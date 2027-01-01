"""Run a real WebView2 desktop twice with a throwaway database."""

import argparse
import ctypes
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.request import ProxyHandler, build_opener

import psutil
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]


def available_port(*, excluding=()):
    while True:
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        if port not in excluding:
            return port


def wait_for_debug_endpoint(process, cdp_url, app_url):
    opener = build_opener(ProxyHandler({}))
    deadline = time.monotonic() + 75
    while time.monotonic() < deadline and process.poll() is None:
        try:
            with opener.open(f"{cdp_url}/json/list", timeout=1) as response:
                if any(target.get("url") == app_url for target in json.load(response)):
                    return
        except OSError:
            pass
        time.sleep(0.1)
    raise RuntimeError(
        "Desktop WebView2 did not expose the app within 75s "
        f"(desktop exit status: {process.poll()}). Verify pywebview, Edge WebView2 Runtime, "
        "and an interactive Windows desktop are available."
    )


def close_desktop(process):
    """Post the native close message to this app's top-level window only."""
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    user32.IsWindowVisible.argtypes = (wintypes.HWND,)
    user32.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    user32.EnumWindows.argtypes = (callback_type, wintypes.LPARAM)
    pids = {process.pid, *[c.pid for c in psutil.Process(process.pid).children()]}
    user32.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    posted = False

    @callback_type
    def visit(hwnd, _):
        nonlocal posted
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value in pids and user32.IsWindowVisible(hwnd):
            title = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(hwnd, title, len(title))
            if "Frame Our Work" not in title.value:
                return True
            posted = bool(user32.PostMessageW(hwnd, 0x0010, 0, 0))  # WM_CLOSE
            return False
        return True

    user32.EnumWindows(visit, 0)
    assert posted, "Could not close the native window"
    assert process.wait(timeout=15) == 0, "Desktop did not shut down cleanly"


def wait_for_webview(browser, app_url):
    from playwright.sync_api import TimeoutError as PlaywrightTimeout

    deadline = time.monotonic() + 10
    while browser.is_connected() and time.monotonic() < deadline:
        for context in browser.contexts:
            for page in context.pages:
                if page.url == app_url:
                    return page
            try:
                # Pump CDP events while waiting for discovery or navigation.
                if context.pages:
                    context.pages[0].wait_for_url(app_url, timeout=250)
                else:
                    context.wait_for_event("page", timeout=250)
            except PlaywrightTimeout:
                pass
    raise RuntimeError("Playwright did not attach to the desktop app's WebView target")


@contextmanager
def launch(pw, exe, db, *, team=False):
    app = available_port()
    debug = available_port(excluding=(app,))
    url = f"http://127.0.0.1:{app}/"
    cdp = f"http://127.0.0.1:{debug}"
    env = {
        **os.environ,
        "PYWEBVIEW_GUI": "edgechromium",
        "NO_PROXY": "localhost,127.0.0.1",
        "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS": f"--remote-debugging-address=127.0.0.1 --remote-debugging-port={debug}",
    }
    cmd = [str(exe)] if exe else [sys.executable, str(ROOT / "fow_app.py")]
    if not team:
        cmd.append("--no-server")
    proc = subprocess.Popen([*cmd, "--db", str(db), "--port", str(app)], env=env)
    try:
        wait_for_debug_endpoint(proc, cdp, url)
        browser = pw.chromium.connect_over_cdp(cdp, timeout=6000)
        page = wait_for_webview(browser, url)
        page.set_default_timeout(6000)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        yield page
        assert not errors, errors
    finally:
        if proc.poll() is None:
            close_desktop(proc)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--exe", type=Path)
    parser.add_argument("--screenshots", type=Path, default=ROOT / "artifacts" / "webview")
    args = parser.parse_args()
    args.screenshots.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
        db = Path(tmp) / "work.db"

        def shot(name):
            page.locator("body:not([aria-busy])").wait_for()
            page.screenshot(path=args.screenshots / (name + ".png"), full_page=True)

        def click(name):
            page.get_by_role("button", name=name, exact=True).click()
            page.locator("body:not([aria-busy])").wait_for()

        def create(title, reduction, *, simulated=False):
            # Legacy profiles remain API-only. Exercise them through the contract gate.
            page.evaluate(
                """async ([title,ratio,profile])=>{const w=await api('/works',{title,objective:'Attention',targetRatio:ratio,profile,maxTrials:8});await sync(true);navigate('detail',w.work_id)}""",
                [
                    title,
                    1 - reduction / 100,
                    "pallas-sim-v2" if simulated else "numpy-attention-v1",
                ],
            )
            click("确认并冻结合同")
            page.locator(".status.contract_frozen").wait_for()
            if not simulated:
                shot("01-create")

        def snapshot():
            click("导出运行记录")
            data = json.loads(page.locator("#snapshot").input_value())
            page.locator('#dialog [data-action="close"]').click()
            page.locator("body:not([aria-busy])").wait_for()
            assert data["trusted"] is False
            if data["work"]["status"] in ("archived", "no_winner", "waiting_approval"):
                name = data["work"]["contract"]["workload"]["kernel"]
                (args.screenshots / (name + ".json")).write_text(
                    json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
                )
            return data["work"]

        def finish():
            page.locator(".status.waiting_approval, .status.no_winner").wait_for(timeout=35000)
            page.locator(".status.running").wait_for(state="hidden")

        def archive():
            button = page.locator("[data-action=confirm]")
            tag = button.inner_text().split()[-1]
            assert tag.startswith("#")
            button.click()
            assert tag in page.locator("#dialog").inner_text()
            click("确认此配置")
            click("归档配置")
            page.locator(".status.archived").wait_for()

        with launch(pw, args.exe, db) as page:
            page.get_by_text("还没有任务，从模板新建。", exact=True).first.wait_for()
            shot("00-home")
            page.locator('[data-action="new"]').click()
            page.locator("body:not([aria-busy])").wait_for()
            page.fill("[name=title]", "不创建")
            click("取消")
            click("刷新")
            assert not page.locator(".run-row").count()
            create("Attention 分块与布局优化", 10)
            click("单步")
            page.locator(".status.baseline_ready").wait_for()
            shot("02-baseline")
            click("开始搜索")
            page.locator(".trial-list .trial:not(.header-row) strong").first.wait_for()
            page.wait_for_function(
                'document.querySelector(".trial-list strong")?.innerText !== "—"'
            )
            click("暂停")
            stopped = snapshot()
            assert 0 < len(stopped["trials"]) < 8
            shot("03-paused")

        with launch(pw, args.exe, db) as page:
            page.locator(".run-row").first.click()
            assert snapshot()["trials"] == stopped["trials"]
            click("继续运行")
            finish()
            result = snapshot()
            assert len(result["trials"]) == 8
            assert result["trials"][: len(stopped["trials"])] == stopped["trials"]
            assert result["verification"], (
                "No measured CPU winner; inspect the timings, do not promote"
            )
            assert result["verification"]["gate"]["pairs"] == 7
            assert len(result["verification"]["receipt"]["metrics"]["samplesMs"]) == 7
            assert page.locator(".trial-list .trial:not(.header-row)").count() == 8
            page.locator('.hit[data-select="4"]').click()
            assert "#05" in page.locator(".inspect-title").first.inner_text()
            assert page.locator(".params s").count() > 0
            shot("04-trace")
            page.locator("summary").filter(has_text="候选分支").click()
            page.locator('.branch[data-select="3"]').click()
            assert page.locator(".branch.picked").count() == 1
            assert "#04" in page.locator(".inspect-title").first.inner_text()
            shot("04-branches")
            page.locator('.branch[data-select="4"]').click()
            page.locator("[data-action=receipt]").first.click()
            assert json.loads(page.locator("#snapshot").input_value())["candidate"]["payload"][
                "parentCandidateId"
            ]
            page.keyboard.press("Escape")
            page.locator(".tabs [data-tab=report]").click()
            page.locator("details summary").last.click()
            shot("05-verify")
            print("CPU:", json.dumps(result["verification"], ensure_ascii=False))
            archive()
            assert snapshot()["status"] == "archived"
            click("优化输出投影")
            page.fill("[name=speedup]", "1.15")
            click("创建合同草稿")
            click("确认并冻结合同")
            click("开始运行")
            finish()
            stage2 = snapshot()
            assert (
                stage2["contract"]["workload"]["parent"]["candidateId"]
                == result["verification"]["candidateId"]
            )
            assert stage2["trials"][0]["result"]["metrics"]["config"].keys() == {
                "fuse",
                "columns",
                "pack",
            }
            shot("06-inheritance")
            create("Pallas 分块与预取模拟", 10, simulated=True)
            click("单步")
            click("模型提案")
            brief = page.locator("#brief").input_value()
            proposal = json.loads(brief.split("格式示例：")[-1])
            proposal["candidates"] = [{"tile": 256, "pipeline": 4, "prefetch": 1}]
            shot("07-proposal")
            page.fill("#proposal", "{}")
            click("加入本轮")
            page.locator("#modal-error:not([hidden])").wait_for()
            page.fill("#proposal", json.dumps(proposal))
            click("加入本轮")
            click("继续运行")
            finish()
            page.locator('.trial[data-select="0"]').click()
            assert "内存超限" in page.locator(".inspector").first.inner_text()
            assert page.locator(".trial .bad").count() >= 1
            shot("07-failure")
            page.locator("summary").filter(has_text="候选分支").click()
            page.locator('.branch[data-select="4"]').click()
            assert "失败配置" in page.locator(".generation").nth(1).inner_text()
            shot("07-feedback")
            page.locator(".tabs [data-tab=events]").click()
            assert page.get_by_text("选择策略", exact=True).count() >= 2
            shot("08-events")
            archive()
            click("经验库")
            assert page.locator(".entry").count() >= 2
            create("Pallas 严格阈值对照", 50, simulated=True)
            click("开始运行")
            finish()
            assert page.locator(".status.no_winner").count() == 1
            assert not page.locator("[data-action=confirm]").count()
            assert "历史经验" in page.locator(".trial-list").inner_text()
            page.locator(".tabs [data-tab=report]").click()
            shot("09-no-winner")
            page.locator('nav [data-view="home"]').click()
            assert page.locator(".run-row").count() >= 2
            shot("10-workspace")
            page.locator(".run-row").first.click()
            page.set_viewport_size({"width": 850, "height": 680})
            page.locator(".tabs [data-tab=trace]").click()
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            shot("11-narrow")
            assert not page.get_by_role("button", name="本机执行器", exact=True).count()
        print(
            "PASS: WebView2 CPU benchmark, pause/restart, candidate lineage, confirmation, inherited projection, manual proposal, failure, archive, warm start, no winner"
        )


if __name__ == "__main__":
    main()
