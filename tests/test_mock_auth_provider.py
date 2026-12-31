import json
import threading
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen

import pytest

from server.fow_server import VALID_PERMISSIONS, Hub, make_handler


def test_mock_auth_is_dev_test_only_and_needs_no_dingtalk_inputs(tmp_path):
    hub = Hub(
        tmp_path / "team.db",
        {
            "FOW_ENV": "test",
            "FOW_MOCK_AUTH_ENABLED": "true",
            "FOW_MOCK_AUTH_TEAM_ID": "sandbox",
        },
        {},
    )
    try:
        assert hub.auth_provider.name == "mock"
        pair = hub.start()
        assert pair["provider"] == "mock"
        result = hub.finish(pair)
        assert result["principal"]["teamId"] == "sandbox"
        assert hub.principal(result["token"]) == result["principal"]
    finally:
        hub.db.close()


def test_mock_auth_is_not_selected_by_provider_name_without_explicit_enable(tmp_path):
    hub = Hub(
        tmp_path / "team.db",
        {"FOW_ENV": "test", "FOW_AUTH_PROVIDER": "mock"},
        {},
    )
    try:
        assert hub.auth_provider.name == "dingtalk"
        assert not hub.ready()
    finally:
        hub.db.close()

@pytest.mark.parametrize(
    "cfg",
    [
        {"FOW_ENV": "production"},
        {"FOW_ENV": "staging"},
        {"FOW_ENV": ""},
        {"FOW_ENV": "dev"},
        {"FOW_ENV": "testing"},
        {"APP_ENV": "development"},
        {"ENVIRONMENT": "testing"},
    ],
)
def test_mock_auth_cannot_be_enabled_outside_dev_or_test(tmp_path, cfg):
    cfg = {**cfg, "FOW_MOCK_AUTH_ENABLED": "true"}
    with pytest.raises(ValueError, match="FOW_ENV"):
        Hub(tmp_path / "team.db", cfg, {})


def test_mock_auth_reuses_http_session_permission_and_logout_contract(tmp_path):
    hub = Hub(
        tmp_path / "team.db",
        {"FOW_ENV": "development", "FOW_MOCK_AUTH_ENABLED": True},
        {},
    )
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(hub))
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{httpd.server_port}"

    def request(path, method="GET", body=None, token=None):
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = "Bearer " + token
        req = Request(
            base + path,
            data=None if body is None else json.dumps(body).encode(),
            method=method,
            headers=headers,
        )
        try:
            with urlopen(req) as response:
                if "/callback" in path:
                    return response.status, response.read().decode()
                return response.status, json.load(response)
        except HTTPError as exc:
            if "/callback" in path:
                return exc.code, exc.read().decode()
            return exc.code, json.load(exc)

    try:
        status, health = request("/health")
        assert status == 200
        assert health["dingtalkConfigured"] is False
        assert health["authProvider"] == "mock"
        assert health["authConfigured"] is True
        status, pair = request("/api/v1/auth/dingtalk/start", "POST", {})
        assert status == 200 and pair["provider"] == "mock"
        status, error = request(
            "/api/v1/auth/dingtalk/callback?state=missing&authCode=mock-code"
        )
        assert status == 400 and error == "mock authorization expired"
        status, error = request(
            "/api/v1/auth/dingtalk/callback?state=" + quote(pair["state"])
        )
        assert status == 400 and error == "mock authorization cancelled"
        expired = hub.start()
        hub.pending[expired["state"]]["until"] = 0
        status, error = request(
            "/api/v1/auth/dingtalk/callback?state="
            + quote(expired["state"])
            + "&authCode=mock-code"
        )
        assert status == 400 and error == "mock authorization expired"
        status, callback = request(
            "/api/v1/auth/dingtalk/callback?state="
            + quote(pair["state"])
            + "&authCode=mock-code"
        )
        assert status == 200 and "Mock authorization complete" in callback
        status, session = request("/api/v1/auth/dingtalk/finish", "POST", pair)
        assert status == 200
        token = session["token"]
        status, principal = request("/api/v1/session", token=token)
        assert status == 200 and principal["role"] == "author"
        status, team = request("/api/v2/teams/mock-team", token=token)
        assert status == 200 and team["members"][0]["memberId"] == principal["member"]
        assert principal["member"] in hub._team_member_ids("mock-team")
        status, _ = request("/api/v1/auth/logout", "POST", {}, token)
        assert status == 200
        status, expired = request("/api/v1/session", token=token)
        assert status == 401 and expired == {"error": "请重新登录"}
    finally:
        httpd.shutdown()
        httpd.server_close()
        hub.db.close()


def test_mock_auth_uses_only_provider_members_and_custom_permissions(tmp_path):
    cfg = {
        "FOW_ENV": "test",
        "FOW_MOCK_AUTH_ENABLED": "true",
        "FOW_MOCK_AUTH_TENANT": "mock-corp",
        "FOW_MOCK_AUTH_TEAM_ID": "sandbox",
        "FOW_MOCK_AUTH_USER_ID": "mock-user",
        "FOW_MOCK_AUTH_ROLE": "reader",
        "FOW_MOCK_AUTH_PERMISSIONS": "read,download",
    }
    members = {
        "configured-user": {
            "corpId": "mock-corp",
            "team": "sandbox",
            "handle": "configured-user",
            "role": "author",
        },
        "other-user": {
            "corpId": "other-corp",
            "team": "sandbox",
            "handle": "other-user",
            "role": "author",
        },
    }
    hub = Hub(tmp_path / "team.db", cfg, members)
    try:
        result = hub.finish(hub.start())
        principal = result["principal"]
        assert principal["role"] == "reader"
        assert principal["permissions"] == ["download", "read"]
        assert hub._team_member_ids("sandbox") == {principal["member"]}
        assert hub.teams(result["token"], "sandbox")["members"] == [
            {
                "memberId": principal["member"],
                "handle": "mock-user",
                "role": "reader",
            }
        ]
    finally:
        hub.db.close()


def test_mock_auth_keeps_concurrent_login_pairs(tmp_path):
    hub = Hub(
        tmp_path / "team.db",
        {"FOW_ENV": "test", "FOW_MOCK_AUTH_ENABLED": "true"},
        {},
    )
    try:
        first = hub.start()
        hub.start()
        result = hub.finish(first)
        assert result["principal"]["member"]
    finally:
        hub.db.close()


@pytest.mark.parametrize("permission", sorted(VALID_PERMISSIONS))
def test_mock_auth_accepts_each_permission_value(tmp_path, permission):
    hub = Hub(
        tmp_path / "team.db",
        {
            "FOW_ENV": "test",
            "FOW_MOCK_AUTH_ENABLED": "true",
            "FOW_MOCK_AUTH_PERMISSIONS": permission,
        },
        {},
    )
    try:
        assert hub.auth_provider.permissions == [permission]
    finally:
        hub.db.close()


def test_mock_auth_rejects_unknown_permission_and_normalizes_empty_duplicates(tmp_path):
    with pytest.raises(ValueError, match="unknown permission"):
        Hub(
            tmp_path / "invalid.db",
            {
                "FOW_ENV": "test",
                "FOW_MOCK_AUTH_ENABLED": "true",
                "FOW_MOCK_AUTH_PERMISSIONS": "read,unknown",
            },
            {},
        )
    with pytest.raises(ValueError, match="unknown permission"):
        Hub(
            tmp_path / "invalid-type.db",
            {
                "FOW_ENV": "test",
                "FOW_MOCK_AUTH_ENABLED": "true",
                "FOW_MOCK_AUTH_PERMISSIONS": [["read"]],
            },
            {},
        )

    hub = Hub(
        tmp_path / "normalized.db",
        {
            "FOW_ENV": "test",
            "FOW_MOCK_AUTH_ENABLED": "true",
            "FOW_MOCK_AUTH_PERMISSIONS": "read,,read,download,",
        },
        {},
    )
    try:
        assert hub.auth_provider.permissions == ["download", "read"]
    finally:
        hub.db.close()

