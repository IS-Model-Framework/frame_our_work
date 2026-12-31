import hashlib
import json
import threading
import urllib.error
import urllib.request

from fow.api.http import serve
from fow.client_config import FowClientConfig
from fow.skypilot_access import dev_dashboard_response, local_dashboard_config
from fow.store import FowStore


def _request(server, path, token=None, method="GET", payload=None):
    headers = {"Origin": f"http://127.0.0.1:{server.server_port}"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    body = None if payload is None else json.dumps(payload).encode()
    if body is not None:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(
        f"http://127.0.0.1:{server.server_port}{path}", data=body, method=method, headers=headers
    )
    try:
        response = urllib.request.urlopen(request, timeout=2)
    except urllib.error.HTTPError as exc:
        response = exc
    with response:
        return response.status, json.loads(response.read())


def test_dev_session_with_local_target_is_allowed(monkeypatch):
    monkeypatch.setenv("FOW_SKYPILOT_LOCAL_URL", "https://sky.example.test/tpu")

    status, payload = dev_dashboard_response("dev-token", {"dev-token": {"member": "dev"}})

    assert status == 200
    assert payload == {"configured": True, "url": "https://sky.example.test/tpu"}


def test_dev_session_without_target_returns_concrete_blocked_reason(monkeypatch):
    monkeypatch.delenv("FOW_SKYPILOT_LOCAL_URL", raising=False)
    monkeypatch.delenv("FOW_SKYPILOT_DASHBOARD_URL", raising=False)
    monkeypatch.delenv("FOW_SKYPILOT_TEAMS_JSON", raising=False)

    assert local_dashboard_config() == {
        "configured": False,
        "reason": "missing",
        "blockedReason": "sky_pilot_target_missing",
    }


def test_invalid_dev_token_is_denied_before_target_resolution(monkeypatch):
    monkeypatch.setenv("FOW_SKYPILOT_LOCAL_URL", "https://sky.example.test/tpu")

    status, payload = dev_dashboard_response("wrong-token", {"dev-token": {}})

    assert status == 401
    assert payload["blockedReason"] == "fow_session_required"


def test_unreachable_local_target_is_blocked_without_claiming_success(monkeypatch):
    monkeypatch.setenv(
        "FOW_SKYPILOT_TEAMS_JSON",
        '{"local:local":{"enabled":true,"reachable":false,"url":"https://sky.example.test/tpu"}}',
    )

    assert local_dashboard_config() == {
        "configured": False,
        "reason": "unavailable",
        "blockedReason": "sky_pilot_target_unreachable",
    }


def test_local_route_passes_bearer_token_to_dev_session_adapter(tmp_path, monkeypatch):
    monkeypatch.setenv("FOW_SKYPILOT_LOCAL_URL", "https://sky.example.test/tpu")
    monkeypatch.setenv("FOW_DEV_USERNAME", "dev-user")
    monkeypatch.setenv("FOW_DEV_PASSWORD_SHA256", hashlib.sha256(b"dev-password").hexdigest())
    store = FowStore(tmp_path / "work.db")
    server = serve(
        store,
        port=0,
        client_config=FowClientConfig("local", "https://team.invalid", None),
        config_path=tmp_path / "client_config.json",
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, session = _request(server, "/api/v2/server/session")
        assert status == 200
        assert session["authenticated"] is False
        assert session["principal"] is None
        assert session["devConfigured"] is True
        assert "dev_password_sha256" not in session
        status, login = _request(
            server,
            "/api/v2/server/login",
            method="POST",
            payload={"username": "dev-user", "password": "dev-password"},
        )
        assert status == 200 and login["authenticated"] is True
        token = login["token"]
        assert login["principal"]["member"] == "dev-user"
        assert login["principal"]["permissions"] == []
        assert _request(server, "/api/v2/skypilot/dashboard", token) == (
            200,
            {"configured": True, "url": "https://sky.example.test/tpu"},
        )
        status, session = _request(server, "/api/v2/server/session", token)
        assert status == 200 and session["authenticated"] is True
        assert session["principal"]["member"] == "dev-user"
        status, payload = _request(server, "/api/v2/skypilot/dashboard", "wrong-token")
        assert status == 401
        assert payload["blockedReason"] == "fow_session_required"
        assert _request(server, "/api/v2/server/logout", token, method="POST", payload={}) == (
            200,
            {"ok": True},
        )
        status, payload = _request(server, "/api/v2/skypilot/dashboard", token)
        assert status == 401 and payload["blockedReason"] == "fow_session_required"
    finally:
        server.shutdown()
        server.server_close()
        server.executor.close()
        store.close()
