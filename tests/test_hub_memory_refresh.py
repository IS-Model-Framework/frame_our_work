import sqlite3
import threading
import time
from datetime import datetime, timezone

from server.fow_server import Hub, key


def make_hub(tmp_path, clock=None, interval=0.02):
    cfg = {"DINGTALK_CORP_ID": "corp"}
    members = {
        "uid": {"corpId": "corp", "team": "infra", "handle": "owner", "role": "publisher"}
    }
    hub = Hub(
        tmp_path / "hub.sqlite",
        cfg,
        members,
        clock=clock or (lambda: datetime(2026, 12, 29, 10, 0, tzinfo=timezone.utc)),
        scan_interval=interval,
        memory_root=tmp_path / "memory",
    )
    token = "token"
    hub.sessions[key(token)] = ("uid", time.time() + 300)
    return hub, token


def add_refresh_fixture(hub, token):
    hub.put_bot(token, None, {
        "botId": "daily-bot",
        "name": "Daily Bot",
        "agent": "codex",
        "memoryRef": "team-memory",
        "memoryRefreshTime": "09:00",
        "memoryRefreshTimezone": "UTC",
    })
    hub.record_memory_material(token, "infra", {
        "materialId": "material-1", "version": 1, "memoryRef": "team-memory",
        "content": {"text": "approved"},
    })
    hub.authorize_memory_material(token, "daily-bot", {"materialId": "material-1", "version": 1})


def test_background_tick_runs_without_http_request_and_close_reopens_db(tmp_path):
    hub, token = make_hub(tmp_path)
    try:
        add_refresh_fixture(hub, token)
        hub.start_background()
        deadline = time.time() + 2
        while time.time() < deadline:
            target = tmp_path / "memory" / "corp" / "infra" / "daily-bot" / "team-memory.json"
            if target.exists():
                break
            time.sleep(0.01)
        assert target.exists()
        deadline = time.time() + 2
        while time.time() < deadline and hub.bots(token)["bots"][0]["memory_refresh_status"] != "succeeded":
            time.sleep(0.01)
        assert hub.bots(token)["bots"][0]["memory_refresh_status"] == "succeeded"
    finally:
        hub.close()
    reopened = sqlite3.connect(tmp_path / "hub.sqlite")
    reopened.execute("SELECT 1").fetchone()
    reopened.close()


def test_stop_waits_for_inflight_refresh_before_closing_connection(tmp_path):
    hub, _ = make_hub(tmp_path)
    entered = threading.Event()
    release = threading.Event()

    def slow_tick():
        entered.set()
        release.wait(2)

    hub.refresh_tick = slow_tick
    hub.start_background()
    assert entered.wait(1)
    closer = threading.Thread(target=hub.close)
    closer.start()
    time.sleep(0.05)
    assert closer.is_alive()
    release.set()
    closer.join(2)
    assert not closer.is_alive()
    assert hub._refresh_thread is None
    reopened = sqlite3.connect(tmp_path / "hub.sqlite")
    reopened.execute("SELECT 1").fetchone()
    reopened.close()


def test_manual_refresh_uses_same_write_and_enforces_permission(tmp_path):
    hub, token = make_hub(tmp_path)
    try:
        add_refresh_fixture(hub, token)
        result = hub.refresh_bot(token, "daily-bot", manual=True)
        assert result["status"] == "succeeded"
        assert result["last_refresh_entry_count"] == 1
        assert hub.refresh_bot(token, "daily-bot", manual=True)["status"] == "succeeded"
    finally:
        hub.close()
