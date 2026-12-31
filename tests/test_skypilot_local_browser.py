"""Verify the local Dev login and SkyPilot monitor path in a real browser."""

import hashlib
import threading
from pathlib import Path

import pytest

from fow.api.http import serve
from fow.client_config import FowClientConfig
from fow.store import FowStore

pw = pytest.importorskip("playwright.sync_api")
WEB = Path(__file__).parents[1] / "fow" / "web"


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


def test_local_dev_login_passes_bearer_to_skypilot_monitor(browser, tmp_path, monkeypatch):
    monkeypatch.setenv("FOW_SKYPILOT_LOCAL_URL", "https://sky.example.test/tpu")
    monkeypatch.setenv("FOW_DEV_USERNAME", "dev-user")
    monkeypatch.setenv("FOW_DEV_PASSWORD_SHA256", hashlib.sha256(b"dev-password").hexdigest())
    store = FowStore(tmp_path / "work.db")
    server = serve(
        store,
        port=0,
        static_root=WEB,
        client_config=FowClientConfig("local", "https://team.invalid", None),
        config_path=tmp_path / "client_config.json",
    )
    context = browser.new_context(service_workers="block")
    page = context.new_page()
    requests = []
    page.on(
        "request",
        lambda request: requests.append(request)
        if request.url.endswith("/api/v2/skypilot/dashboard")
        else None,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        page.goto(f"http://127.0.0.1:{server.server_port}")
        page.locator("#dev-username").fill("dev-user")
        page.locator("#dev-password").fill("dev-password")
        page.get_by_role("button", name="Sign in").click()
        page.locator('.sidebar [data-view="skypilot"]').click()
        page.locator("button.sky-open").wait_for()

        assert requests
        assert requests[-1].all_headers()["authorization"].startswith("Bearer ")
        blocked = page.evaluate(
            """async () => {
                const response = await fetch('/api/v2/skypilot/dashboard', {
                    headers: {Authorization: 'Bearer invalid-browser-token'},
                });
                return {status: response.status, body: await response.json()};
            }"""
        )
        assert blocked == {
            "status": 401,
            "body": {
                "error": "FOW Dev session required",
                "blockedReason": "fow_session_required",
            },
        }
    finally:
        context.close()
        server.shutdown()
        server.server_close()
        server.executor.close()
        store.close()
