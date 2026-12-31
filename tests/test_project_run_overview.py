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
        hub.save_run_metadata(token, "run-fow-self-dev", {"title": "FOW hot-loading work", "status": "in_progress"})

        overview = hub.project_overview(token, "proj-product")
        assert overview["scope"] == "project"
        assert overview["owner"] == "product-owner"
        assert overview["features"] == [{"title": "Feature A", "status": "planned"}]
        assert [run["runId"] for run in overview["runs"]] == ["run-product"]
        assert all("FOW" not in json.dumps(value) for value in overview.values())
    finally:
        hub.close()


def test_hub_project_overview_excludes_pending_orphan_index(tmp_path):
    cfg = {"DINGTALK_CORP_ID": "corp-overview-pending"}
    members = {"u-alice": {"corpId": cfg["DINGTALK_CORP_ID"], "team": "alpha", "handle": "alice", "role": "author"}}
    hub = Hub(tmp_path / "hub.sqlite", cfg, members, memory_root=tmp_path / "hub_mem")
    token = secrets.token_urlsafe(16)
    hub.sessions[key(token)] = ("u-alice", time.time() + 600)
    try:
        hub.create_project(token, {"projectId": "proj-product", "name": "Product project"})
        hub.save_run_metadata(
            token,
            "run-pending-orphan",
            {"projectId": "proj-product", "taskId": "missing-task", "title": "Orphan run"},
        )

        pending = hub.db.execute(
            "SELECT reason FROM fow_migration_pending WHERE run_id=?",
            ("run-pending-orphan",),
        ).fetchone()
        assert pending["reason"] == "missing_parent"
        assert hub.db.execute(
            "SELECT project_id FROM fow_run_index WHERE run_id=?",
            ("run-pending-orphan",),
        ).fetchone()["project_id"] == "proj-product"
        assert hub.project_overview(token, "proj-product")["runs"] == []
    finally:
        hub.close()


def test_project_switch_ignores_stale_task_and_overview_responses(tmp_path):
    pw = pytest.importorskip("playwright.sync_api")
    cfg = {"DINGTALK_CORP_ID": "corp-overview-race"}
    members = {"u-alice": {"corpId": cfg["DINGTALK_CORP_ID"], "team": "alpha", "handle": "alice", "role": "author"}}
    hub = Hub(tmp_path / "hub.sqlite", cfg, members, memory_root=tmp_path / "hub_mem")
    token = secrets.token_urlsafe(16)
    hub.sessions[key(token)] = ("u-alice", time.time() + 600)
    hub.create_project(token, {"projectId": "proj-a", "name": "Project A"})
    hub.create_project(token, {"projectId": "proj-b", "name": "Project B"})
    hub_httpd = ThreadingHTTPServer(("127.0.0.1", 0), fow_server.make_handler(hub))
    hub_thread = threading.Thread(target=hub_httpd.serve_forever, daemon=True)
    hub_thread.start()

    class SpyClient:
        def request(self, path, body=None, token=None, timeout=10):
            from urllib.request import Request, urlopen

            raw = None if body is None else json.dumps(body).encode()
            req = Request(
                f"http://127.0.0.1:{hub_httpd.server_port}{path}",
                data=raw,
                method="GET" if body is None else "POST",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                },
            )
            with urlopen(req, timeout=timeout) as response:
                return json.load(response)

    server = thread = store = None
    try:
        server, thread, store, _ = _start_desktop_server(
            tmp_path, "overview-race", SpyClient(), token, hub.member("u-alice")
        )
        with pw.sync_playwright() as playwright:
            browser = _launch_browser(playwright)
            try:
                page = browser.new_page(viewport={"width": 1380, "height": 960})
                page.goto(f"http://127.0.0.1:{server.server_port}/")
                page.locator('nav [data-view="projects"]').click()
                page.locator('[data-project-select="proj-a"]').wait_for()
                result = page.evaluate(
                    """async () => {
                      const st = ui.projectsState;
                      const originalApi = window.api;
                      const pending = new Map();
                      window.api = (path) => new Promise((resolve) => {
                        const queue = pending.get(path) || [];
                        queue.push(resolve);
                        pending.set(path, queue);
                      });
                      const take = (path) => pending.get(path).shift();
                      const response = (path, value) => take(path)(value);

                      st.selectedProjectId = "proj-a";
                      const aTasks = loadProjectTasks("proj-a", { silentRender: true, silentToast: true });
                      const aOverview = loadProjectOverview("proj-a", { silentRender: true, silentToast: true });
                      st.selectedProjectId = "proj-b";
                      const bTasks = loadProjectTasks("proj-b", { silentRender: true, silentToast: true });
                      const bOverview = loadProjectOverview("proj-b", { silentRender: true, silentToast: true });
                      await new Promise((resolve) => setTimeout(resolve, 0));
                      response("/tasks?projectId=proj-b", { tasks: [{ taskId: "task-b", projectId: "proj-b" }] });
                      response("/projects/proj-b/overview", { scope: "project", project: { projectId: "proj-b" }, runs: [] });
                      await Promise.all([bTasks, bOverview]);
                      response("/tasks?projectId=proj-a", { tasks: [{ taskId: "task-a", projectId: "proj-a" }] });
                      response("/projects/proj-a/overview", { scope: "project", project: { projectId: "proj-a" }, runs: [] });
                      await Promise.all([aTasks, aOverview]);
                      window.api = originalApi;
                      return {
                        taskProject: st.tasksLoadedFor,
                        taskIds: st.tasks.map((task) => task.taskId),
                        overviewProject: st.projectOverviewFor,
                      };
                    }"""
                )
                assert result == {
                    "taskProject": "proj-b",
                    "taskIds": ["task-b"],
                    "overviewProject": "proj-b",
                }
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
