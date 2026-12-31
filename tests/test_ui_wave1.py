"""Wave 1 UI/UX comprehensive verification tests (Playwright + isolated serve()).

Covers:
1. Dual-theme (Light + Dark) Framey theme & 760px 3-tab Bot Create/Edit modal
2. Compact 52px Avatar Picker Popover (5x4 grid, keyboard nav, Esc closes only popover)
3. Narrow viewport (390x844) layout without horizontal overflow or clipped buttons
4. Agent vs code_only split, logical vs local binding separation, single-string soul,
   non-destructive preflight ("预检 ≠ 试运行"), and independent cognitive refinement
5. Invite to Roundtable (instant non-blocking open, empty state, already-invited state,
   404 error preserving input with source badge + retry, success visible Toast + action)
6. Four waiting states (fast <300ms no flash, slow 640ms spinner + 300ms/500ms skeleton,
   background poll never re-covering skeleton, determinate/indeterminate Progress w/o fake ETA,
   prefers-reduced-motion: reduce)
7. Capability discovery chips in Bot drawer, version diff, Artifacts Index hierarchy in Monitor
8. Refresh/reopen persistence & zero JS page/console errors
"""

from __future__ import annotations

import base64
import json
import os
import threading
from pathlib import Path

import pytest
from web_test_support import wait_for_local_server

from fow import FowStore
from fow.api.http import serve

STATIC_ROOT = Path(__file__).parents[1] / "fow/web"
SHOT_DIR = Path(
    os.getenv(
        "FOW_WAVE1_SHOT_DIR",
        r"C:\Users\qihang\AppData\Roaming\orca\chat-scratch\632de3dab2a92f652b8609e6219b0ef8\wave1_screenshots",
    )
)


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


def _save_shot(page, name: str):
    if os.getenv("FOW_CAPTURE_SHOTS", "0") != "1":
        return
    SHOT_DIR.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(SHOT_DIR / f"{name}.png"), full_page=False)


@pytest.fixture
def live_server(tmp_path, monkeypatch):
    for key in ("FOW_PALLAS_REPO", "FOW_LLOSCOPE_REPO", "FOW_FLEX_DOCS", "FOW_RUN_ROOT"):
        monkeypatch.setenv(key, str(tmp_path / key))
    store = FowStore(tmp_path / "wave1_ui.db")
    server = serve(store, port=0, static_root=STATIC_ROOT)
    server.api.executor.providers.catalog = lambda: [
        {
            "id": "local-codex-demo",
            "label": "本机 Codex 演示源",
            "agent": "codex",
            "wire": "responses",
            "models": ["gpt-5.4", "gpt-5.4-mini"],
            "efforts": ["low", "medium", "high"],
        }
    ]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        wait_for_local_server(server, thread=thread, name="Wave 1 UI live server")
        yield server
    finally:
        server.shutdown()
        thread.join(2)
        server.server_close()
        server.executor.close()
        store.close()


def test_wave1_bot_modal_popover_soul_binding_preflight_and_themes(live_server):
    pw = pytest.importorskip("playwright.sync_api")
    base = f"http://127.0.0.1:{live_server.server_port}"

    with pw.sync_playwright() as playwright:
        browser = _launch_browser(playwright)
        try:
            page = browser.new_page(viewport={"width": 1380, "height": 900})
            page.set_default_timeout(10000)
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

            # Verify version display drift is fixed (0.12, not hardcoded v0.11.0)
            assert "v0.11.0" not in page.locator("#local").inner_text()

            # Open Create Bot modal -> verify 760px width parity, compact header, closed popover, 3 tabs
            page.locator('[data-action="new-bot"]').click()
            page.locator("#create-bot-form").wait_for()
            dialog_w = page.locator("#dialog").bounding_box()["width"]
            assert 720 <= dialog_w <= 780, f"Expected ~760px create modal width, got {dialog_w}"
            assert page.locator("#bot-avatar-picker").is_hidden()
            assert page.locator('[data-bot-tab]').count() == 3
            assert page.locator('[data-bot-panel="basic"]').is_visible()
            assert page.locator('[data-bot-panel="runtime"]').is_hidden()
            assert page.locator('[data-bot-panel="cognitive"]').is_hidden()
            _save_shot(page, "01_bot_create_light")

            # Open compact 5x4 Avatar Popover -> verify 20 SVGs + single auto button, keyboard nav, Esc closes ONLY popover
            page.locator("#bot-avatar-trigger").click()
            page.locator("#bot-avatar-picker").wait_for(state="visible")
            assert page.locator('#bot-avatar-picker .avatar-tile[data-avatar-pick^="avatar-"]').count() == 20
            assert page.locator("#bot-avatar-picker .bot-avatar-auto-btn").count() == 1
            _save_shot(page, "02_avatar_popover_5x4")

            # Press ArrowRight then Escape -> popover closes, parent Bot modal stays open!
            page.keyboard.press("ArrowRight")
            page.keyboard.press("Escape")
            assert page.locator("#bot-avatar-picker").is_hidden()
            assert page.locator("#create-bot-form").is_visible()

            # Re-open popover and pick avatar-09
            page.locator("#bot-avatar-trigger").click()
            page.locator('#bot-avatar-picker [data-avatar-pick="avatar-09"]').click()
            assert page.locator("#bot-avatar-picker").is_hidden()
            assert page.locator("#bot-avatar-input").input_value() == "avatar-09"

            # Fill Tab 1 (identity + custom domain + 3-slot single-string soul)
            page.locator('#create-bot-form input[name="name"]').fill("Wave1 架构评审 Bot")
            page.locator("#bot-domain-select").select_option("__custom__")
            page.locator("#bot-domain-custom").fill("架构评审")
            page.locator('[data-soul-slot="duty"]').fill("核查算子契约与精度边界")
            page.locator('[data-soul-slot="boundary"]').fill("只输出评审建议，不改写仓库")
            page.locator('[data-soul-slot="tradeoff"]').fill("正确性优先于峰值吞吐")

            # Switch to Tab 2 (Runtime & Capability) -> check logical vs local binding & preflight
            page.locator('[data-bot-tab="runtime"]').click()
            page.locator("#bot-logical-model").fill("gpt-5.4")
            assert "本机 Codex 演示源" in page.locator("#bot-binding-body").inner_text()
            assert "按本机 Key/额度计费" in page.locator("#bot-binding-body").inner_text()

            # Searchable chip multi-select for callable_bots
            page.locator("#bot-callable-search").fill("flex")
            page.locator("#bot-callable-list .bot-callable-option:not([hidden])").first.click()
            assert page.locator("#bot-callable-chips .bot-callable-chip").count() == 1
            _save_shot(page, "04_runtime_agent_binding")

            # Toggle Agent -> code_only -> verify agent fields hidden, code_entrypoint shown
            page.locator('[data-bot-mode-toggle="code_only"]').click()
            assert page.locator("#bot-form-agent-fields").is_hidden()
            assert page.locator("#bot-form-code-fields").is_visible()
            # Run non-destructive local preflight with missing code_entrypoint -> reports ok=false
            page.locator('[data-action="bot-dry-run"]').click()
            dryrun = page.locator("[data-bot-dryrun-result]")
            dryrun.wait_for(state="visible")
            assert "预检 ≠ 试运行" in dryrun.inner_text()
            assert dryrun.get_attribute("data-preflight-ok") == "false"

            # Toggle back to Agent and run preflight -> ok=true
            page.locator('[data-bot-mode-toggle="agent"]').click()
            page.locator('[data-action="bot-dry-run"]').click()
            assert page.locator("[data-bot-dryrun-result]").get_attribute("data-preflight-ok") == "true"

            # Switch to Tab 3 (Cognitive & Advanced) -> verify independent cognitive copy & memory_refresh separation
            page.locator('[data-bot-tab="cognitive"]').click()
            cog_text = page.locator("#create-bot-form [data-cognitive-panel]").inner_text()
            assert "尚无认知沉淀" in cog_text
            assert "灵魂不自动改写" in cog_text
            assert "独立于定时记忆刷新" in cog_text

            # Submit & verify persisted Bot + no personal agentSource written + visible Toast
            with page.expect_response(
                lambda r: r.url.endswith("/api/v2/bots") and r.request.method == "POST"
            ) as resp_info:
                page.locator('[data-action="submit-new-bot"]').click()
            req_payload = json.loads(resp_info.value.request.post_data or "{}")
            assert req_payload["runtime"]["agentSource"] is None
            assert req_payload["runtime"]["model"] == "gpt-5.4"
            assert "职责：核查算子契约与精度边界" in req_payload["soul"]
            assert req_payload["domain"] == "架构评审"
            page.locator("#create-bot-form").wait_for(state="hidden")
            page.locator('.fow-toast[data-toast-variant="ok"]').wait_for(state="visible")

            # Verify Capability Discovery chips in Bot Drawer + direct jump to Edit Tab
            assert page.locator("[data-bot-capabilities]").is_visible()
            page.locator('[data-bot-capabilities] .bot-cap-chip.is-missing').first.click()
            page.locator("#bot-editor-form").wait_for()
            edit_w = page.locator("#dialog").bounding_box()["width"]
            assert 720 <= edit_w <= 780, f"Expected ~760px edit modal width, got {edit_w}"
            assert page.locator('[data-bot-tab="runtime"]').get_attribute("aria-selected") == "true"

            # Switch to Dark theme via Settings -> Appearance Settings, then capture Dark Create modal shot
            page.locator('#dialog [data-action="close"]').first.click()
            _set_theme_via_settings(page, "dark")
            assert page.evaluate("document.documentElement.dataset.theme === 'dark'")
            page.locator('nav [data-view="bots"]').click()
            page.locator(".bots-list .bot-card").first.wait_for()
            page.locator('[data-action="new-bot"]').click()
            page.locator("#create-bot-form").wait_for()
            _save_shot(page, "01b_bot_create_dark")
            page.locator('#dialog [data-action="close"]').first.click()
            _set_theme_via_settings(page, "light")
            assert page.evaluate("document.documentElement.dataset.theme !== 'dark'")

            # Verify reload persistence of created Bot
            page.reload()
            page.locator('nav [data-view="bots"]').click()
            page.locator(".bots-list .bot-card").first.wait_for()
            assert "Wave1 架构评审 Bot" in page.locator(".bots-list").inner_text()

            assert not page_errors, page_errors
            assert not console_errors, console_errors
        finally:
            browser.close()

def test_wave1_invite_roundtable_states_errors_and_toast(live_server):
    pw = pytest.importorskip("playwright.sync_api")
    base = f"http://127.0.0.1:{live_server.server_port}"

    with pw.sync_playwright() as playwright:
        browser = _launch_browser(playwright)
        try:
            page = browser.new_page(viewport={"width": 1380, "height": 900})
            page.set_default_timeout(10000)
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

            # Drawer invite button is calm secondary (NOT .primary)
            invite_btn = page.locator(".bot-drawer [data-bot-invite-run]")
            assert "primary" not in (invite_btn.get_attribute("class") or "")
            assert "邀请进任务" in invite_btn.inner_text()

            # 1. Empty state (0 tasks) -> shows honest empty state + "新建任务" CTA
            invite_btn.click()
            page.locator("[data-invite-empty]").wait_for(state="visible")
            assert page.locator('[data-action="invite-new-task"]').is_visible()
            page.locator('#dialog [data-action="close"]').first.click()

            # Create a real local task via API so invite modal lists it
            st, created_work = live_server.api.dispatch(
                "POST",
                "/api/v2/works",
                {"title": "Wave1 圆桌联调任务", "objective": "验证邀请与产物索引", "targetRatio": 0.9},
            )
            assert st == 201
            wid = created_work["work_id"]

            page.reload()
            page.locator('nav [data-view="bots"]').click()
            page.locator(".bots-list .bot-card").first.wait_for()

            # 2. Mock 502 hub error (source="hub", upstreamStatus=502) -> modal stays open, input preserved, error source badge + retry shown
            fail_mode = {"active": True}
            invite_requests: list[dict] = []
            roundtable_get_urls: list[str] = []

            def intercept_invite(route):
                body = json.loads(route.request.post_data or "{}")
                invite_requests.append(body)
                if fail_mode["active"]:
                    route.fulfill(
                        status=502,
                        content_type="application/json",
                        body=json.dumps(
                            {
                                "error": "bot not synced to task service",
                                "source": "hub",
                                "upstreamStatus": 502,
                            }
                        ),
                    )
                    return
                route.continue_()

            page.route("**/roundtable/invite", intercept_invite)
            page.on(
                "request",
                lambda req: roundtable_get_urls.append(req.url)
                if "/roundtable?" in req.url and req.method == "GET"
                else None,
            )
            page.locator(".bot-drawer [data-bot-invite-run]").click()
            page.locator("#invite-target-run").wait_for()
            assert "不会自动启动执行" in page.locator(".invite-disclosure").inner_text()
            page.locator("#invite-reason").fill("协助核对 Roofline 指标")
            page.locator('[data-action="confirm-bot-invite"]').click()

            page.locator("#modal-error").wait_for(state="visible")
            err_text = page.locator("#modal-error").inner_text()
            assert "团队 Hub" in err_text
            assert "502" in err_text
            assert "上游 502" in err_text
            assert invite_requests and invite_requests[0].get("requestId")
            # Input strictly preserved!
            assert page.locator("#invite-reason").input_value() == "协助核对 Roofline 指标"
            assert page.locator("#invite-target-run").input_value() == wid
            _save_shot(page, "05_invite_error_preserved")

            # 3. Allow real invite -> click Retry button in error banner -> succeeds, closes modal, shows visible opaque Toast w/ action + Drawer joined runs!
            fail_mode["active"] = False
            page.locator('#modal-error [data-action="retry-bot-invite"]').click()
            page.locator("#dialog").wait_for(state="hidden")
            ok_toast = page.locator('.fow-toast[data-toast-variant="ok"]').last
            ok_toast.wait_for(state="visible")
            assert "Wave1 圆桌联调任务" in ok_toast.inner_text()
            assert ok_toast.locator(".fow-toast-act").inner_text().strip() == "打开任务圆桌"
            assert page.locator("[data-bot-joined-runs]").is_visible()
            assert any("/roundtable?after=&limit=" in u for u in roundtable_get_urls), roundtable_get_urls

            # Verify Toast is solid opaque and does NOT cover the Bot drawer sticky footer button
            toast_qa = page.evaluate(
                """() => {
                  const t = document.querySelector('.fow-toast[data-toast-variant="ok"]');
                  const foot = document.querySelector('.bot-drawer .stage-inspector-foot');
                  const badge = document.querySelector('.bot-drawer .bot-cognitive-card .meta-chip');
                  const ts = t ? getComputedStyle(t) : null;
                  const bs = badge ? getComputedStyle(badge) : null;
                  const tr = t ? t.getBoundingClientRect() : null;
                  const fr = foot ? foot.getBoundingClientRect() : null;
                  const br = badge ? badge.getBoundingClientRect() : null;
                  const overlapsFoot = Boolean(
                    tr && fr &&
                    tr.left < fr.right && tr.right > fr.left &&
                    tr.top < fr.bottom && tr.bottom > fr.top
                  );
                  return {
                    opacity: ts?.opacity,
                    bg: ts?.backgroundColor,
                    overlapsFoot,
                    badgeWhiteSpace: bs?.whiteSpace,
                    badgeFlexShrink: bs?.flexShrink,
                    badgeHeight: br?.height,
                  };
                }"""
            )
            assert toast_qa["opacity"] == "1"
            assert toast_qa["bg"] and "rgba(0, 0, 0, 0)" not in toast_qa["bg"]
            assert toast_qa["overlapsFoot"] is False, f"Toast overlaps drawer footer: {toast_qa}"
            assert toast_qa["badgeWhiteSpace"] == "nowrap"
            assert toast_qa["badgeFlexShrink"] == "0"
            assert toast_qa["badgeHeight"] <= 30, f"Cognitive badge wrapped: {toast_qa}"
            _save_shot(page, "05b_invite_success_toast_and_drawer")

            # Verify window.openTaskRoundtable hook invocation on Toast CTA click (also dismisses toast)
            page.evaluate("window.__rtOpened = null; window.openTaskRoundtable = async (id) => { window.__rtOpened = id; };")
            ok_toast.locator(".fow-toast-act").click()
            assert page.evaluate("window.__rtOpened") == wid
            ok_toast.wait_for(state="hidden")

            # Re-open invite modal -> marks task as "已在圆桌"
            page.locator(".bot-drawer [data-bot-invite-run]").click()
            page.locator(f'[data-already-invited="{wid}"]').wait_for(state="visible")
            page.locator('#dialog [data-action="close"]').first.click()

            assert not page_errors, page_errors
            js_console = [m for m in console_errors if "Failed to load resource" not in m]
            assert not js_console, js_console
        finally:
            browser.close()


def test_wave1_waiting_states_narrow_viewport_and_artifacts_index(live_server):
    pw = pytest.importorskip("playwright.sync_api")
    base = f"http://127.0.0.1:{live_server.server_port}"

    # Seed a work with trials so Monitor Center & Artifacts Index have real data
    st, w = live_server.api.dispatch(
        "POST",
        "/api/v2/works",
        {"title": "Artifacts 层级验收任务", "objective": "验证产物索引展示", "targetRatio": 0.9},
    )
    assert st == 201
    wid = w["work_id"]
    live_server.api.dispatch(
        "POST",
        f"/api/v2/works/{wid}/contract/freeze",
        {"confirmed": True, "digest": w["draft"]["digest"], "version": w["version"]},
    )
    live_server.api.dispatch("POST", f"/api/v2/works/{wid}/doctor", {})

    with pw.sync_playwright() as playwright:
        browser = _launch_browser(playwright)
        try:
            page = browser.new_page(viewport={"width": 1380, "height": 900})
            page.set_default_timeout(10000)
            page_errors: list[str] = []
            console_errors: list[str] = []
            page.on("pageerror", lambda err: page_errors.append(str(err)))
            page.on(
                "console",
                lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
            )

            page.goto(base + "/")

            # 1. Monitor Center -> Artifacts Index hierarchy + honest synthetic badge + ref-only NO fake download/preview
            def augment_artifacts(route):
                if route.request.method == "GET" and route.request.url.endswith("/artifacts"):
                    resp = route.fetch()
                    data = resp.json()
                    data["artifacts"].append(
                        {
                            "artifactId": "ref-only-trace",
                            "teamId": "team-demo",
                            "taskId": wid,
                            "runId": wid,
                            "name": "remote-trace.xplane",
                            "size": 4096,
                            "sha256": "abcdef1234567890",
                            "contentType": "application/octet-stream",
                            "scope": "team",
                            "availability": "indexed",
                            "range": "0..4096",
                            "ref": "gs://private-bucket/traces/remote-trace.xplane",
                        }
                    )
                    route.fulfill(
                        status=200,
                        content_type="application/json",
                        body=json.dumps(data),
                    )
                    return
                route.continue_()

            page.route("**/api/v2/runs/*/artifacts", augment_artifacts)
            page.locator('nav [data-view="monitor"]').click()
            page.locator("#monitor-artifacts-index").wait_for()
            hier_text = page.locator("#monitor-artifacts-index .art-hierarchy").inner_text()
            assert "团队" in hier_text and "任务" in hier_text and "Run" in hier_text
            assert page.locator("#monitor-artifacts-index [data-artifact-index-row]").count() >= 3
            assert "摘要预览" in page.locator("#monitor-artifacts-index").inner_text()

            # Verify ref-only artifact renders range & ref metadata with ZERO fake download/preview buttons or links
            ref_row = page.locator('[data-artifact-index-row="ref-only-trace"]')
            ref_row.wait_for(state="visible")
            ref_row_text = ref_row.inner_text()
            assert "范围：0..4096" in ref_row_text
            assert "引用：gs://private-bucket/traces/remote-trace.xplane" in ref_row_text
            assert ref_row.locator("[data-artifact-pick]").count() == 0
            assert ref_row.locator("[data-artifact-download]").count() == 0
            assert ref_row.locator("a").count() == 0
            _save_shot(page, "07_monitor_artifacts_index")

            # 2. Verify all 4 Waiting-State Primitives directly via window.fowFeedback
            waiting_checks = page.evaluate(
                """async () => {
                  const fb = window.fowFeedback;
                  const host = document.createElement('div');
                  host.id = 'wave1-waiting-demo';
                  host.className = 'fow-progress-dock';
                  document.body.appendChild(host);

                  // (a) Fast response (<300ms): skeleton MUST NOT appear
                  const fastBox = document.createElement('div');
                  host.appendChild(fastBox);
                  const fastRes = await fb.runWithSkeleton({
                    container: fastBox,
                    kind: 'table',
                    count: 2,
                    hasExistingData: false,
                    load: () => new Promise(r => setTimeout(() => r('fast-ok'), 80)),
                    renderReal: (v) => { fastBox.textContent = v; },
                  });

                  // (b) Slow response (>300ms): skeleton appears and stays >= 500ms
                  const slowBox = document.createElement('div');
                  host.appendChild(slowBox);
                  let skelSeenDuringSlow = false;
                  const t0 = performance.now();
                  const slowRes = await fb.runWithSkeleton({
                    container: slowBox,
                    kind: 'table',
                    count: 2,
                    hasExistingData: false,
                    load: () => new Promise(r => setTimeout(() => {
                      skelSeenDuringSlow = Boolean(slowBox.querySelector('[data-skeleton]'));
                      r('slow-ok');
                    }, 420)),
                    renderReal: (v) => { slowBox.textContent = v; },
                  });
                  const slowElapsed = performance.now() - t0;

                  // (c) Background poll with existing data: MUST NOT show skeleton
                  const pollBox = document.createElement('div');
                  pollBox.textContent = 'existing-live-data';
                  host.appendChild(pollBox);
                  const pollRes = await fb.runWithSkeleton({
                    container: pollBox,
                    kind: 'table',
                    hasExistingData: true,
                    isBackgroundPoll: true,
                    load: () => new Promise(r => setTimeout(() => r('updated-live-data'), 380)),
                    renderReal: (v) => { pollBox.textContent = v; },
                  });

                  // (d) Progress determinate + indeterminate (no fake ETA!) + accepted vs completed
                  host.innerHTML =
                    fb.renderProgressCard({ mode: 'determinate', title: '批量核验进度', state: 'completed', done: 4, total: 4, phase: '已完成全部核验' }) +
                    fb.renderProgressCard({ mode: 'indeterminate', title: '远端作业受理中', state: 'accepted', phase: '等待执行节点回执', startedAt: Date.now() - 4000, steps: [{ label: '提交请求', state: 'done' }, { label: '等待回执', state: 'active' }] });
                  fb.mountProgressTimers(host);

                  // (e) In-place button spinner: >= 640ms full circle & preserves button text
                  const btn = document.querySelector('[data-action="refresh"]');
                  const labelBefore = btn.innerHTML;
                  const b0 = performance.now();
                  await fb.withButtonSpinner(btn, () => new Promise(r => setTimeout(r, 120)));
                  const spinElapsed = performance.now() - b0;
                  const labelAfter = btn.innerHTML;

                  return {
                    fastShowed: fastRes.showedSkeleton,
                    slowShowed: slowRes.showedSkeleton,
                    skelSeenDuringSlow,
                    slowElapsed,
                    pollShowed: pollRes.showedSkeleton,
                    spinElapsed,
                    labelUnchanged: labelBefore === labelAfter,
                    progressHtml: host.innerText,
                  };
                }"""
            )
            assert waiting_checks["fastShowed"] is False
            assert waiting_checks["slowShowed"] is True
            assert waiting_checks["skelSeenDuringSlow"] is True
            assert waiting_checks["slowElapsed"] >= 760  # >=300ms delay + >=500ms min stay (with timer jitter tolerance)
            assert waiting_checks["pollShowed"] is False
            assert waiting_checks["spinElapsed"] >= 600  # >=640ms full rotation
            assert waiting_checks["labelUnchanged"] is True
            assert "已受理" in waiting_checks["progressHtml"]
            assert "已完成" in waiting_checks["progressHtml"]
            assert "已用时" in waiting_checks["progressHtml"]
            assert "预计剩余" not in waiting_checks["progressHtml"]

            # Verify floating Progress dock does NOT overlap left sidebar footer (#local)
            dock_box = page.locator("#wave1-waiting-demo").bounding_box()
            sidebar_box = page.locator("aside.sidebar").bounding_box()
            assert dock_box["x"] >= sidebar_box["x"] + sidebar_box["width"] - 1, (
                f"Progress dock overlapped sidebar: dock={dock_box}, sidebar={sidebar_box}"
            )
            _save_shot(page, "06_progress_and_waiting_states")
            page.evaluate("document.getElementById('wave1-waiting-demo')?.remove()")

            # 3. Verify prefers-reduced-motion: reduce disables animations cleanly
            page.emulate_media(reduced_motion="reduce")
            assert page.evaluate("window.fowFeedback.prefersReducedMotion()") is True
            reduced_spin_ms = page.evaluate(
                """async () => {
                  const btn = document.querySelector('[data-action="refresh"]');
                  const t0 = performance.now();
                  await window.fowFeedback.withButtonSpinner(btn, () => new Promise(r => setTimeout(r, 30)));
                  return performance.now() - t0;
                }"""
            )
            assert reduced_spin_ms < 450, f"Reduced motion should not wait 640ms spin cycle, took {reduced_spin_ms}"
            page.emulate_media(reduced_motion="no-preference")

            # 4. Narrow viewport (390x844) -> zero horizontal overflow, clean Bot drawer & modal
            page.set_viewport_size({"width": 390, "height": 844})
            page.locator('nav [data-view="bots"]').click()
            page.locator(".bots-list .bot-card").first.wait_for()
            overflow = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
            assert overflow <= 2, f"Horizontal overflow on 390px viewport: {overflow}px"
            _save_shot(page, "03_narrow_viewport_bots")

            page.locator('[data-action="new-bot"]').click()
            page.locator("#create-bot-form").wait_for()
            modal_box = page.locator("#dialog").bounding_box()
            assert modal_box["width"] <= 390
            _save_shot(page, "03b_narrow_viewport_modal")
            page.locator('#dialog [data-action="close"]').first.click()

            assert not page_errors, page_errors
            assert not console_errors, console_errors
        finally:
            browser.close()


def test_wave1_artifact_content_download_security_and_retention_preview(live_server, tmp_path):
    """Verify authenticated /content base64 download, 403 error Toast, active-content security,
    ref-only safety, and read-only team retention-preview (200 & 404 degradation).
    """
    pw = pytest.importorskip("playwright.sync_api")
    base = f"http://127.0.0.1:{live_server.server_port}"

    st, w = live_server.api.dispatch(
        "POST",
        "/api/v2/works",
        {"title": "产物内容安全验收任务", "objective": "验证认证下载与保留预览", "targetRatio": 0.9},
    )
    assert st == 201
    wid = w["work_id"]
    live_server.api.dispatch(
        "POST",
        f"/api/v2/works/{wid}/contract/freeze",
        {"confirmed": True, "digest": w["draft"]["digest"], "version": w["version"]},
    )

    sample_bytes = b"FOW-BINARY-ARTIFACT:\x00\x01\x02hello-wave1\n"
    sample_b64 = base64.b64encode(sample_bytes).decode("ascii")
    html_payload = b"<!doctype html><html><body><script>window.__xssExecuted = true;</script><h1>Report</h1></body></html>"
    html_b64 = base64.b64encode(html_payload).decode("ascii")

    artifacts_index = [
        {
            "artifactId": "art-ok-bin",
            "teamId": "team-alpha",
            "taskId": wid,
            "runId": wid,
            "name": "metrics-report.bin",
            "size": len(sample_bytes),
            "sha256": "1111222233334444",
            "contentType": "application/octet-stream",
            "scope": "team",
            "availability": "ready",
            "downloadable": True,
            "previewable": False,
        },
        {
            "artifactId": "art-forbidden",
            "teamId": "team-alpha",
            "taskId": wid,
            "runId": wid,
            "name": "restricted.log",
            "size": 512,
            "sha256": "5555666677778888",
            "contentType": "text/plain",
            "scope": "team",
            "availability": "ready",
            "downloadable": True,
            "previewable": False,
        },
        {
            "artifactId": "art-active-html",
            "teamId": "team-alpha",
            "taskId": wid,
            "runId": wid,
            "name": "unsafe-report.html",
            "size": len(html_payload),
            "sha256": "9999aaaabbbbcccc",
            "contentType": "text/html; charset=utf-8",
            "scope": "team",
            "availability": "ready",
            "downloadable": True,
            "previewable": True,  # Even if flagged previewable, UI MUST block inline preview/execution!
        },
        {
            "artifactId": "art-ref-only",
            "teamId": "team-alpha",
            "taskId": wid,
            "runId": wid,
            "name": "external-trace.xplane",
            "size": 8192,
            "sha256": "ddddeeeeffff0000",
            "contentType": "application/octet-stream",
            "scope": "team",
            "availability": "indexed",
            "range": "0..8192",
            "ref": "gs://bucket/external-trace.xplane",
        },
    ]

    retention_state = {"mode": "ok"}

    def handle_artifacts(route):
        if route.request.method == "GET" and route.request.url.endswith("/artifacts"):
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps({"runId": wid, "artifacts": artifacts_index}),
            )
            return
        route.continue_()

    def handle_content(route):
        url = route.request.url
        if "/art-ok-bin/content" in url:
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps(
                    {
                        "artifactId": "art-ok-bin",
                        "runId": wid,
                        "name": "metrics-report.bin",
                        "sha256": "1111222233334444",
                        "size": len(sample_bytes),
                        "contentType": "application/octet-stream",
                        "contentBase64": sample_b64,
                    }
                ),
            )
            return
        if "/art-forbidden/content" in url:
            route.fulfill(
                status=403,
                content_type="application/json",
                body=json.dumps(
                    {
                        "error": "artifact read permission required",
                        "source": "hub",
                        "upstreamStatus": 403,
                    }
                ),
            )
            return
        if "/art-active-html/content" in url:
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps(
                    {
                        "artifactId": "art-active-html",
                        "runId": wid,
                        "name": "unsafe-report.html",
                        "sha256": "9999aaaabbbbcccc",
                        "size": len(html_payload),
                        "contentType": "text/html; charset=utf-8",
                        "contentBase64": html_b64,
                    }
                ),
            )
            return
        route.continue_()

    def handle_retention(route):
        if retention_state["mode"] == "ok":
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps(
                    {
                        "previewOnly": True,
                        "teamId": "team-alpha",
                        "quotaBytes": 10 * 1024 * 1024,
                        "usedBytes": 16384,
                        "remainingBytes": 10 * 1024 * 1024 - 16384,
                        "retentionSeconds": 30 * 86400,
                        "candidates": [
                            {
                                "artifactId": "art-old-1",
                                "runId": wid,
                                "sha256": "aaaabbbb",
                                "size": 2048,
                                "createdAt": "2026-10-01T00:00:00Z",
                                "reclaimable": True,
                            }
                        ],
                        "wouldReclaimBytes": 2048,
                    }
                ),
            )
            return
        route.fulfill(
            status=404,
            content_type="application/json",
            body=json.dumps({"error": "retention preview unavailable"}),
        )

    with pw.sync_playwright() as playwright:
        browser = _launch_browser(playwright)
        try:
            context = browser.new_context(accept_downloads=True, viewport={"width": 1380, "height": 900})
            page = context.new_page()
            page.set_default_timeout(10000)
            page_errors: list[str] = []
            console_errors: list[str] = []
            page.on("pageerror", lambda err: page_errors.append(str(err)))
            page.on(
                "console",
                lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
            )

            def handle_overview(route):
                resp = route.fetch()
                data = resp.json()
                data["team"] = {
                    "cursor": 1,
                    "error": "",
                    "principal": {
                        "corpId": "corp-demo",
                        "teamId": "team-alpha",
                        "team": "team-alpha",
                        "handle": "alice",
                        "role": "author",
                    },
                    "records": [],
                }
                route.fulfill(
                    status=200,
                    content_type="application/json",
                    body=json.dumps(data),
                )

            page.route("**/api/v2/overview", handle_overview)
            page.route(
                "**/api/v2/server/status",
                lambda route: route.fulfill(
                    status=200,
                    content_type="application/json",
                    body=json.dumps({"cursor": 1, "error": "", "principal": {"teamId": "team-alpha", "team": "team-alpha", "handle": "alice", "role": "author"}}),
                ),
            )
            page.route("**/api/v2/runs/*/artifacts", handle_artifacts)
            page.route("**/api/v2/runs/*/artifacts/*/content", handle_content)
            page.route("**/api/v2/teams/*/artifacts/retention-preview", handle_retention)

            with page.expect_response(lambda response: response.url.endswith("/api/v2/overview")):
                page.goto(base + "/")
            page.locator("#local b").wait_for()
            with page.expect_response(
                lambda response: response.url.endswith("/api/v2/teams/team-alpha/artifacts/retention-preview")
                and response.status == 200
            ):
                page.locator('nav [data-view="monitor"]').click()
            page.locator("#monitor-artifacts-index").wait_for()

            # (e-1) Read-only retention preview renders cleanly when 200 OK (and has NO delete button)
            ret_card = page.locator('[data-retention-preview="team-alpha"]')
            ret_card.wait_for(state="visible")
            ret_text = ret_card.inner_text()
            assert "只读预览" in ret_text
            assert "超期候选 1 项" in ret_text
            assert "删除" not in ret_text or "不执行删除" in ret_text
            assert ret_card.locator("button").count() == 0

            # (a) Authenticated /content download decodes base64 to exact bytes and shows success Toast
            with page.expect_download() as dl_info, page.expect_response(
                lambda response: response.url.endswith(f"/api/v2/runs/{wid}/artifacts/art-ok-bin/content")
                and response.status == 200
            ):
                page.locator('[data-artifact-index-row="art-ok-bin"] [data-artifact-download]').click()
            dl = dl_info.value
            assert dl.suggested_filename == "metrics-report.bin"
            saved_path = tmp_path / "dl_metrics.bin"
            dl.save_as(str(saved_path))
            assert saved_path.read_bytes() == sample_bytes
            ok_toast = page.locator('.fow-toast[data-toast-variant="ok"]').last
            ok_toast.wait_for(state="visible")
            assert "已下载产物" in ok_toast.inner_text()
            assert "metrics-report.bin" in ok_toast.inner_text()
            ok_toast.locator(".fow-toast-close").click()

            # (b) 403 permission denied on /content shows Hub 403 error Toast and NEVER shows "已下载"
            with page.expect_response(
                lambda response: response.url.endswith(f"/api/v2/runs/{wid}/artifacts/art-forbidden/content")
                and response.status == 403
            ):
                page.locator('[data-artifact-index-row="art-forbidden"] [data-artifact-download]').click()
            err_toast = page.locator('.fow-toast[data-toast-variant="err"]').last
            err_toast.wait_for(state="visible")
            err_text = err_toast.inner_text()
            assert "团队 Hub" in err_text
            assert "403" in err_text
            assert "已下载" not in err_text
            err_toast.locator(".fow-toast-close").click()

            # (c) text/html artifact containing <script> is NEVER previewed/executed inline; download-only
            html_row = page.locator('[data-artifact-index-row="art-active-html"]')
            assert html_row.locator("[data-active-content-warning]").is_visible()
            assert "主动内容不内联执行，仅支持下载" in html_row.inner_text()
            assert html_row.locator("[data-artifact-pick]").count() == 0
            with page.expect_download() as html_dl_info, page.expect_response(
                lambda response: response.url.endswith(f"/api/v2/runs/{wid}/artifacts/art-active-html/content")
                and response.status == 200
            ):
                html_row.locator("[data-artifact-download]").click()
            html_saved = tmp_path / "unsafe.html"
            html_dl_info.value.save_as(str(html_saved))
            assert html_saved.read_bytes() == html_payload
            assert page.evaluate("window.__xssExecuted === undefined") is True

            # (d) ref-only artifact renders ZERO fake download/preview controls and ZERO <a> links
            ref_row = page.locator('[data-artifact-index-row="art-ref-only"]')
            assert "范围：0..8192" in ref_row.inner_text()
            assert "引用：gs://bucket/external-trace.xplane" in ref_row.inner_text()
            assert ref_row.locator("[data-artifact-pick]").count() == 0
            assert ref_row.locator("[data-artifact-download]").count() == 0
            assert ref_row.locator("a").count() == 0

            # (e-2) Retention preview 404 degrades gracefully (hidden, zero JS errors)
            retention_state["mode"] = "404"
            page.locator('[data-action="refresh-monitor"]').click()
            page.wait_for_function(
                "() => !document.querySelector('[data-retention-preview=\"team-alpha\"]')"
            )

            assert not page_errors, page_errors
            js_console = [m for m in console_errors if "Failed to load resource" not in m]
            assert not js_console, js_console
        finally:
            browser.close()
