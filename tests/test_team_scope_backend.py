import base64
import hashlib
import json
import secrets
import threading
import time
from http.server import ThreadingHTTPServer
from types import SimpleNamespace
from urllib.request import Request, urlopen

import pytest

from fow.remote import DesktopTeam, RemoteServerError
from fow.store import FowStore, StoreError
from server.fow_server import Hub, Problem, key, make_handler


def make_hub(tmp_path):
    members = {
        "a": {"corpId": "corp", "team": "alpha", "handle": "alice", "role": "author"},
        "b": {"corpId": "corp", "team": "alpha", "handle": "bob", "role": "author"},
        "x": {"corpId": "corp", "team": "other", "handle": "x", "role": "author"},
    }
    hub = Hub(tmp_path / "team.db", {"DINGTALK_CORP_ID": "corp"}, members)
    tokens = {}
    for uid in members:
        token = secrets.token_urlsafe(16)
        hub.sessions[key(token)] = (uid, time.time() + 300)
        tokens[uid] = token
    return hub, tokens


def add_visible_bot(hub):
    hub.db.execute(
        "INSERT INTO bots VALUES(?,?,?,?,?,?,?,?,?)",
        ("corp", "alpha", "shared-bot", 1, hub.member("a")["member"], hub.member("a")["member"], "[]", json.dumps({"bot_id": "shared-bot", "version": 1, "visibility": "team", "name": "Shared Bot", "description": "", "executionMode": "code_only", "constraints": {}, "acceptanceGate": {"mode": "none"}}), "now"),
    )
    hub.db.commit()


def test_team_run_index_invites_are_authorized_and_idempotent(tmp_path):
    hub, tokens = make_hub(tmp_path)
    try:
        add_visible_bot(hub)
        hub.save_run_metadata(tokens["a"], "run-1", {"projectId": "project-1", "taskId": "task-1", "caseId": "case-1", "attemptId": "attempt-1"})
        first = hub.invite_roundtable(tokens["a"], "run-1", {"botId": "shared-bot", "reason": "review"})
        replay = hub.invite_roundtable(tokens["a"], "run-1", {"botId": "shared-bot", "reason": "review"})
        assert first["duplicate"] is False
        assert replay["duplicate"] is True
        assert replay["receiptId"] == first["receiptId"]
        with pytest.raises(Problem) as conflict:
            hub.invite_roundtable(tokens["a"], "run-1", {"requestId": first["requestId"], "botId": "shared-bot", "reason": "changed"})
        assert conflict.value.status == 409
        assert hub.roundtable(tokens["b"], "run-1")["members"][0]["memberId"] == first["member"]["memberId"]
        with pytest.raises(Problem) as hidden:
            hub.roundtable(tokens["x"], "run-1")
        assert hidden.value.status == 404
    finally:
        hub.db.close()


def test_artifact_index_rejects正文_and_keeps_private_local(tmp_path):
    hub, tokens = make_hub(tmp_path)
    try:
        hub.save_run_metadata(tokens["a"], "run-1", {"taskId": "task-1"})
        with pytest.raises(ValueError):
            hub.put_artifact(tokens["a"], "run-1", {"artifactId": "private", "content": "secret", "shared": True})
        with pytest.raises(ValueError):
            hub.put_artifact(tokens["a"], "run-1", {"artifactId": "path", "path": "C:/private/a", "shared": True})
        saved = hub.put_artifact(tokens["a"], "run-1", {"artifactId": "shared", "name": "summary.json", "size": 12, "sha256": "abc", "shared": True})
        assert saved["availability"] == "available" and "content" not in saved
        assert hub.artifact_indexes(tokens["b"], "run-1")["artifacts"][0]["artifactId"] == "shared"
        with pytest.raises(Problem) as other:
            hub.artifact_indexes(tokens["x"], "run-1")
        assert other.value.status == 404
    finally:
        hub.db.close()


def test_old_run_payloads_are_sanitized_before_summary_and_pull(tmp_path):
    hub, tokens = make_hub(tmp_path)
    try:
        hub.save_run_metadata(tokens["a"], "run-old", {"taskId": "task-old"})
        hub.db.execute(
            "INSERT INTO run_artifacts VALUES(?,?,?,?,?,?)",
            ("corp", "alpha", "old-artifact", "run-old", json.dumps({"artifactId": "old-artifact", "name": "old.json", "content": "secret", "path": "C:/private/old.json", "shared": True}), "now"),
        )
        hub._publish_run_change(hub.principal(tokens["a"]), "run-old")
        summary = hub.run_summary(tokens["b"], "run-old")
        assert "content" not in summary["artifacts"][0] and "path" not in summary["artifacts"][0]
        pulled = hub.pull(tokens["b"], 0, 0)["records"]
        run = next(item for item in pulled if item.get("kind") == "run" and item.get("artifacts"))
        assert "content" not in run["artifacts"][0] and "path" not in run["artifacts"][0]
    finally:
        hub.db.close()


def test_cognitive_private_record_and_confirmed_snapshot_lifecycle(tmp_path):
    store = FowStore(tmp_path / "local.db")
    try:
        record = store.put_cognitive_record(
            {"recordId": "record-1", "taskId": "task-1", "botId": "bot-1", "botVersion": 1, "scope": "private", "status": "observed", "evidenceDigest": "digest", "observation": {"finding": "safe"}},
            actor="local-user",
        )
        assert record["scope"] == "private"
        assert store.put_cognitive_record(
            {"recordId": "record-other", "taskId": "task-1", "botId": "bot-1", "botVersion": 1, "scope": "private", "status": "observed", "evidenceDigest": "digest", "observation": {"finding": "new"}},
            actor="local-user",
        )["recordId"] == "record-1"
        with pytest.raises(StoreError):
            store.put_cognitive_snapshot(record, actor="local-user")
        snapshot = store.put_cognitive_snapshot(record, actor="reviewer", confirm=True)
        assert snapshot["botId"] == "bot-1" and snapshot["botVersion"] == 1
        assert store.get_cognitive_snapshot(snapshot["snapshotId"])["revoked"] is False
        store.revoke_cognitive_snapshot(snapshot["snapshotId"], actor="reviewer")
        with pytest.raises(StoreError):
            store.get_cognitive_snapshot(snapshot["snapshotId"])
    finally:
        store.close()


def test_cognitive_snapshot_uses_authoritative_bot_binding_and_team_acl(tmp_path):
    hub, tokens = make_hub(tmp_path)
    try:
        add_visible_bot(hub)
        hub.register_cognitive_binding(
            team_id="alpha", account_id=hub.principal(tokens["a"])["member"],
            record_id="record-1", task_id="task-1", bot_id="shared-bot", bot_version=1,
            approved_by=hub.principal(tokens["a"])["member"],
        )
        published = hub.publish_cognitive_snapshot(tokens["a"], "alpha", {
            "recordId": "record-1", "taskId": "task-1", "botId": "forged", "botVersion": 99,
            "confirm": True, "observation": {"finding": "sanitized"},
        })
        assert published["botId"] == "shared-bot" and published["botVersion"] == 1
        assert hub.latest_cognitive_snapshot(tokens["b"], "alpha", "shared-bot", 1)["snapshotId"] == published["snapshotId"]
        with pytest.raises(Problem) as wrong_version:
            hub.latest_cognitive_snapshot(tokens["b"], "alpha", "shared-bot", 2)
        assert wrong_version.value.status == 404
        with pytest.raises(Problem) as cross_team:
            hub.latest_cognitive_snapshot(tokens["x"], "alpha", "shared-bot", 1)
        assert cross_team.value.status == 404
        hub.revoke_cognitive_snapshot(tokens["a"], "alpha", published["snapshotId"])
        with pytest.raises(Problem):
            hub.latest_cognitive_snapshot(tokens["b"], "alpha", "shared-bot", 1)
        hub.db.execute(
            "INSERT INTO fow_cognitive_snapshots(snapshot_id,corp,team,task_id,record_id,bot_id,bot_version,version,content,approved_by,visible,revoked,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("old", "corp", "alpha", "task-1", "old-record", None, None, 9, "{}", "old", 1, 0, "now"),
        )
        hub.db.commit()
        with pytest.raises(Problem):
            hub.latest_cognitive_snapshot(tokens["b"], "alpha", "shared-bot", 1)
    finally:
        hub.db.close()


def test_artifact_content_is_authenticated_deduplicated_and_preview_only(tmp_path):
    hub, tokens = make_hub(tmp_path)
    hub.cfg.update({"FOW_ARTIFACT_QUOTA_BYTES": "5", "FOW_ARTIFACT_RETENTION_SECONDS": "60"})
    try:
        hub.save_run_metadata(tokens["a"], "run-1", {"taskId": "task-1"})
        hub.put_artifact(tokens["a"], "run-1", {"artifactId": "shared-1", "name": "a", "shared": True})
        content = b"hello"
        uploaded = hub.put_artifact_content(tokens["a"], "run-1", "shared-1", {"contentBase64": base64.b64encode(content).decode()})
        assert uploaded["artifact"]["sha256"] == hashlib.sha256(content).hexdigest()
        assert hub.get_artifact_content(tokens["b"], "run-1", "shared-1")["contentBase64"] == base64.b64encode(content).decode()
        hub.put_artifact(tokens["a"], "run-1", {"artifactId": "shared-2", "name": "b", "shared": True})
        assert hub.put_artifact_content(tokens["a"], "run-1", "shared-2", {"contentBase64": base64.b64encode(content).decode()})["deduplicated"]
        assert hub.db.execute("SELECT COUNT(*) FROM fow_artifact_blobs WHERE corp='corp' AND team='alpha'").fetchone()[0] == 1
        hub.db.execute("UPDATE fow_artifact_content SET created_at='2000-01-01T00:00:00+00:00' WHERE artifact_id='shared-1'")
        hub.db.commit()
        hub.put_artifact(tokens["a"], "run-1", {"artifactId": "private", "name": "p"})
        with pytest.raises(Problem) as private:
            hub.put_artifact_content(tokens["a"], "run-1", "private", {"contentBase64": base64.b64encode(content).decode()})
        assert private.value.status == 403
        with pytest.raises(Problem) as cross_team:
            hub.get_artifact_content(tokens["x"], "run-1", "shared-1")
        assert cross_team.value.status == 404
        preview = hub.artifact_retention_preview(tokens["b"], "alpha")
        assert preview["previewOnly"] is True and preview["wouldReclaimBytes"] == 0
        assert preview["candidates"][0]["reclaimable"] is False
        assert hub.db.execute("SELECT COUNT(*) FROM fow_artifact_content").fetchone()[0] == 2
        hub.put_artifact(tokens["a"], "run-1", {"artifactId": "other", "name": "c", "shared": True})
        with pytest.raises(Problem) as quota:
            hub.put_artifact_content(tokens["a"], "run-1", "other", {"contentBase64": base64.b64encode(b"!").decode()})
        assert quota.value.status == 413
    finally:
        hub.db.close()


def test_artifact_content_same_id_is_scoped_to_trial(tmp_path):
    hub, tokens = make_hub(tmp_path)
    try:
        hub.save_run_metadata(tokens["a"], "trial-1", {"workId": "work-1", "trialId": "trial-1"})
        hub.save_run_metadata(tokens["a"], "trial-2", {"workId": "work-1", "trialId": "trial-2"})
        for trial in ("trial-1", "trial-2"):
            hub.put_artifact(tokens["a"], trial, {"artifactId": "same-id", "name": trial, "shared": True})
        first = base64.b64encode(b"first trial").decode()
        second = base64.b64encode(b"second trial").decode()
        hub.put_artifact_content(tokens["a"], "trial-1", "same-id", {"contentBase64": first})
        hub.put_artifact_content(tokens["a"], "trial-2", "same-id", {"contentBase64": second})
        assert hub.get_artifact_content(tokens["b"], "trial-1", "same-id")["contentBase64"] == first
        assert hub.get_artifact_content(tokens["b"], "trial-2", "same-id")["contentBase64"] == second
        assert hub.db.execute(
            "SELECT COUNT(*) FROM fow_artifact_content WHERE corp='corp' AND team='alpha' AND artifact_id='same-id'"
        ).fetchone()[0] == 2
    finally:
        hub.db.close()


def test_desktop_team_preserves_query_and_hub_errors_without_closing_local_store(tmp_path):
    calls = []

    class Client:
        def request(self, path, body=None, token=None, timeout=5):
            calls.append((path, body))
            return {"ok": True}

    legacy = FowStore(tmp_path / "legacy.db")
    desktop = DesktopTeam(legacy, Client(), lambda *_: None)
    desktop.session = SimpleNamespace(
        stop=threading.Event(), expires=time.monotonic() + 60, me={"role": "author"}, token="token", client=desktop.client,
        disconnected=False, state=lambda include=False: {"records": []},
    )
    try:
        assert desktop.dispatch("GET", "/api/v2/runs/run-1/roundtable?after=7&limit=2", None) == (200, {"ok": True})
        assert calls[-1][0].endswith("?after=7&limit=2")
        class Down:
            def request(self, *args, **kwargs):
                raise RemoteServerError(503, "offline")
        desktop.session.client = Down()
        status, body = desktop.dispatch("GET", "/api/v2/runs/run-1/roundtable?after=9", None)
        assert status == 503 and body["source"] == "hub" and body["upstreamStatus"] == 503
        assert desktop.session is not None
    finally:
        legacy.close()


def test_hub_team_and_roundtable_http_routes(tmp_path):
    hub, tokens = make_hub(tmp_path)
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(hub))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        def call(path, method="GET", payload=None):
            data = None if payload is None else json.dumps(payload).encode()
            request = Request(
                f"http://127.0.0.1:{server.server_port}{path}",
                data=data,
                method=method,
                headers={"Authorization": "Bearer " + tokens["a"], "Content-Type": "application/json"},
            )
            with urlopen(request) as response:
                return response.status, json.load(response)

        status, teams = call("/api/v2/teams")
        assert status == 200 and teams["teams"][0]["teamId"] == "alpha"
        hub.save_run_metadata(tokens["a"], "run-http", {"taskId": "task-http"})
        status, roundtable = call("/api/v2/runs/run-http/roundtable?after=0&limit=5")
        assert status == 200 and roundtable["runId"] == "run-http"
        hub.put_artifact(tokens["a"], "run-http", {"artifactId": "http-artifact", "name": "h", "shared": True})
        status, uploaded = call(
            "/api/v2/runs/run-http/artifacts/http-artifact/content", "POST",
            {"contentBase64": base64.b64encode(b"http-body").decode()},
        )
        assert status == 200 and uploaded["artifact"]["size"] == 9
        status, downloaded = call("/api/v2/runs/run-http/artifacts/http-artifact/content")
        assert status == 200 and base64.b64decode(downloaded["contentBase64"]) == b"http-body"
        status, preview = call("/api/v2/teams/alpha/artifacts/retention-preview")
        assert status == 200 and preview["previewOnly"] is True
    finally:
        server.shutdown()
        server.server_close()
        hub.db.close()
