import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from threading import Lock

from fow.domain import BotDefinition
from fow.memory_refresh import (
    MemoryRefreshExecution,
    MemoryRefreshScheduler,
    SQLiteRefreshLedger,
)


def bot(**overrides):
    data = {
        "botId": "daily-bot",
        "version": 2,
        "name": "Daily Bot",
        "agent": "codex",
        "memoryRefreshTime": "09:30",
        "memoryRefreshTimezone": "Asia/Shanghai",
    }
    data.update(overrides)
    return BotDefinition.from_dict(data)


def test_scheduler_uses_timezone_and_deduplicates_success():
    connection = sqlite3.connect(":memory:")
    ledger = SQLiteRefreshLedger(connection)
    requests = []

    def refresh(request):
        requests.append(request)
        return MemoryRefreshExecution(refreshed=True, approved_only=True, details={"count": 2})

    scheduler = MemoryRefreshScheduler(refresh, ledger, scope="team-a")
    now = datetime(2026, 12, 29, 1, 30, tzinfo=timezone.utc)
    first = scheduler.run_once(bot(), now)
    second = scheduler.run_once(bot(), now)

    assert first.status == "refreshed"
    assert first.local_date == "2026-12-29"
    assert first.scheduled_for.startswith("2026-12-29T09:30:00+08:00")
    assert second.status == "skipped_duplicate"
    assert len(requests) == 1
    assert requests[0].refresh_key == "team-a:daily-bot:2026-12-29"
    assert scheduler.run_once(bot(version=3), now).status == "skipped_duplicate"


def test_scheduler_retries_failed_execution():
    connection = sqlite3.connect(":memory:")
    ledger = SQLiteRefreshLedger(connection)
    attempts = []

    def refresh(request):
        attempts.append(request)
        if len(attempts) == 1:
            raise RuntimeError("memory target unavailable")
        return {"refreshed": True, "approvedOnly": True}

    scheduler = MemoryRefreshScheduler(refresh, ledger, scope="team-a")
    now = datetime(2026, 12, 29, 1, 30, tzinfo=timezone.utc)
    assert scheduler.run_once(bot(), now).status == "failed"
    assert scheduler.run_once(bot(), now).status == "refreshed"
    assert scheduler.run_once(bot(), now).status == "skipped_duplicate"
    assert len(attempts) == 2


def test_scheduler_does_not_claim_refresh_without_service_or_approval():
    connection = sqlite3.connect(":memory:")
    ledger = SQLiteRefreshLedger(connection)
    now = datetime(2026, 12, 29, 1, 30, tzinfo=timezone.utc)
    assert MemoryRefreshScheduler(None, ledger).run_once(bot(), now).status == "unavailable"

    scheduler = MemoryRefreshScheduler(
        lambda request: {"refreshed": True, "approved_only": False}, ledger
    )
    result = scheduler.run_once(bot(version=3), now)
    assert result.status == "rejected_unapproved"
    assert result.execution is not None
    assert result.execution.refreshed is True


def test_scheduler_reports_disabled_and_not_due_separately():
    connection = sqlite3.connect(":memory:")
    ledger = SQLiteRefreshLedger(connection)
    scheduler = MemoryRefreshScheduler(lambda request: {"refreshed": True, "approved_only": True}, ledger)
    now = datetime(2026, 12, 29, 0, 0, tzinfo=timezone.utc)
    assert scheduler.run_once(bot(memoryRefreshTime=None, memoryRefreshTimezone=None), now).status == "disabled"
    assert scheduler.run_once(bot(), now).status == "not_due"


def test_concurrent_ticks_claim_before_callback():
    connection = sqlite3.connect(":memory:", check_same_thread=False)
    ledger = SQLiteRefreshLedger(connection)
    calls = []
    lock = Lock()

    def refresh(request):
        with lock:
            calls.append(request.refresh_key)
        return {"refreshed": True, "approved_only": True}

    scheduler = MemoryRefreshScheduler(refresh, ledger, scope="team-a")
    now = datetime(2026, 12, 29, 1, 30, tzinfo=timezone.utc)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: scheduler.run_once(bot(), now), range(2)))

    assert sorted(result.status for result in results) == ["refreshed", "skipped_duplicate"]
    assert calls == ["team-a:daily-bot:2026-12-29"]


def test_running_claim_can_be_recovered_after_lease_expiry():
    connection = sqlite3.connect(":memory:")
    ledger = SQLiteRefreshLedger(connection, lease_seconds=30)
    scheduler = MemoryRefreshScheduler(
        lambda request: {"refreshed": True, "approved_only": True},
        ledger,
        scope="team-a",
    )
    first_now = datetime(2026, 12, 29, 1, 30, tzinfo=timezone.utc)
    due = datetime(2026, 12, 29, 9, 30, tzinfo=timezone.utc)
    assert ledger.claim("team-a:daily-bot:2026-12-29", due, first_now)
    recovered = scheduler.run_once(
        bot(), datetime(2026, 12, 29, 1, 31, tzinfo=timezone.utc)
    )
    assert recovered.status == "refreshed"


def test_success_dedupe_survives_ledger_reopen(tmp_path):
    path = tmp_path / "refresh.sqlite"
    now = datetime(2026, 12, 29, 1, 30, tzinfo=timezone.utc)
    connection = sqlite3.connect(path)
    first_ledger = SQLiteRefreshLedger(connection)
    first = MemoryRefreshScheduler(
        lambda request: {"refreshed": True, "approved_only": True},
        first_ledger,
        scope="team-a",
    )
    assert first.run_once(bot(), now).status == "refreshed"
    connection.close()

    reopened = sqlite3.connect(path)
    second = MemoryRefreshScheduler(
        lambda request: {"refreshed": True, "approved_only": True},
        SQLiteRefreshLedger(reopened),
        scope="team-a",
    )
    assert second.run_once(bot(version=3), now).status == "skipped_duplicate"
