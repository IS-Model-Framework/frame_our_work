"""Focused scope tests for Project Overview and the separate FOW monitor panel."""

from __future__ import annotations

import json
import secrets
import threading
import time
from http.server import ThreadingHTTPServer

import pytest
from test_projects_tasks_ui import _launch_browser, _save_shot, _start_desktop_server

from fow.runtime import FowRuntime
from server import fow_server
from server.fow_server import Hub, key


def test_hub_project_overview_excludes_unlinked_fow_records(tmp_path):
    cfg = {"DINGTALK_CORP_ID": "corp-overview"}
    members = {"u-alice": {"corpId": cfg["DINGTALK_CORP_ID"], "team": "alpha", "handle": "alice", "role": "author"}}
    hub = Hub(tmp_path / "hub.sqlite", cfg, members, memory_root=tmp_path / "hub_mem")
    token = secrets.token_urlsafe(16)
    hub.sessions[key(token)] = ("u-alice", time.time() + 600)
    try:
        hub.create_project(
            token,
            {
                "projectId": "proj-product",
                "name": "Product project",
                "metadata": {
                    "owner": "product-owner",
                    "features": [{"title": "Feature A", "status": "planned"}],
                    "backlog": ["Backlog item"],
                    "evidence": ["Evidence item"],
                    "artifacts": ["Artifact item"],
                    "nextActions": ["Next action"],
                    "needsHuman": ["Choose release window"],
                },
            },
        )
        hub.create_task(token, "proj-product", {"taskId": "task-product", "title": "Product task"})
        hub.save_run_metadata(token, "run-product", {"projectId": "proj-product", "taskId": "task-product", "title": "Product run"})
        hub.save_run_metadata(
            token,
            "run-pending-parent",
            {"projectId": "proj-product", "taskId": "task-not-confirmed", "title": "Pending run"},
        )
        hub.save_run_metadata(token, "run-fow-self-dev", {"title": "FOW hot-loading work", "status": "in_progress"})

        overview = hub.project_overview(token, "proj-product")
        assert overview["scope"] == "project"
        assert overview["owner"] == "product-owner"
        assert overview["features"] == [{"title": "Feature A", "status": "planned"}]
        assert [run["runId"] for run in overview["runs"]] == ["run-product"]
        pending = hub.list_migration_pending(token)
        assert [item["runId"] for item in pending["items"]] == ["run-pending-parent"]
        assert all("FOW" not in json.dumps(value) for value in overview.values())
    finally:
        hub.close()


def test_project_overview_ignores_stale_cross_project_response(tmp_path):
    pw = pytest.importorskip("playwright.sync_api")
    cfg = {
        "DINGTALK_CORP_ID": "corp-overview-race",
        "DINGTALK_CLIENT_ID": "app-overview-race",
        "DINGTALK_CLIENT_SECRET": "secret-overview-race",
        "DINGTALK_REDIRECT_URI": "https://hub.example/api/v1/auth/dingtalk/callback",
    }
    members = {"u-alice": {"corpId": cfg["DINGTALK_CORP_ID"], "team": "alpha", "handle": "alice", "role": "author"}}
    hub = Hub(tmp_path / "hub.sqlite", cfg, members, memory_root=tmp_path / "hub_mem")
    token = secrets.token_urlsafe(16)
    hub.sessions[key(token)] = ("u-alice", time.time() + 600)
    hub.create_project(token, {"projectId": "proj-a", "name": "Project A"})
    hub.create_project(token, {"projectId": "proj-b", "name": "Project B"})
    hub_httpd = ThreadingHTTPServer(("127.0.0.1", 0), fow_server.make_handler(hub))
    hub_thread = threading.Thread(target=hub_httpd.serve_forever, daemon=True)
    hub_thread.start()

    class DelayedClient:
        def __init__(self):
            self.delay_project_a = False

        def request(self, path, body=None, token=None, timeout=10):
            from urllib.request import Request, urlopen

            if self.delay_project_a and path == "/api/v2/projects/proj-a/overview":
                time.sleep(0.35)
            raw = None if body is None else json.dumps(body).encode()
            req = Request(
                f"http://127.0.0.1:{hub_httpd.server_port}{path}",
                data=raw,
                method="GET" if body is None else "POST",
                headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            )
            with urlopen(req, timeout=timeout) as response:
                return json.load(response)

    client = DelayedClient()
    server = thread = store = None
    try:
        server, thread, store, _ = _start_desktop_server(tmp_path, "overview-race", client, token, hub.member("u-alice"))
        base = f"http://127.0.0.1:{server.server_port}"
        with pw.sync_playwright() as playwright:
            browser = _launch_browser(playwright)
            try:
                page = browser.new_page(viewport={"width": 1380, "height": 960})
                page.goto(base + "/")
                page.locator('nav [data-view="projects"]').click()
                page.locator('[data-project-select="proj-a"]').wait_for()
                client.delay_project_a = True
                page.locator('[data-project-select="proj-a"]').click()
                page.locator('[data-project-select="proj-b"]').click()
                page.locator('[data-project-overview="ready"]').wait_for()
                page.wait_for_timeout(450)
                selected_classes = page.locator('[data-project-select="proj-b"]').get_attribute("class")
                assert selected_classes and "is-selected" in selected_classes
                assert page.locator('[data-project-overview="ready"]').is_visible()
            finally:
                browser.close()
    finally:
        if server:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
        if store:
            store.close()
        hub_httpd.shutdown()
        hub_httpd.server_close()
        hub_thread.join(timeout=5)
        hub.close()


def test_project_overview_and_fow_monitor_have_distinct_ui_scopes(tmp_path, monkeypatch):
    pw = pytest.importorskip("playwright.sync_api")
    cfg = {"DINGTALK_CORP_ID": "corp-overview-ui"}
    members = {"u-alice": {"corpId": cfg["DINGTALK_CORP_ID"], "team": "alpha", "handle": "alice", "role": "author"}}
    hub = Hub(tmp_path / "hub.sqlite", cfg, members, memory_root=tmp_path / "hub_mem")
    token = secrets.token_urlsafe(16)
    hub.sessions[key(token)] = ("u-alice", time.time() + 600)
    project = hub.create_project(
        token,
        {
            "projectId": "proj-product",
            "name": "Product project",
            "metadata": {
                "owner": "product-owner",
                "features": [{"title": "Product feature", "status": "verified"}],
                "backlog": ["Product backlog"],
                "evidence": ["Product evidence"],
                "artifacts": ["Product artifact"],
                "nextActions": ["Product next action"],
                "needsHuman": ["Product decision"],
            },
        },
    )
    hub.create_task(token, project["projectId"], {"taskId": "task-product", "title": "Product task"})
    hub_httpd = None
    server = thread = store = None
    try:
        class SpyClient:
            def request(self, path, body=None, token=None, timeout=10):
                from urllib.request import Request, urlopen
                raw = None if body is None else json.dumps(body).encode()
                req = Request(f"http://127.0.0.1:{hub_httpd.server_port}{path}", data=raw, method="GET" if body is None else "POST", headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
                with urlopen(req, timeout=timeout) as response:
                    return json.load(response)

        hub_httpd = ThreadingHTTPServer(("127.0.0.1", 0), fow_server.make_handler(hub))
        hub_thread = threading.Thread(target=hub_httpd.serve_forever, daemon=True)
        hub_thread.start()
        client = SpyClient()
        server, thread, store, _ = _start_desktop_server(tmp_path, "overview-ui", client, token, hub.member("u-alice"))
        FowRuntime(store).create_work(team_id="default", title="FOW self-development", objective="hot-loading", created_by="local-user")
        base = f"http://127.0.0.1:{server.server_port}"
        with pw.sync_playwright() as playwright:
            browser = _launch_browser(playwright)
            try:
                page = browser.new_page(viewport={"width": 1380, "height": 960})
                page.goto(base + "/")
                page.locator('nav [data-view="projects"]').click()
                page.locator('[data-project-select="proj-product"]').click()
                page.locator('[data-project-overview="ready"]').wait_for()
                overview_text = page.locator('[data-project-overview="ready"]').inner_text()
                assert "Product feature" not in overview_text
                assert "verified" in overview_text
                assert "Product backlog" in overview_text
                assert "FOW self-development" not in overview_text
                page.locator('nav [data-view="monitor"]').click()
                page.locator('[data-monitor-panel="fow"]').click()
                page.locator('[data-fow-monitor="true"]').wait_for()
                fow_text = page.locator('[data-fow-monitor="true"]').inner_text()
                assert "FOW self-development" in fow_text
                assert "Product feature" not in fow_text
                _save_shot(page, "project_run_overview_scope")
            finally:
                browser.close()
    finally:
        if server:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
        if store:
            store.close()
        if hub_httpd:
            hub_httpd.shutdown()
            hub_httpd.server_close()
            hub_thread.join(timeout=5)
        hub.close()
