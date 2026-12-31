from __future__ import annotations

import json
import os
import threading
from pathlib import Path

import pytest

from fow import FowStore
from fow.api.http import serve
from fow.domain import WorkStatus

WEB = Path(__file__).parents[1] / "fow" / "web"
SHOT_DIR = Path(os.getenv("FOW_CORE_UX_SHOT_DIR", "reports/screenshots/core-ux"))


@pytest.fixture
def live_server(tmp_path):
    store = FowStore(tmp_path / "core-ux.db")
    server = serve(store, port=0, static_root=WEB)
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


def _launch_browser(playwright):
    channel = os.getenv("FOW_BROWSER_CHANNEL")
    if not channel and not Path(playwright.chromium.executable_path).exists():
        edge = Path("C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe")
        if not edge.exists():
            pytest.skip("Install Playwright Chromium or set FOW_BROWSER_CHANNEL")
        return playwright.chromium.launch(executable_path=str(edge), headless=True)
    return playwright.chromium.launch(channel=channel, headless=True)


def _shot(page, name):
    if os.getenv("FOW_CAPTURE_SHOTS") == "1":
        SHOT_DIR.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(SHOT_DIR / f"{name}.png"), full_page=False)


def test_first_run_path_explains_mode_contract_and_next_action(live_server):
    pw = pytest.importorskip("playwright.sync_api")
    base = f"http://127.0.0.1:{live_server.server_port}"
    with pw.sync_playwright() as playwright:
        browser = _launch_browser(playwright)
        page = browser.new_page(viewport={"width": 1380, "height": 900})
        page.set_default_timeout(12000)
        page.route(
            "**/api/v2/server/config",
            lambda route: route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps(
                    {
                        "configured": True,
                        "login_mode": "dingtalk",
                        "server_url": "https://team.example.test",
                        "ca_file": None,
                    }
                ),
            ),
        )
        page.route(
            "**/api/v2/server/session",
            lambda route: route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps(
                    {
                        "configured": True,
                        "authenticated": False,
                        "ready": False,
                        "login_mode": "dingtalk",
                        "server_url": "https://team.example.test",
                    }
                ),
            ),
        )
        page.goto(base + "/")
        page.locator(".login-card").wait_for()
        assert "连接团队服务器" in page.locator(".mode-choice").first.inner_text()
        page.locator('input[name="login-login-mode"][value="local"]').check()
        assert page.locator(".login-team-fields").is_hidden()
        assert page.get_by_role("button", name="进入本地模式", exact=True).is_visible()
        _shot(page, "01-login-mode-local")

        page.unroute("**/api/v2/server/config")
        page.unroute("**/api/v2/server/session")
        page.reload()
        page.locator("body:not(.sign-in) #content .page").first.wait_for()
        _shot(page, "02-home")

        status, blocked_work = live_server.api.dispatch(
            "POST",
            "/api/v2/works",
            {"title": "Blocked result evidence", "objective": "Show the next action", "targetRatio": 0.9},
        )
        assert status == 201
        live_server.api.dispatch(
            "POST",
            f"/api/v2/works/{blocked_work['work_id']}/contract/freeze",
            {"confirmed": True, "digest": blocked_work["draft"]["digest"], "version": blocked_work["version"]},
        )
        live_server.api.store.update_work_status(blocked_work["work_id"], WorkStatus.NO_WINNER)
        page.reload()
        page.locator(".run-row").filter(has_text="Blocked result evidence").click()
        page.locator(".run-context.is-blocked").wait_for()
        assert "本轮未达标" in page.locator(".run-context").inner_text()
        assert "查看复测报告" in page.locator(".run-context").inner_text()
        _shot(page, "05-blocked-result")

        page.get_by_role("button", name="新建任务", exact=True).first.click()
        page.locator("#create").wait_for()
        page.locator("#preview-state").wait_for()
        page.locator("#preview-state").filter(has_text="合同已生成").wait_for()
        assert "审阅 Bot 拓扑" in page.locator(".create-flow").inner_text()
        assert "保存草稿不会开始执行" in page.locator(".create-flow").inner_text()
        _shot(page, "03-new-run")

        page.get_by_role("button", name="保存合同草稿并审阅", exact=False).click()
        page.locator(".run-context").wait_for()
        assert "负责人" in page.locator(".run-context").inner_text()
        assert "下一步" in page.locator(".run-context").inner_text()
        _shot(page, "04-run-draft-context")
        browser.close()


def test_legacy_draft_and_regression_no_winner_keep_actions_visible(live_server):
    pw = pytest.importorskip("playwright.sync_api")
    base = f"http://127.0.0.1:{live_server.server_port}"
    with pw.sync_playwright() as playwright:
        browser = _launch_browser(playwright)
        page = browser.new_page(viewport={"width": 1380, "height": 900})
        page.set_default_timeout(12000)
        page.goto(base + "/")
        page.locator("body:not(.sign-in) #content .page").first.wait_for()

        status, legacy = live_server.api.dispatch(
            "POST",
            "/api/v2/works",
            {
                "title": "Legacy FLEX draft",
                "objective": "Keep freeze available",
                "targetRatio": 0.9,
                "profile": "flex-packed16-v6e",
                "maxTrials": 3,
            },
        )
        assert status == 201
        page.reload()
        page.locator(".run-row").filter(has_text="Legacy FLEX draft").click()
        page.locator('[data-action="freeze"]').last.wait_for()
        assert page.locator('[data-action="freeze"]').count() >= 1
        _shot(page, "04-run-draft-context")

        status, report_work = live_server.api.dispatch(
            "POST",
            "/api/v2/works",
            {
                "title": "Regression no winner",
                "objective": "Open the regression report",
                "targetRatio": 0.9,
            },
        )
        assert status == 201
        live_server.api.dispatch(
            "POST",
            f"/api/v2/works/{report_work['work_id']}/contract/freeze",
            {
                "confirmed": True,
                "digest": report_work["draft"]["digest"],
                "version": report_work["version"],
            },
        )
        live_server.api.store.update_work_status(report_work["work_id"], WorkStatus.NO_WINNER)
        page.reload()
        page.locator(".run-row").filter(has_text="Regression no winner").click()
        for profile in ("lloscope-offline-v1", "jax-compat-v1"):
            page.evaluate(
                """profile => {
                    const w = current();
                    w.contract.execution_profile_id = profile;
                    w.contract.workload.tests = ["tests/example.py"];
                    ui.tab = "trace";
                    render();
                }""",
                profile,
            )
            page.locator('.run-context [data-tab="report"]').wait_for()
            page.locator('.run-context [data-tab="report"]').click()
            assert page.locator('nav [data-tab="report"]').get_attribute("aria-selected") == "true"
            assert page.locator(".document").filter(has_text="复测报告").is_visible()
            if profile == "jax-compat-v1":
                _shot(page, "05-blocked-result")
        browser.close()
