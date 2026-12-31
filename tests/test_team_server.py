import base64
import http.client
import json
import secrets
import threading
import time
from http.server import ThreadingHTTPServer

import pytest

from fow.api.http import FowApi
from fow.domain import CandidateSpec, WorkStatus
from fow.remote import RemoteServerError, TeamSession
from fow.runtime import FowRuntime
from fow.store import FowStore
from server.fow_server import Hub, Problem, key


def record(work_id="work_aaaaaaaaaaaa", version=1, title="Attention"):
    return {
        "kind": "work",
        "id": work_id,
        "version": version,
        "title": title,
        "profile": "pallas-sim-v2",
        "status": "draft",
        "used": 0,
        "budget": 1,
        "stages": ["contract"],
        "digest": "",
        "branch": "perf/attention",
    }


def hub(tmp_path):
    cfg = {"DINGTALK_CORP_ID": "corp"}
    members = {
        "uid-a": {"corpId": "corp", "team": "infra", "handle": "qihang", "role": "author"},
        "uid-b": {"corpId": "corp", "team": "infra", "handle": "teammate", "role": "author"},
        "uid-c": {"corpId": "corp", "team": "other", "handle": "other", "role": "author"},
        "uid-r": {"corpId": "corp", "team": "infra", "handle": "reader", "role": "reader"},
    }
    h = Hub(tmp_path / "team.db", cfg, members)
    tokens = {}
    for uid in members:
        token = secrets.token_urlsafe(16)
        h.sessions[key(token)] = (uid, time.time() + 300)
        tokens[uid] = token
    return h, tokens


def test_team_pull_is_scoped_and_idempotent(tmp_path):
    h, tokens = hub(tmp_path)
    try:
        assert h.put(tokens["uid-a"], [record()]) == {"changed": 1}
        assert h.put(tokens["uid-a"], [record()]) == {"changed": 0}
        assert h.pull(tokens["uid-b"], 0, 0)["records"][0]["handle"] == "qihang"
        assert h.pull(tokens["uid-c"], 0, 0)["records"] == []
        with pytest.raises(Problem) as exc:
            h.put(tokens["uid-b"], [record(title="overwrite")])
        assert exc.value.status == 403
    finally:
        h.db.close()


def test_reader_cannot_publish_and_version_conflicts_are_rejected(tmp_path):
    h, tokens = hub(tmp_path)
    try:
        with pytest.raises(Problem) as exc:
            h.put(tokens["uid-r"], [record()])
        assert exc.value.status == 403
        assert h.put(tokens["uid-a"], [record()])["changed"] == 1
        with pytest.raises(Problem) as exc:
            h.put(tokens["uid-a"], [record(version=1, title="different")])
        assert exc.value.status == 409
    finally:
        h.db.close()


def test_run_events_are_team_scoped_idempotent_and_replayable(tmp_path):
    h, tokens = hub(tmp_path)
    try:
        first = h.append_run_event(tokens["uid-a"], "run-1", {"eventId": "evt-1", "type": "token", "data": {"n": 1}})
        same = h.append_run_event(tokens["uid-a"], "run-1", {"eventId": "evt-1", "type": "changed"})
        assert first["seq"] == same["seq"] == 1
        assert h.run_events(tokens["uid-b"], "run-1", 0, 100)["events"][0]["eventId"] == "evt-1"
        assert h.run_events(tokens["uid-c"], "run-1", 0, 100)["events"] == []
        with pytest.raises(Problem) as exc:
            h.append_run_event(tokens["uid-r"], "run-1", {"eventId": "evt-reader"})
        assert exc.value.status == 403
    finally:
        h.db.close()


def test_v2_run_routes_use_same_team_authentication(tmp_path):
    import json
    import threading
    from http.server import ThreadingHTTPServer
    from urllib.request import Request, urlopen

    from server import fow_server

    h, tokens = hub(tmp_path)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), fow_server.make_handler(h))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        def request(method, path, payload=None):
            body = None if payload is None else json.dumps(payload).encode()
            req = Request(f"http://127.0.0.1:{httpd.server_port}{path}", data=body, method=method, headers={"Authorization": "Bearer " + tokens["uid-a"], "Content-Type": "application/json"})
            with urlopen(req) as response:
                return response.status, json.load(response)
        assert request("POST", "/api/v2/runs/run-v2/metadata", {"taskId": "task-v2"})[0] == 200
        assert request("POST", "/api/v2/runs/run-v2/artifacts", {"artifactId": "artifact-v2", "name": "report.json", "uri": "inline://artifact-v2", "shared": True})[0] == 200
        encoded = base64.b64encode(b"{}").decode()
        assert request("POST", "/api/v2/runs/run-v2/artifacts/artifact-v2/content", {"contentBase64": encoded})[0] == 200
        assert request("POST", "/api/v2/runs/run-v2/events", {"eventId": "evt-v2", "data": {"ok": True}})[0] == 200
        status, run = request("GET", "/api/v2/runs/run-v2")
        assert status == 200 and run["events"][0]["eventId"] == "evt-v2"
        assert run["artifacts"][0]["artifactId"] == "artifact-v2"
        assert "content" not in run["artifacts"][0]
        status, body = request("GET", "/api/v2/runs/run-v2/artifacts/artifact-v2/content")
        assert status == 200 and body["contentBase64"] == encoded
        assert request("POST", "/api/v2/runs/run-v2/metrics", {"e2e_time_ms": 10})[1]["metrics"]["e2e_time_ms"] == 10
    finally:
        httpd.shutdown()
        httpd.server_close()
        h.db.close()


def test_team_asset_release_permissions_and_immutable_versions(tmp_path):
    h, tokens = hub(tmp_path)
    h.members["uid-p"] = {"corpId": "corp", "team": "infra", "handle": "publisher", "role": "publisher"}
    h.sessions[key("publisher-token")] = ("uid-p", time.time() + 300)
    try:
        bot = {"kind": "bot", "id": "bot_alpha", "version": 1, "title": "Alpha", "text": "Reusable bot", "module": "fow", "workId": "", "retired": False, "definition": {"executor": "code"}, "downloadable": True}
        assert h.put_asset(tokens["uid-a"], "infra", bot)["version"] == 1
        assert h.assets(tokens["uid-b"], kind="bot")[0]["id"] == "bot_alpha"
        with pytest.raises(Problem) as exc:
            h.put_asset(tokens["uid-a"], "infra", bot, "publish")
        assert exc.value.status == 403
        published = h.put_asset("publisher-token", "infra", bot, "publish")
        assert published["published"] and published["version"] == 2
        assert h.put_asset("publisher-token", "infra", published, "accept")["accepted"]
        with pytest.raises(Problem) as exc:
            h.put_asset(tokens["uid-a"], "other", bot)
        assert exc.value.status == 404
    finally:
        h.db.close()


def test_explicit_permissions_are_independent(tmp_path):
    h, tokens = hub(tmp_path)
    h.members["uid-e"] = {"corpId": "corp", "team": "infra", "handle": "editor", "role": "author", "permissions": ["edit"]}
    h.sessions[key("editor-token")] = ("uid-e", time.time() + 300)
    row = {"kind": "template", "id": "template_alpha", "version": 1, "title": "Template", "text": "Reusable template", "module": "fow", "workId": "", "retired": False}
    try:
        assert h.put_asset("editor-token", "infra", row)["id"] == "template_alpha"
        with pytest.raises(Problem) as exc:
            h.assets("editor-token")
        assert exc.value.status == 403
        with pytest.raises(Problem) as exc:
            h.append_run_event("editor-token", "run", {"eventId": "evt"})
        assert exc.value.status == 403
    finally:
        h.db.close()


def test_two_authenticated_hub_clients_replay_events_and_artifact_permissions(tmp_path):
    h, tokens = hub(tmp_path)
    import json
    import threading
    from http.server import ThreadingHTTPServer
    from urllib.error import HTTPError
    from urllib.request import Request, urlopen

    from server import fow_server

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), fow_server.make_handler(h))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        def call(token, method, path, payload=None):
            body = None if payload is None else json.dumps(payload).encode()
            req = Request(f"http://127.0.0.1:{httpd.server_port}{path}", data=body, method=method, headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
            try:
                with urlopen(req) as response:
                    return response.status, json.load(response)
            except HTTPError as exc:
                return exc.code, json.load(exc)

        event = {"eventId": "approval-1", "eventType": "approval", "invocationId": "inv-1", "data": {"decision": "approved"}}
        assert call(tokens["uid-a"], "POST", "/api/v2/runs/run-shared/events", event)[0] == 200
        status, replay = call(tokens["uid-b"], "GET", "/api/v2/runs/run-shared/events?afterSeq=0&limit=100")
        assert status == 200 and replay["events"][0]["eventId"] == "approval-1"
        assert call(tokens["uid-a"], "POST", "/api/v2/runs/run-shared/artifacts", {"artifactId": "local-only", "shared": False})[0] == 200
        assert call(tokens["uid-b"], "GET", "/api/v2/artifacts/local-only")[0] == 403
        assert call(tokens["uid-a"], "POST", "/api/v2/runs/run-shared/artifacts", {"artifactId": "shared", "shared": True, "uri": "https://example.invalid/trace"})[0] == 200
        status, artifact = call(tokens["uid-b"], "GET", "/api/v2/runs/run-shared/artifacts/shared")
        assert status == 200 and artifact["runId"] == "run-shared"
        assert call(tokens["uid-b"], "GET", "/api/v2/runs/other/artifacts/shared")[0] == 404
        assert call(tokens["uid-c"], "GET", "/api/v2/runs/run-shared/events?afterSeq=0&limit=100")[1]["events"] == []
    finally:
        httpd.shutdown()
        httpd.server_close()
        h.db.close()


def test_oauth_pair_is_single_use_and_checks_corp(tmp_path, monkeypatch):
    import io
    import json
    from urllib.parse import parse_qs, urlsplit

    from server import fow_server as server

    h, tokens = hub(tmp_path)
    h.cfg.update(
        DINGTALK_CLIENT_ID="app",
        DINGTALK_CLIENT_SECRET="fixture-only",
        DINGTALK_REDIRECT_URI="https://company.example" + server.CALLBACK,
    )
    replies = iter(
        [
            {},
            {"corpId": "other"},
            {"corpId": "corp", "accessToken": "sample"},
            {"unionId": "unknown"},
            {"corpId": "corp", "accessToken": "sample"},
            {"unionId": "uid-a"},
        ]
    )
    monkeypatch.setattr(
        server, "urlopen", lambda *a, **kw: io.BytesIO(json.dumps(next(replies)).encode())
    )
    try:
        for _ in range(3):
            pair = h.start()
            with pytest.raises(Problem) as denied:
                h.callback(pair["state"], "code", nonce=h.pending[pair["state"]]["nonce"])
            assert denied.value.status == 403
            with pytest.raises(Problem):
                h.finish(pair)
        pair = h.start()
        params = parse_qs(urlsplit(pair["authorizationUrl"]).query)
        assert params["scope"] == ["openid corpid"] and params["corpId"] == ["corp"]
        assert h.finish(pair) == {"pending": True}
        with pytest.raises(Problem):
            h.callback("unknown", "code")
        with pytest.raises(Problem):
            h.finish(dict(pair, proof="wrong"))
        h.callback(pair["state"], "code", nonce=h.pending[pair["state"]]["nonce"])
        with pytest.raises(Problem):
            h.callback(pair["state"], "code")
        result = h.finish(pair)
        assert result["principal"] == h.principal(tokens["uid-a"])
        with pytest.raises(Problem):
            h.finish(pair)
        del h.members["uid-a"]
        with pytest.raises(Problem):
            h.pull(result["token"], 0, 0)
        h.sessions[key(tokens["uid-b"])] = ("uid-b", 0)
        with pytest.raises(Problem):
            h.pull(tokens["uid-b"], 0, 0)
    finally:
        h.db.close()


def test_paging_and_private_fields(tmp_path):
    h, tokens = hub(tmp_path)
    try:
        token = tokens["uid-a"]
        h.put(token, [record(f"work_{n:012x}") for n in range(64)])
        h.put(token, [record()])
        page = h.pull(token, 0, 0)
        assert page["more"] and len(page["records"]) == 64
        assert h.pull(token, page["cursor"], 0)["records"][0]["id"] == record()["id"]
        for item in [
            dict(record(), owner="forged"),
            dict(record(), prompt="not shared"),
            record(title="api_key=12345"),
            record(title="C:/Users/private"),
        ]:
            with pytest.raises(ValueError):
                h.put(token, [item])
    finally:
        h.db.close()


def test_two_desktops_sync_and_switch_accounts(tmp_path, monkeypatch):
    import http.client
    import json
    import threading
    from http.server import ThreadingHTTPServer

    from fow.api.http import FowApi
    from fow.remote import DesktopTeam, RemoteServerError
    from fow.store import FowStore
    from server import fow_server as server

    h, _ = hub(tmp_path)
    h.cfg.update(
        DINGTALK_CLIENT_ID="app",
        DINGTALK_CLIENT_SECRET="fixture-only",
        DINGTALK_REDIRECT_URI="https://company.example" + server.CALLBACK,
    )
    monkeypatch.setattr(server, "ding_identity", lambda cfg, code: code)
    monkeypatch.setattr("webbrowser.open", lambda url: True)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(h))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    class Transport:
        def request(self, path, body=None, token=None, timeout=5):
            conn = http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=timeout)
            try:
                conn.request(
                    "GET" if body is None else "POST",
                    path,
                    None if body is None else json.dumps(body),
                    {
                        "Content-Type": "application/json",
                        "Authorization": "Bearer " + (token or ""),
                    },
                )
                res = conn.getresponse()
                data = json.load(res)
                if res.status != 200:
                    raise RemoteServerError(res.status, data["error"])
                return data
            finally:
                conn.close()

    def desktop(name):
        return DesktopTeam(
            FowStore(tmp_path / name), Transport(), lambda db, actor: FowApi(db, actor=actor)
        )

    def login(d, uid):
        assert d.dispatch("GET", "/api/v2/overview", None)[0] == 401
        assert d.dispatch("POST", "/api/v2/server/login", {}) == (200, {"pending": True})
        h.callback(d.pair["state"], uid, nonce=h.pending[d.pair["state"]]["nonce"])
        assert d.dispatch("POST", "/api/v2/server/finish", {}) == (200, {"authenticated": True})

    def wait_for(d, predicate):
        until = time.monotonic() + 4
        while time.monotonic() < until:
            records = d.session.state(True)["records"]
            if predicate(records):
                return records
            time.sleep(0.02)
        pytest.fail(str(d.session.state()))

    a, b = desktop("a.db"), desktop("b.db")
    try:
        old = FowApi(a.legacy)
        status, w = old.dispatch(
            "POST",
            "/api/v2/works",
            {"title": "Test", "objective": "Do not upload this private objective"},
        )
        old.executor.close()
        assert status == 201
        login(a, "uid-a")
        login(b, "uid-r")
        assert b.dispatch("POST", "/api/v2/works", {})[0] == 403
        assert a.dispatch("POST", "/api/v2/server/import", {"confirmed": True})[0] == 200
        rows = wait_for(b, lambda rs: len(rs) == 1)
        assert rows[0]["owner"] == a.session.me["member"] and "objective" not in rows[0]
        assert a.legacy.get_work(w["work_id"])["created_by"] == "local-user"
        asset = dict(
            id="learn_000000000000",
            kind="skill",
            module="attention",
            version=1,
            workId=w["work_id"],
            title="demo",
            text="Retest before reuse",
        )
        with a.session.store.write():
            a.session.store._conn.execute(
                "INSERT INTO assets VALUES('default',?,1,?,0)", (asset["id"], json.dumps(asset))
            )
        assert (
            a.dispatch("POST", "/api/v2/server/share", {"id": asset["id"], "version": 1})[0] == 200
        )
        wait_for(b, lambda rs: len(rs) == 2)
        with a.session.store.write():
            a.session.store._conn.execute("UPDATE assets SET retired=1")
        a.session.wake.set()
        wait_for(b, lambda rs: any(r.get("retired") for r in rs))
        token = a.session.token
        assert a.dispatch("POST", "/api/v2/server/logout", {})[0] == 200
        with pytest.raises(Problem):
            h.principal(token)
        login(a, "uid-c")
        assert not a.session.store.list_works() and a.legacy_count() == 0
        assert a.dispatch("POST", "/api/v2/server/import", {"confirmed": True})[0] == 409
    finally:
        for d in (a, b):
            d.close()
            d.legacy.close()
        httpd.shutdown()
        httpd.server_close()
        h.db.close()


def test_team_session_automatically_syncs_run_approval_metrics_events_and_artifacts(tmp_path):
    h, tokens = hub(tmp_path)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), __import__("server.fow_server", fromlist=["make_handler"]).make_handler(h))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    class Transport:
        def request(self, path, body=None, token=None, timeout=5):
            conn = http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=timeout)
            try:
                conn.request(
                    "GET" if body is None else "POST",
                    path,
                    None if body is None else json.dumps(body),
                    {"Content-Type": "application/json", "Authorization": "Bearer " + (token or "")},
                )
                response = conn.getresponse()
                data = json.load(response)
                if response.status != 200:
                    raise RemoteServerError(response.status, data.get("error", "request failed"))
                return data
            finally:
                conn.close()

    a_store, b_store = FowStore(tmp_path / "a-run.db"), FowStore(tmp_path / "b-run.db")
    a_member = h.member("uid-a")["member"]
    a = TeamSession(Transport(), tokens["uid-a"], h.member("uid-a"), a_store, lambda db, actor: FowApi(db, actor=actor))
    b = TeamSession(Transport(), tokens["uid-b"], h.member("uid-b"), b_store, lambda db, actor: FowApi(db, actor=actor))
    try:
        runtime = FowRuntime(a_store)
        runtime.register_repository(binding_id="repo", team_id="default", name="repo", root=".", revision="rev", allowed_paths=["kernels/**"])
        work = runtime.create_work(team_id="default", title="Synced run", objective="Verify automatic run sync", created_by=a_member)
        work = runtime.freeze_contract(work["work_id"], repository_binding_id="repo")
        candidate = CandidateSpec("candidate_sync", work["work_id"], work["contract_digest"], "config", {"tile": 1})
        a_store.add_candidate(candidate)
        trial = a_store.create_trial(work["work_id"], candidate.candidate_id, 1)
        report = {
            "candidateId": candidate.candidate_id,
            "receipt": {"candidate_digest": candidate.digest, "contract_digest": work["contract_digest"]},
            "passed": True,
        }
        a_store.add_evidence(work["work_id"], "verification", report, trusted=False, trial_id=trial["runId"])
        a_store.update_work_status(work["work_id"], WorkStatus.VERIFYING, expected=(WorkStatus.CONTRACT_FROZEN,))
        a_store.update_work_status(work["work_id"], WorkStatus.WAITING_APPROVAL, expected=(WorkStatus.VERIFYING,))
        runtime.approve(work["work_id"], candidate.candidate_id, a_member)
        a_store.append_run_event(trial["runId"], {"eventId": "sync-event", "eventType": "measurement", "data": {"ok": True}})
        a_store.update_run_metrics(trial["runId"], {"latencyMs": 12.5, "hardware": "cpu"})
        a.wake.set()

        deadline = time.monotonic() + 5
        synced = None
        while time.monotonic() < deadline:
            synced = next((row for row in b.state(True)["records"] if row.get("kind") == "run" and row.get("runId") == trial["runId"]), None)
            if synced and synced.get("approvals") and synced.get("metrics", {}).get("latencyMs") == 12.5 and synced.get("artifacts"):
                break
            time.sleep(0.02)
        assert synced is not None
        assert synced["approvals"][0]["candidate_id"] == candidate.candidate_id
        assert synced["events"][0]["eventId"] == trial["runId"] + ":created"
        assert synced["events"][-1]["eventId"] == "sync-event"
        artifact = synced["artifacts"][0]
        assert "content" not in artifact
        local_artifact = a_store.get_run_artifacts(trial["runId"])[0]
        encoded = base64.b64encode(local_artifact["content"].encode()).decode()
        a.put_artifact_content(trial["runId"], artifact["artifactId"], encoded)
        downloaded = b.artifact_content(trial["runId"], artifact["artifactId"])
        assert base64.b64decode(downloaded["contentBase64"]) == local_artifact["content"].encode()
        assert b.run_events(trial["runId"], 1)["events"][-1]["eventId"] == "sync-event"
    finally:
        a.close()
        b.close()
        a_store.close()
        b_store.close()
        httpd.shutdown()
        httpd.server_close()
        h.db.close()
