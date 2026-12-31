import os
import threading
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from fow import FowStore
from fow.api.http import serve

WEB = Path(__file__).parents[1] / "fow" / "web"
EDGE = Path("C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe")


@pytest.fixture
def live_server(tmp_path):
    store = FowStore(tmp_path / "startup-latency.db")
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
    executable = None
    if not channel and not Path(playwright.chromium.executable_path).exists():
        if not EDGE.exists():
            pytest.skip("Install Playwright Chromium or set FOW_BROWSER_CHANNEL")
        executable = str(EDGE)
    return playwright.chromium.launch(channel=channel, executable_path=executable, headless=True)


def _api_path(request):
    return urlsplit(request.url).path


def test_startup_and_deferred_views_request_paths(live_server):
    pw = pytest.importorskip("playwright.sync_api")
    base = f"http://127.0.0.1:{live_server.server_port}"
    with pw.sync_playwright() as playwright:
        browser = _launch_browser(playwright)
        try:
            page = browser.new_page()
            api_requests = []
            page.on(
                "request",
                lambda request: api_requests.append(_api_path(request))
                if "/api/v2/" in request.url
                else None,
            )
            page.goto(base + "/", wait_until="domcontentloaded")
            page.locator("body:not(.sign-in) #content .page").first.wait_for(timeout=10000)
            initial = list(api_requests)
            assert not {
                "/api/v2/bots",
                "/api/v2/bots/activity",
                "/api/v2/runs/compare",
            } & set(initial)
            print(f"startup_api_paths={initial}")

            with page.expect_response(lambda r: _api_path(r) == "/api/v2/bots"):
                with page.expect_response(lambda r: _api_path(r) == "/api/v2/bots/activity"):
                    page.locator('nav [data-view="bots"]').click()
            bots_view = api_requests[len(initial) :]
            assert set(bots_view) >= {"/api/v2/bots", "/api/v2/bots/activity"}
            print(f"bots_view_api_paths={bots_view}")

            before_monitor = len(api_requests)
            with page.expect_response(lambda r: _api_path(r) == "/api/v2/runs/compare"):
                with page.expect_response(lambda r: _api_path(r) == "/api/v2/bots"):
                    with page.expect_response(lambda r: _api_path(r) == "/api/v2/bots/activity"):
                        page.locator('nav [data-view="monitor"]').click()
            monitor_view = api_requests[before_monitor:]
            assert set(monitor_view) >= {
                "/api/v2/runs/compare",
                "/api/v2/bots",
                "/api/v2/bots/activity",
            }
            print(f"monitor_view_api_paths={monitor_view}")
        finally:
            browser.close()
