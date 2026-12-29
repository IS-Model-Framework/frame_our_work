import json
import ssl

import pytest

from fow.client_config import DEFAULT_SERVER_URL, FowClientConfig
from fow.remote import RemoteSyncClient, default_server_ca_file, default_server_url
from server.fow_server import Hub, Problem, key


def test_default_team_configuration_is_dingtalk(monkeypatch, tmp_path):
    monkeypatch.delenv("FOW_SERVER_URL", raising=False)
    monkeypatch.delenv("FOW_SERVER_CA_FILE", raising=False)
    monkeypatch.delenv("FOW_LOGIN_MODE", raising=False)
    monkeypatch.setenv("FOW_CLIENT_CONFIG", str(tmp_path / "client_config.json"))
    assert default_server_url() == DEFAULT_SERVER_URL
    assert default_server_ca_file() is None


def test_explicit_local_configuration_is_available(tmp_path):
    config = FowClientConfig("local", DEFAULT_SERVER_URL, None)
    config.save(tmp_path / "client_config.json")
    assert json.loads((tmp_path / "client_config.json").read_text())["login_mode"] == "local"


def test_external_ca_keeps_strict_https_verification(tmp_path, monkeypatch):
    client = RemoteSyncClient("https://team.example.invalid")
    assert client.context.verify_mode == ssl.CERT_REQUIRED
    assert client.context.check_hostname is True

    with pytest.raises(ValueError, match="CA 文件无效"):
        RemoteSyncClient("https://team.example.invalid", str(tmp_path / "missing-ca.pem"))

    seen = {}
    original = ssl.create_default_context

    def capture_context(*, cafile=None, **kwargs):
        seen["cafile"] = cafile
        return original(cafile=None, **kwargs)

    monkeypatch.setattr(ssl, "create_default_context", capture_context)
    RemoteSyncClient("https://team.example.invalid", "external-ca.pem")
    assert seen["cafile"] == "external-ca.pem"

    with pytest.raises(ValueError, match="需要 HTTPS"):
        RemoteSyncClient("http://team.example.invalid")


def test_packaging_does_not_reference_or_include_pilot_certificate():
    from pathlib import Path

    root = Path(__file__).parents[1]
    removed_name = "pilot" + ".pem"
    assert not (root / "fow" / removed_name).exists()
    assert removed_name not in (root / "packaging" / "windows" / "build.py").read_text()
    assert removed_name not in (root / "pyproject.toml").read_text()


def test_dingtalk_membership_and_permission_revocation_are_server_side(tmp_path):
    hub = Hub(
        tmp_path / "team.db",
        {"DINGTALK_CORP_ID": "corp"},
        {
            "uid-author": {
                "corpId": "corp",
                "team": "infra",
                "handle": "author",
                "role": "author",
            },
            "uid-other-corp": {
                "corpId": "other",
                "team": "infra",
                "handle": "wrong-corp",
                "role": "author",
            },
            "uid-reader": {
                "corpId": "corp",
                "team": "infra",
                "handle": "reader",
                "role": "reader",
            },
        },
    )
    try:
        assert not hub.ready()
        with pytest.raises(Problem) as missing:
            hub.start()
        assert missing.value.status == 503
        with pytest.raises(Problem) as cross_corp:
            hub.member("uid-other-corp")
        assert cross_corp.value.status == 403

        token = "author-token"
        hub.sessions[key(token)] = ("uid-author", 9999999999)
        assert hub.member("uid-author")["role"] == "author"
        del hub.members["uid-author"]
        with pytest.raises(Problem) as revoked:
            hub.principal(token)
        assert revoked.value.status == 403
    finally:
        hub.db.close()


def test_explicit_empty_permissions_are_denied_and_team_binding_is_returned(tmp_path):
    hub = Hub(
        tmp_path / "team.db",
        {"DINGTALK_CORP_ID": "corp"},
        {
            "uid-empty": {
                "corpId": "corp",
                "teamId": "infra",
                "handle": "empty",
                "role": "author",
                "permissions": [],
            },
            "uid-invalid": {
                "corpId": "corp",
                "team": "infra",
                "handle": "invalid",
                "role": "author",
                "permissions": ["not-a-permission"],
            },
        },
    )
    try:
        principal = hub.member("uid-empty")
        assert principal["corpId"] == "corp"
        assert principal["teamId"] == principal["team"] == "infra"
        assert principal["permissions"] == []
        assert not hub.can(principal, "edit")
        with pytest.raises(Problem) as invalid:
            hub.member("uid-invalid")
        assert invalid.value.status == 403
    finally:
        hub.db.close()
