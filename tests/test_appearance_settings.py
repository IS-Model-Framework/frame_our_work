"""Tests for Appearance Settings inside Settings (Light/Dark explicit switching)."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from urllib.request import urlopen

import pytest
from web_test_support import wait_for_local_server

import fow
from fow import FowStore
from fow.api.http import serve
from fow.update import APP_VERSION

STATIC_ROOT = Path(__file__).parents[1] / "fow/web"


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
    store = FowStore(tmp_path / "appearance.db")
    server = serve(store, port=0, static_root=STATIC_ROOT)
    server.api.executor.providers.catalog = lambda: []
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        wait_for_local_server(server, thread=thread, name="appearance live server")
        yield server
    finally:
        server.shutdown()
        server.server_close()
        server.executor.close()
        store.close()


def test_sidebar_theme_toggle_removed_and_version_matches_runtime(live_server):
    html = (STATIC_ROOT / "index.html").read_text(encoding="utf-8")
    css = (STATIC_ROOT / "styles.css").read_text(encoding="utf-8")
    app = (STATIC_ROOT / "app.js").read_text(encoding="utf-8")
    ws = (STATIC_ROOT / "workspace.js").read_text(encoding="utf-8")

    assert "theme-toggle" not in html
    assert "toggle-theme" not in html
    assert "深色模式" not in html
    assert ".theme-toggle" not in css
    assert ".theme-label" not in css
    assert "toggle-theme" not in app
    assert "外观设置" in ws
    assert 'data-theme-mode="light"' in ws
    assert 'data-theme-mode="dark"' in ws
    assert fow.__version__ == APP_VERSION

    base = f"http://127.0.0.1:{live_server.server_port}"
    with urlopen(f"{base}/api/v2/health") as resp:
        health = json.loads(resp.read().decode("utf-8"))
    assert health["ok"] is True
    assert health["version"] == APP_VERSION


def test_appearance_settings_light_and_dark_switching_and_persistence(live_server):
    pw = pytest.importorskip("playwright.sync_api")
    base = f"http://127.0.0.1:{live_server.server_port}"

    with pw.sync_playwright() as playwright:
        browser = _launch_browser(playwright)
        try:
            context = browser.new_context(
                viewport={"width": 1380, "height": 900},
                color_scheme="light",
            )
            page = context.new_page()
            page.set_default_timeout(10000)
            page_errors: list[str] = []
            console_errors: list[str] = []
            page.on("pageerror", lambda err: page_errors.append(str(err)))
            page.on(
                "console",
                lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
            )

            page.goto(base + "/")
            page.locator("#local b").wait_for()

            # Sidebar must not render a standalone dark mode toggle
            assert page.locator(".sidebar .theme-toggle").count() == 0
            assert page.locator('.sidebar [data-action="toggle-theme"]').count() == 0
            assert "深色模式" not in page.locator(".sidebar").inner_text()
            assert f"v{APP_VERSION}" in page.locator("#local").inner_text()

            # Open Settings -> verify Appearance Settings section with both Light and Dark options
            page.locator('.sidebar-bottom [data-view="settings"]').click()
            section = page.locator(".appearance-settings")
            section.wait_for()
            assert "外观设置" in section.inner_text()

            light_btn = section.locator('[data-action="set-theme"][data-theme-mode="light"]')
            dark_btn = section.locator('[data-action="set-theme"][data-theme-mode="dark"]')
            status_chip = section.locator("[data-theme-status]")

            assert light_btn.is_visible()
            assert dark_btn.is_visible()
            assert "浅色模式" in light_btn.inner_text()
            assert "深色模式" in dark_btn.inner_text()
            assert light_btn.locator("svg.icon").count() >= 1
            assert dark_btn.locator("svg.icon").count() >= 1

            # Initial Light mode state
            assert light_btn.get_attribute("aria-pressed") == "true"
            assert dark_btn.get_attribute("aria-pressed") == "false"
            assert status_chip.inner_text().strip() == "当前：浅色模式"
            assert page.evaluate("document.documentElement.dataset.theme || ''") == ""

            # Switch explicitly to Dark mode -> immediate update + localStorage persistence
            dark_btn.click()
            assert page.evaluate("document.documentElement.dataset.theme") == "dark"
            assert page.evaluate("localStorage.getItem('fow.theme')") == "dark"
            assert dark_btn.get_attribute("aria-pressed") == "true"
            assert light_btn.get_attribute("aria-pressed") == "false"
            assert status_chip.inner_text().strip() == "当前：深色模式"

            # Reload -> Dark mode persists and Settings reflects Dark active
            page.reload()
            page.locator('.sidebar-bottom [data-view="settings"]').wait_for()
            assert page.evaluate("document.documentElement.dataset.theme") == "dark"
            page.locator('.sidebar-bottom [data-view="settings"]').click()
            section.wait_for()
            assert dark_btn.get_attribute("aria-pressed") == "true"
            assert light_btn.get_attribute("aria-pressed") == "false"
            assert status_chip.inner_text().strip() == "当前：深色模式"

            # Switch explicitly back to Light mode -> immediate update + localStorage persistence
            light_btn.click()
            assert page.evaluate("document.documentElement.dataset.theme || ''") == ""
            assert page.evaluate("localStorage.getItem('fow.theme')") == "light"
            assert light_btn.get_attribute("aria-pressed") == "true"
            assert dark_btn.get_attribute("aria-pressed") == "false"
            assert status_chip.inner_text().strip() == "当前：浅色模式"

            # Reload -> Light mode persists
            page.reload()
            page.locator('.sidebar-bottom [data-view="settings"]').wait_for()
            assert page.evaluate("document.documentElement.dataset.theme || ''") == ""
            assert page.evaluate("localStorage.getItem('fow.theme')") == "light"
            page.locator('.sidebar-bottom [data-view="settings"]').click()
            section.wait_for()
            assert light_btn.get_attribute("aria-pressed") == "true"
            assert dark_btn.get_attribute("aria-pressed") == "false"

            # Narrow viewport check (640x900)
            page.set_viewport_size({"width": 640, "height": 900})
            page.wait_for_timeout(120)
            overflow = page.evaluate(
                "() => document.documentElement.scrollWidth > document.documentElement.clientWidth + 2"
            )
            assert not overflow, "Settings view overflowed horizontally at 640px width"

            assert not page_errors, page_errors
            assert not console_errors, console_errors
        finally:
            browser.close()
