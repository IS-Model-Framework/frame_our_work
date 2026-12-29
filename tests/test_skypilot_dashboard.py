import http.client
import json
import secrets
import threading
import time

import pytest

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


def test_dashboard_endpoint_requires_session_and_returns_only_safe_config(tmp_path):
    from http.server import ThreadingHTTPServer

    from server import fow_server as server

    h, tokens = hub(tmp_path)
    h.cfg["FOW_SKYPILOT_TEAMS_JSON"] = json.dumps(
        {"corp:infra": {"enabled": True, "url": "https://sky.example.test/tpu"}}
    )
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(h))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        def request(token=None, path="/api/v1/skypilot/dashboard"):
            conn = http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=3)
            try:
                headers = {"Authorization": "Bearer " + token} if token else {}
                conn.request("GET", path, headers=headers)
                response = conn.getresponse()
                return response.status, json.load(response)
            finally:
                conn.close()

        assert request() == (401, {"error": "请登录钉钉"})
        assert request(tokens["uid-a"]) == (
            200,
            {
                "configured": True,
                "url": "https://sky.example.test/tpu",
                "scheme": "https",
                "transportSecure": True,
                "readOnly": True,
            },
        )
        h.cfg["FOW_SKYPILOT_TEAMS_JSON"] = json.dumps(
            {"corp:infra": {"enabled": True, "url": "https://user:pw@sky.example.test/?token=secret"}}
        )
        assert request(tokens["uid-a"]) == (200, {"configured": False, "reason": "invalid"})
    finally:
        httpd.shutdown()
        httpd.server_close()
        h.db.close()


def test_dashboard_endpoint_requires_execute_permission(tmp_path):
    from http.server import ThreadingHTTPServer

    from server import fow_server as server

    h, tokens = hub(tmp_path)
    h.cfg["FOW_SKYPILOT_TEAMS_JSON"] = json.dumps(
        {"corp:infra": {"enabled": True, "url": "https://sky.example.test/tpu"}}
    )
    h.members["uid-r"]["permissions"] = ["read", "download"]
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(h))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        def request(token):
            conn = http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=3)
            try:
                conn.request("GET", "/api/v1/skypilot/dashboard", headers={"Authorization": "Bearer " + token})
                response = conn.getresponse()
                return response.status, json.load(response)
            finally:
                conn.close()

        assert request(tokens["uid-a"])[0] == 200
        assert request(tokens["uid-r"]) == (403, {"error": "褰撳墠鎴愬憳娌℃湁 SkyPilot 鍏ュ彛鏉冮檺"})
        del h.members["uid-a"]
        assert request(tokens["uid-a"])[0] == 403
    finally:
        httpd.shutdown()
        httpd.server_close()
        h.db.close()


def test_dashboard_uses_corp_team_binding_without_global_or_http_fallback(tmp_path):
    from http.server import ThreadingHTTPServer

    from server import fow_server as server

    h, tokens = hub(tmp_path)
    h.cfg.update(
        FOW_SKYPILOT_DASHBOARD_URL="https://global.example.test/should-not-be-used",
        FOW_SKYPILOT_TEAMS_JSON=json.dumps(
            {
                "corp:infra": {"enabled": True, "url": "https://infra.example.test/login"},
                "corp:disabled": {"enabled": False, "url": "https://disabled.example.test"},
            }
        ),
    )
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(h))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        def request(token, path="/api/v1/skypilot/dashboard"):
            conn = http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=3)
            try:
                conn.request("GET", path, headers={"Authorization": "Bearer " + token})
                response = conn.getresponse()
                return response.status, json.load(response)
            finally:
                conn.close()

        assert request(tokens["uid-a"])[1]["url"] == "https://infra.example.test/login"
        assert request(tokens["uid-a"], "/api/v1/skypilot/dashboard?teamId=other")[0] == 403
        h.cfg["FOW_SKYPILOT_TEAMS_JSON"] = json.dumps(
            {"corp:other": {"enabled": True, "url": "https://other.example.test"}}
        )
        assert request(tokens["uid-a"])[1] == {"configured": False, "reason": "missing"}
        h.cfg["FOW_SKYPILOT_TEAMS_JSON"] = json.dumps(
            {"corp:infra": {"enabled": True, "url": "http://infra.example.test"}}
        )
        assert request(tokens["uid-a"])[1] == {"configured": False, "reason": "invalid"}
    finally:
        httpd.shutdown()
        httpd.server_close()
        h.db.close()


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
