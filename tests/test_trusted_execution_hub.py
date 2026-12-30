import json
import secrets
import time
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from server.fow_server import Hub, Problem, key, make_handler
from server.trusted_execution import TrustedServiceIdentity


def make_service_hub(tmp_path, *, enabled=True):
    members = {
        "author": {"corpId": "corp", "team": "alpha", "handle": "author", "role": "author"},
        "reviewer": {"corpId": "corp", "team": "alpha", "handle": "reviewer", "role": "publisher"},
        "other": {"corpId": "corp", "team": "beta", "handle": "other", "role": "author"},
    }
    cfg = {
        "DINGTALK_CORP_ID": "corp",
        "FOW_TRUSTED_EXECUTION_ENABLED": enabled,
        "FOW_TRUSTED_EXECUTION_SERVICE_ID": "local-executor",
        "FOW_TRUSTED_EXECUTION_SERVICE_TOKEN": "local-secret",
        "FOW_TRUSTED_EXECUTION_TEAMS": "alpha",
        "FOW_TRUSTED_EXECUTION_TOKEN_EXPIRES_AT": "2099-01-01T00:00:00+00:00",
    }
    hub = Hub(tmp_path / "trusted-execution.db", cfg, members)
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
            json.dumps({"bot_id": "review-bot", "version": 7, "visibility": "team"}),
            "now",
        ),
    )
    hub.db.commit()
    return hub, tokens


def start_server(hub):
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(hub))
    server_thread = __import__("threading").Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    return server


def call(server, authorization, path, body=None):
    payload = json.dumps({} if body is None else body).encode()
    request = Request(
        f"http://127.0.0.1:{server.server_port}{path}",
        data=payload,
        method="POST",
        headers={"Authorization": authorization, "Content-Type": "application/json"},
    )
    try:
        with urlopen(request) as response:
            return response.status, json.load(response)
    except HTTPError as exc:
        return exc.code, json.load(exc)


def get_call(server, authorization, path):
    request = Request(
        f"http://127.0.0.1:{server.server_port}{path}",
        method="GET",
        headers={"Authorization": authorization},
    )
    try:
        with urlopen(request) as response:
            return response.status, json.load(response)
    except HTTPError as exc:
        return exc.code, json.load(exc)


def freeze_execution(hub, token, run_id="run-service", *, revision="rev-1", graph_digest=None):
    graph_digest = graph_digest or "a" * 64
    hub.save_run_metadata(
        token, run_id,
        {
            "frozen": True, "taskId": "task-1", "botId": "review-bot", "botVersion": 7,
            "attemptId": "attempt-1", "nodeId": "node-1", "revision": revision,
            "graphDigest": graph_digest, "executionCapacity": 1,
        },
    )
    identity = hub._authorize_internal_execution(
        {"Authorization": "Service local-secret"}, ("127.0.0.1", 1)
    )
    return hub.freeze_and_allocate_execution(identity, run_id, graph_digest, revision)


def test_loopback_service_binding_is_authoritative_idempotent_and_revocable(tmp_path):
    hub, tokens = make_service_hub(tmp_path)
    server = start_server(hub)
    try:
        execution = freeze_execution(hub, tokens["author"])
        execution_id = execution["executionId"]
        hub.save_run_metadata(
            tokens["author"], "run-service",
            {"taskId": "forged-task", "botId": "forged-after-freeze", "botVersion": 999},
        )
        path = f"/internal/v1/executions/{execution_id}/trusted-run-binding"
        status, ordinary = call(server, "Bearer " + tokens["author"], path)
        assert status == 401
        status, forged = call(server, "Service local-secret", path, {"botId": "forged", "botVersion": 999})
        assert status == 400
        status, bound = call(server, "Service local-secret", path)
        assert status == 200
        assert bound["status"] == "bound" and bound["bindingId"]
        assert bound["executionId"] == execution_id
        assert bound["runId"] == "run-service" and bound["taskId"] == "task-1"
        assert bound["botId"] == "review-bot" and bound["botVersion"] == 7
        assert bound["revision"] == "rev-1" and bound["fingerprint"]
        assert bound["issuedAt"] and bound["expiresAt"]
        status, duplicate = call(server, "Service local-secret", path)
        assert status == 200 and duplicate["duplicate"] is True
        assert duplicate["bindingId"] == bound["bindingId"]

        status, unknown = call(
            server, "Service local-secret",
            "/internal/v1/executions/exec_unknown/trusted-run-binding",
        )
        assert status == 404
        status, cross_service = call(server, "Service wrong-secret", path)
        assert status == 401

        status, review = call(
            server, "Bearer " + tokens["author"], "/api/v2/teams/alpha/cognitive/reviews",
            {"runId": "run-service", "observation": {"finding": "safe"}},
        )
        assert status == 200 and review["botId"] == "review-bot" and review["botVersion"] == 7
        status, approved = call(
            server, "Bearer " + tokens["reviewer"],
            f"/api/v2/teams/alpha/cognitive/reviews/{review['reviewId']}/approve",
        )
        assert status == 200 and approved["status"] == "approved"
        status, selected = get_call(
            server, "Bearer " + tokens["author"],
            "/api/v2/teams/alpha/cognitive/snapshots/latest?botId=review-bot&botVersion=7",
        )
        assert status == 200 and selected["botVersion"] == 7
        status, wrong_version = get_call(
            server, "Bearer " + tokens["author"],
            "/api/v2/teams/alpha/cognitive/snapshots/latest?botId=review-bot&botVersion=8",
        )
        assert status == 404

        status, revoked = call(server, "Service local-secret", f"/internal/v1/executions/{execution_id}/trusted-run-binding/revoke")
        assert status in (200, 404)
        status, revoked_again = call(server, "Service local-secret", f"/internal/v1/executions/{execution_id}/trusted-run-binding/revoke")
        assert status == 200 and revoked_again["duplicate"] is True
        status, after_revoke = call(
            server, "Bearer " + tokens["author"], "/api/v2/teams/alpha/cognitive/reviews",
            {"runId": "run-service", "observation": {"finding": "new"}},
        )
        assert status == 409
    finally:
        server.shutdown()
        server.server_close()
        hub.db.close()


def test_frozen_allocation_rejects_missing_or_wrong_source_and_conflicts(tmp_path):
    hub, tokens = make_service_hub(tmp_path)
    try:
        hub.save_run_metadata(
            tokens["author"], "run-source",
            {
                "frozen": True, "taskId": "task-1", "botId": "review-bot", "botVersion": 7,
                "attemptId": "attempt-1", "nodeId": "node-1", "revision": "rev-1",
                "graphDigest": "b" * 64, "executionCapacity": 1,
            },
        )
        identity = hub._authorize_internal_execution(
            {"Authorization": "Service local-secret"}, ("127.0.0.1", 1)
        )
        with pytest.raises(Problem) as missing_digest:
            hub.freeze_and_allocate_execution(identity, "run-source", None, "")
        assert missing_digest.value.status == 400
        with pytest.raises(Problem) as cross_team:
            other_identity = TrustedServiceIdentity({
                "serviceId": "local-executor", "credentialId": identity["credentialId"],
                "teams": {"beta"}, "permissions": {"allocate"},
            })
            hub.freeze_and_allocate_execution(other_identity, "run-source", "b" * 64, "rev-1")
        assert cross_team.value.status == 403
        with pytest.raises(Problem) as wrong_bot:
            hub.save_run_metadata(
                tokens["author"], "run-source", {"botVersion": 8}
            )
            hub.freeze_and_allocate_execution(identity, "run-source", "b" * 64, "rev-1")
        assert wrong_bot.value.status == 409
        hub.save_run_metadata(
            tokens["author"], "run-source", {"botId": "review-bot", "botVersion": 7}
        )
        first = hub.freeze_and_allocate_execution(identity, "run-source", "b" * 64, "rev-1")
        duplicate = hub.freeze_and_allocate_execution(identity, "run-source", "b" * 64, "rev-1")
        assert duplicate["duplicate"] is True and duplicate["executionId"] == first["executionId"]
        with pytest.raises(Problem) as conflict:
            hub.freeze_and_allocate_execution(identity, "run-source", "c" * 64, "rev-1")
        assert conflict.value.status == 409
        with pytest.raises(Problem) as non_loopback:
            hub._authorize_internal_execution(
                {"Authorization": "Service local-secret"}, ("192.0.2.1", 1000),
            )
        assert non_loopback.value.status == 403
    finally:
        hub.db.close()


def test_trusted_execution_endpoint_is_default_off(tmp_path):
    hub, tokens = make_service_hub(tmp_path, enabled=False)
    server = start_server(hub)
    try:
        status, body = call(
            server, "Service local-secret",
            "/internal/v1/executions/exec_unknown/trusted-run-binding",
        )
        assert status == 404 and body["error"] == "not found"
    finally:
        server.shutdown()
        server.server_close()
        hub.db.close()
