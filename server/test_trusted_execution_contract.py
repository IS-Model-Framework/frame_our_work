import hashlib
import json
import secrets
import threading
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from server.fow_server import Hub, Problem, key, make_handler


def make_hub(tmp_path, *, ttl=3600):
    members = {
        "author": {"corpId": "corp", "team": "alpha", "handle": "author", "role": "author"},
        "other": {"corpId": "corp", "team": "beta", "handle": "other", "role": "author"},
    }
    credentials = [{
        "keyId": "v1", "serviceId": "executor", "token": "secret-v1",
        "teams": ["alpha"], "permissions": ["allocate", "bind", "revoke"],
    }]
    cfg = {
        "DINGTALK_CORP_ID": "corp", "FOW_TRUSTED_EXECUTION_ENABLED": True,
        "FOW_TRUSTED_EXECUTION_CREDENTIALS_JSON": json.dumps(credentials),
        "FOW_TRUSTED_EXECUTION_ACTIVE_KEY_ID": "v1",
        "FOW_TRUSTED_EXECUTION_BINDING_TTL_SECONDS": str(ttl),
    }
    hub = Hub(tmp_path / "trusted-contract.db", cfg, members)
    token = secrets.token_urlsafe(16)
    hub.sessions[key(token)] = ("author", 10**10)
    hub.db.execute(
        "INSERT INTO bots VALUES(?,?,?,?,?,?,?,?,?)",
        ("corp", "alpha", "review-bot", 7, hub.member("author")["member"],
         hub.member("author")["member"], "[]", json.dumps({"bot_id": "review-bot", "version": 7}), "now"),
    )
    hub.db.commit()
    return hub, token


def identity(hub, token="secret-v1"):
    return hub._authorize_internal_execution({"Authorization": "Service " + token}, ("127.0.0.1", 1))


def freeze_run(hub, token, run_id="run-1", team="alpha", revision="r7", digest=None):
    if digest is None:
        digest = "a" * 64
    hub.save_run_metadata(token, run_id, {
        "teamId": team, "taskId": "task-1", "botId": "review-bot", "botVersion": 7,
        "attemptId": "attempt-1", "nodeId": "node-1", "revision": revision,
        "graphDigest": digest, "frozen": True, "executionCapacity": 1,
    })
    return identity(hub)


def http_call(server, authorization, path, body=None, *, empty=False):
    data = b"" if empty else json.dumps({} if body is None else body).encode()
    headers = {"Authorization": authorization}
    if not empty:
        headers["Content-Type"] = "application/json"
    request = Request(f"http://127.0.0.1:{server.server_port}{path}", data=data, method="POST", headers=headers)
    try:
        with urlopen(request) as response:
            return response.status, json.load(response)
    except HTTPError as exc:
        return exc.code, json.load(exc)


def test_freeze_derives_authoritative_fields_and_checks_expected_revision(tmp_path):
    hub, token = make_hub(tmp_path)
    try:
        service = freeze_run(hub, token)
        first = hub.freeze_and_allocate_execution(service, "run-1", "a" * 64, "r7")
        assert first["executionId"].startswith("exec_")
        assert first["taskId"] == "task-1" and first["botId"] == "review-bot" and first["botVersion"] == 7
        assert first["issuedAt"] and first["expiresAt"] and first["revision"] == "r7"
        expected_fingerprint = hashlib.sha256(json.dumps({
            "attemptId": "attempt-1", "botId": "review-bot", "botVersion": 7,
            "corp": "corp", "graphDigest": "a" * 64, "nodeId": "node-1",
            "revision": "r7", "runId": "run-1", "taskId": "task-1", "teamId": "alpha",
        }, separators=(",", ":"), sort_keys=True).encode()).hexdigest()
        assert first["fingerprint"] == expected_fingerprint
        assert isinstance(first["botVersion"], int)
        replay = hub.freeze_and_allocate_execution(service, "run-1", "a" * 64, "r7")
        assert replay["executionId"] == first["executionId"] and replay["duplicate"] is True
        with pytest.raises(Problem) as conflict:
            hub.freeze_and_allocate_execution(service, "run-1", "a" * 64, "wrong")
        assert conflict.value.status == 409
    finally:
        hub.db.close()


def test_binding_is_empty_body_authoritative_idempotent_and_revoke_fail_closed(tmp_path):
    hub, token = make_hub(tmp_path)
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(hub))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        service = freeze_run(hub, token)
        execution = hub.freeze_and_allocate_execution(service, "run-1", "a" * 64, "r7")
        path = f"/internal/v1/executions/{execution['executionId']}/trusted-run-binding"
        status, bound = http_call(server, "Service secret-v1", path, empty=True)
        assert status == 200 and bound["status"] == "bound"
        assert {key for key in ("bindingId", "executionId", "teamId", "runId", "taskId", "botId", "botVersion", "issuedAt", "expiresAt", "revision", "fingerprint", "status") if key not in bound} == set()
        status, replay = http_call(server, "Service secret-v1", path, empty=True)
        assert status == 200 and replay["bindingId"] == bound["bindingId"] and replay["duplicate"] is True
        status, forged = http_call(server, "Service secret-v1", path, {"botId": "fake"})
        assert status == 400
        status, ordinary = http_call(server, "Bearer desktop", path, empty=True)
        assert status == 401
        status, revoked = http_call(server, "Service secret-v1", path + "/revoke", empty=True)
        assert status == 200 and revoked["status"] == "revoked"
        status, after = http_call(server, "Service secret-v1", path, empty=True)
        assert status == 409
    finally:
        server.shutdown()
        server.server_close()
        hub.db.close()


def test_cross_team_unknown_and_rotation_are_fail_closed(tmp_path):
    hub, token = make_hub(tmp_path)
    try:
        service = freeze_run(hub, token)
        hub.db.execute(
            "INSERT INTO run_runs VALUES(?,?,?,?,?)",
            ("corp", "beta", "run-beta", json.dumps({"runId": "run-beta", "taskId": "task-b", "botId": "review-bot", "botVersion": 7, "attemptId": "a", "nodeId": "n", "revision": "r1", "graphDigest": "b" * 64, "frozen": True}), "now"),
        )
        hub.db.commit()
        with pytest.raises(Problem) as cross_team:
            hub.freeze_and_allocate_execution(service, "run-beta", "b" * 64, "r1")
        assert cross_team.value.status == 403
        with pytest.raises(Problem) as unknown:
            hub.freeze_and_allocate_execution(service, "missing", "a" * 64, "r7")
        assert unknown.value.status == 404
        hub.cfg["FOW_TRUSTED_EXECUTION_CREDENTIALS_JSON"] = json.dumps([{
            "keyId": "v2", "serviceId": "executor", "token": "secret-v2", "teams": ["alpha"],
            "permissions": ["allocate", "bind", "revoke"],
        }])
        hub.cfg["FOW_TRUSTED_EXECUTION_ACTIVE_KEY_ID"] = "v2"
        with pytest.raises(Problem) as old:
            hub._authorize_internal_execution({"Authorization": "Service secret-v1"}, ("127.0.0.1", 1))
        assert old.value.status == 401
        assert hub._authorize_internal_execution({"Authorization": "Service secret-v2"}, ("127.0.0.1", 1))["serviceId"] == "executor"
    finally:
        hub.db.close()


def test_expired_execution_cannot_bind(tmp_path):
    hub, token = make_hub(tmp_path, ttl=1)
    now = datetime.now(timezone.utc)
    hub.clock = lambda: now
    try:
        service = freeze_run(hub, token)
        execution = hub.freeze_and_allocate_execution(service, "run-1", "a" * 64, "r7")
        hub.clock = lambda: now + timedelta(seconds=2)
        with pytest.raises(Problem) as expired:
            hub.bind_trusted_execution(identity(hub), execution["executionId"])
        assert expired.value.status == 409
    finally:
        hub.db.close()


def test_enabled_trusted_execution_requires_valid_service_config(tmp_path):
    with pytest.raises(ValueError):
        Hub(tmp_path / "invalid.db", {"FOW_TRUSTED_EXECUTION_ENABLED": True}, {})
