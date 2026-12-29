"""Real desktop browser, disposable local API and SQLite. No provider, login or run actions."""

import os
import threading
from pathlib import Path

import pytest

from fow import FowStore
from fow.api.http import serve


@pytest.fixture
def page(tmp_path, monkeypatch):
    pw = pytest.importorskip("playwright.sync_api")
    for key in ("FOW_PALLAS_REPO", "FOW_LLOSCOPE_REPO", "FOW_FLEX_DOCS", "FOW_RUN_ROOT"):
        monkeypatch.setenv(key, str(tmp_path / key))
    with pw.sync_playwright() as playwright:
        channel = os.getenv("FOW_BROWSER_CHANNEL")
        if not channel and not Path(playwright.chromium.executable_path).exists():
            if not Path("C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe").exists():
                pytest.skip("Install Playwright Chromium or set FOW_BROWSER_CHANNEL")
            channel = "msedge"
        browser = playwright.chromium.launch(channel=channel, headless=True)
        store = FowStore(tmp_path / "canvas.db")
        server = serve(store, port=0, static_root=Path(__file__).parents[1] / "fow/web")
        server.api.executor.providers.catalog = lambda: []
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            status, work = server.api.dispatch(
                "POST", "/api/v2/works", {"title": "DAG 交互测试", "objective": "仅检查画布"}
            )
            assert status == 201, work
            p = browser.new_page(viewport={"width": 1380, "height": 900})
            p.set_default_timeout(6000)
            errors = []
            p.on("pageerror", lambda error: errors.append(str(error)))
            p.goto(f"http://127.0.0.1:{server.server_port}/")
            p.locator(".task-title-cell button").first.wait_for()
            yield p
            assert not errors, errors
        finally:
            browser.close()
            server.shutdown()
            thread.join(2)
            server.server_close()
            server.executor.close()
            store.close()


def camera(page):
    return page.locator(".viewport .map").evaluate("""map => {
      const rect = map.getBoundingClientRect(), view = map.closest('.viewport').getBoundingClientRect();
      return [rect.width / map.offsetWidth, rect.x - view.x, rect.y - view.y];
    }""")


def shot(page, name):
    if folder := os.getenv("FOW_DAG_SCREENSHOTS"):
        page.screenshot(path=Path(folder) / f"{name}.png", full_page=True)


@pytest.mark.parametrize("structured", [False, True], ids=["run", "structured"])
def test_canvas(page, structured):
    if structured:
        page.locator('nav [data-view="templates"]').click()
        page.locator('[data-tpl-mode="structured"]').first.click()
    else:
        page.locator(".task-title-cell button").first.click()
    view = page.locator(".viewport")
    view.scroll_into_view_if_needed()
    page.evaluate("""() => {
      fitMap(); fitMap();
      window.wheels = [];
      document.addEventListener('wheel', e => wheels.push([e.isTrusted,e.ctrlKey,e.defaultPrevented]), {passive:true});
    }""")
    bounds = view.bounding_box()
    x, y = int(bounds["x"] + bounds["width"] * 0.32), int(bounds["y"] + bounds["height"] * 0.41)
    before = camera(page)
    page.mouse.move(x, y)
    page.keyboard.down("Control")
    page.mouse.wheel(0, -100)
    page.keyboard.up("Control")
    page.wait_for_function("wheels.length === 1")
    assert page.evaluate("wheels[0]") == [True, True, True]
    after = camera(page)
    assert after[0] == pytest.approx(before[0] * 1.2, abs=0.001)
    for index, pos in enumerate((x - bounds["x"], y - bounds["y"]), 1):
        assert (pos - before[index]) / before[0] == pytest.approx(
            (pos - after[index]) / after[0], abs=0.1
        )
    print("Edge", page.context.browser.version, "scale", before[0], after[0])
    shot(page, "structured-zoom" if structured else "run-zoom")
    page.locator('[data-zoom="1"]').click()
    assert camera(page)[0] > after[0]
    page.locator('[data-zoom="-1"]').click()
    assert camera(page) == pytest.approx(after, abs=0.01)
    for sign, bound in [(-1, 2), (1, 0.3)]:
        view.evaluate(
            """(v,sign) => {for(let i=0;i<20;i++) v.dispatchEvent(new WheelEvent('wheel', {
          ctrlKey:true,deltaY:sign*100,cancelable:true,clientX:600,clientY:500}));}""",
            sign,
        )
        assert camera(page)[0] == pytest.approx(bound, abs=0.001)
    page.locator('[data-zoom="0"]').click()
    assert camera(page) == pytest.approx(before, abs=0.1)
    page.mouse.move(bounds["x"] + 10, bounds["y"] + 10)
    page.mouse.down()
    page.mouse.move(bounds["x"] + 55, bounds["y"] + 35, steps=4)
    page.mouse.up()
    moved = camera(page)
    assert moved[1:] == pytest.approx([before[1] + 45, before[2] + 25], abs=1)
    page.evaluate("render()")
    assert camera(page) == pytest.approx(moved, abs=0.1)
    page.mouse.move(x, y)
    page.mouse.wheel(0, 120)
    page.wait_for_function("wheels.length === 2")
    assert page.evaluate("wheels[1]") == [True, False, False]
    assert camera(page) == pytest.approx(moved, abs=0.1)
    page.mouse.move(32, 92)
    page.keyboard.down("Control")
    page.mouse.wheel(0, -100)
    page.keyboard.up("Control")
    page.wait_for_function("wheels.length === 3")
    assert page.evaluate("wheels[2]") == [True, True, False]
    assert camera(page) == pytest.approx(moved, abs=0.1)
    page.set_viewport_size({"width": 840, "height": 680})
    page.locator('[data-zoom="0"]').click()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert view.locator(".map").bounding_box()["width"] <= view.bounding_box()["width"]
    shot(page, "structured-narrow" if structured else "run-narrow")


def test_structured_graph_edit_and_save(page):
    page.locator('nav [data-view="templates"]').click()
    page.locator('[data-tpl-mode="structured"]').first.click()
    page.locator("#struct-tpl-name").fill("DAG 冒烟")
    field = page.locator('[data-struct-row="1"] .struct-id-input')
    page.locator('[data-struct-node="1"]').click()
    assert field.evaluate("el => el === document.activeElement")
    assert page.locator('[data-struct-row="1"].is-selected').count() == 1
    assert page.locator(".mini-stage.is-upstream").count() == 1
    assert page.locator(".mini-stage.is-downstream").count() == 1
    assert page.locator("[data-structured] path.is-downstream").count() == 1
    shot(page, "structured-selection")
    page.locator('[data-zoom="1"]').click()
    previous = camera(page)
    cycle = page.locator('[data-struct-dep="0"][value="static"]')
    cycle.click()
    assert not cycle.is_checked()
    assert "循环" in page.locator("#struct-error").inner_text()
    assert not page.locator('[data-struct-dep="0"][value="contract"]').count()
    field.fill("contract")
    field.press("Tab")
    assert "重复" in page.locator("#struct-error").inner_text()
    page.locator('[data-action="save-structured-tpl"]').click()
    assert page.locator("#struct-error").is_visible()
    field.fill("")
    field.press("Tab")
    assert "不能为空" in page.locator("#struct-error").inner_text()
    field.fill("plan_A")
    field.press("Tab")
    assert page.locator('[data-struct-dep="2"][value="plan_A"]').is_checked()
    assert not page.locator('[data-struct-dep][value="initial"]').count()
    assert page.evaluate("structuredProblem([{id:'X',dependsOn:['X'],gateMode:'none'}])").endswith(
        "不能依赖自身。"
    )
    page.locator('[data-struct-idx="0"][data-struct-field="gateMode"]').select_option("both")
    assert "起止均验收" in page.locator('[data-struct-node="0"]').inner_text()
    assert camera(page) == pytest.approx(previous, abs=0.1)
    page.locator("#struct-add-bot").select_option("flex-initial")
    for _ in range(2):
        page.locator('[data-action="struct-add-row"]').click()
    page.locator('[data-struct-remove="1"]').click()
    assert not page.locator('[data-struct-dep][value="plan_A"]').count()
    assert camera(page) == pytest.approx(previous, abs=0.1)
    page.evaluate(
        "window.botAvatarHtml = (bot, size) => `<i data-test-avatar='${size}'></i>`; render()"
    )
    assert page.locator("[data-struct-node] [data-test-avatar]").count() == 4
    with page.expect_response(
        lambda r: r.url.endswith("/api/v2/templates") and r.request.method == "POST"
    ) as response:
        page.locator('[data-action="save-structured-tpl"]').click()
    assert response.value.status == 201
    saved = response.value.json()["bots"]
    assert saved[0]["gateMode"] == "both"
    assert len({b["id"] for b in saved}) == len(saved) == 4
    assert sum(b["botId"] == "flex-initial" and b["version"] == 2 for b in saved) == 2
    assert saved[1]["dependsOn"] == []
    assert (
        page.locator("[data-tpl-stage]").first.is_visible()
        or page.locator("[data-tpl-stage]").first.wait_for() is None
    )
    assert not page.locator("#error").is_visible()
