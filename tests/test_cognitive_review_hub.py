import json
import secrets
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from fow.remote import DesktopTeam, RemoteServerError
from fow.store import FowStore
from server.fow_server import Hub, key, make_handler


def make_hub(tmp_path):
    members = {
        "author": {"corpId": "corp", "team": "alpha", "handle": "author", "role": "author"},
        "reader": {"corpId": "corp", "team": "alpha", "handle": "reader", "role": "reader"},
        "reviewer": {"corpId": "corp", "team": "alpha", "handle": "reviewer", "role": "publisher"},
        "other": {"corpId": "corp", "team": "beta", "handle": "other", "role": "author"},
    }
    hub = Hub(tmp_path / "cognitive-review.db", {"DINGTALK_CORP_ID": "corp"}, members)
    tokens = {}
    for uid in members:
        token = secrets.token_urlsafe(16)
        hub.sessions[key(token)] = (uid, time.time() + 300)
        tokens[uid] = token
    hub.db.execute(
        "INSERT INTO bots VALUES(?,?,?,?,?,?,?,?,?)",
        (
            "corp", "alpha", "review-bot", 7,
            hub.member("author")["member"], hub.member("author")["member"], "[]",
            json.dumps({
                "bot_id": "review-bot", "version": 7, "visibility": "team",
                "name": "Review Bot", "description": "", "executionMode": "code_only",
                "constraints": {}, "acceptanceGate": {"mode": "none"},
            }),
            "now",
        ),
    )
    hub.db.commit()
    return hub, tokens


def start_server(hub):
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(hub))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


def call(server, token, method, path, payload=None):
    data = None if payload is None else json.dumps(payload).encode()
    request = Request(
        f"http://127.0.0.1:{server.server_port}{path}",
        data=data,
        method=method,
        headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
    )
    try:
        with urlopen(request) as response:
            return response.status, json.load(response)
    except HTTPError as exc:
        return exc.code, json.load(exc)


def establish_run(hub, token, run_id="run-review"):
    hub.save_run_metadata(token, run_id, {"projectId": "project-1", "taskId": "task-1"})
    hub.record_trusted_run_execution(
        team_id="alpha", run_id=run_id, task_id="task-1", bot_id="review-bot", bot_version=7,
    )
    hub.append_run_event(
        token,
        run_id,
        {"eventId": run_id + ":created", "eventType": "run_created", "botId": "forged-bot", "botVersion": 999},
    )


class HttpClient:
    def __init__(self, server):
        self.server = server
        self.paths = []

    def request(self, path, body=None, token=None, timeout=5):
        self.paths.append(path)
        data = None if body is None else json.dumps(body).encode()
        request = Request(
            f"http://127.0.0.1:{self.server.server_port}{path}",
            data=data,
            method="GET" if body is None else "POST",
            headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
        )
        try:
            with urlopen(request, timeout=timeout) as response:
                payload = json.load(response)
                if response.status != 200:
                    raise RemoteServerError(response.status, payload.get("error", "request failed"))
                return payload
        except HTTPError as exc:
            payload = json.load(exc)
            raise RemoteServerError(exc.code, payload.get("error", "request failed")) from exc


class ProxySession:
    def __init__(self, client, token, principal, store):
        self.client = client
        self.token = token
        self.me = principal
        self.store = store
        self.stop = threading.Event()
        self.expires = time.monotonic() + 3600
        self.disconnected = False

    def disconnect(self, reason="hub session unavailable"):
        self.disconnected = True
        self.stop.set()

    def close(self):
        self.disconnect("closed")


def test_formal_cognitive_review_http_lifecycle_and_isolation(tmp_path):
    hub, tokens = make_hub(tmp_path)
    server = start_server(hub)
    try:
        establish_run(hub, tokens["author"])
        safe = {"finding": "approved", "score": 1}
        status, pending = call(
            server,
            tokens["author"],
            "POST",
            "/api/v2/teams/alpha/cognitive/reviews",
            {
                "runId": "run-review", "observation": safe,
                "actor": "forged", "teamId": "beta", "accountId": "forged",
                "botId": "forged-bot", "botVersion": 999, "confirm": True,
            },
        )
        assert status == 200
        assert pending["status"] == "pending"
        assert pending["taskId"] == "task-1"
        assert pending["botId"] == "review-bot" and pending["botVersion"] == 7
        assert pending["approvedBy"] is None and pending["snapshotId"] is None

        status, not_ready = call(
            server, tokens["reader"], "GET",
            "/api/v2/teams/alpha/cognitive/snapshots/latest?botId=review-bot&botVersion=7",
        )
        assert status == 404

        status, duplicate = call(
            server, tokens["author"], "POST", "/api/v2/teams/alpha/cognitive/reviews",
            {"runId": "run-review", "observation": safe, "botId": "wrong"},
        )
        assert status == 200 and duplicate["duplicate"] is True and duplicate["reviewId"] == pending["reviewId"]
        status, conflict = call(
            server, tokens["author"], "POST", "/api/v2/teams/alpha/cognitive/reviews",
            {"runId": "run-review", "observation": {"finding": "changed"}},
        )
        assert status == 409
        status, unsafe = call(
            server, tokens["author"], "POST", "/api/v2/teams/alpha/cognitive/reviews",
            {"runId": "run-review", "observation": {"path": "C:/private/report"}},
        )
        assert status == 400

        status, denied = call(
            server, tokens["author"], "POST",
            f"/api/v2/teams/alpha/cognitive/reviews/{pending['reviewId']}/approve", {"confirm": False},
        )
        assert status == 403
        status, approved = call(
            server, tokens["reviewer"], "POST",
            f"/api/v2/teams/alpha/cognitive/reviews/{pending['reviewId']}/approve",
            {"confirm": False, "actor": "forged"},
        )
        assert status == 200 and approved["status"] == "approved"
        assert approved["botId"] == "review-bot" and approved["botVersion"] == 7
        assert approved["approvedBy"] == hub.member("reviewer")["member"]
        status, approved_again = call(
            server, tokens["reviewer"], "POST",
            f"/api/v2/teams/alpha/cognitive/reviews/{pending['reviewId']}/approve", {},
        )
        assert status == 200 and approved_again["duplicate"] is True

        status, selected = call(
            server, tokens["reader"], "GET",
            "/api/v2/teams/alpha/cognitive/snapshots/latest?botId=review-bot&botVersion=7",
        )
        assert status == 200 and selected["botId"] == "review-bot" and selected["botVersion"] == 7
        status, wrong_version = call(
            server, tokens["reader"], "GET",
            "/api/v2/teams/alpha/cognitive/snapshots/latest?botId=review-bot&botVersion=8",
        )
        assert status == 404
        status, cross_team = call(
            server, tokens["other"], "GET",
            "/api/v2/teams/alpha/cognitive/snapshots/latest?botId=review-bot&botVersion=7",
        )
        assert status == 404
        status, cross_review = call(
            server, tokens["other"], "POST", "/api/v2/teams/alpha/cognitive/reviews",
            {"runId": "run-review", "observation": safe},
        )
        assert status == 404

        status, revoke_denied = call(
            server, tokens["author"], "POST",
            f"/api/v2/teams/alpha/cognitive/reviews/{pending['reviewId']}/revoke", {},
        )
        assert status == 403
        status, revoked = call(
            server, tokens["reviewer"], "POST",
            f"/api/v2/teams/alpha/cognitive/reviews/{pending['reviewId']}/revoke", {},
        )
        assert status == 200 and revoked["status"] == "revoked"
        status, after_revoke = call(
            server, tokens["reader"], "GET",
            "/api/v2/teams/alpha/cognitive/snapshots/latest?botId=review-bot&botVersion=7",
        )
        assert status == 404
    finally:
        server.shutdown()
        server.server_close()
        hub.db.close()


def test_cognitive_review_requires_server_owned_run_binding_and_serializes_duplicates(tmp_path):
    hub, tokens = make_hub(tmp_path)
    server = start_server(hub)
    try:
        hub.save_run_metadata(tokens["author"], "run-unbound", {"taskId": "task-unbound"})
        hub.append_run_event(
            tokens["author"], "run-unbound",
            {"eventId": "run-unbound:created", "eventType": "run_created", "botId": "review-bot", "botVersion": 7},
        )
        status, rejected = call(
            server, tokens["author"], "POST", "/api/v2/teams/alpha/cognitive/reviews",
            {"runId": "run-unbound", "observation": {"finding": "safe", "botId": "forged"}, "botVersion": 7},
        )
        assert status == 409 and "binding" in rejected["error"]

        establish_run(hub, tokens["author"], "run-race")
        payload = {"runId": "run-race", "observation": {"finding": "same"}}
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: call(server, tokens["author"], "POST", "/api/v2/teams/alpha/cognitive/reviews", payload), range(2)))
        assert all(status == 200 for status, _ in results)
        review_ids = {body["reviewId"] for _, body in results}
        assert len(review_ids) == 1
        assert sum(not body["duplicate"] for _, body in results) == 1
        count = hub.db.execute("SELECT COUNT(*) FROM fow_cognitive_reviews WHERE run_id='run-race'").fetchone()[0]
        assert count == 1
    finally:
        server.shutdown()
        server.server_close()
        hub.db.close()


def test_desktop_team_proxies_cognitive_review_http_lifecycle_without_local_fallback(tmp_path):
    hub, tokens = make_hub(tmp_path)
    server = start_server(hub)
    legacy = FowStore(tmp_path / "desktop.db")
    client = HttpClient(server)
    desktop = DesktopTeam(legacy, client, lambda store, member: None)
    desktop.session = ProxySession(
        client, tokens["reviewer"], hub.member("reviewer"), legacy,
    )
    try:
        establish_run(hub, tokens["author"], "run-proxy")
        status, listed = desktop.dispatch(
            "GET", "/api/v2/teams/alpha/cognitive/reviews?after=0&limit=10", None,
        )
        assert status == 200 and listed["reviews"] == []
        assert client.paths[-1].endswith("/cognitive/reviews?after=0&limit=10")

        status, pending = desktop.dispatch(
            "POST", "/api/v2/teams/alpha/cognitive/reviews", {
                "runId": "run-proxy", "observation": {"finding": "safe"},
                "actor": "forged", "teamId": "beta", "accountId": "forged",
                "botId": "forged", "botVersion": 999, "confirm": False,
            },
        )
        assert status == 200 and pending["status"] == "pending"
        review_id = pending["reviewId"]

        status, approved = desktop.dispatch(
            "POST", f"/api/v2/teams/alpha/cognitive/reviews/{review_id}/approve", {"confirm": False},
        )
        assert status == 200 and approved["status"] == "approved"
        status, snapshot = desktop.dispatch(
            "GET", "/api/v2/teams/alpha/cognitive/snapshots/latest?botId=review-bot&botVersion=7", None,
        )
        assert status == 200 and snapshot["botId"] == "review-bot" and snapshot["botVersion"] == 7

        status, revoked = desktop.dispatch(
            "POST", f"/api/v2/teams/alpha/cognitive/reviews/{review_id}/revoke", {},
        )
        assert status == 200 and revoked["status"] == "revoked"
        status, after_revoke = desktop.dispatch(
            "GET", "/api/v2/teams/alpha/cognitive/snapshots/latest?botId=review-bot&botVersion=7", None,
        )
        assert status == 404 and after_revoke["source"] == "hub"
        assert after_revoke["upstreamStatus"] == 404
    finally:
        desktop.close()
        legacy.close()
        server.shutdown()
        server.server_close()
        hub.db.close()


def test_desktop_team_reader_and_author_post_errors_are_hub_attributed(tmp_path):
    hub, tokens = make_hub(tmp_path)
    server = start_server(hub)
    legacy = FowStore(tmp_path / "desktop-reader.db")
    client = HttpClient(server)
    desktop = DesktopTeam(legacy, client, lambda store, member: None)
    try:
        establish_run(hub, tokens["author"], "run-reader")
        desktop.session = ProxySession(
            client, tokens["reader"], hub.member("reader"), legacy,
        )
        status, reader_create = desktop.dispatch(
            "POST", "/api/v2/teams/alpha/cognitive/reviews", {
                "runId": "run-reader", "observation": {"finding": "safe"},
            },
        )
        assert status == 403
        assert reader_create["source"] == "hub" and reader_create["upstreamStatus"] == 403
        assert hub.db.execute("SELECT COUNT(*) FROM fow_cognitive_reviews").fetchone()[0] == 0

        desktop.session = ProxySession(
            client, tokens["author"], hub.member("author"), legacy,
        )
        status, pending = desktop.dispatch(
            "POST", "/api/v2/teams/alpha/cognitive/reviews", {
                "runId": "run-reader", "observation": {"finding": "safe"},
            },
        )
        assert status == 200 and pending["status"] == "pending"
        desktop.session = ProxySession(
            client, tokens["reader"], hub.member("reader"), legacy,
        )
        status, reader_approve = desktop.dispatch(
            "POST", f"/api/v2/teams/alpha/cognitive/reviews/{pending['reviewId']}/approve", {},
        )
        assert status == 403
        assert reader_approve["source"] == "hub" and reader_approve["upstreamStatus"] == 403
        assert hub.db.execute(
            "SELECT status, approved_by FROM fow_cognitive_reviews WHERE review_id=?",
            (pending["reviewId"],),
        ).fetchone()["status"] == "pending"
        assert client.paths[-1].endswith(f"/cognitive/reviews/{pending['reviewId']}/approve")
    finally:
        desktop.close()
        legacy.close()
        server.shutdown()
        server.server_close()
        hub.db.close()
