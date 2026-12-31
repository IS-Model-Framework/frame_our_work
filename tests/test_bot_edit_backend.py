import json
import secrets
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from server import fow_server
from server.fow_server import Hub, Problem, key


def make_hub(tmp_path):
    cfg = {
        "DINGTALK_CORP_ID": "local-mock-corp",
        "DINGTALK_CLIENT_ID": "local-mock-app",
        "DINGTALK_CLIENT_SECRET": "fixture-only",
        "DINGTALK_REDIRECT_URI": "https://local.example/api/v1/auth/dingtalk/callback",
    }
    members = {
        "owner": {"corpId": cfg["DINGTALK_CORP_ID"], "team": "team-a", "handle": "owner", "role": "author"},
        "editor": {"corpId": cfg["DINGTALK_CORP_ID"], "team": "team-a", "handle": "editor", "role": "reader"},
        "other": {"corpId": cfg["DINGTALK_CORP_ID"], "team": "team-b", "handle": "other", "role": "author"},
    }
    hub = Hub(tmp_path / "bots.sqlite", cfg, members)
    tokens = {}
    for uid in members:
        token = secrets.token_urlsafe(16)
        hub.sessions[key(token)] = (uid, time.time() + 300)
        tokens[uid] = token
    return hub, tokens


def start_server(hub):
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), fow_server.make_handler(hub))
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd


def call(httpd, token, method, path, payload=None):
    body = None if payload is None else json.dumps(payload).encode()
    headers = {"Authorization": "Bearer " + token}
    if body is not None:
        headers["Content-Type"] = "application/json"
    request = Request(
        f"http://127.0.0.1:{httpd.server_port}{path}",
        data=body,
        method=method,
        headers=headers,
    )
    try:
        with urlopen(request) as response:
            return response.status, json.load(response)
    except HTTPError as exc:
        return exc.code, json.load(exc)


def test_bot_routes_use_authenticated_local_mock_and_owner_editor_history(tmp_path):
    hub, tokens = make_hub(tmp_path)
    httpd = start_server(hub)
    try:
        owner = hub.member("owner")["member"]
        editor = hub.member("editor")["member"]
        status, created = call(
            httpd,
            tokens["owner"],
            "POST",
            "/api/v2/bots/local-bot",
            {"name": "Local Bot", "editors": [editor], "avatar": "avatar-02"},
        )
        assert status == 200
        assert created["bot"]["created_by"] == owner
        assert created["bot"]["author"] == owner
        assert created["bot"]["editors"] == [editor]

        status, updated = call(
            httpd,
            tokens["editor"],
            "POST",
            "/api/v2/bots/local-bot/versions",
            {"base_version": 1, "name": "Edited by explicit editor"},
        )
        assert status == 200
        assert updated["bot"]["version"] == 2
        assert updated["bot"]["created_by"] == owner
        assert updated["bot"]["author"] == editor

        status, history = call(httpd, tokens["owner"], "GET", "/api/v2/bots/local-bot/versions")
        assert status == 200
        assert [row["version"] for row in history["versions"]] == [1, 2]
        assert [row["author"] for row in history["versions"]] == [owner, editor]

        assert call(httpd, tokens["other"], "PUT", "/api/v2/bots/local-bot", {"base_version": 2})[0] == 403
        assert call(httpd, tokens["owner"], "PUT", "/api/v2/bots/local-bot", {"base_version": 1})[0] == 409
        assert call(
            httpd,
            tokens["owner"],
            "PUT",
            "/api/v2/bots/local-bot",
            {"base_version": 2, "created_by": "forged"},
        )[0] == 400
    finally:
        httpd.shutdown()
        httpd.server_close()
        hub.db.close()


def test_bot_profile_validation_and_concurrent_base_version(tmp_path):
    hub, tokens = make_hub(tmp_path)
    try:
        created = hub.put_bot(tokens["owner"], "profile", {"name": "Profile"})["bot"]
        assert created["avatar"] == "avatar-01"
        for payload in (
            {"base_version": 1, "avatar": "avatar-21"},
            {"base_version": 1, "memory_refresh_time": "9:05", "memory_refresh_timezone": "UTC"},
            {"base_version": 1, "memory_refresh_time": "09:05"},
            {"base_version": 1, "memory_refresh_timezone": "Not/IANA"},
        ):
            with pytest.raises(ValueError):
                hub.put_bot(tokens["owner"], "profile", payload)

        def update(name):
            try:
                hub.put_bot(tokens["owner"], "profile", {"base_version": 1, "name": name})
                return 200
            except Problem as exc:
                return exc.status

        with ThreadPoolExecutor(max_workers=2) as pool:
            statuses = sorted(pool.map(update, ["one", "two"]))
        assert statuses == [200, 409]
        assert hub.db.execute(
            "SELECT COUNT(*) FROM bots WHERE corp=? AND team=? AND bot_id=?",
            ("local-mock-corp", "team-a", "profile"),
        ).fetchone()[0] == 2
    finally:
        hub.db.close()


def test_bot_login_path_issues_session_for_local_mock_user(tmp_path, monkeypatch):
    hub, _ = make_hub(tmp_path)
    httpd = start_server(hub)
    monkeypatch.setattr(fow_server, "ding_identity", lambda cfg, code: code)
    try:
        status, pair = call(httpd, "", "POST", "/api/v1/auth/dingtalk/start", {})
        assert status == 200
        hub.callback(pair["state"], "owner", nonce=hub.pending[pair["state"]]["nonce"])
        status, result = call(
            httpd,
            "",
            "POST",
            "/api/v1/auth/dingtalk/finish",
            {"state": pair["state"], "proof": pair["proof"]},
        )
        assert status == 200
        token = result.get("token")
        assert token
        status, session = call(httpd, token, "GET", "/api/v1/session")
        assert status == 200 and session["team"] == "team-a"
    finally:
        httpd.shutdown()
        httpd.server_close()
        hub.db.close()
