"""Exercise the shipped UI in Chromium with all requests intercepted, including popups."""

from pathlib import Path
from urllib.parse import urlsplit

import pytest

pw = pytest.importorskip("playwright.sync_api")
WEB = Path(__file__).parents[1] / "fow" / "web"
APP = "http://127.0.0.1:4174"
DASHBOARD = "/skypilot/dashboard"
TARGET = "https://sky.example.test/tpu"


@pytest.fixture(scope="module")
def browser():
    with pw.sync_playwright() as playwright:
        for channel in (None, "msedge", "chrome"):
            try:
                instance = playwright.chromium.launch(
                    channel=channel, ignore_default_args=["--disable-popup-blocking"]
                )
            except pw.Error as exc:
                if "executable" not in str(exc).lower() and "not found" not in str(exc).lower():
                    raise
            else:
                yield instance
                instance.close()
                return
        pytest.skip("Install Chromium, Edge or Chrome for browser checks")


@pytest.fixture
def panel(browser):
    context = browser.new_context(service_workers="block")
    page = context.new_page()
    page.set_default_timeout(10000)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    principal = dict(
        corpId="corp",
        teamId="a",
        team="a",
        member="m",
        handle="member",
        role="author",
        permissions=["execute"],
    )
    team = dict(principal=principal, records=[], cursor=1, error="")
    session = dict(configured=True, authenticated=True, principal=principal)
    overview = dict(team=team, recentWorks=[], assets=[], operations=[])
    replies = {
        "/server/session": session,
        "/server/status": team,
        "/overview": overview,
        "/models": {"providers": []},
        "/templates": {"graphs": {}},
        "/runs/compare": {"runs": [], "groups": [], "total": 0},
        DASHBOARD: {"configured": True, "url": TARGET},
    }
    requests, held, outgoing = [], [], []

    def respond(route):
        request = route.request
        path = urlsplit(request.url).path
        if request.url == TARGET:
            outgoing.append(request)
            return route.fulfill(
                content_type="text/html; charset=utf-8",
                body="<!doctype html><title>SkyPilot 登录</title><h1>SkyPilot Dashboard</h1>"
                '<p>请在 SkyPilot 原生页面独立登录</p><form><label>账号<input name="username"></label>'
                '<label>密码<input type="password" name="password"></label><button>登录</button></form>',
            )
        if not request.url.startswith(APP + "/"):
            errors.append("Unexpected external request")
            return route.abort()
        if path.startswith("/api/v2/"):
            endpoint = path.removeprefix("/api/v2")
            requests.append(endpoint)
            result = replies.get(endpoint, {})
            if result is None:
                held.append(route)
                return
            if isinstance(result, int):
                return route.fulfill(status=result, json={"error": "not for display"})
            return route.fulfill(json=result)
        file = WEB / (path.lstrip("/") or "index.html")
        if file.parent != WEB or not file.is_file():
            return route.abort()
        route.fulfill(path=file)

    context.route("**/*", respond)
    page.goto(APP)
    page.get_by_role("button", name="监控中心").click()
    pw.expect(page.get_by_role("heading", name="监控中心 · Kernels 优化总览")).to_be_visible()
    # Wait for the stale handler itself, not just a DOM state that was already true.
    page.evaluate("""() => {
        const load = loadSkyDashboard;
        window.pendingChecks = 0;
        window.loadSkyDashboard = async (...args) => {
            window.pendingChecks++;
            try { await load(...args); } finally { window.pendingChecks--; }
        };
    }""")
    yield page, replies, requests, held, outgoing
    context.close()
    assert not errors


def test_checked_keyboard_open_and_kernels(panel):
    page, replies, requests, _, outgoing = panel
    page.context.add_cookies(
        [
            {"name": "fow_mock", "value": "workbench-only", "url": APP},
            {"name": "ding_mock", "value": "identity-only", "url": "https://id.example.test"},
        ]
    )
    page.get_by_role("tab", name="Kernels 监控").press("ArrowRight")
    check = page.get_by_role("button", name="核验权限并在新窗口打开 Dashboard")
    pw.expect(check).to_be_visible()
    pw.expect(page.locator(".sky-panel")).to_contain_text("独立登录")
    assert requests.count(DASHBOARD) == 1
    assert not page.locator(".sky-panel a").count()
    # The original target must not be used when the Hub changes its decision.
    replies[DASHBOARD] = 403
    check.press("Enter")
    pw.expect(page.locator(".sky-panel")).to_contain_text("没有 SkyPilot 入口权限")
    assert not page.locator(".sky-open").count() and not outgoing
    replies[DASHBOARD] = {"configured": True, "url": "https://old.example.test/"}
    page.get_by_role("button", name="刷新监控").click()
    pw.expect(check).to_be_visible()
    replies[DASHBOARD] = {"configured": True, "url": TARGET}
    with page.expect_popup() as popup:
        check.press("Enter")
    assert requests.count(DASHBOARD) == 4
    assert popup.value.evaluate("window.opener === null && !document.referrer")
    assert len(outgoing) == 1 and outgoing[0].method == "GET"
    headers = outgoing[0].all_headers()
    assert not {"referer", "authorization", "cookie", "origin"}.intersection(headers)
    assert all("workbench-only" not in v and "identity-only" not in v for v in headers.values())
    assert outgoing[0].post_data is None and popup.value.url == TARGET
    pw.expect(popup.value.get_by_role("heading", name="SkyPilot Dashboard")).to_be_visible()
    pw.expect(popup.value.get_by_text("原生页面独立登录")).to_be_visible()
    pw.expect(popup.value.get_by_label("账号")).to_have_value("")
    pw.expect(popup.value.get_by_label("密码")).to_have_value("")
    assert not page.locator('.sky-panel :is(form, input, iframe), input[type="password"]').count()
    popup.value.close()
    pw.expect(check).to_be_focused()
    assert not page.locator(".sky-panel a").count()
    assert page.evaluate("!ui.skyDashboard.url")
    run = dict(work_id="run_a", kernel="attention", title="Kernel A", roofline_pct=80)
    replies["/runs/compare"] = {"runs": [run], "groups": [], "total": 1}
    page.get_by_role("tab", name="Kernels 监控").click()
    table = page.get_by_role("region", name="跨 Run 对比")
    pw.expect(table).to_contain_text("Kernel A")
    before = requests.count("/runs/compare")
    run.update(title="Kernel B")
    page.get_by_role("button", name="刷新监控").click()
    pw.expect(table).to_contain_text("Kernel B")
    assert requests.count("/runs/compare") == before + 1
    assert requests.count(DASHBOARD) == 4


def test_sidebar_sky_pilot_route_opens_the_monitor_panel(panel):
    page, replies, requests, _, _ = panel
    page.locator('.sidebar [data-view="skypilot"]').click()
    pw.expect(page.get_by_role("heading", name="监控中心 · SkyPilot TPU")).to_be_visible()
    pw.expect(page.locator("button.sky-open")).to_be_visible()
    assert page.locator('.sidebar [data-view="skypilot"]').get_attribute("class") == "active"
    assert requests.count(DASHBOARD) == 1


def test_global_refresh_invalidates_a_pending_open(panel):
    page, replies, requests, held, outgoing = panel
    page.get_by_role("tab", name="SkyPilot TPU").click()
    check = page.locator("button.sky-open")
    pw.expect(check).to_be_visible()
    replies[DASHBOARD] = None
    with page.expect_request(APP + "/api/v2" + DASHBOARD):
        check.click()
    replies[DASHBOARD] = 403
    page.get_by_role("button", name="刷新", exact=True).click()
    pw.expect(page.locator(".sky-panel")).to_contain_text("没有 SkyPilot 入口权限")
    held.pop().fulfill(json={"configured": True, "url": TARGET})
    page.wait_for_function("pendingChecks === 0")
    assert requests.count(DASHBOARD) == 3
    assert not page.locator(".sky-panel a, .sky-open").count() and not outgoing
    assert page.evaluate("!ui.skyDashboard.url")


def test_no_link_for_unavailable_or_unsafe_targets(panel):
    page, replies, _, _, outgoing = panel
    for result, message in [
        (401, "尚未登录"),
        (403, "没有 SkyPilot 入口权限"),
        (503, "无法核验"),
        ({"configured": False, "reason": "missing"}, "尚未配置"),
        ({"configured": False, "reason": "disabled"}, "已停用"),
        ({"configured": False, "reason": "forbidden"}, "没有 SkyPilot 入口权限"),
        ({"configured": False, "reason": "server_only"}, "本地模式"),
        *[
            ({"configured": True, "url": raw}, "配置无效")
            for raw in [
                "javascript:alert(1)",
                "https://user:pass@sky.example.test",
                TARGET + "?id=1",
                TARGET + "#part",
                "https://sky.example.test:bad",
                "//sky.example.test",
            ]
        ],
    ]:
        replies[DASHBOARD] = result
        page.get_by_role("tab", name="SkyPilot TPU").click()
        pw.expect(page.locator(".sky-panel")).to_contain_text(message)
        assert not page.locator(".sky-open").count() and not outgoing
    replies[DASHBOARD] = {"configured": True, "transportSecure": True, "url": "http://sky.test/"}
    page.get_by_role("tab", name="SkyPilot TPU").click()
    pw.expect(page.locator(".sky-panel")).to_contain_text("请勿在此地址登录")
    assert not page.locator(".sky-panel a, .sky-open").count() and not outgoing
    replies["/server/session"] = {"configured": False}
    replies["/overview"].pop("team")
    page.reload()
    page.get_by_role("button", name="监控中心").click()
    page.get_by_role("tab", name="SkyPilot TPU").click()
    pw.expect(page.locator(".sky-panel")).to_contain_text("本地模式")


def test_reentry_team_switch_revocation_and_logout_races(panel):
    page, replies, requests, held, outgoing = panel
    sky = page.get_by_role("tab", name="SkyPilot TPU")
    check = page.locator("button.sky-open")
    sky.click()
    pw.expect(check).to_be_visible()
    page.locator('[data-view="home"]').click()
    pw.expect(page.locator(".hub")).to_be_visible()
    assert page.evaluate("ui.skyDashboard === null")
    replies[DASHBOARD] = None
    with page.expect_request(APP + "/api/v2" + DASHBOARD):
        page.locator('[data-view="monitor"]').click()
    pw.expect(page.locator(".monitor-panel-loading")).to_be_visible()
    assert not page.locator(".sky-open").count()
    # Same cursor, same role: switching enterprise or team must still invalidate the request.
    principal = replies["/server/status"]["principal"]
    principal.update(corpId="other", teamId="b", team="b")
    replies[DASHBOARD] = {"configured": False, "reason": "missing"}
    pw.expect(page.locator(".sky-panel")).to_contain_text("尚未配置")
    assert requests.count(DASHBOARD) == 3
    held.pop().fulfill(json={"configured": True, "url": TARGET})
    page.wait_for_function("pendingChecks === 0")
    assert page.evaluate("ui.skyDashboard.reason === 'missing'")
    replies[DASHBOARD] = {"configured": True, "url": TARGET}
    sky.click()
    pw.expect(check).to_be_visible()
    replies[DASHBOARD] = None
    with page.expect_request(APP + "/api/v2" + DASHBOARD):
        check.click()
    principal["permissions"] = []
    replies[DASHBOARD] = 403
    pw.expect(page.locator(".sky-panel")).to_contain_text("没有 SkyPilot 入口权限")
    held.pop().fulfill(json={"configured": True, "url": TARGET})
    page.wait_for_function("pendingChecks === 0")
    pw.expect(page.locator(".sky-open")).to_have_count(0)
    principal["permissions"] = ["execute"]
    replies[DASHBOARD] = {"configured": True, "url": TARGET}
    pw.expect(check).to_be_visible()
    replies[DASHBOARD] = replies["/server/logout"] = None
    with page.expect_request(APP + "/api/v2" + DASHBOARD):
        check.click()
    with page.expect_request(APP + "/api/v2/server/logout"):
        page.get_by_role("button", name="退出").click()
    held[0].fulfill(json={"configured": True, "url": TARGET})
    page.wait_for_function("pendingChecks === 0")
    assert not page.locator(".sky-open").count() and not outgoing
    replies["/server/session"] = {"configured": True, "authenticated": False, "ready": True}
    held[1].fulfill(json={"ok": True})
    pw.expect(page.get_by_role("button", name="使用钉钉登录")).to_be_visible()


def test_stale_session_response_cannot_launch_after_same_scope_reentry(panel):
    page, replies, requests, held, outgoing = panel
    sky = page.get_by_role("tab", name="SkyPilot TPU")
    sky.click()
    session = replies["/server/session"]
    check = page.locator("button.sky-open")
    pw.expect(check).to_be_visible()
    replies["/server/session"] = None
    with page.expect_request(APP + "/api/v2/server/session"):
        check.click()
    page.get_by_role("tab", name="Kernels 监控").click()
    pw.expect(page.get_by_role("region", name="跨 Run 对比")).to_be_visible()
    replies["/server/session"] = session
    replies[DASHBOARD] = 403
    sky.click()
    pw.expect(page.locator(".sky-panel")).to_contain_text("没有 SkyPilot 入口权限")
    held.pop().fulfill(json=session)
    page.wait_for_function("pendingChecks === 0")
    assert requests.count(DASHBOARD) == 3
    assert not page.locator(".sky-open").count() and not outgoing


def test_changed_session_and_insecure_downgrade_cannot_launch(panel):
    page, replies, _, _, outgoing = panel
    sky = page.get_by_role("tab", name="SkyPilot TPU")
    check = page.locator("button.sky-open")
    session = replies["/server/session"]
    for update, message in [
        ({"principal": dict(session["principal"], corpId="other")}, "会话已切换"),
        ({"principal": dict(session["principal"], teamId="other")}, "会话已切换"),
        ({"principal": dict(session["principal"], member="another")}, "会话已切换"),
        ({"authenticated": False}, "尚未登录"),
    ]:
        sky.click()
        pw.expect(check).to_be_visible()
        replies["/server/session"] = dict(session, **update)
        check.click()
        pw.expect(page.locator(".sky-panel")).to_contain_text(message)
        assert not check.count() and not outgoing
        replies["/server/session"] = session
    sky.click()
    pw.expect(check).to_be_visible()
    replies[DASHBOARD] = {"configured": True, "url": "http://sky.example.test"}
    check.click()
    pw.expect(page.locator(".sky-panel")).to_contain_text("请勿在此地址登录")
    assert not outgoing


def test_expired_user_activation_offers_rechecked_same_tab_navigation(panel):
    page, replies, requests, _, outgoing = panel
    sky = page.get_by_role("tab", name="SkyPilot TPU")
    check = page.locator("button.sky-open")
    fallback = page.get_by_role("button", name="重新核验并在当前页打开")
    # Delay completion inside Chromium: evaluating from the driver can itself
    # renew transient user activation between the two requests.
    page.evaluate("""() => {
        const request = api;
        window.api = async (...args) => {
            const result = await request(...args);
            if (args[0] === '/server/session' && window.delayCheck) {
                window.delayCheck = false;
                while (navigator.userActivation.isActive)
                    await new Promise(resolve => setTimeout(resolve, 100));
            }
            return result;
        };
    }""")
    for result in [403, {"configured": True, "url": TARGET}]:
        sky.click()
        pw.expect(check).to_be_visible()
        page.evaluate("window.delayCheck = true")
        check.click()
        page.evaluate("""async () => {
            const deadline = Date.now() + 10000;
            while (pendingChecks && Date.now() < deadline)
                await new Promise(resolve => setTimeout(resolve, 100));
        }""")
        pw.expect(page.locator(".sky-panel")).to_contain_text("核验耗时较长")
        pw.expect(fallback).to_be_visible()
        assert not outgoing
        replies[DASHBOARD] = result
        fallback.press("Enter")
        if result == 403:
            pw.expect(page.locator(".sky-panel")).to_contain_text("没有 SkyPilot 入口权限")
            assert not outgoing
            replies[DASHBOARD] = {"configured": True, "url": TARGET}
    page.wait_for_url(TARGET)
    assert requests.count(DASHBOARD) == 6
    assert len(outgoing) == 1 and not page.evaluate("document.referrer")
    assert not {"referer", "authorization", "cookie"}.intersection(outgoing[0].all_headers())
