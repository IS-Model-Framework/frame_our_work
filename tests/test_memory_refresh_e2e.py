"""Unit and isolated local E2E tests for Bot daily memory refresh."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from fow.api.http import FowApi, serve
from fow.domain import BotDefinition, CandidateSpec, WorkStatus, canonical_json
from fow.memory_refresh import (
    LocalApprovedMemoryRefreshService,
    MemoryRefreshScheduler,
    SQLiteRefreshLedger,
    compute_next_refresh_at,
    create_local_memory_refresh_runtime,
    is_local_refresh_bot,
    normalize_memory_ref_key,
)
from fow.remote import DesktopTeam
from fow.runtime import FowRuntime
from fow.store import FowStore


def _http_json(server, method: str, path: str, payload: dict | None = None) -> tuple[int, dict]:
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        f"http://127.0.0.1:{server.server_port}{path}",
        data=body,
        method=method,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def _seed_approved_experience_for_bot(
    store: FowStore,
    *,
    team_id: str = "default",
    bot_id: str = "daily-bot",
    actor: str = "alice",
    title: str = "Approved Kernel Win",
) -> str:
    """Create a real archived, approved work + experience + trial linked to *bot_id*."""
    runtime = FowRuntime(store)
    runtime.register_repository(
        binding_id="repo_default",
        team_id=team_id,
        name="Pallas simulation",
        root="simulation",
        revision="fixture-v2",
        allowed_paths=["attention"],
    )
    work = runtime.create_work(
        team_id=team_id,
        title=title,
        objective="Optimize Pallas attention latency",
        created_by=actor,
        max_trials=1,
    )
    wid = work["work_id"]
    work = runtime.freeze_contract(wid, repository_binding_id="repo_default", target_paths=["attention"])
    cand = CandidateSpec(
        candidate_id=f"cand_{wid}_1",
        work_id=wid,
        contract_digest=work["contract_digest"],
        kind="seed",
        payload={"config": {"tile": 128}},
    )
    store.add_candidate(cand)
    trial = store.create_trial(
        wid,
        cand.candidate_id,
        1,
        metadata={"botId": bot_id, "botVersion": "1", "executor": "agent"},
    )
    receipt = {
        "receipt_id": f"rcpt_{wid}",
        "kind": "verification",
        "work_id": wid,
        "trial_id": trial["trial_id"] + "_verify",
        "contract_digest": work["contract_digest"],
        "candidate_digest": cand.digest,
        "profile_id": work["contract"]["execution_profile_id"],
        "metrics": {"latencyMs": 0.5, "compile": "pass", "correctness": "pass"},
        "invariants": {"compile": True, "correctness": True, "contract": True},
        "trusted": False,
        "signer": "unsigned-simulation",
    }
    store.add_evidence(
        wid,
        "verification",
        {"candidateId": cand.candidate_id, "passed": True, "receipt": receipt},
        trusted=False,
        trial_id=trial["trial_id"],
    )
    store.update_work_status(wid, WorkStatus.VERIFYING, expected=(WorkStatus.CONTRACT_FROZEN,))
    store.update_work_status(wid, WorkStatus.WAITING_APPROVAL, expected=(WorkStatus.VERIFYING,))
    runtime.approve(wid, cand.candidate_id, actor)
    runtime.archive(wid, cand.candidate_id, actor)
    return wid


def _insert_asset(
    store: FowStore,
    *,
    team_id: str,
    asset_id: str,
    version: int = 1,
    content: dict,
    retired: int = 0,
) -> None:
    with store.write():
        store._conn.execute(
            "INSERT INTO assets(team_id, asset_id, version, content, retired) VALUES (?, ?, ?, ?, ?)",
            (team_id, asset_id, version, canonical_json(content), retired),
        )


def test_is_local_refresh_bot_excludes_hub_and_team_bots():
    assert is_local_refresh_bot({"bot_id": "local-bot", "source": "custom", "visibility": "team"}) is True
    assert is_local_refresh_bot({"bot_id": "local-bot", "source": "local", "team_id": "default"}, local_team_id="default") is True
    assert is_local_refresh_bot(
        BotDefinition.from_dict(
            {
                "botId": "def-bot",
                "version": 1,
                "name": "Def",
                "agent": "codex",
                "memoryRefreshTime": "09:30",
                "memoryRefreshTimezone": "Asia/Shanghai",
            }
        )
    ) is True

    for excluded in (
        {"bot_id": "hub-bot", "source": "hub"},
        {"bot_id": "remote-bot", "source": "remote"},
        {"bot_id": "server-bot", "source": "server"},
        {"bot_id": "corp-bot", "source": "custom", "corp": "ding-corp-1"},
        {"bot_id": "flag-bot", "source": "custom", "hub_managed": True},
        {"bot_id": "auth-bot", "source": "custom", "authority": "hub"},
        {"bot_id": "ref-bot", "source": "custom", "memory_ref": "hub://team/bot"},
        {"bot_id": "other-team-bot", "source": "custom", "team_id": "team-other"},
    ):
        assert is_local_refresh_bot(excluded, local_team_id="default") is False


def test_path_traversal_rejected_and_storage_isolated_by_scope_bot_ref(tmp_path):
    for bad_ref in (
        "../secret",
        "memory://team/../other",
        "memory://team/%2e%2e/other",
        "/etc/passwd",
        "C:/Windows/win.ini",
        "file:///tmp/secret",
        "memory\\bad",
        "a\x00b",
    ):
        with pytest.raises(ValueError, match="memory_ref"):
            normalize_memory_ref_key("default", "bot-1", bad_ref)

    key_a, ref_a = normalize_memory_ref_key("team-a", "bot-1", "memory://shared/ledger")
    key_b, ref_b = normalize_memory_ref_key("team-a", "bot-2", "memory://shared/ledger")
    key_c, ref_c = normalize_memory_ref_key("team-b", "bot-1", "memory://shared/ledger")
    assert ref_a == ref_b == ref_c == "memory://shared/ledger"
    assert len({key_a, key_b, key_c}) == 3

    store = FowStore(tmp_path / "isolation.db")
    try:
        api = FowApi(store, actor="alice")
        status, err = api.dispatch(
            "POST",
            "/api/v2/bots",
            {"bot_id": "bad-ref-bot", "name": "Bad Ref", "memory_ref": "memory://a/../escape"},
        )
        assert status == 400
        assert "memory_ref" in err["error"]
    finally:
        store.close()


def test_timezone_due_boundary_same_day_restart_catchup_and_cross_version_dedupe(tmp_path):
    db_path = tmp_path / "tz_dedupe.db"
    store = FowStore(db_path)
    try:
        _seed_approved_experience_for_bot(store, bot_id="tz-bot", actor="alice")
        api = FowApi(store, actor="alice")
        status, _ = api.dispatch(
            "POST",
            "/api/v2/bots",
            {
                "bot_id": "tz-bot",
                "name": "TZ Bot",
                "memory_ref": "memory://default/tz-bot",
                "memory_refresh_time": "09:30",
                "memory_refresh_timezone": "Asia/Shanghai",
            },
        )
        assert status == 201
    finally:
        store.close()

    # 1. Runtime starts inactive until start() / set_runtime_active(True)
    before_due = datetime(2026, 12, 29, 1, 29, tzinfo=timezone.utc)  # 09:29+08:00
    rt1 = create_local_memory_refresh_runtime(db_path, scope="default", clock=lambda: before_due)
    assert rt1.is_runtime_active is False
    assert rt1.ledger.uses_short_connections is True

    bot_v1 = BotDefinition.from_dict(
        {
            "botId": "tz-bot",
            "version": 1,
            "name": "TZ Bot",
            "agent": "codex",
            "memoryRef": "memory://default/tz-bot",
            "memoryRefreshTime": "09:30",
            "memoryRefreshTimezone": "Asia/Shanghai",
        }
    )
    inactive_receipt = rt1.status_for_bot(bot_v1, now=before_due)
    assert inactive_receipt.memory_refresh_enabled_runtime is False
    assert inactive_receipt.memory_refresh_status == "unavailable"
    assert inactive_receipt.last_refreshed_at is None
    assert inactive_receipt.next_refresh_at == "2026-12-29T09:30:00+08:00"

    rt1.set_runtime_active(True)
    assert rt1.status_for_bot(bot_v1, now=before_due).memory_refresh_status == "scheduled"
    not_due = rt1.tick_once(now=before_due)
    assert [r.status for r in not_due] == ["not_due"]

    # 2. Simulate process restart later the same day (14:00+08:00 -> catch-up once)
    same_day_after = datetime(2026, 12, 29, 6, 0, tzinfo=timezone.utc)  # 14:00+08:00
    rt2 = create_local_memory_refresh_runtime(db_path, scope="default", clock=lambda: same_day_after)
    rt2.set_runtime_active(True)
    caught_up = rt2.tick_once(now=same_day_after)
    assert len(caught_up) == 1
    assert caught_up[0].status == "refreshed"
    assert caught_up[0].receipt is not None
    assert caught_up[0].receipt.memory_refresh_status == "succeeded"
    assert caught_up[0].receipt.last_refreshed_at == same_day_after.isoformat()
    assert caught_up[0].receipt.last_refresh_entry_count == 1
    assert caught_up[0].receipt.next_refresh_at == "2026-12-30T09:30:00+08:00"

    # 3. Upgrade bot to v2 and restart runtime -> still deduplicated for same local date
    store2 = FowStore(db_path)
    try:
        api2 = FowApi(store2, actor="alice")
        st, upgraded = api2.dispatch(
            "POST",
            "/api/v2/bots",
            {
                "bot_id": "tz-bot",
                "name": "TZ Bot v2",
                "memory_ref": "memory://default/tz-bot",
                "memory_refresh_time": "09:30",
                "memory_refresh_timezone": "Asia/Shanghai",
            },
        )
        assert st == 201 and upgraded["bot"]["version"] == 2
    finally:
        store2.close()

    rt3 = create_local_memory_refresh_runtime(db_path, scope="default", clock=lambda: same_day_after)
    rt3.set_runtime_active(True)
    deduped = rt3.tick_once(now=same_day_after)
    assert [r.status for r in deduped] == ["skipped_duplicate"]

    # 4. Verify DST-aware next_refresh_at helper
    ny_now = datetime(2026, 3, 7, 15, 0, tzinfo=timezone.utc)  # 10:00 EST (day before US DST)
    next_ny = compute_next_refresh_at("09:30", "America/New_York", now=ny_now, already_succeeded_today=True)
    assert next_ny == "2026-03-08T09:30:00-04:00"


def test_strict_approved_only_filtering_rejects_unapproved_retired_cross_scope_and_run_events(tmp_path):
    db_path = tmp_path / "approval_filter.db"
    store = FowStore(db_path)
    try:
        api = FowApi(store, actor="alice")
        api.dispatch(
            "POST",
            "/api/v2/bots",
            {
                "bot_id": "strict-bot",
                "name": "Strict Bot",
                "memory_ref": "memory://default/strict-bot",
                "memory_refresh_time": "08:00",
                "memory_refresh_timezone": "UTC",
            },
        )
        # Ordinary run events & unapproved draft/waiting work MUST NEVER count as approved
        rt = api.runtime
        w_unapproved = rt.create_work(
            team_id="default", title="Unapproved", objective="Obj", created_by="alice", max_trials=1
        )
        w_unapproved = rt.freeze_contract(
            w_unapproved["work_id"], repository_binding_id="repo_default", target_paths=["attention"]
        )
        c_un = CandidateSpec("cand_un", w_unapproved["work_id"], w_unapproved["contract_digest"], "seed", {"tile": 64})
        store.add_candidate(c_un)
        t_un = store.create_trial(w_unapproved["work_id"], c_un.candidate_id, 1, metadata={"botId": "strict-bot"})
        store.append_run_event(t_un["trial_id"], {"eventId": "evt-ordinary", "eventType": "agent_step", "botId": "strict-bot", "data": {"note": "not an approval"}})

        # Unverified observation, retired asset, revoked asset, expired asset, cross-team asset, other-bot asset
        _insert_asset(
            store,
            team_id="default",
            asset_id="asset_unverified",
            content={"id": "asset_unverified", "kind": "memory", "botId": "strict-bot", "verified": False, "text": "obs"},
        )
        _insert_asset(
            store,
            team_id="default",
            asset_id="asset_retired",
            retired=1,
            content={"id": "asset_retired", "kind": "memory", "botId": "strict-bot", "approved": True, "approvedBy": "alice", "text": "old"},
        )
        _insert_asset(
            store,
            team_id="default",
            asset_id="asset_revoked",
            content={"id": "asset_revoked", "kind": "memory", "botId": "strict-bot", "approved": True, "approvedBy": "alice", "revoked": True, "text": "revoked"},
        )
        _insert_asset(
            store,
            team_id="default",
            asset_id="asset_expired",
            content={"id": "asset_expired", "kind": "memory", "botId": "strict-bot", "approved": True, "approvedBy": "alice", "expiresAt": "2026-01-01T00:00:00+00:00", "text": "expired"},
        )
        _insert_asset(
            store,
            team_id="other-team",
            asset_id="asset_other_team",
            content={"id": "asset_other_team", "kind": "memory", "botId": "strict-bot", "approved": True, "approvedBy": "bob", "text": "cross-team"},
        )
        _insert_asset(
            store,
            team_id="default",
            asset_id="asset_other_bot",
            content={"id": "asset_other_bot", "kind": "memory", "botId": "other-bot", "approved": True, "approvedBy": "alice", "text": "wrong-bot"},
        )

        due_time = datetime(2026, 12, 29, 9, 0, tzinfo=timezone.utc)
        runtime = create_local_memory_refresh_runtime(db_path, scope="default", clock=lambda: due_time)
        runtime.set_runtime_active(True)

        # No qualifying approved entries => MUST fail and NEVER update last_refreshed_at
        res_empty = runtime.tick_once(now=due_time)
        assert len(res_empty) == 1
        assert res_empty[0].status == "failed"
        assert res_empty[0].receipt is not None
        assert res_empty[0].receipt.memory_refresh_status == "failed"
        assert res_empty[0].receipt.last_refreshed_at is None
        assert "no approved" in (res_empty[0].receipt.last_refresh_error or "").lower()

        # Now add ONE valid approved entry for strict-bot -> retry on next tick succeeds with ONLY that 1 entry!
        _insert_asset(
            store,
            team_id="default",
            asset_id="asset_valid",
            content={
                "id": "asset_valid",
                "kind": "memory",
                "botId": "strict-bot",
                "approved": True,
                "approvedBy": "alice",
                "title": "Approved Lesson",
                "text": "Verified safe memory entry",
            },
        )
        res_ok = runtime.tick_once(now=due_time + timedelta(minutes=1))
        assert len(res_ok) == 1
        assert res_ok[0].status == "refreshed"
        assert res_ok[0].receipt is not None
        assert res_ok[0].receipt.memory_refresh_status == "succeeded"
        assert res_ok[0].receipt.last_refreshed_at is not None
        assert res_ok[0].receipt.last_refresh_entry_count == 1
        assert res_ok[0].receipt.last_refresh_error is None

        assert isinstance(runtime.service, LocalApprovedMemoryRefreshService)
        snap = runtime.service.get_snapshot("strict-bot", "memory://default/strict-bot")
        assert snap is not None
        assert snap["entry_count"] == 1
        assert [e["id"] for e in snap["content"]["entries"]] == ["asset_valid"]

        # Explicit memory_ref pointing directly to an unapproved asset -> rejected_unapproved
        api.dispatch(
            "POST",
            "/api/v2/bots",
            {
                "bot_id": "bad-target-bot",
                "name": "Bad Target",
                "memory_ref": "asset_unverified",
                "memory_refresh_time": "08:00",
                "memory_refresh_timezone": "UTC",
            },
        )
        res_rej = [r for r in runtime.tick_once(now=due_time + timedelta(minutes=2)) if r.bot_id == "bad-target-bot"]
        assert len(res_rej) == 1
        assert res_rej[0].status == "rejected_unapproved"
        assert res_rej[0].receipt is not None
        assert res_rej[0].receipt.last_refreshed_at is None
        assert res_rej[0].receipt.memory_refresh_status == "failed"
    finally:
        store.close()


def test_write_failure_does_not_overwrite_last_refreshed_at_and_retries_cleanly(tmp_path):
    db_path = tmp_path / "retry.db"
    store = FowStore(db_path)
    try:
        _seed_approved_experience_for_bot(store, bot_id="retry-bot", actor="alice")
    finally:
        store.close()

    attempts = {"count": 0}
    day1 = datetime(2026, 12, 29, 10, 0, tzinfo=timezone.utc)
    day2 = datetime(2026, 12, 30, 10, 0, tzinfo=timezone.utc)
    current = {"now": day1}

    def flaky_writer(conn: sqlite3.Connection, record: dict) -> None:
        attempts["count"] += 1
        if attempts["count"] in (1, 3):
            raise RuntimeError("simulated sqlite disk I/O error")
        conn.execute(
            """
            INSERT INTO bot_memory_snapshot_history(
                refresh_key, storage_key, scope, bot_id, memory_ref,
                entry_count, content_digest, content_json, refreshed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                record["refresh_key"],
                record["storage_key"],
                record["scope"],
                record["bot_id"],
                record["memory_ref"],
                record["entry_count"],
                record["content_digest"],
                record["content_json"],
                record["refreshed_at"],
            ),
        )
        conn.execute(
            """
            INSERT INTO bot_memory_snapshots(
                storage_key, scope, bot_id, memory_ref, refresh_key,
                entry_count, content_digest, content_json, refreshed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(storage_key) DO UPDATE SET
                refresh_key=excluded.refresh_key,
                entry_count=excluded.entry_count,
                content_digest=excluded.content_digest,
                content_json=excluded.content_json,
                refreshed_at=excluded.refreshed_at
            """,
            (
                record["storage_key"],
                record["scope"],
                record["bot_id"],
                record["memory_ref"],
                record["refresh_key"],
                record["entry_count"],
                record["content_digest"],
                record["content_json"],
                record["refreshed_at"],
            ),
        )

    ledger = SQLiteRefreshLedger(db_path)
    service = LocalApprovedMemoryRefreshService(
        db_path, scope="default", clock=lambda: current["now"], snapshot_writer=flaky_writer
    )
    scheduler = MemoryRefreshScheduler(service, ledger, clock=lambda: current["now"], scope="default")
    bot = BotDefinition.from_dict(
        {
            "botId": "retry-bot",
            "version": 1,
            "name": "Retry Bot",
            "agent": "codex",
            "memoryRef": "memory://default/retry-bot",
            "memoryRefreshTime": "09:00",
            "memoryRefreshTimezone": "UTC",
        }
    )

    # Attempt 1 fails -> last_refreshed_at stays None
    r1 = scheduler.run_once(bot, day1, runtime_active=True)
    assert r1.status == "failed"
    assert r1.receipt is not None
    assert r1.receipt.last_refreshed_at is None
    assert "disk I/O error" in (r1.receipt.last_refresh_error or "")

    # Attempt 2 retries same day and succeeds!
    r2 = scheduler.run_once(bot, day1, runtime_active=True)
    assert r2.status == "refreshed"
    assert r2.receipt is not None
    assert r2.receipt.last_refreshed_at == day1.isoformat()
    assert r2.receipt.last_refresh_status if hasattr(r2.receipt, "last_refresh_status") else r2.receipt.memory_refresh_status == "succeeded"
    assert r2.receipt.last_refresh_error is None

    # Day 2 Attempt 3 fails -> last_refreshed_at MUST preserve day1 (never wiped or bumped to day2)
    current["now"] = day2
    r3 = scheduler.run_once(bot, day2, runtime_active=True)
    assert r3.status == "failed"
    assert r3.receipt is not None
    assert r3.receipt.memory_refresh_status == "failed"
    assert r3.receipt.last_refreshed_at == day1.isoformat()
    assert "disk I/O error" in (r3.receipt.last_refresh_error or "")


def test_concurrent_file_sqlite_ticks_dedupe_without_shared_connection(tmp_path):
    db_path = tmp_path / "concurrent.db"
    store = FowStore(db_path)
    try:
        _seed_approved_experience_for_bot(store, bot_id="race-bot", actor="alice")
        api = FowApi(store, actor="alice")
        api.dispatch(
            "POST",
            "/api/v2/bots",
            {
                "bot_id": "race-bot",
                "name": "Race Bot",
                "memory_ref": "memory://default/race-bot",
                "memory_refresh_time": "09:00",
                "memory_refresh_timezone": "UTC",
            },
        )
    finally:
        store.close()

    due = datetime(2026, 12, 29, 9, 5, tzinfo=timezone.utc)
    runtime = create_local_memory_refresh_runtime(db_path, scope="default", clock=lambda: due)
    runtime.set_runtime_active(True)
    assert runtime.ledger.uses_short_connections is True

    def run_tick(_):
        return runtime.tick_once(now=due)[0].status

    with ThreadPoolExecutor(max_workers=6) as pool:
        statuses = list(pool.map(run_tick, range(6)))

    assert statuses.count("refreshed") == 1
    assert statuses.count("skipped_duplicate") == 5


def test_manual_refresh_auth_403_and_preserves_daily_scheduled_dedupe(tmp_path):
    db_path = tmp_path / "manual_auth.db"
    store = FowStore(db_path)
    try:
        _seed_approved_experience_for_bot(store, bot_id="auth-bot", actor="alice")
        before_due = datetime(2026, 12, 29, 8, 0, tzinfo=timezone.utc)
        at_due = datetime(2026, 12, 29, 9, 30, tzinfo=timezone.utc)
        clock_box = {"now": before_due}
        runtime = create_local_memory_refresh_runtime(
            db_path, scope="default", clock=lambda: clock_box["now"]
        )
        runtime.set_runtime_active(True)

        api_owner = FowApi(store, actor="alice", memory_refresh_runtime=runtime)
        api_editor = FowApi(store, actor="bob", memory_refresh_runtime=runtime)
        api_outsider = FowApi(store, actor="mallory", memory_refresh_runtime=runtime)

        st, created = api_owner.dispatch(
            "POST",
            "/api/v2/bots",
            {
                "bot_id": "auth-bot",
                "name": "Auth Bot",
                "editors": ["bob"],
                "memory_ref": "memory://default/auth-bot",
                "memory_refresh_time": "09:30",
                "memory_refresh_timezone": "UTC",
            },
        )
        assert st == 201 and created["bot"]["memory_refresh_status"] == "scheduled"

        # Unauthorized outsider -> 403
        st_403, err_403 = api_outsider.dispatch("POST", "/api/v2/bots/auth-bot/memory/refresh", {})
        assert st_403 == 403
        assert "authorized" in err_403["error"]

        # Builtin bot -> 403; unknown bot -> 404; spoofed body -> 400
        assert api_owner.dispatch("POST", "/api/v2/bots/flex-initial/memory/refresh", {})[0] == 403
        assert api_owner.dispatch("POST", "/api/v2/bots/does-not-exist/memory/refresh", {})[0] == 404
        assert api_owner.dispatch("POST", "/api/v2/bots/auth-bot/memory/refresh", {"actor": "alice"})[0] == 400

        # Editor manual trigger BEFORE daily due time -> 200 succeeded
        st_ed, res_ed = api_editor.dispatch("POST", "/api/v2/bots/auth-bot/memory/refresh", {})
        assert st_ed == 200
        assert res_ed["ok"] is True
        assert res_ed["memory_refresh_status"] == "succeeded"
        assert res_ed["last_refreshed_at"] == before_due.isoformat()
        assert res_ed["last_refresh_entry_count"] == 1
        # Crucial: daily scheduled next_refresh_at is STILL today 09:30 (manual did NOT consume daily slot!)
        assert res_ed["next_refresh_at"] == "2026-12-29T09:30:00+00:00"

        # Owner manual trigger with explicit idempotency refresh_key -> 200, second replay idempotent
        st_own, res_own = api_owner.dispatch(
            "POST", "/api/v2/bots/auth-bot/memory/refresh", {"refresh_key": "req-1"}
        )
        assert st_own == 200 and res_own["ok"] is True
        st_rep, res_rep = api_owner.dispatch(
            "POST", "/api/v2/bots/auth-bot/memory/refresh", {"refresh_key": "req-1"}
        )
        assert st_rep == 200 and res_rep["idempotent"] is True

        # Now advance to daily scheduled due time (09:30 UTC) -> daily auto-tick MUST STILL run once!
        clock_box["now"] = at_due
        tick_res = runtime.tick_once(now=at_due)
        assert [r.status for r in tick_res] == ["refreshed"]
        assert tick_res[0].receipt is not None
        assert tick_res[0].receipt.next_refresh_at == "2026-12-30T09:30:00+00:00"
        assert runtime.tick_once(now=at_due)[0].status == "skipped_duplicate"
    finally:
        store.close()


def test_real_serve_http_background_tick_e2e_and_graceful_shutdown(tmp_path):
    db_path = tmp_path / "serve_e2e.db"
    store = FowStore(db_path)
    before_due = datetime(2026, 12, 29, 1, 20, tzinfo=timezone.utc)  # 09:20+08:00
    after_due = datetime(2026, 12, 29, 1, 35, tzinfo=timezone.utc)  # 09:35+08:00
    clock_lock = threading.Lock()
    clock_state = {"now": before_due}

    def controlled_clock() -> datetime:
        with clock_lock:
            return clock_state["now"]

    server = serve(
        store,
        port=0,
        memory_refresh_interval_seconds=0.02,
        memory_refresh_clock=controlled_clock,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        assert server.memory_refresh_runtime is not None
        assert server.memory_refresh_runtime.is_runtime_active is True

        _seed_approved_experience_for_bot(store, bot_id="e2e-bot", actor="local-user")

        st, created = _http_json(
            server,
            "POST",
            "/api/v2/bots",
            {
                "bot_id": "e2e-bot",
                "name": "E2E Daily Bot",
                "memory_ref": "memory://default/e2e-bot",
                "memory_refresh_time": "09:30",
                "memory_refresh_timezone": "Asia/Shanghai",
            },
        )
        assert st == 201
        assert created["bot"]["memory_refresh_enabled_runtime"] is True
        assert created["bot"]["memory_refresh_status"] == "scheduled"
        assert created["bot"]["last_refreshed_at"] is None
        assert created["bot"]["next_refresh_at"] == "2026-12-29T09:30:00+08:00"

        # Before due, GET /api/v2/bots and /api/v2/bots/activity agree
        st_list, bots_payload = _http_json(server, "GET", "/api/v2/bots")
        st_act, act_payload = _http_json(server, "GET", "/api/v2/bots/activity")
        assert st_list == 200 and st_act == 200
        bot_item = next(b for b in bots_payload["bots"] if b["bot_id"] == "e2e-bot")
        act_item = next(b for b in act_payload["bots"] if b["bot_id"] == "e2e-bot")
        assert bot_item["memory_refresh_status"] == act_item["memory_refresh_status"] == "scheduled"
        assert bot_item["last_refreshed_at"] is None
        assert act_item["memory_refresh_enabled_runtime"] is True

        # Advance controlled clock past due -> background tick thread fires automatically!
        with clock_lock:
            clock_state["now"] = after_due

        deadline = time.monotonic() + 5.0
        refreshed_bot = None
        while time.monotonic() < deadline:
            _, payload = _http_json(server, "GET", "/api/v2/bots")
            candidate = next(b for b in payload["bots"] if b["bot_id"] == "e2e-bot")
            if candidate["memory_refresh_status"] == "succeeded":
                refreshed_bot = candidate
                break
            time.sleep(0.02)

        assert refreshed_bot is not None, "background tick did not trigger memory refresh in time"
        assert refreshed_bot["memory_refresh_enabled_runtime"] is True
        assert refreshed_bot["last_refreshed_at"] == after_due.isoformat()
        assert refreshed_bot["next_refresh_at"] == "2026-12-30T09:30:00+08:00"
        assert refreshed_bot["last_refresh_error"] is None
        assert refreshed_bot["last_refresh_entry_count"] == 1

        # Activity endpoint returns identical real receipt
        _, act_after = _http_json(server, "GET", "/api/v2/bots/activity")
        act_bot = next(b for b in act_after["bots"] if b["bot_id"] == "e2e-bot")
        for key in (
            "memory_refresh_enabled_runtime",
            "memory_refresh_status",
            "last_refreshed_at",
            "next_refresh_at",
            "last_refresh_error",
            "last_refresh_entry_count",
        ):
            assert act_bot[key] == refreshed_bot[key]

        # Real snapshot persisted in SQLite on disk
        snap = server.memory_refresh_runtime.service.get_snapshot("e2e-bot", "memory://default/e2e-bot")
        assert snap is not None
        assert snap["entry_count"] == 1
        assert snap["refresh_key"] == "default:e2e-bot:2026-12-29"

        # Unauthorized actor on HTTP POST /memory/refresh -> 403
        server.api.actor = "intruder"
        st_unauth, _ = _http_json(server, "POST", "/api/v2/bots/e2e-bot/memory/refresh", {})
        assert st_unauth == 403

        # Restore owner -> manual trigger over HTTP -> 200
        server.api.actor = "local-user"
        st_man, man_res = _http_json(server, "POST", "/api/v2/bots/e2e-bot/memory/refresh", {})
        assert st_man == 200
        assert man_res["ok"] is True
        assert man_res["memory_refresh_status"] == "succeeded"
    finally:
        server.shutdown()
        thread.join(2)
        server.server_close()
        server.executor.close()
        store.close()

    # After shutdown/close, runtime is cleanly stopped and inactive
    assert server.memory_refresh_runtime.is_runtime_active is False


def test_desktop_team_forwards_team_bots_to_hub_and_never_starts_local_tick(tmp_path):
    calls: list[tuple[str, dict | None, str | None]] = []

    class FakeHubClient:
        def request(self, path, body=None, token=None, timeout=5):
            calls.append((path, body, token))
            if path == "/api/v2/bots":
                return {"bots": [{"bot_id": "hub-bot", "memory_refresh_status": "scheduled"}]}
            if path == "/api/v2/bots/activity":
                return {"bots": [{"bot_id": "hub-bot", "memory_refresh_status": "succeeded"}]}
            if path == "/api/v2/bots/hub-bot/memory/refresh":
                return {"ok": True, "memory_refresh_status": "succeeded"}
            return {"dingtalkConfigured": True}

    store = FowStore(tmp_path / "team_legacy.db")
    server = serve(store, port=0, remote=FakeHubClient())
    try:
        assert server.memory_refresh_runtime is None
        desktop = server.api
        assert isinstance(desktop, DesktopTeam)
        desktop.session = SimpleNamespace(
            client=FakeHubClient(),
            token="tok-1",
            me={"member": "m-editor", "team": "infra", "role": "reader"},
            stop=threading.Event(),
            expires=time.monotonic() + 300,
            api=SimpleNamespace(dispatch=lambda *a: (500, {"error": "should not hit local api"})),
            wake=SimpleNamespace(set=lambda: None),
            close=lambda: None,
        )
        assert desktop.dispatch("GET", "/api/v2/bots", None) == (
            200,
            {"bots": [{"bot_id": "hub-bot", "memory_refresh_status": "scheduled"}]},
        )
        assert desktop.dispatch("GET", "/api/v2/bots/activity", None) == (
            200,
            {"bots": [{"bot_id": "hub-bot", "memory_refresh_status": "succeeded"}]},
        )
        # Even a reader who may be an explicit Hub bot editor gets forwarded to Hub for auth!
        assert desktop.dispatch("POST", "/api/v2/bots/hub-bot/memory/refresh", {}) == (
            200,
            {"ok": True, "memory_refresh_status": "succeeded"},
        )
        assert [c[0] for c in calls] == [
            "/api/v2/bots",
            "/api/v2/bots/activity",
            "/api/v2/bots/hub-bot/memory/refresh",
        ]
    finally:
        server.server_close()
        server.executor.close()
        store.close()


def test_unavailable_service_never_claims_succeeded(tmp_path):
    db_path = tmp_path / "unavailable.db"
    rt = create_local_memory_refresh_runtime(db_path, scope="default", disable_service=True)
    rt.set_runtime_active(True)
    bot = BotDefinition.from_dict(
        {
            "botId": "no-svc-bot",
            "version": 1,
            "name": "No Service",
            "agent": "codex",
            "memoryRefreshTime": "09:00",
            "memoryRefreshTimezone": "UTC",
        }
    )
    now = datetime(2026, 12, 29, 10, 0, tzinfo=timezone.utc)
    res = rt.scheduler.run_once(bot, now, runtime_active=True)
    assert res.status == "unavailable"
    receipt = rt.status_for_bot(bot, now=now)
    assert receipt.memory_refresh_enabled_runtime is False
    assert receipt.memory_refresh_status == "unavailable"
    assert receipt.last_refreshed_at is None
    manual = rt.run_manual(bot, actor="alice", now=now)
    assert manual.status == "unavailable"
    assert rt.status_for_bot(bot, now=now).last_refreshed_at is None


def test_tick_once_skips_hub_bots_and_prewrite_rechecks_revoked_editor(tmp_path):
    db_path = tmp_path / "hub_skip_and_perm.db"
    store = FowStore(db_path)
    try:
        _seed_approved_experience_for_bot(store, bot_id="perm-bot", actor="alice")
        api = FowApi(store, actor="alice")
        api.dispatch(
            "POST",
            "/api/v2/bots",
            {
                "bot_id": "perm-bot",
                "name": "Perm Bot",
                "editors": ["bob"],
                "memory_ref": "memory://default/perm-bot",
                "memory_refresh_time": "09:00",
                "memory_refresh_timezone": "UTC",
            },
        )
        # Hub bot provided to runtime MUST be skipped completely by tick_once
        due = datetime(2026, 12, 29, 10, 0, tzinfo=timezone.utc)
        hub_bot = {
            "bot_id": "hub-only-bot",
            "version": 1,
            "name": "Hub Bot",
            "source": "hub",
            "corp": "ding-corp",
            "execution_mode": "agent",
            "memory_refresh_time": "09:00",
            "memory_refresh_timezone": "UTC",
        }
        rt = create_local_memory_refresh_runtime(
            db_path,
            scope="default",
            bot_provider=lambda: [hub_bot],
            clock=lambda: due,
        )
        rt.set_runtime_active(True)
        assert rt.tick_once(now=due) == []

        # Revoke bob's editor access in DB -> pre-write permission re-check blocks manual refresh
        with store.write():
            store._conn.execute(
                "UPDATE v2_bots SET editors='[]' WHERE team_id='default' AND bot_id='perm-bot'"
            )
        bot_def = BotDefinition.from_dict(
            {
                "botId": "perm-bot",
                "version": 1,
                "name": "Perm Bot",
                "agent": "codex",
                "memoryRef": "memory://default/perm-bot",
                "memoryRefreshTime": "09:00",
                "memoryRefreshTimezone": "UTC",
            }
        )
        revoked = rt.run_manual(bot_def, actor="bob", now=due)
        assert revoked.status == "failed"
        assert "not authorized" in (revoked.reason or "")
        assert rt.status_for_bot(bot_def, now=due).last_refreshed_at is None
    finally:
        store.close()


def test_slow_inflight_refresh_blocks_shutdown_cancels_write_and_allows_safe_retry_on_restart(
    tmp_path,
):
    """Regression for slow (>5s) in-flight refresh during server.shutdown()."""
    from concurrent.futures import wait as futures_wait

    db_path = tmp_path / "slow_shutdown.db"
    due = datetime(2026, 12, 29, 16, 5, tzinfo=timezone.utc)  # 2026-12-30 00:05+08:00
    entered, release = threading.Event(), threading.Event()

    store = FowStore(db_path)
    try:
        _seed_approved_experience_for_bot(store, bot_id="nightly", actor="local-user")
        api = FowApi(store, actor="local-user")
        st, _ = api.dispatch(
            "POST",
            "/api/v2/bots",
            {
                "bot_id": "nightly",
                "name": "Nightly",
                "memory_ref": "memory://default/nightly",
                "memory_refresh_time": "00:05",
                "memory_refresh_timezone": "Asia/Shanghai",
            },
        )
        assert st == 201
        api.executor.close()

        runtime = create_local_memory_refresh_runtime(
            db_path, scope="default", clock=lambda: due, interval_seconds=0.02
        )
        real_service = runtime.service
        assert isinstance(real_service, LocalApprovedMemoryRefreshService)

        def slow_service(request):
            entered.set()
            assert release.wait(12)
            return real_service(request)

        runtime.scheduler.refresh_service = slow_service

        server = serve(store, port=0, memory_refresh_runtime=runtime)
        http_thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        http_thread.start()
        try:
            assert entered.wait(4)
            worker = runtime._thread
            assert worker is not None and worker.is_alive()

            with ThreadPoolExecutor(max_workers=1) as pool:
                stopping = pool.submit(server.shutdown)
                try:
                    assert runtime._stop_event.wait(2)
                    # Hold for >5.0s (past old 5s timeout): shutdown MUST NOT return early,
                    # thread reference MUST stay intact, and runtime MUST NOT falsely claim inactive.
                    _, not_done = futures_wait([stopping], timeout=5.3)
                    assert stopping in not_done, "shutdown returned before in-flight worker exited"
                    assert worker.is_alive()
                    assert runtime._thread is worker
                    assert runtime.is_stopping is True
                    assert runtime.is_runtime_active is True
                finally:
                    release.set()
                stopping.result(timeout=4)

            http_thread.join(4)
            assert not http_thread.is_alive()
            assert not worker.is_alive()
            assert runtime._thread is None
            assert runtime.is_stopping is False
            assert runtime.is_runtime_active is False

            # Post-shutdown write barrier: no snapshot persisted and ledger NOT marked succeeded
            assert real_service.get_snapshot("nightly", "memory://default/nightly") is None
            assert (
                store._conn.execute("SELECT COUNT(*) FROM bot_memory_snapshot_history").fetchone()[
                    0
                ]
                == 0
            )
            state = runtime.ledger.get_state("default", "nightly")
            assert state is not None
            assert state["last_refresh_status"] == "failed"
            assert state["last_refreshed_at"] is None
            assert "cancelled" in (state["last_refresh_error"] or "").lower()
        finally:
            release.set()
            server.server_close()
            server.executor.close()
    finally:
        store.close()

    # Restart on same DB same day -> cancelled run retries cleanly and succeeds!
    restarted = create_local_memory_refresh_runtime(db_path, scope="default", clock=lambda: due)
    restarted.set_runtime_active(True)
    retried = restarted.tick_once(now=due)
    assert [r.status for r in retried] == ["refreshed"]
    assert isinstance(restarted.service, LocalApprovedMemoryRefreshService)
    snap = restarted.service.get_snapshot("nightly", "memory://default/nightly")
    assert snap is not None and snap["entry_count"] == 1
    state_after = restarted.ledger.get_state("default", "nightly")
    assert state_after is not None
    assert state_after["last_refresh_status"] == "succeeded"
    assert state_after["last_refreshed_at"] == due.isoformat()


def test_finite_timeout_stop_preserves_thread_ref_and_honest_stopping_state(tmp_path):
    """Finite-timeout stop() must keep _thread and honest state until worker actually exits."""
    db_path = tmp_path / "finite_stop.db"
    due = datetime(2026, 12, 29, 10, 0, tzinfo=timezone.utc)
    entered, release = threading.Event(), threading.Event()

    store = FowStore(db_path)
    try:
        _seed_approved_experience_for_bot(store, bot_id="finite-bot", actor="alice")
        api = FowApi(store, actor="alice")
        api.dispatch(
            "POST",
            "/api/v2/bots",
            {
                "bot_id": "finite-bot",
                "name": "Finite Bot",
                "memory_ref": "memory://default/finite-bot",
                "memory_refresh_time": "09:00",
                "memory_refresh_timezone": "UTC",
            },
        )
        api.executor.close()
    finally:
        store.close()

    runtime = create_local_memory_refresh_runtime(
        db_path, scope="default", clock=lambda: due, interval_seconds=0.02
    )
    real_service = runtime.service

    def blocked_service(request):
        entered.set()
        assert release.wait(10)
        return real_service(request)

    runtime.scheduler.refresh_service = blocked_service
    runtime.start()
    try:
        assert entered.wait(4)
        worker = runtime._thread
        assert worker is not None

        # Short finite timeout expires while worker is still blocked
        assert runtime.stop(timeout=0.05) is False
        assert worker.is_alive() is True
        assert runtime._thread is worker
        assert runtime.is_thread_alive is True
        assert runtime.is_stopping is True
        assert runtime.is_runtime_active is True

        # Must refuse duplicate start or dishonest inactive flag while worker is alive
        with pytest.raises(RuntimeError, match="still stopping"):
            runtime.start()
        with pytest.raises(RuntimeError, match="alive"):
            runtime.set_runtime_active(False)

        # Unblock worker -> repeated stop() still holds worker ref and completes cleanly
        release.set()
        assert runtime.stop(timeout=5.0) is True
        assert worker.is_alive() is False
        assert runtime._thread is None
        assert runtime.is_thread_alive is False
        assert runtime.is_stopping is False
        assert runtime.is_runtime_active is False

        assert isinstance(real_service, LocalApprovedMemoryRefreshService)
        assert real_service.get_snapshot("finite-bot", "memory://default/finite-bot") is None
        state = runtime.ledger.get_state("default", "finite-bot")
        assert state is not None and state["last_refresh_status"] == "failed"
        assert state["last_refreshed_at"] is None
    finally:
        release.set()
        runtime.stop(timeout=5.0)


def test_uncooperative_callback_cannot_mark_succeeded_after_stop(tmp_path):
    """Even if a custom service ignores request.is_cancelled(), ledger refuses succeeded."""
    db_path = tmp_path / "uncoop_stop.db"
    due = datetime(2026, 12, 29, 10, 0, tzinfo=timezone.utc)
    entered, release = threading.Event(), threading.Event()
    bot = BotDefinition.from_dict(
        {
            "botId": "uncoop-bot",
            "version": 1,
            "name": "Uncoop Bot",
            "agent": "codex",
            "memoryRefreshTime": "09:00",
            "memoryRefreshTimezone": "UTC",
        }
    )

    def uncooperative_service(request):
        entered.set()
        assert release.wait(10)
        return {"refreshed": True, "approved_only": True, "entry_count": 3}

    runtime = create_local_memory_refresh_runtime(
        db_path,
        scope="default",
        bot_provider=lambda: [bot],
        refresh_service=uncooperative_service,
        clock=lambda: due,
        interval_seconds=0.02,
    )
    runtime.start()
    try:
        assert entered.wait(4)
        assert runtime.stop(timeout=0.05) is False
        release.set()
        assert runtime.stop(timeout=5.0) is True
        state = runtime.ledger.get_state("default", "uncoop-bot")
        assert state is not None
        assert state["last_refresh_status"] == "failed"
        assert state["last_refreshed_at"] is None
        assert runtime.ledger.has_succeeded("default:uncoop-bot:2026-12-29") is False
    finally:
        release.set()
        runtime.stop(timeout=5.0)


@pytest.mark.parametrize(
    "hook_sql",
    [
        "INSERT INTO bot_memory_snapshot_history",
        "INSERT INTO bot_memory_snapshots",
    ],
    ids=["first-insert-history", "second-insert-snapshots"],
)
def test_trace_callback_inside_snapshot_transaction_rolls_back_atomically_on_shutdown(
    tmp_path, hook_sql
):
    """Shutdown during first or second INSERT must atomically roll back both tables."""
    from contextlib import contextmanager

    db_path = tmp_path / f"tx_cancel_{hook_sql.split()[-1]}.db"
    due = datetime(2026, 12, 29, 16, 5, tzinfo=timezone.utc)  # 2026-12-30 00:05+08:00
    entered, release = threading.Event(), threading.Event()

    store = FowStore(db_path)
    try:
        _seed_approved_experience_for_bot(store, bot_id="tx-bot", actor="local-user")
        api = FowApi(store, actor="local-user")
        st, _ = api.dispatch(
            "POST",
            "/api/v2/bots",
            {
                "bot_id": "tx-bot",
                "name": "TX Bot",
                "memory_ref": "memory://default/tx-bot",
                "memory_refresh_time": "00:05",
                "memory_refresh_timezone": "Asia/Shanghai",
            },
        )
        assert st == 201
        api.executor.close()

        rt = create_local_memory_refresh_runtime(
            db_path, scope="default", clock=lambda: due, interval_seconds=0.02
        )
        assert isinstance(rt.service, LocalApprovedMemoryRefreshService)
        orig_connect = rt.service._access.connect

        @contextmanager
        def hooked_connect(*args, **kwargs):
            with orig_connect(*args, **kwargs) as conn:
                if kwargs.get("write"):
                    def trace(sql):
                        if hook_sql in sql:
                            entered.set()
                            release.wait(12)

                    conn.set_trace_callback(trace)
                yield conn

        rt.service._access.connect = hooked_connect  # type: ignore[method-assign]

        server = serve(store, port=0, memory_refresh_runtime=rt)
        http_thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        http_thread.start()
        try:
            assert entered.wait(4)
            worker = rt._thread
            assert worker is not None and worker.is_alive()

            with ThreadPoolExecutor(max_workers=1) as pool:
                shutdown = pool.submit(server.shutdown)
                try:
                    # Must not deadlock with trace holding INSERT; _stop_event sets immediately
                    assert rt._stop_event.wait(3)
                    assert not shutdown.done() and worker.is_alive()
                finally:
                    release.set()
                shutdown.result(timeout=4)

            http_thread.join(4)
            assert not worker.is_alive()
            assert rt._thread is None
            assert rt.is_runtime_active is False

            with sqlite3.connect(db_path) as check_conn:
                hist_count = check_conn.execute(
                    "SELECT COUNT(*) FROM bot_memory_snapshot_history"
                ).fetchone()[0]
                snap_count = check_conn.execute(
                    "SELECT COUNT(*) FROM bot_memory_snapshots"
                ).fetchone()[0]
            assert hist_count == 0
            assert snap_count == 0

            state = rt.ledger.get_state("default", "tx-bot")
            assert state is not None
            assert state["last_refresh_status"] == "failed"
            assert state["last_refreshed_at"] is None
            assert "cancelled" in (state["last_refresh_error"] or "").lower()
            assert rt.ledger.has_succeeded("default:tx-bot:2026-12-30") is False
        finally:
            release.set()
            server.server_close()
            server.executor.close()
    finally:
        store.close()

    # Next startup on same day cleanly retries and commits 1 snapshot row
    restarted = create_local_memory_refresh_runtime(db_path, scope="default", clock=lambda: due)
    restarted.set_runtime_active(True)
    results = restarted.tick_once(now=due)
    assert [r.status for r in results] == ["refreshed"]
    assert isinstance(restarted.service, LocalApprovedMemoryRefreshService)
    snap = restarted.service.get_snapshot("tx-bot", "memory://default/tx-bot")
    assert snap is not None and snap["entry_count"] == 1
    assert restarted.ledger.has_succeeded("default:tx-bot:2026-12-30") is True
    assert restarted.tick_once(now=due)[0].status == "skipped_duplicate"
