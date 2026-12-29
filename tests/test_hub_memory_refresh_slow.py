import sqlite3
import threading
import time

import pytest

from server.memory_refresh_hub import HubMemoryRefreshService
from tests.test_hub_memory_refresh import add_refresh_fixture, make_hub


def test_hub_close_waits_for_slow_write_and_releases_db(tmp_path, monkeypatch):
    hub, token = make_hub(tmp_path, interval=0.02)
    add_refresh_fixture(hub, token)
    entered, release = threading.Event(), threading.Event()
    original = HubMemoryRefreshService.__call__

    def hold(service, request):
        entered.set()
        assert release.wait(12)
        return original(service, request)

    monkeypatch.setattr(HubMemoryRefreshService, "__call__", hold)
    hub.start_background()
    assert entered.wait(4)
    closer = threading.Thread(target=hub.close)
    started = time.monotonic()
    closer.start()
    assert hub._refresh_stop.wait(2)
    time.sleep(5.5)
    assert closer.is_alive()
    release.set()
    closer.join(4)
    assert not closer.is_alive()
    assert time.monotonic() - started >= 5.5
    assert hub._refresh_thread is None
    with pytest.raises(sqlite3.ProgrammingError):
        hub.db.execute("SELECT 1")
    hub.close()
    reopened = sqlite3.connect(tmp_path / "hub.sqlite")
    reopened.execute("SELECT 1").fetchone()
    reopened.close()
