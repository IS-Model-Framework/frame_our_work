import json
import secrets
import threading
import time
from http.server import ThreadingHTTPServer
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from fow.remote import DesktopTeam, RemoteServerError
from fow.store import FowStore
from server.fow_server import Hub, key, make_handler


def make_hub(tmp_path):
    members = {
        "a": {"corpId": "corp", "team": "alpha", "handle": "alice", "role": "author"},
        "reader": {"corpId": "corp", "team": "alpha", "handle": "reader", "role": "reader"},
        "other": {"corpId": "corp", "team": "beta", "handle": "other", "role": "author"},
    }
    hub = Hub(tmp_path / "hub.db", {"DINGTALK_CORP_ID": "corp"}, members)
    tokens = {}
    for uid in members:
        token = secrets.token_urlsafe(16)
        hub.sessions[key(token)] = (uid, time.time() + 300)
        tokens[uid] = token
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(hub))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return hub, tokens, server


class HttpClient:
    def __init__(self, server):
        self.base = f"http://127.0.0.1:{server.server_port}"
        self.calls = []

    def request(self, path, body=None, token=None, timeout=5):
        self.calls.append((path, body))
        raw = None if body is None else json.dumps(body).encode()
        req = Request(
            self.base + path, data=raw, method="GET" if body is None else "POST",
            headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
        )
        try:
            with urlopen(req, timeout=timeout) as response:
                return json.load(response)
        except HTTPError as exc:
            body = json.load(exc)
            raise RemoteServerError(exc.code, body.get("error", "request failed"))


def desktop_for(hub, tokens, server, user="a"):
    client = HttpClient(server)
    # Use an independent local ledger; this test only verifies proxy routing.
    import tempfile
    store = FowStore(tempfile.mktemp(suffix=".db"))
    desktop = DesktopTeam(store, client, lambda *_: None)
    desktop.session = SimpleNamespace(
        stop=threading.Event(), expires=time.monotonic() + 60,
        me=hub.member(user), token=tokens[user], client=client,
        state=lambda include=False: {"principal": hub.member(user)},
        disconnect=lambda reason: None,
    )
    return desktop, client, store


def test_desktop_team_projects_tasks_crud_and_raw_query(tmp_path):
    hub, tokens, server = make_hub(tmp_path)
    desktop, client, store = desktop_for(hub, tokens, server)
    try:
        status, project = desktop.dispatch("POST", "/api/v2/projects", {"projectId": "p1", "name": "Project"})
        assert status == 200 and project["teamId"] == "alpha" and project["accountId"]
        status, duplicate = desktop.dispatch("POST", "/api/v2/projects", {"projectId": "p1", "name": "Project"})
        assert status == 409 and duplicate["source"] == "hub" and duplicate["upstreamStatus"] == 409
        status, listed = desktop.dispatch("GET", "/api/v2/projects?status=active", None)
        assert status == 200 and listed["projects"][0]["projectId"] == "p1"
        assert client.calls[-1][0].endswith("?status=active")
        status, changed_project = desktop.dispatch("POST", "/api/v2/projects/p1", {"status": "archived"})
        assert status == 200 and changed_project["status"] == "archived"
        status, task = desktop.dispatch("POST", "/api/v2/projects/p1/tasks", {"taskId": "t1", "title": "Task"})
        assert status == 200 and task["projectId"] == "p1" and task["teamId"] == "alpha"
        status, changed = desktop.dispatch("POST", "/api/v2/tasks/t1", {"status": "done"})
        assert status == 200 and changed["status"] == "done"
        status, tasks = desktop.dispatch("GET", "/api/v2/tasks?projectId=p1", None)
        assert status == 200 and tasks["tasks"][0]["taskId"] == "t1"
    finally:
        store.close(); server.shutdown(); server.server_close(); hub.db.close()


def test_legacy_run_index_without_authoritative_parent_stays_pending(tmp_path):
    hub, tokens, server = make_hub(tmp_path)
    try:
        hub.save_run_metadata(
            tokens["a"], "legacy-run", {"projectId": "missing", "taskId": "legacy-task"}
        )
        pending = hub.db.execute(
            "SELECT project_id, task_id, reason FROM fow_migration_pending WHERE run_id=?",
            ("legacy-run",),
        ).fetchone()
        assert tuple(pending) == ("missing", "legacy-task", "missing_parent")
    finally:
        server.shutdown()
        server.server_close()
        hub.db.close()


def test_pending_run_keeps_attribution_when_legacy_parents_are_added(tmp_path):
    hub, tokens, server = make_hub(tmp_path)
    try:
        payload = {
            "project_id": "p1",
            "task_id": "t1",
            "case_id": "case-1",
            "attempt_id": "attempt-1",
        }
        hub.save_run_metadata(tokens["a"], "legacy-snake-run", payload)
        pending = hub.db.execute(
            "SELECT project_id, task_id, reason FROM fow_migration_pending WHERE run_id=?",
            ("legacy-snake-run",),
        ).fetchone()
        assert tuple(pending) == ("p1", "t1", "missing_parent")

        hub.create_project(tokens["a"], {"projectId": "p1", "name": "Project"})
        hub.create_task(tokens["a"], "p1", {"taskId": "t1", "title": "Task"})
        hub.save_run_metadata(tokens["a"], "legacy-snake-run", payload)

        assert hub.db.execute(
            "SELECT 1 FROM fow_migration_pending WHERE run_id=?", ("legacy-snake-run",)
        ).fetchone() is None
        index = hub.db.execute(
            "SELECT project_id, task_id, case_id, attempt_id FROM fow_run_index WHERE run_id=?",
            ("legacy-snake-run",),
        ).fetchone()
        assert tuple(index) == ("p1", "t1", "case-1", "attempt-1")
        overview = hub.project_overview(tokens["a"], "p1")
        assert [run["runId"] for run in overview["runs"]] == ["legacy-snake-run"]
    finally:
        server.shutdown()
        server.server_close()
        hub.db.close()


def test_unattributed_run_is_visible_as_pending(tmp_path):
    hub, tokens, server = make_hub(tmp_path)
    try:
        hub.save_run_metadata(tokens["a"], "unattributed-run", {"title": "Needs attribution"})
        pending = hub.list_migration_pending(tokens["a"])
        assert len(pending["items"]) == 1
        assert pending["items"][0]["runId"] == "unattributed-run"
        assert pending["items"][0]["projectId"] is None
        assert pending["items"][0]["taskId"] is None
        assert pending["items"][0]["reason"] == "missing_parent"
    finally:
        server.shutdown()
        server.server_close()
        hub.db.close()


def test_desktop_team_proxies_pending_migrations_pagination_and_errors(tmp_path):
    hub, tokens, server = make_hub(tmp_path)
    desktop, client, store = desktop_for(hub, tokens, server)
    try:
        for run_id in ("legacy-a", "legacy-b", "legacy-c"):
            hub.save_run_metadata(tokens["a"], run_id, {"projectId": "missing", "taskId": run_id})
        status, page = desktop.dispatch("GET", "/api/v2/migrations/pending?limit=2", None)
        assert status == 200 and len(page["items"]) == 2 and page["nextCursor"]
        assert client.calls[-1][0] == "/api/v2/migrations/pending?limit=2"
        status, next_page = desktop.dispatch(
            "GET", "/api/v2/migrations/pending?limit=2&cursor=" + page["nextCursor"], None
        )
        assert status == 200 and len(next_page["items"]) == 1
        status, bad = desktop.dispatch("GET", "/api/v2/migrations/pending?limit=wat", None)
        assert status == 400 and bad["source"] == "hub" and bad["upstreamStatus"] == 400
        other, _, other_store = desktop_for(hub, tokens, server, "other")
        status, isolated = other.dispatch("GET", "/api/v2/migrations/pending?limit=2", None)
        assert status == 200 and isolated["items"] == []
        other_store.close()
    finally:
        store.close(); server.shutdown(); server.server_close(); hub.db.close()


    hub, tokens, server = make_hub(tmp_path)
    desktop, _, store = desktop_for(hub, tokens, server)
    try:
        status, missing = desktop.dispatch("GET", "/api/v2/projects/not-there", None)
        assert status == 404 and missing["source"] == "hub"
        status, listed = desktop.dispatch("GET", "/api/v2/projects", None)
        assert status == 200 and listed["projects"] == []
        reader, _, reader_store = desktop_for(hub, tokens, server, "reader")
        status, forbidden = reader.dispatch("POST", "/api/v2/projects", {"projectId": "p", "name": "No"})
        assert status == 403 and forbidden["source"] == "hub"
        reader_store.close()
    finally:
        store.close(); server.shutdown(); server.server_close(); hub.db.close()
