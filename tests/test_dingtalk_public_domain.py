import http.client
import json
import threading
from urllib.parse import parse_qs, urlsplit

import pytest

from server import fow_server
from server.fow_server import Hub, Problem, load_config, request_context

PUBLIC_ORIGIN = "https://fow.frame.infiscale.cn"


def make_hub(tmp_path):
    cfg = {
        "DINGTALK_CLIENT_ID": "test-app-key",
        "DINGTALK_CLIENT_SECRET": "test-app-secret",
        "DINGTALK_CORP_ID": "test-corp-id",
        "DINGTALK_REDIRECT_URI": PUBLIC_ORIGIN + fow_server.CALLBACK,
        "FOW_PUBLIC_ORIGIN": PUBLIC_ORIGIN,
        "FOW_REQUIRE_HTTPS": "true",
        "FOW_TRUSTED_PROXY_HOSTS": "127.0.0.1,::1",
    }
    members = {"uid-1": {"corpId": cfg["DINGTALK_CORP_ID"], "team": "infra", "handle": "user", "role": "author"}}
    return Hub(tmp_path / "team.db", cfg, members)


def call(conn, method, path, payload=None, headers=None):
    request_headers = {"Content-Type": "application/json", **(headers or {})}
    body = None if payload is None else json.dumps(payload).encode()
    conn.request(method, path, body, request_headers)
    response = conn.getresponse()
    raw = response.read()
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        data = raw.decode()
    return response.status, data, dict(response.headers)


def test_forwarded_https_requires_trusted_loopback_proxy():
    cfg = {"FOW_TRUSTED_PROXY_HOSTS": "127.0.0.1,::1"}
    trusted = request_context(
        {"X-Forwarded-Proto": "https", "X-Forwarded-Host": "fow.frame.infiscale.cn"},
        ("127.0.0.1", 8080),
        cfg,
    )
    assert trusted["trustedProxy"] and trusted["scheme"] == "https"
    spoofed = request_context({"X-Forwarded-Proto": "https"}, ("203.0.113.10", 8080), cfg)
    assert not spoofed["trustedProxy"] and spoofed["scheme"] == "http"


def test_public_redirect_uri_is_exact_https_origin(tmp_path):
    hub = make_hub(tmp_path)
    try:
        assert hub.ready()
        hub.cfg["DINGTALK_REDIRECT_URI"] = "https://other.example" + fow_server.CALLBACK
        assert not hub.ready()
        hub.cfg["DINGTALK_REDIRECT_URI"] = "http://fow.frame.infiscale.cn" + fow_server.CALLBACK
        assert not hub.ready()
        with pytest.raises(Problem) as exc:
            hub.start()
        assert exc.value.status == 503
    finally:
        hub.db.close()


def test_malformed_redirect_uri_is_not_ready_or_raised(tmp_path):
    hub = make_hub(tmp_path)
    try:
        hub.cfg["DINGTALK_REDIRECT_URI"] = "https://["
        assert not hub.ready()
        with pytest.raises(Problem) as exc:
            hub.start()
        assert exc.value.status == 503
    finally:
        hub.db.close()


def test_custom_origin_and_legacy_config_are_supported(tmp_path):
    custom = "https://team.example.test"
    hub = make_hub(tmp_path)
    try:
        hub.cfg["FOW_PUBLIC_ORIGIN"] = custom
        hub.cfg["DINGTALK_REDIRECT_URI"] = custom + fow_server.CALLBACK
        assert hub.ready()
        params = parse_qs(urlsplit(hub.start()["authorizationUrl"]).query)
        assert params["redirect_uri"] == [custom + fow_server.CALLBACK]
    finally:
        hub.db.close()

    config = tmp_path / "legacy.env"
    config.write_text(
        "DINGTALK_CLIENT_ID=test-app-key\n"
        "DINGTALK_CLIENT_SECRET=test-app-secret\n"
        "DINGTALK_CORP_ID=test-corp-id\n"
        f"DINGTALK_REDIRECT_URI={custom}{fow_server.CALLBACK}\n",
        encoding="utf-8",
    )
    assert load_config(config)["FOW_PUBLIC_ORIGIN"] == custom


def test_invalid_public_origin_is_not_ready(tmp_path):
    hub = make_hub(tmp_path)
    try:
        hub.cfg["FOW_PUBLIC_ORIGIN"] = PUBLIC_ORIGIN + "/login"
        assert not hub.ready()
        hub.cfg["FOW_PUBLIC_ORIGIN"] = "https://["
        assert not hub.ready()
    finally:
        hub.db.close()


def test_oauth_success_session_logout_and_no_cookie(tmp_path, monkeypatch):
    hub = make_hub(tmp_path)
    monkeypatch.setattr(fow_server, "ding_identity", lambda cfg, code: "uid-1")
    httpd = __import__("http.server", fromlist=["ThreadingHTTPServer"]).ThreadingHTTPServer(
        ("127.0.0.1", 0), fow_server.make_handler(hub)
    )
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    conn = http.client.HTTPConnection("127.0.0.1", httpd.server_port)
    try:
        status, pair, _ = call(conn, "POST", "/api/v1/auth/dingtalk/start", {})
        assert status == 200
        params = parse_qs(urlsplit(pair["authorizationUrl"]).query)
        assert params["redirect_uri"] == [PUBLIC_ORIGIN + fow_server.CALLBACK]
        assert params["nonce"]
        callback = (
            f"{fow_server.CALLBACK}?state={pair['state']}&nonce={params['nonce'][0]}&authCode=code"
        )
        status, _, headers = call(
            conn,
            "GET",
            callback,
            headers={
                "X-Forwarded-Proto": "https",
                "X-Forwarded-Host": "fow.frame.infiscale.cn",
                "X-Forwarded-Port": "443",
            },
        )
        assert status == 200 and "Set-Cookie" not in headers
        status, result, _ = call(conn, "POST", "/api/v1/auth/dingtalk/finish", pair)
        assert status == 200 and result["principal"]["handle"] == "user"
        token = result["token"]
        status, session, _ = call(conn, "GET", "/api/v1/session", headers={"Authorization": "Bearer " + token})
        assert status == 200 and session["teamId"] == "infra"
        status, _, _ = call(conn, "POST", "/api/v1/auth/logout", {}, {"Authorization": "Bearer " + token})
        assert status == 200
        status, _, _ = call(conn, "GET", "/api/v1/session", headers={"Authorization": "Bearer " + token})
        assert status == 401
    finally:
        conn.close()
        httpd.shutdown()
        httpd.server_close()
        hub.db.close()


def test_cancel_missing_code_expired_and_replayed_callbacks(tmp_path, monkeypatch):
    hub = make_hub(tmp_path)
    monkeypatch.setattr(fow_server, "ding_identity", lambda cfg, code: "uid-1")
    try:
        cancelled = hub.start()
        with pytest.raises(Problem) as exc:
            hub.callback(cancelled["state"], "ignored", "access_denied")
        assert exc.value.status == 400 and "ignored" not in str(exc.value)
        missing = hub.start()
        with pytest.raises(Problem) as exc:
            hub.callback(missing["state"], "")
        assert exc.value.status == 400
        missing_nonce = hub.start()
        with pytest.raises(Problem) as exc:
            hub.callback(missing_nonce["state"], "code")
        assert exc.value.status == 400
        nonce_mismatch = hub.start()
        with pytest.raises(Problem) as exc:
            hub.callback(nonce_mismatch["state"], "code", nonce="wrong-nonce")
        assert exc.value.status == 400
        replay = hub.start()
        hub.callback(replay["state"], "code", nonce=hub.pending[replay["state"]]["nonce"])
        with pytest.raises(Problem) as exc:
            hub.callback(replay["state"], "code")
        assert exc.value.status == 400
        expired = hub.start()
        hub.pending[expired["state"]]["until"] = 0
        with pytest.raises(Problem) as exc:
            hub.callback(expired["state"], "code")
        assert exc.value.status == 400
    finally:
        hub.db.close()


def test_callback_rejects_plain_http_and_hides_upstream_details(tmp_path, monkeypatch):
    hub = make_hub(tmp_path)
    monkeypatch.setattr(fow_server, "ding_identity", lambda cfg, code: (_ for _ in ()).throw(TimeoutError()))
    httpd = __import__("http.server", fromlist=["ThreadingHTTPServer"]).ThreadingHTTPServer(
        ("127.0.0.1", 0), fow_server.make_handler(hub)
    )
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    conn = http.client.HTTPConnection("127.0.0.1", httpd.server_port)
    try:
        _, pair, _ = call(conn, "POST", "/api/v1/auth/dingtalk/start", {})
        callback = f"{fow_server.CALLBACK}?state={pair['state']}&authCode=code"
        status, body, _ = call(conn, "GET", callback)
        assert status == 400 and "code" not in body
        _, pair, _ = call(conn, "POST", "/api/v1/auth/dingtalk/start", {})
        nonce = hub.pending[pair["state"]]["nonce"]
        upstream_callback = f"{fow_server.CALLBACK}?state={pair['state']}&nonce={nonce}&authCode=code"
        status, body, _ = call(
            conn,
            "GET",
            upstream_callback,
            headers={
                "X-Forwarded-Proto": "https",
                "X-Forwarded-Host": "other.example.test",
                "X-Forwarded-Port": "443",
            },
        )
        assert status == 400 and "code" not in body
        status, body, _ = call(
            conn,
            "GET",
            upstream_callback,
            headers={
                "X-Forwarded-Proto": "https",
                "X-Forwarded-Host": "fow.frame.infiscale.cn",
                "X-Forwarded-Port": "443",
            },
        )
        assert status == 502 and "code" not in body
    finally:
        conn.close()
        httpd.shutdown()
        httpd.server_close()
        hub.db.close()
