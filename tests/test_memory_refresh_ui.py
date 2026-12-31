"""Memory auto-refresh runtime receipt & gated manual trigger UI verification.

Scope separation (pure frontend on 584ae2b, zero backend edits):
- Part A (Real `serve()` on 584ae2b): verifies backward-compatible honest
  un-wired/disabled rendering, zero trigger buttons when runtime capability is
  absent, and zero console/page errors across Light & Dark themes.
- Part B (Frontend Contract Mock Verification — explicitly NOT claimed as real
  backend E2E): intercepts `GET /api/v2/bots`, `GET /api/v2/bots/activity`, and
  `POST /api/v2/bots/{botId}/memory/refresh` in Playwright to verify all 6
  status values, receipt fields, strict capability+permission gating, POST ->
  server re-query behavior (never fabricating `last_refreshed_at`), and
  403/409/503 error handling in both Bot Detail Drawer and Bot Monitor.
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path

import pytest
from web_test_support import wait_for_local_server

from fow import FowStore
from fow.api.http import serve

STATIC_ROOT = Path(__file__).parents[1] / "fow/web"


def _set_theme_via_settings(page, mode: str) -> None:
    page.locator('.sidebar-bottom [data-view="settings"]').click()
    btn = page.locator(f'.appearance-settings [data-action="set-theme"][data-theme-mode="{mode}"]')
    btn.wait_for()
    btn.click()
    assert btn.get_attribute("aria-pressed") == "true"


def _launch_browser(playwright):
    channel = os.getenv("FOW_BROWSER_CHANNEL")
    if not channel and not Path(playwright.chromium.executable_path).exists():
        if not Path("C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe").exists():
            pytest.skip("Install Playwright Chromium or set FOW_BROWSER_CHANNEL")
        channel = "msedge"
    return playwright.chromium.launch(channel=channel, headless=True)


@pytest.fixture
def live_server(tmp_path, monkeypatch):
    for key in ("FOW_PALLAS_REPO", "FOW_LLOSCOPE_REPO", "FOW_FLEX_DOCS", "FOW_RUN_ROOT"):
        monkeypatch.setenv(key, str(tmp_path / key))
    store = FowStore(tmp_path / "memory_refresh_ui.db")
    server = serve(store, port=0, static_root=STATIC_ROOT)
    server.api.executor.providers.catalog = lambda: []
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        wait_for_local_server(server, thread=thread, name="memory refresh UI live server")
        yield server
    finally:
        server.shutdown()
        thread.join(2)
        server.server_close()
        server.executor.close()
        store.close()


def _base_bot(bot_id: str, name: str, **overrides) -> dict:
    doc = {
        "bot_id": bot_id,
        "version": 1,
        "latest_version": 1,
        "name": name,
        "description": f"{name} 描述",
        "domain": "PallasKernels",
        "tags": ["PallasKernels", "Agent"],
        "visibility": "team",
        "avatar": "avatar-04",
        "soul": f"{name} 灵魂契约",
        "memory_ref": f"memory://team/{bot_id}",
        "memory_refresh_time": None,
        "memory_refresh_timezone": None,
        "memory_refresh_enabled_runtime": False,
        "memory_refresh_status": "disabled",
        "last_refreshed_at": None,
        "next_refresh_at": None,
        "last_refresh_error": None,
        "last_refresh_entry_count": None,
        "skills": [],
        "constraints": {},
        "execution_mode": "agent",
        "runtime": {"agent": "codex", "agentSource": None, "model": "gpt-5.4", "reasoningEffort": "high"},
        "code_entrypoint": None,
        "callable_bots": [],
        "acceptance_gate": {"mode": "none", "auto_checks": []},
        "source": "custom",
        "created_by": "alice",
        "created_at": "2026-12-28T09:00:00+00:00",
        "can_edit": True,
        "editable": True,
        "runtime_stats": {"status": "idle", "active_run_count": 0, "invocation_count": 1},
    }
    doc.update(overrides)
    if "versions" not in doc:
        doc["versions"] = [dict(doc)]
    return doc


def _activity_for(bots: list[dict]) -> dict:
    items = []
    for b in bots:
        items.append(
            {
                "bot_id": b["bot_id"],
                "version": b["version"],
                "name": b["name"],
                "domain": b["domain"],
                "description": b.get("description"),
                "soul": b.get("soul"),
                "avatar": b.get("avatar"),
                "execution_mode": b["execution_mode"],
                "runtime": b.get("runtime"),
                "code_entrypoint": b.get("code_entrypoint"),
                "callable_bots": b.get("callable_bots", []),
                "memory_ref": b.get("memory_ref"),
                "memory_refresh_time": b.get("memory_refresh_time"),
                "memory_refresh_timezone": b.get("memory_refresh_timezone"),
                "memory_refresh_enabled_runtime": b.get("memory_refresh_enabled_runtime"),
                "memory_refresh_status": b.get("memory_refresh_status"),
                "last_refreshed_at": b.get("last_refreshed_at"),
                "next_refresh_at": b.get("next_refresh_at"),
                "last_refresh_error": b.get("last_refresh_error"),
                "last_refresh_entry_count": b.get("last_refresh_entry_count"),
                "created_by": b.get("created_by"),
                "created_at": b.get("created_at"),
                "can_edit": b.get("can_edit"),
                "editable": b.get("editable"),
                **({"can_refresh_memory": b["can_refresh_memory"]} if "can_refresh_memory" in b else {}),
                "source": b.get("source", "custom"),
                "status": "idle",
                "active_run_count": 0,
                "invocation_count": 1,
            }
        )
    return {
        "summary": {"total": len(items), "busy": 0, "waiting_acceptance": 0, "idle": len(items)},
        "bots": items,
        "delegations": [],
    }


# ---------------------------------------------------------------------------
# PART A — REAL `serve()` ON 584ae2b (unmodified backend)
# ---------------------------------------------------------------------------


def test_real_serve_memory_refresh_honest_unwired_and_no_trigger(live_server):
    pw = pytest.importorskip("playwright.sync_api")
    base = f"http://127.0.0.1:{live_server.server_port}"

    with pw.sync_playwright() as playwright:
        browser = _launch_browser(playwright)
        try:
            page = browser.new_page(viewport={"width": 1380, "height": 900})
            page.set_default_timeout(8000)
            page_errors: list[str] = []
            console_errors: list[str] = []
            refresh_post_urls: list[str] = []
            page.on("pageerror", lambda err: page_errors.append(str(err)))
            page.on(
                "console",
                lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
            )
            page.on(
                "request",
                lambda req: refresh_post_urls.append(req.url) if "/memory/refresh" in req.url else None,
            )

            page.goto(base + "/")
            page.locator('nav [data-view="bots"]').click()
            page.locator(".bots-list .bot-card").first.wait_for()

            # Unmodified 584ae2b has no runtime memory refresh flag => honest "未开启" & zero trigger buttons.
            assert page.locator("[data-bot-refresh-status]").inner_text().strip() == "未开启"
            assert page.locator("[data-bot-refresh-memory]").count() == 0

            # Also verify Monitor Center Bot overview in both Light & Dark themes.
            page.locator('nav [data-view="monitor"]').click()
            page.locator('[data-monitor-panel="bots"]').click()
            page.locator(".bm-bot-card").first.wait_for()
            assert page.locator("[data-bot-refresh-memory]").count() == 0
            assert page.locator("[data-bm-refresh-status]").first.inner_text().strip() == "未开启"

            _set_theme_via_settings(page, "dark")
            assert page.evaluate("document.documentElement.dataset.theme === 'dark'")
            page.locator('nav [data-view="monitor"]').click()
            page.locator('[data-monitor-panel="bots"]').click()
            page.locator(".bm-bot-card").first.wait_for()
            assert page.locator("[data-bot-refresh-memory]").count() == 0
            page.locator('nav [data-view="bots"]').click()
            page.locator(".bot-drawer").wait_for()
            assert page.locator("[data-bot-refresh-memory]").count() == 0

            _set_theme_via_settings(page, "light")
            assert page.evaluate("document.documentElement.dataset.theme !== 'dark'")
            assert not refresh_post_urls
            assert not page_errors, page_errors
            assert not console_errors, console_errors
        finally:
            browser.close()


# ---------------------------------------------------------------------------
# PART B — FRONTEND CONTRACT MOCK VERIFICATION (NOT real backend E2E)
# ---------------------------------------------------------------------------


def test_mocked_formal_contract_all_six_statuses_and_gating(live_server):
    """Verify all 6 memory refresh statuses & strict trigger gating via mocked API."""
    pw = pytest.importorskip("playwright.sync_api")
    base = f"http://127.0.0.1:{live_server.server_port}"

    bot_disabled = _base_bot(
        "bot-disabled",
        "未开启 Bot",
        memory_refresh_time=None,
        memory_refresh_timezone=None,
        memory_refresh_enabled_runtime=True,
        memory_refresh_status="disabled",
        can_refresh_memory=False,
    )
    bot_unavailable = _base_bot(
        "bot-unavailable",
        "未接通 Bot",
        memory_refresh_time="08:00",
        memory_refresh_timezone="Asia/Shanghai",
        memory_refresh_enabled_runtime=False,
        memory_refresh_status="unavailable",
        can_edit=True,
    )
    v1_hist = _base_bot(
        "bot-scheduled",
        "已调度 Bot",
        version=1,
        latest_version=2,
        memory_refresh_time="20:00",
        memory_refresh_timezone="Asia/Shanghai",
        memory_refresh_enabled_runtime=True,
        memory_refresh_status="scheduled",
        can_edit=False,
        editable=False,
    )
    bot_scheduled = _base_bot(
        "bot-scheduled",
        "已调度 Bot",
        version=2,
        latest_version=2,
        memory_refresh_time="21:30",
        memory_refresh_timezone="Asia/Shanghai",
        memory_refresh_enabled_runtime=True,
        memory_refresh_status="scheduled",
        last_refreshed_at="2026-12-28T21:30:00+08:00",
        next_refresh_at="2026-12-29T21:30:00+08:00",
        last_refresh_entry_count=7,
        can_edit=True,
    )
    bot_scheduled["versions"] = [v1_hist, dict(bot_scheduled)]

    bot_running = _base_bot(
        "bot-running",
        "刷新中 Bot",
        memory_refresh_time="22:00",
        memory_refresh_timezone="Asia/Shanghai",
        memory_refresh_enabled_runtime=True,
        memory_refresh_status="running",
        can_edit=False,
        can_refresh_memory=True,
    )
    bot_succeeded = _base_bot(
        "bot-succeeded",
        "刷新正常 Bot",
        memory_refresh_time="06:00",
        memory_refresh_timezone="Asia/Shanghai",
        memory_refresh_enabled_runtime=True,
        memory_refresh_status="succeeded",
        last_refreshed_at="2026-12-29T06:00:00+08:00",
        next_refresh_at="2026-12-30T06:00:00+08:00",
        last_refresh_entry_count=12,
        can_edit=False,
        editable=False,
        can_refresh_memory=False,
    )
    bot_failed = _base_bot(
        "bot-failed",
        "刷新失败 Bot",
        memory_refresh_time="23:00",
        memory_refresh_timezone="Asia/Shanghai",
        memory_refresh_enabled_runtime=True,
        memory_refresh_status="failed",
        last_refreshed_at="2026-12-27T23:00:00+08:00",
        next_refresh_at="2026-12-29T23:00:00+08:00",
        last_refresh_error="上游记忆仓库连接超时",
        editable=True,
    )
    bot_failed.pop("can_edit", None)
    bot_failed["versions"][0].pop("can_edit", None)

    bots = [bot_disabled, bot_unavailable, bot_scheduled, bot_running, bot_succeeded, bot_failed]

    with pw.sync_playwright() as playwright:
        browser = _launch_browser(playwright)
        try:
            page = browser.new_page(viewport={"width": 1380, "height": 900})
            page.set_default_timeout(8000)
            page_errors: list[str] = []
            console_errors: list[str] = []
            page.on("pageerror", lambda err: page_errors.append(str(err)))
            page.on(
                "console",
                lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
            )

            page.route(
                "**/api/v2/bots",
                lambda route: route.fulfill(
                    status=200,
                    content_type="application/json",
                    body=json.dumps({"bots": bots, "domains": ["PallasKernels"]}),
                ),
            )
            page.route(
                "**/api/v2/bots/activity",
                lambda route: route.fulfill(
                    status=200,
                    content_type="application/json",
                    body=json.dumps(_activity_for(bots)),
                ),
            )

            page.goto(base + "/")
            page.locator('nav [data-view="bots"]').click()
            page.locator(".bots-list .bot-card").first.wait_for()

            expectations = [
                ("bot-disabled", "disabled", ["未开启"], False),
                (
                    "bot-unavailable",
                    "unavailable",
                    ["每日 08:00 (Asia/Shanghai)", "刷新时间已保存，自动刷新未接通"],
                    False,
                ),
                (
                    "bot-scheduled",
                    "scheduled",
                    ["每日 21:30 (Asia/Shanghai)", "已接入调度", "下次刷新：", "上次成功：", "写入 7 条"],
                    True,
                ),
                ("bot-running", "running", ["每日 22:00 (Asia/Shanghai)", "正在刷新记忆…"], True),
                (
                    "bot-succeeded",
                    "succeeded",
                    ["每日 06:00 (Asia/Shanghai)", "自动刷新正常", "上次成功：", "写入 12 条", "下次刷新："],
                    False,
                ),
                (
                    "bot-failed",
                    "failed",
                    ["每日 23:00 (Asia/Shanghai)", "上次刷新失败", "上游记忆仓库连接超时", "上次成功：", "下次刷新："],
                    True,
                ),
            ]

            for bid, expected_state, expected_fragments, expect_trigger in expectations:
                page.locator(f'[data-bot-select="{bid}"]').click()
                status_el = page.locator("[data-bot-refresh-status]")
                text = status_el.inner_text().strip()
                assert status_el.get_attribute("data-refresh-state") == expected_state
                for frag in expected_fragments:
                    assert frag in text, f"{bid}: expected '{frag}' in '{text}'"
                assert "null" not in text.lower()
                assert "undefined" not in text.lower()
                trigger_count = page.locator(f'.bot-drawer [data-bot-refresh-memory="{bid}"]').count()
                assert trigger_count == (1 if expect_trigger else 0), f"{bid} trigger gating mismatch"

            # Historical version v1 of bot-scheduled must NEVER show trigger button.
            page.locator('[data-bot-select="bot-scheduled"]').click()
            assert page.locator('.bot-drawer [data-bot-refresh-memory="bot-scheduled"]').count() == 1
            page.locator("#bot-version-select").select_option("1")
            assert page.locator('.bot-drawer [data-bot-refresh-memory="bot-scheduled"]').count() == 0
            page.locator("#bot-version-select").select_option("2")
            assert page.locator('.bot-drawer [data-bot-refresh-memory="bot-scheduled"]').count() == 1

            # Verify identical rendering & gating in Monitor Center -> Bot 监控总览 (Light & Dark).
            page.locator('nav [data-view="monitor"]').click()
            page.locator('[data-monitor-panel="bots"]').click()
            page.locator(".bm-bot-card").first.wait_for()

            for theme_toggle in (False, True):
                if theme_toggle:
                    _set_theme_via_settings(page, "dark")
                    assert page.evaluate("document.documentElement.dataset.theme === 'dark'")
                    page.locator('nav [data-view="monitor"]').click()
                    page.locator('[data-monitor-panel="bots"]').click()
                    page.locator(".bm-bot-card").first.wait_for()
                for bid, expected_state, expected_fragments, expect_trigger in expectations:
                    el = page.locator(f'[data-bm-refresh-status="{bid}"]')
                    text = el.inner_text().strip()
                    assert el.get_attribute("data-refresh-state") == expected_state
                    for frag in expected_fragments:
                        assert frag in text, f"Monitor {bid}: expected '{frag}' in '{text}'"
                    assert "null" not in text.lower()
                    assert "undefined" not in text.lower()
                    btn_cnt = page.locator(f'#bm-card-{bid} [data-bot-refresh-memory="{bid}"]').count()
                    assert btn_cnt == (1 if expect_trigger else 0), f"Monitor {bid} trigger gating mismatch"

            assert not page_errors, page_errors
            assert not console_errors, console_errors
        finally:
            browser.close()


def test_mocked_formal_contract_manual_refresh_requery_and_errors(live_server):
    """Verify POST /memory/refresh -> server re-query (no optimistic timestamp) and 403/409/503 UI."""
    pw = pytest.importorskip("playwright.sync_api")
    base = f"http://127.0.0.1:{live_server.server_port}"

    bot_state = _base_bot(
        "bot-refreshable",
        "可手动刷新 Bot",
        memory_refresh_time="21:30",
        memory_refresh_timezone="Asia/Shanghai",
        memory_refresh_enabled_runtime=True,
        memory_refresh_status="scheduled",
        last_refreshed_at=None,
        next_refresh_at="2026-12-29T21:30:00+08:00",
        last_refresh_entry_count=None,
        can_edit=True,
        can_refresh_memory=True,
    )

    tracker: dict = {
        "bots": [bot_state],
        "events": [],
        "force_status": None,
        "refresh_count": 0,
    }

    def on_bots(route):
        tracker["events"].append("GET:/bots")
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps({"bots": tracker["bots"], "domains": ["PallasKernels"]}),
        )

    def on_activity(route):
        tracker["events"].append("GET:/bots/activity")
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(_activity_for(tracker["bots"])),
        )

    def on_refresh(route):
        tracker["events"].append("POST:/memory/refresh")
        if tracker["force_status"] == 403:
            route.fulfill(
                status=403,
                content_type="application/json",
                body=json.dumps({"error": "forbidden"}),
            )
            return
        if tracker["force_status"] == 409:
            route.fulfill(
                status=409,
                content_type="application/json",
                body=json.dumps({"error": "already running"}),
            )
            return
        if tracker["force_status"] == 503:
            route.fulfill(
                status=503,
                content_type="application/json",
                body=json.dumps({"error": "unavailable"}),
            )
            return

        tracker["refresh_count"] += 1
        entries = 19 if tracker["refresh_count"] == 1 else 24
        # Update authoritative server state that will be returned by the subsequent GETs.
        updated = dict(
            tracker["bots"][0],
            memory_refresh_status="succeeded",
            last_refreshed_at="2026-12-29T16:45:00+08:00",
            next_refresh_at="2026-12-30T21:30:00+08:00",
            last_refresh_error=None,
            last_refresh_entry_count=entries,
        )
        updated["versions"] = [dict(updated)]
        tracker["bots"][0] = updated
        # Deliberately include a bogus timestamp in the POST body to prove UI ignores it
        # and renders strictly from the re-queried GET /api/v2/bots & /activity receipt.
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(
                {
                    "ok": True,
                    "last_refreshed_at": "1999-01-01T00:00:00+00:00",
                    "last_refresh_entry_count": 999,
                }
            ),
        )

    with pw.sync_playwright() as playwright:
        browser = _launch_browser(playwright)
        try:
            page = browser.new_page(viewport={"width": 1380, "height": 900})
            page.set_default_timeout(8000)
            page_errors: list[str] = []
            console_errors: list[str] = []
            page.on("pageerror", lambda err: page_errors.append(str(err)))
            page.on(
                "console",
                lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
            )

            page.route("**/api/v2/bots", on_bots)
            page.route("**/api/v2/bots/activity", on_activity)
            page.route("**/api/v2/bots/*/memory/refresh", on_refresh)

            page.goto(base + "/")
            page.locator('nav [data-view="bots"]').click()
            page.locator('.bot-drawer [data-bot-refresh-memory="bot-refreshable"]').wait_for()
            assert "已接入调度" in page.locator("[data-bot-refresh-status]").inner_text()

            # 1. Trigger manual refresh from Bot Detail Drawer -> POST -> re-query GETs.
            tracker["events"].clear()
            page.locator('.bot-drawer [data-bot-refresh-memory="bot-refreshable"]').click()
            page.wait_for_function(
                """() => {
                  const el = document.querySelector('[data-bot-refresh-status]');
                  return el && el.getAttribute('data-refresh-state') === 'succeeded';
                }"""
            )
            assert tracker["events"][0] == "POST:/memory/refresh"
            assert "GET:/bots" in tracker["events"][1:]
            assert "GET:/bots/activity" in tracker["events"][1:]
            detail_text = page.locator("[data-bot-refresh-status]").inner_text()
            assert "自动刷新正常" in detail_text
            assert "写入 19 条" in detail_text
            assert "2026" in detail_text
            assert "1999" not in detail_text
            assert "999" not in detail_text

            # 2. Verify 403, 409, and 503 error messages without corrupting server receipt.
            for status_code, expected_msg in (
                (403, "无权限触发记忆刷新"),
                (409, "记忆正在刷新中，请稍候"),
                (503, "自动刷新服务暂不可用"),
            ):
                tracker["force_status"] = status_code
                page.locator('.bot-drawer [data-bot-refresh-memory="bot-refreshable"]').click()
                page.locator("#error").wait_for(state="visible")
                assert expected_msg in page.locator("#error").inner_text()
                # Existing persisted receipt must remain intact.
                assert "写入 19 条" in page.locator("[data-bot-refresh-status]").inner_text()

            # 3. Trigger manual refresh from Monitor Center card in Dark theme.
            tracker["force_status"] = None
            _set_theme_via_settings(page, "dark")
            assert page.evaluate("document.documentElement.dataset.theme === 'dark'")
            page.locator('nav [data-view="monitor"]').click()
            page.locator('[data-monitor-panel="bots"]').click()
            page.locator('#bm-card-bot-refreshable [data-bot-refresh-memory="bot-refreshable"]').wait_for()

            tracker["events"].clear()
            page.locator('#bm-card-bot-refreshable [data-bot-refresh-memory="bot-refreshable"]').click()
            page.wait_for_function(
                """() => {
                  const el = document.querySelector('[data-bm-refresh-status="bot-refreshable"]');
                  return el && el.textContent.includes('写入 24 条');
                }"""
            )
            assert tracker["events"][0] == "POST:/memory/refresh"
            assert "GET:/bots" in tracker["events"][1:]
            assert "GET:/bots/activity" in tracker["events"][1:]
            mon_text = page.locator('[data-bm-refresh-status="bot-refreshable"]').inner_text()
            assert "自动刷新正常" in mon_text
            assert "写入 24 条" in mon_text
            assert "1999" not in mon_text

            assert not page_errors, page_errors
            js_console_errors = [
                msg for msg in console_errors if "Failed to load resource" not in msg
            ]
            assert not js_console_errors, js_console_errors
        finally:
            browser.close()
