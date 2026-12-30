"""Bot Library avatars, explicit fallback, and formal edit UI verification.

Scope separation (Option 1 — pure frontend on df89e6b, zero backend write changes):
- Real `serve()` tests verify static `/avatars/avatar-01..20.svg` HTTP serving,
  Bot Library list/detail avatar parity with Monitor Center, 404 broken-image
  explicit fallback (`[data-avatar-fallback="true"]`), and read-only lock when
  `df89e6b` lacks formal server edit capability/permission.
- Mocked formal API contract tests verify the frontend Edit UI against mocked
  `GET /api/v2/bots` and `POST /api/v2/bots/{botId}/versions` responses; these
  are explicitly frontend contract tests and NOT claimed as real backend E2E.
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from urllib.request import urlopen

import pytest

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
    store = FowStore(tmp_path / "bots_ui.db")
    server = serve(store, port=0, static_root=STATIC_ROOT)
    server.api.executor.providers.catalog = lambda: []
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        thread.join(2)
        server.server_close()
        server.executor.close()
        store.close()


# ---------------------------------------------------------------------------
# PART A — REAL `serve()` HTTP & PLAYWRIGHT VERIFICATION (unmodified df89e6b)
# ---------------------------------------------------------------------------


def test_real_serve_static_avatars_http(live_server):
    base = f"http://127.0.0.1:{live_server.server_port}"
    for idx in range(1, 21):
        avatar_id = f"avatar-{idx:02d}"
        with urlopen(f"{base}/avatars/{avatar_id}.svg", timeout=5) as resp:
            assert resp.status == 200
            assert "image/svg+xml" in resp.headers.get("Content-Type", "")
            body = resp.read().decode("utf-8")
            assert "<svg" in body


def test_real_serve_bot_avatars_match_monitor_center_and_readonly_lock(live_server):
    pw = pytest.importorskip("playwright.sync_api")
    base = f"http://127.0.0.1:{live_server.server_port}"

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

            page.goto(base + "/")
            page.locator('nav [data-view="bots"]').click()
            page.locator(".bots-list .bot-card").first.wait_for()

            # 1. Verify Bot Library list cards & detail drawer render real SVG <img> avatars.
            page.wait_for_function(
                """() => {
                  const imgs = [...document.querySelectorAll('.bots-list .bot-avatar img, .bot-drawer .bot-avatar img')];
                  return imgs.length > 0 && imgs.every(img => img.complete && img.naturalWidth > 0);
                }"""
            )
            lib_avatar_map = page.evaluate(
                """() => {
                  const out = {};
                  for (const card of document.querySelectorAll('.bots-list .bot-card')) {
                    const bid = card.dataset.botSelect;
                    const wrap = card.querySelector('.bot-avatar');
                    const img = wrap?.querySelector('img');
                    out[bid] = {
                      avatarId: wrap?.dataset.avatarId || null,
                      src: img?.getAttribute('src') || null,
                      ok: Boolean(img && img.complete && img.naturalWidth > 0),
                      fallbackHidden: Boolean(wrap?.querySelector('[data-avatar-fallback="true"]')?.hidden),
                    };
                  }
                  return out;
                }"""
            )
            assert lib_avatar_map
            for bid, info in lib_avatar_map.items():
                assert info["ok"], f"{bid} list avatar failed to load: {info}"
                assert info["src"] == f"/avatars/{info['avatarId']}.svg"
                assert info["fallbackHidden"] is True

            # Detail drawer matches selected card avatar and shows builtin read-only state.
            first_bid = next(iter(lib_avatar_map))
            drawer_avatar = page.evaluate(
                """() => {
                  const wrap = document.querySelector('.bot-drawer .bot-drawer-avatar');
                  const img = wrap?.querySelector('img');
                  return {
                    avatarId: wrap?.dataset.avatarId || null,
                    src: img?.getAttribute('src') || null,
                    ok: Boolean(img && img.complete && img.naturalWidth > 0),
                  };
                }"""
            )
            assert drawer_avatar["ok"] is True
            assert drawer_avatar["avatarId"] == lib_avatar_map[first_bid]["avatarId"]
            assert drawer_avatar["src"] == lib_avatar_map[first_bid]["src"]
            assert page.locator(".bot-drawer [data-bot-edit]").count() == 0
            assert page.locator('.bot-drawer [data-bot-edit-disabled="builtin"]').is_visible()
            assert page.locator("[data-bot-creator]").inner_text().strip() == "系统内置"
            assert "null" not in page.locator(".bot-drawer").inner_text().lower()

            # 2. Verify Create Bot modal compact 20-avatar popover & 3-tab flow.
            page.locator('[data-action="new-bot"]').click()
            page.locator("#create-bot-form").wait_for()
            assert page.locator("#bot-avatar-picker").is_hidden()
            page.locator("#bot-avatar-trigger").click()
            page.locator("#bot-avatar-picker").wait_for(state="visible")
            assert page.locator("#bot-avatar-picker .avatar-tile[data-avatar-pick^='avatar-']").count() == 20
            assert page.locator("#bot-avatar-picker .bot-avatar-auto-btn").count() == 1
            page.wait_for_function(
                """() => {
                  const imgs = [...document.querySelectorAll('#bot-avatar-picker .bot-avatar img')];
                  return imgs.length === 20 && imgs.every(img => img.complete && img.naturalWidth > 0);
                }"""
            )
            page.locator('#bot-avatar-picker [data-avatar-pick="avatar-07"]').click()
            assert page.locator("#bot-avatar-picker").is_hidden()
            page.locator('#create-bot-form input[name="name"]').fill("本地验收只读检查 Bot")
            page.locator('#create-bot-form [data-soul-mode="free"]').click()
            page.locator('#create-bot-form textarea[name="soul"]').fill("检查未开放编辑接口时的只读锁定。")
            page.locator('#create-bot-form [data-bot-tab="cognitive"]').click()
            page.locator("#bot-advanced-details > summary").click()
            page.locator('#create-bot-form input[name="bot_id"]').fill("local-ro-check")
            page.locator('[data-action="submit-new-bot"]').click()
            page.locator('#create-bot-form').wait_for(state="hidden")

            # Custom bot created locally now exposes authoritative owner/can_edit from FowApi.
            assert page.locator(".bot-drawer h2").inner_text().strip() == "本地验收只读检查 Bot"
            assert page.locator('.bot-drawer [data-bot-edit="local-ro-check"]').is_visible()
            assert page.locator("[data-bot-creator]").inner_text().strip() == "local-user"

            # Reload page and verify created Bot + avatar persist across reopen.
            page.reload()
            page.locator('nav [data-view="bots"]').click()
            page.locator('[data-bot-select="local-ro-check"]').click()
            assert page.locator(".bot-drawer .bot-drawer-avatar").get_attribute("data-avatar-id") == "avatar-07"
            assert page.locator('.bot-drawer [data-bot-edit="local-ro-check"]').is_visible()

            # 3. Verify Monitor Center uses the exact same avatar IDs for the exact same Bots.
            page.locator('nav [data-view="monitor"]').click()
            page.locator('[data-monitor-panel="bots"]').click()
            page.locator(".bm-bot-card").first.wait_for()
            page.wait_for_function(
                """() => {
                  const imgs = [...document.querySelectorAll('.bm-bot-card .bot-avatar img')];
                  return imgs.length > 0 && imgs.every(img => img.complete && img.naturalWidth > 0);
                }"""
            )
            monitor_avatar_map = page.evaluate(
                """() => {
                  const out = {};
                  for (const card of document.querySelectorAll('.bm-bot-card')) {
                    const bid = card.dataset.bmCard;
                    const wrap = card.querySelector('.bm-card-avatar');
                    const img = wrap?.querySelector('img');
                    out[bid] = {
                      avatarId: wrap?.dataset.avatarId || null,
                      src: img?.getAttribute('src') || null,
                      ok: Boolean(img && img.complete && img.naturalWidth > 0),
                    };
                  }
                  return out;
                }"""
            )
            for bid, lib_info in lib_avatar_map.items():
                assert bid in monitor_avatar_map
                assert monitor_avatar_map[bid]["ok"] is True
                assert monitor_avatar_map[bid]["avatarId"] == lib_info["avatarId"]
                assert monitor_avatar_map[bid]["src"] == lib_info["src"]

            # 4. Toggle Dark & Light themes via Settings and verify zero console/page errors.
            _set_theme_via_settings(page, "dark")
            assert page.evaluate("document.documentElement.dataset.theme === 'dark'")
            page.locator('nav [data-view="bots"]').click()
            page.locator(".bot-drawer .bot-drawer-avatar img").wait_for()
            _set_theme_via_settings(page, "light")
            assert page.evaluate("document.documentElement.dataset.theme !== 'dark'")

            assert not page_errors, page_errors
            assert not console_errors, console_errors
        finally:
            browser.close()


def test_real_serve_avatar_load_failure_explicit_fallback(live_server):
    pw = pytest.importorskip("playwright.sync_api")
    base = f"http://127.0.0.1:{live_server.server_port}"

    with pw.sync_playwright() as playwright:
        browser = _launch_browser(playwright)
        try:
            page = browser.new_page(viewport={"width": 1380, "height": 900})
            page.set_default_timeout(8000)
            page_errors: list[str] = []
            page.on("pageerror", lambda err: page_errors.append(str(err)))

            # Intercept all avatar SVG requests with 404 to force load failure.
            page.route("**/avatars/*.svg", lambda route: route.fulfill(status=404, body="missing"))

            page.goto(base + "/")
            page.locator('nav [data-view="bots"]').click()
            page.locator(".bots-list .bot-card").first.wait_for()

            page.wait_for_function(
                """() => {
                  const wraps = [...document.querySelectorAll('.bots-list .bot-avatar, .bot-drawer .bot-avatar')];
                  return wraps.length > 0 && wraps.every(w => {
                    const img = w.querySelector('img');
                    const fb = w.querySelector('[data-avatar-fallback="true"]');
                    return w.classList.contains('is-fallback') && img?.hidden === true && fb && fb.hidden === false;
                  });
                }"""
            )

            # Verify broken img is hidden and explicit fallback badge is visibly rendered.
            fb_stats = page.evaluate(
                """() => {
                  const wraps = [...document.querySelectorAll('.bots-list .bot-avatar, .bot-drawer .bot-avatar')];
                  return wraps.map(w => {
                    const img = w.querySelector('img');
                    const fb = w.querySelector('[data-avatar-fallback="true"]');
                    const rect = fb.getBoundingClientRect();
                    return {
                      imgHidden: img.hidden && getComputedStyle(img).display === 'none',
                      fbVisible: !fb.hidden && rect.width > 0 && rect.height > 0,
                      text: fb.textContent.trim(),
                      aria: fb.getAttribute('aria-label') || '',
                    };
                  });
                }"""
            )
            assert len(fb_stats) >= 2
            for st in fb_stats:
                assert st["imgHidden"] is True
                assert st["fbVisible"] is True
                assert st["text"] != ""
                assert st["aria"] != ""

            # Also verify Monitor Center inherits the exact same explicit fallback in Dark mode.
            _set_theme_via_settings(page, "dark")
            page.locator('nav [data-view="monitor"]').click()
            page.locator('[data-monitor-panel="bots"]').click()
            page.locator(".bm-bot-card").first.wait_for()
            page.wait_for_function(
                """() => {
                  const wraps = [...document.querySelectorAll('.bm-bot-card .bot-avatar')];
                  return wraps.length > 0 && wraps.every(w => {
                    const img = w.querySelector('img');
                    const fb = w.querySelector('[data-avatar-fallback="true"]');
                    return w.classList.contains('is-fallback') && img?.hidden === true && fb && fb.hidden === false;
                  });
                }"""
            )

            assert not page_errors, page_errors
        finally:
            browser.close()


# ---------------------------------------------------------------------------
# PART B — FRONTEND CONTRACT MOCK VERIFICATION (NOT real backend E2E)
# ---------------------------------------------------------------------------


def test_mocked_formal_api_bot_edit_flow_versions_permissions_and_conflicts(live_server):
    """Verify frontend Edit UI against mocked formal authenticated API responses.

    NOTE: This test mocks `/api/v2/bots` and `/api/v2/bots/{botId}/versions` in
    Playwright because `df89e6b` does not yet include the formal backend Bot
    version-write endpoints.
    """
    pw = pytest.importorskip("playwright.sync_api")
    base = f"http://127.0.0.1:{live_server.server_port}"

    bot_v1 = {
        "bot_id": "self-roofline-bot",
        "version": 1,
        "latest_version": 1,
        "name": "自建 Roofline Bot",
        "description": "初版描述",
        "domain": "PallasKernels",
        "tags": ["PallasKernels", "Agent"],
        "visibility": "team",
        "avatar": "avatar-03",
        "soul": "初版灵魂：关注 HBM 带宽瓶颈。",
        "memory_ref": "memory://pallas/v1",
        "memory_refresh_time": None,
        "memory_refresh_timezone": None,
        "memory_refresh_status": None,
        "last_refreshed_at": None,
        "skills": [{"filename": "roofline.md", "version": 1, "text": "初版技能内容"}],
        "constraints": {"maxHeads": 16},
        "execution_mode": "agent",
        "runtime": {"agent": "codex", "agentSource": None, "model": "gpt-5.4", "reasoningEffort": "high"},
        "code_entrypoint": None,
        "callable_bots": ["teammate-readonly-bot"],
        "acceptance_gate": {"mode": "after_finish", "auto_checks": ["precision"]},
        "source": "custom",
        "created_by": "alice",
        "created_at": "2026-12-28T10:00:00+00:00",
        "can_edit": True,
        "editable": True,
        "runtime_stats": {"status": "idle", "active_run_count": 0, "invocation_count": 2},
    }
    bot_v1["versions"] = [dict(bot_v1)]

    teammate_bot = {
        "bot_id": "teammate-readonly-bot",
        "version": 1,
        "latest_version": 1,
        "name": "队友只读 Bot",
        "description": "其他成员创建",
        "domain": "通用",
        "tags": ["通用"],
        "visibility": "team",
        "avatar": "avatar-11",
        "soul": "由 bob 维护，alice 不可编辑。",
        "memory_ref": None,
        "memory_refresh_time": None,
        "memory_refresh_timezone": None,
        "skills": [],
        "constraints": {},
        "execution_mode": "code_only",
        "runtime": None,
        "code_entrypoint": "fow.packed.metrics:evaluate_roofline",
        "callable_bots": [],
        "acceptance_gate": {"mode": "none", "auto_checks": []},
        "source": "custom",
        "created_by": "bob",
        "created_at": "2026-12-27T09:00:00+00:00",
        "can_edit": False,
        "editable": False,
        "runtime_stats": {"status": "idle", "active_run_count": 0, "invocation_count": 0},
    }
    teammate_bot["versions"] = [dict(teammate_bot)]

    unsupported_bot = {
        "bot_id": "legacy-unsupported-bot",
        "version": 1,
        "latest_version": 1,
        "name": "旧服务端只读 Bot",
        "description": "缺少编辑能力声明",
        "domain": "通用",
        "tags": ["通用"],
        "visibility": "team",
        "avatar": "avatar-08",
        "soul": "服务端未返回 can_edit 与 created_by。",
        "memory_ref": None,
        "memory_refresh_time": None,
        "memory_refresh_timezone": None,
        "skills": [],
        "constraints": {},
        "execution_mode": "agent",
        "runtime": {"agent": "codex", "agentSource": None, "model": None, "reasoningEffort": None},
        "code_entrypoint": None,
        "callable_bots": [],
        "acceptance_gate": {"mode": "none", "auto_checks": []},
        "source": "custom",
        "runtime_stats": {"status": "idle", "active_run_count": 0, "invocation_count": 0},
    }
    unsupported_bot["versions"] = [dict(unsupported_bot)]

    state: dict = {
        "bots": [bot_v1, teammate_bot, unsupported_bot],
        "post_bots_calls": 0,
        "version_requests": [],
        "force_status": None,
    }

    def handle_bots_route(route):
        req = route.request
        if req.method == "GET":
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps({"bots": state["bots"], "domains": ["PallasKernels", "通用"]}),
            )
            return
        if req.method == "POST":
            state["post_bots_calls"] += 1
            route.fulfill(
                status=500,
                content_type="application/json",
                body=json.dumps({"error": "Edit must never fall back to POST /api/v2/bots"}),
            )
            return
        route.continue_()

    def handle_bot_versions_route(route):
        req = route.request
        payload = json.loads(req.post_data or "{}")
        state["version_requests"].append({"url": req.url, "method": req.method, "payload": payload})
        if state["force_status"] == 409:
            route.fulfill(
                status=409,
                content_type="application/json",
                body=json.dumps({"error": "bot base version is stale"}),
            )
            return
        if state["force_status"] == 403:
            route.fulfill(
                status=403,
                content_type="application/json",
                body=json.dumps({"error": "bot is not editable by this account"}),
            )
            return

        current = state["bots"][0]
        v1_hist = dict(current["versions"][0], can_edit=False, editable=False)
        v2 = {
            **current,
            "version": 2,
            "latest_version": 2,
            "name": payload["name"],
            "description": payload.get("description", ""),
            "domain": payload.get("domain", current["domain"]),
            "visibility": payload.get("visibility", current["visibility"]),
            "avatar": payload.get("avatar"),
            "soul": payload.get("soul", ""),
            "memory_ref": payload.get("memory_ref"),
            "memory_refresh_time": payload.get("memory_refresh_time"),
            "memory_refresh_timezone": payload.get("memory_refresh_timezone"),
            "memory_refresh_status": None,
            "last_refreshed_at": None,
            "skills": payload.get("skills", []),
            "constraints": payload.get("constraints", {}),
            "execution_mode": payload.get("execution_mode", "agent"),
            "runtime": payload.get("runtime"),
            "code_entrypoint": payload.get("code_entrypoint"),
            "callable_bots": payload.get("callable_bots", []),
            "acceptance_gate": payload.get("acceptance_gate", {"mode": "none", "auto_checks": []}),
            "created_by": "alice",
            "created_at": "2026-12-29T12:30:00+00:00",
            "can_edit": True,
            "editable": True,
        }
        v2_snap = dict(v2)
        v2["versions"] = [v1_hist, v2_snap]
        state["bots"][0] = v2
        route.fulfill(
            status=201,
            content_type="application/json",
            body=json.dumps({"bot": v2}),
        )

    def handle_activity_route(route):
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(
                {
                    "summary": {"total": len(state["bots"]), "busy": 0, "waiting_acceptance": 0, "idle": len(state["bots"])},
                    "bots": [
                        {
                            "bot_id": b["bot_id"],
                            "version": b["version"],
                            "name": b["name"],
                            "domain": b["domain"],
                            "avatar": b["avatar"],
                            "execution_mode": b["execution_mode"],
                            "status": "idle",
                            "active_run_count": 0,
                            "invocation_count": 0,
                            "created_by": b.get("created_by"),
                            "can_edit": b.get("can_edit"),
                            "editable": b.get("editable"),
                        }
                        for b in state["bots"]
                    ],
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

            page.route("**/api/v2/bots", handle_bots_route)
            page.route("**/api/v2/bots/activity", handle_activity_route)
            page.route("**/api/v2/bots/*/versions", handle_bot_versions_route)

            page.goto(base + "/")
            page.locator('nav [data-view="bots"]').click()
            page.locator(".bots-list .bot-card").first.wait_for()

            # 1. Teammate bot (can_edit: false) & legacy bot (no can_edit) stay strictly read-only.
            page.locator('[data-bot-select="legacy-unsupported-bot"]').click()
            assert page.locator(".bot-drawer [data-bot-edit]").count() == 0
            assert page.locator('.bot-drawer [data-bot-edit-disabled="unsupported"]').is_visible()
            assert "只读" in page.locator('[data-bot-readonly-hint="unsupported"]').inner_text()
            assert page.locator("[data-bot-creator]").inner_text().strip() == "未知"

            page.locator('[data-bot-select="teammate-readonly-bot"]').click()
            assert page.locator(".bot-drawer [data-bot-edit]").count() == 0
            assert page.locator('.bot-drawer [data-bot-edit-disabled="forbidden"]').is_visible()
            assert page.locator("[data-bot-creator]").inner_text().strip() == "bob"

            # 2. Self-created bot (can_edit: true) shows enabled Edit button and "未开启" refresh.
            page.locator('[data-bot-select="self-roofline-bot"]').click()
            assert page.locator('[data-bot-edit="self-roofline-bot"]').is_visible()
            assert page.locator("[data-bot-refresh-status]").inner_text().strip() == "未开启"
            assert page.locator("[data-bot-creator]").inner_text().strip() == "alice"

            # 3. Open Edit modal, update Avatar (via popover), Soul (Tab 1), Skills (Tab 2), Memory & Constraints (Tab 3).
            page.locator('[data-bot-edit="self-roofline-bot"]').click()
            page.locator("#bot-editor-form").wait_for()

            assert page.locator("#bot-avatar-picker").is_hidden()
            page.locator("#bot-avatar-trigger").click()
            page.locator("#bot-avatar-picker").wait_for(state="visible")
            assert page.locator("#bot-avatar-picker .avatar-tile[data-avatar-pick^='avatar-']").count() == 20
            assert page.locator("#bot-avatar-picker .bot-avatar-auto-btn").count() == 1
            page.locator('#bot-avatar-picker [data-avatar-pick="avatar-15"]').click()
            assert page.locator("#bot-avatar-picker").is_hidden()
            page.locator('#bot-editor-form textarea[name="soul"]').fill("二版灵魂：联合分析 MXU 与 HBM 利用率。")

            # Switch to Tab 2 (运行与能力): edit existing skill, add a new skill, add & remove a temporary skill.
            page.locator('#bot-editor-form [data-bot-tab="runtime"]').click()
            page.locator('[data-skill-row]').first.locator('[data-skill-field="text"]').fill("更新后的 Roofline 技能正文")
            page.locator('[data-action="add-bot-skill"]').click()
            page.locator('[data-skill-row]').nth(1).locator('[data-skill-field="filename"]').fill("xplane.md")
            page.locator('[data-skill-row]').nth(1).locator('[data-skill-field="text"]').fill("新增 XPlane 诊断技能")
            page.locator('[data-action="add-bot-skill"]').click()
            page.locator('[data-skill-row]').nth(2).locator('[data-remove-skill]').click()
            assert page.locator('[data-skill-row]').count() == 2

            # Switch to Tab 3 (认知与高级): update Memory + daily refresh + Constraints JSON.
            page.locator('#bot-editor-form [data-bot-tab="cognitive"]').click()
            page.locator('#bot-editor-form input[name="memory_ref"]').fill("memory://pallas/v2-ledger")
            page.locator("#bot-refresh-enabled").check()
            page.locator('#bot-editor-form [data-time-preset="21:30"]').click()
            page.locator("#bot-refresh-timezone").fill("Asia/Shanghai")
            page.locator("#bot-advanced-details > summary").click()
            page.locator('#bot-editor-form [data-constraints-mode="json"]').click()
            page.locator('#bot-editor-form textarea[name="constraints_json"]').fill('{"maxHeads": 32, "strict": true}')
            page.locator('[data-action="submit-edit-bot"]').click()
            page.locator("#bot-editor-form").wait_for(state="hidden")

            # 4. Verify request payload against formal contract.
            assert state["post_bots_calls"] == 0
            assert len(state["version_requests"]) == 1
            sent = state["version_requests"][0]["payload"]
            assert sent["base_version"] == 1
            assert sent["avatar"] == "avatar-15"  # ID only, never a file path
            assert sent["soul"] == "二版灵魂：联合分析 MXU 与 HBM 利用率。"
            assert sent["memory_ref"] == "memory://pallas/v2-ledger"
            assert sent["memory_refresh_time"] == "21:30"
            assert sent["memory_refresh_timezone"] == "Asia/Shanghai"
            assert [s["filename"] for s in sent["skills"]] == ["roofline.md", "xplane.md"]
            assert sent["constraints"] == {"maxHeads": 32, "strict": True}
            for forbidden_field in ("owner", "owner_id", "created_by", "created_at", "can_edit", "editable"):
                assert forbidden_field not in sent

            # 5. Verify v2 renders updated fields, avatar, author, and honest refresh copy.
            assert page.locator('[data-bot-active-version="2"]').is_visible()
            assert page.locator(".bot-drawer .bot-drawer-avatar").get_attribute("data-avatar-id") == "avatar-15"
            assert "二版灵魂" in page.locator("[data-bot-soul]").inner_text()
            assert page.locator("[data-bot-memory-ref]").inner_text().strip() == "memory://pallas/v2-ledger"
            refresh_text = page.locator("[data-bot-refresh-status]").inner_text().strip()
            assert "21:30" in refresh_text
            assert "Asia/Shanghai" in refresh_text
            assert "刷新时间已保存，自动刷新未接通" in refresh_text
            assert "xplane.md" in page.locator("[data-bot-skills-list]").inner_text()

            # 6. Switch back to v1 -> historical version renders v1 fields & is read-only.
            page.locator("#bot-version-select").select_option("1")
            assert page.locator('[data-bot-active-version="1"]').is_visible()
            assert page.locator(".bot-drawer .bot-drawer-avatar").get_attribute("data-avatar-id") == "avatar-03"
            assert "初版灵魂" in page.locator("[data-bot-soul]").inner_text()
            assert page.locator("[data-bot-refresh-status]").inner_text().strip() == "未开启"
            assert page.locator(".bot-drawer [data-bot-edit]").count() == 0
            assert page.locator('.bot-drawer [data-bot-edit-disabled="historical"]').is_visible()

            # Switch back to v2 -> editable again.
            page.locator("#bot-version-select").select_option("2")
            assert page.locator('[data-bot-edit="self-roofline-bot"]').is_visible()

            # 7. Test 409 conflict & 403 forbidden error handling (strictly no fallback write).
            page.locator('[data-bot-edit="self-roofline-bot"]').click()
            page.locator("#bot-editor-form").wait_for()

            state["force_status"] = 409
            page.locator('[data-action="submit-edit-bot"]').click()
            page.locator("#modal-error").wait_for(state="visible")
            assert "版本冲突，请刷新后重试" in page.locator("#modal-error").inner_text()

            state["force_status"] = 403
            page.locator('[data-action="submit-edit-bot"]').click()
            page.locator("#modal-error").wait_for(state="visible")
            assert "无编辑权限" in page.locator("#modal-error").inner_text()
            assert state["post_bots_calls"] == 0

            page.locator('#dialog [data-action="close"]').first.click()

            # 8. Verify "复制为我的新 Bot" opens Create modal prefilled from the active version.
            page.locator('[data-bot-clone="self-roofline-bot"]').click()
            page.locator("#create-bot-form").wait_for()
            assert "副本" in page.locator('#create-bot-form input[name="name"]').input_value()
            assert page.locator("#bot-avatar-input").input_value() == "avatar-15"
            page.locator('#create-bot-form [data-bot-tab="cognitive"]').click()
            assert page.locator('#create-bot-form input[name="memory_ref"]').input_value() == "memory://pallas/v2-ledger"
            page.locator('#dialog [data-action="close"]').first.click()

            # Verify Dark mode renders cleanly too.
            _set_theme_via_settings(page, "dark")
            assert page.evaluate("document.documentElement.dataset.theme === 'dark'")
            page.locator('nav [data-view="bots"]').click()
            page.locator(".bot-drawer .bot-drawer-avatar img").wait_for()
            assert page.locator(".bot-drawer .bot-drawer-avatar img").is_visible()

            assert not page_errors, page_errors
            # Filter out expected 403/409 network resource logs caused by mocked error tests
            js_console_errors = [
                msg for msg in console_errors if "Failed to load resource" not in msg
            ]
            assert not js_console_errors, js_console_errors
        finally:
            browser.close()
