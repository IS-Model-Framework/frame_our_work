from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request

import pytest

from fow.api.http import serve
from fow.remote import DEFAULT_SERVER_URL, FowClientConfig, RemoteServerError, load_client_config
from fow.store import FowStore


def request(server, method, path, payload=None):
    body = None if payload is None else json.dumps(payload).encode()
    req = urllib.request.Request(
        f"http://127.0.0.1:{server.server_port}{path}",
        data=body,
        method=method,
        headers={
            "Content-Type": "application/json",
            "Origin": f"http://127.0.0.1:{server.server_port}",
        },
    )
    try:
        response = urllib.request.urlopen(req, timeout=2)
    except urllib.error.HTTPError as exc:
        response = exc
    with response:
        return response.status, json.loads(response.read())


def test_default_client_config_is_dingtalk_and_persists(tmp_path, monkeypatch):
    monkeypatch.delenv("FOW_LOGIN_MODE", raising=False)
    monkeypatch.delenv("FOW_SERVER_URL", raising=False)
    monkeypatch.delenv("FOW_SERVER_CA_FILE", raising=False)
    path = tmp_path / "client_config.json"

    config = load_client_config(path)

    assert config == FowClientConfig("dingtalk", DEFAULT_SERVER_URL, None)
    assert not path.exists()

    config.save(path)
    assert json.loads(path.read_text()) == {
        "login_mode": "dingtalk",
        "server_url": DEFAULT_SERVER_URL,
        "ca_file": None,
    }
    assert load_client_config(path) == config


def test_client_config_rejects_non_https_server(tmp_path):
    with pytest.raises(ValueError, match="HTTPS"):
        FowClientConfig("dingtalk", "http://team.example.invalid", None).save(
            tmp_path / "client_config.json"
        )


def test_server_config_api_rejects_non_https_without_persisting(tmp_path, monkeypatch):
    class Hub:
        def __init__(self, url, ca_file=None):
            pass

        def request(self, path, body=None, token=None, timeout=5):
            return {"dingtalkConfigured": True}

    monkeypatch.setattr("fow.runtime_config.RemoteSyncClient", Hub)
    config_path = tmp_path / "client_config.json"
    store = FowStore(tmp_path / "work.db")
    server = serve(
        store,
        port=0,
        client_config=FowClientConfig("dingtalk", DEFAULT_SERVER_URL, None),
        config_path=config_path,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, payload = request(
            server,
            "POST",
            "/api/v2/server/config",
            {"login_mode": "dingtalk", "server_url": "http://remote.invalid", "ca_file": None},
        )
        assert status == 400 and "HTTPS" in payload["error"]
        assert not config_path.exists()
    finally:
        server.shutdown()
        server.server_close()
        server.executor.close()
        store.close()


def test_server_config_switches_between_dingtalk_and_local(tmp_path, monkeypatch):
    class Hub:
        def __init__(self, url, ca_file=None):
            self.url = url

        def request(self, path, body=None, token=None, timeout=5):
            assert path == "/health"
            return {"dingtalkConfigured": False}

    monkeypatch.setattr("fow.runtime_config.RemoteSyncClient", Hub)
    store = FowStore(tmp_path / "work.db")
    server = serve(
        store,
        port=0,
        client_config=FowClientConfig("dingtalk", DEFAULT_SERVER_URL, None),
        config_path=tmp_path / "client_config.json",
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, config = request(server, "GET", "/api/v2/server/config")
        assert status == 200
        assert config["login_mode"] == "dingtalk"
        assert config["server_url"] == DEFAULT_SERVER_URL

        status, session = request(server, "GET", "/api/v2/server/session")
        assert status == 200
        assert session["login_mode"] == "dingtalk"
        assert session["configured"] is True
        assert session["ready"] is False

        status, saved = request(
            server,
            "POST",
            "/api/v2/server/config",
            {"login_mode": "local", "server_url": DEFAULT_SERVER_URL, "ca_file": None},
        )
        assert status == 200 and saved["login_mode"] == "local"
        assert load_client_config(tmp_path / "client_config.json").login_mode == "local"

        status, session = request(server, "GET", "/api/v2/server/session")
        assert status == 200
        assert session["configured"] is False
        assert session["login_mode"] == "local"
    finally:
        server.shutdown()
        server.server_close()
        server.executor.close()
        store.close()


def test_local_mode_enters_without_dev_environment(tmp_path, monkeypatch):
    monkeypatch.delenv("FOW_DEV_USERNAME", raising=False)
    monkeypatch.delenv("FOW_DEV_PASSWORD_SHA256", raising=False)
    store = FowStore(tmp_path / "work.db")
    server = serve(
        store,
        port=0,
        client_config=FowClientConfig("local", DEFAULT_SERVER_URL, None),
        config_path=tmp_path / "client_config.json",
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, session = request(server, "GET", "/api/v2/server/session")
        assert status == 200
        assert session["authenticated"] is True
        assert session["principal"]["member"] == "local-user"
        assert "devConfigured" not in session
    finally:
        server.shutdown()
        server.server_close()
        server.executor.close()
        store.close()


def test_unreachable_hub_returns_network_diagnostic(tmp_path, monkeypatch):
    class Offline:
        def __init__(self, url, ca_file=None):
            pass

        def request(self, path, body=None, token=None, timeout=5):
            raise RemoteServerError(503, "无法连接团队服务器")

    monkeypatch.setattr("fow.runtime_config.RemoteSyncClient", Offline)
    store = FowStore(tmp_path / "work.db")
    server = serve(
        store,
        port=0,
        client_config=FowClientConfig("dingtalk", DEFAULT_SERVER_URL, None),
        config_path=tmp_path / "client_config.json",
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, session = request(server, "GET", "/api/v2/server/session")
        assert status == 503
        assert session["diagnostic"] == "network_unreachable"
        assert session["login_mode"] == "dingtalk"
    finally:
        server.shutdown()
        server.server_close()
        server.executor.close()
        store.close()


def test_login_ui_exposes_dingtalk_default_and_local_switch():
    root = __import__("pathlib").Path(__file__).parents[1]
    app = (root / "fow" / "web" / "app.js").read_text(encoding="utf-8")
    workspace = (root / "fow" / "web" / "workspace.js").read_text(encoding="utf-8")
    assert "\\u9489\\u9489\\u767b\\u5f55" in app
    assert 'data-action="save-login-config"' in app
    assert "network_unreachable" in app
    assert "dingtalk_unconfigured" in app
    assert 'data-action="save-auth-config"' in workspace


def test_persisted_server_config_can_complete_simulated_login(tmp_path, monkeypatch):
    class Hub:
        def __init__(self, url, ca_file=None):
            self.url = url

        def request(self, path, body=None, token=None, timeout=5):
            if path == "/health":
                return {"dingtalkConfigured": True}
            if path == "/api/v1/auth/dingtalk/start":
                return {
                    "authorizationUrl": "https://login.dingtalk.com/oauth2/auth?state=state",
                    "proof": "proof",
                    "state": "state",
                }
            if path == "/api/v1/auth/dingtalk/finish":
                return {
                    "token": "token",
                    "principal": {
                        "member": "uid",
                        "team": "infra",
                        "role": "author",
                        "handle": "u",
                    },
                }
            if path in {
                "/api/v1/sync/pull?after=0&wait=0",
                "/api/v1/sync/pull?after=0&wait=20",
            }:
                return {"cursor": 0, "records": []}
            if path == "/api/v1/auth/logout":
                return {"ok": True}
            return {"ok": True}

    monkeypatch.setattr("fow.runtime_config.RemoteSyncClient", Hub)
    monkeypatch.setattr("fow.remote.webbrowser.open", lambda url: True)
    config_path = tmp_path / "client_config.json"
    store = FowStore(tmp_path / "work.db")
    server = serve(
        store,
        port=0,
        client_config=FowClientConfig("dingtalk", DEFAULT_SERVER_URL, None),
        config_path=config_path,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, saved = request(
            server,
            "POST",
            "/api/v2/server/config",
            {"login_mode": "dingtalk", "server_url": "https://isolated.test", "ca_file": None},
        )
        assert status == 200 and saved["server_url"] == "https://isolated.test"
        assert load_client_config(config_path).server_url == "https://isolated.test"

        assert request(server, "POST", "/api/v2/server/login", {}) == (200, {"pending": True})
        assert request(server, "POST", "/api/v2/server/finish", {}) == (
            200,
            {"authenticated": True},
        )
        assert request(server, "GET", "/api/v2/server/session")[1]["authenticated"] is True
        assert request(server, "POST", "/api/v2/server/logout", {}) == (200, {"ok": True})
        assert request(server, "GET", "/api/v2/server/session")[1]["authenticated"] is False
    finally:
        server.shutdown()
        server.server_close()
        server.executor.close()
        store.close()
