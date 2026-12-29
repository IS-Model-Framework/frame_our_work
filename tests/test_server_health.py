import json
import threading
from http.server import ThreadingHTTPServer
from urllib.request import urlopen

from server.fow_server import CALLBACK, Hub, make_handler


def test_team_health_reports_ready_oauth_configuration(tmp_path):
    cfg = {
        "DINGTALK_CLIENT_ID": "fixture-app",
        "DINGTALK_CLIENT_SECRET": "fixture-secret",
        "DINGTALK_CORP_ID": "fixture-corp",
        "DINGTALK_REDIRECT_URI": "https://fow.example.invalid" + CALLBACK,
    }
    members = {
        "fixture-union-id": {
            "corpId": "fixture-corp",
            "team": "infra",
            "handle": "fixture",
            "role": "reader",
        }
    }
    hub = Hub(tmp_path / "team.db", cfg, members)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(hub))
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        with urlopen(f"http://127.0.0.1:{httpd.server_port}/health") as response:
            payload = json.load(response)
        assert payload == {
            "ok": True,
            "mode": "team",
            "authRequired": True,
            "dingtalkConfigured": True,
        }
    finally:
        httpd.shutdown()
        httpd.server_close()
        hub.db.close()
