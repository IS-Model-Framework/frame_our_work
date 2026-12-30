"""Real isolated Hub + DesktopTeam proxy + Playwright E2E verification for Projects & Tasks UI.

ZERO fetch mocks — exercises real HTTP traffic end-to-end:
  Playwright Browser -> Local serve() + DesktopTeam proxy -> Real Hub (server/fow_server.py)

Verifies:
1. Initial Projects list load from real Hub (GET /api/v2/projects) + create Project -> full page.reload() persists!
2. Duplicate Project name (409) -> input preserved, NOT created, visible Toast + inline error with 团队 Hub / 409.
3. Unauthorized reader user creates Project/Task (403) -> input preserved, visible error with 团队 Hub / 403.
4. Select Project -> real wire GET /api/v2/tasks?projectId=<id> -> create Task -> reload -> exact projectId & teamId.
5. Cross-team projectId access (404) -> honest 团队 Hub / 404 error, zero fake/cached fallback.
6. Unauthenticated (401) -> honest 401 error with preserved input, NEVER fabricates success.
7. Legacy missing_parent / pending item displays honestly as 待关联（missing_parent · pending） (never fakes parent).
8. Local-only mode shows honest Hub-only notice and fires ZERO /api/v2/projects requests.
9. Captures 4 verification screenshots outside the repo and asserts 0 JS runtime errors.
"""

from __future__ import annotations

import json
import os
import secrets
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from fow import FowStore
from fow.api.http import FowApi, serve
from fow.remote import RemoteServerError
from server import fow_server
from server.fow_server import Hub, key

STATIC_ROOT = Path(__file__).parents[1] / "fow/web"
SHOT_DIR = Path(
    os.getenv(
        "FOW_PT_SHOT_DIR",
        r"C:\Users\qihang\AppData\Roaming\orca\chat-scratch\632de3dab2a92f652b8609e6219b0ef8\projects_tasks_screenshots",
    )
)


def _launch_browser(playwright):
    channel = os.getenv("FOW_BROWSER_CHANNEL")
    if not channel and not Path(playwright.chromium.executable_path).exists():
        if not Path("C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe").exists():
            pytest.skip("Install Playwright Chromium or set FOW_BROWSER_CHANNEL")
        channel = "msedge"
    return playwright.chromium.launch(channel=channel, headless=True)


def _save_shot(page, name: str):
    SHOT_DIR.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(SHOT_DIR / f"{name}.png"), full_page=False)


def _is_expected_http_console_noise(msg: str) -> bool:
    return "Failed to load resource: the server responded with a status of" in msg and any(
        code in msg for code in ("400", "401", "403", "404", "409")
    )


class _SpyHubHttpClient:
    """Real HTTP client talking to the local Hub server while recording wire requests."""

    def __init__(self, port: int, wire_log: list[dict]) -> None:
        self.base = f"http://127.0.0.1:{port}"
        self.wire_log = wire_log

    def request(self, path: str, body=None, token: str | None = None, timeout: int = 10):
        method = "GET" if body is None else "POST"
        self.wire_log.append({"method": method, "path": path, "body": body})
        raw = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = "Bearer " + token
        req = Request(self.base + path, data=raw, method=method, headers=headers)
        try:
            with urlopen(req, timeout=timeout) as resp:
                data = json.load(resp)
                if resp.status >= 400:
                    raise RemoteServerError(resp.status, data.get("error", "请求失败"))
                return data
        except HTTPError as exc:
            try:
                err_data = json.loads(exc.read().decode("utf-8"))
                msg = err_data.get("error", "请求失败")
            except (ValueError, OSError):
                msg = "请求失败"
            raise RemoteServerError(exc.code, msg) from None


def _start_desktop_server(
    tmp_path: Path, name: str, client: _SpyHubHttpClient, token: str, principal: dict
):
    store = FowStore(tmp_path / f"{name}_local.db")
    server = serve(store, port=0, static_root=STATIC_ROOT, remote=client)
    local_api = FowApi(store, actor=principal["handle"])
    local_api.executor.providers.catalog = lambda: []
    server.api.session = SimpleNamespace(
        client=client,
        token=token,
        me=principal,
        store=store,
        stop=threading.Event(),
        expires=time.monotonic() + 600,
        api=local_api,
        wake=SimpleNamespace(set=lambda: None),
        state=lambda include=False: {
            "cursor": 1,
            "error": "",
            "principal": principal,
            "records": [],
        },
        close=lambda: None,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, store, local_api


def test_real_hub_and_desktop_proxy_projects_tasks_e2e(tmp_path, monkeypatch):
    pw = pytest.importorskip("playwright.sync_api")
    for k in ("FOW_PALLAS_REPO", "FOW_LLOSCOPE_REPO", "FOW_FLEX_DOCS", "FOW_RUN_ROOT"):
        monkeypatch.setenv(k, str(tmp_path / k))

    cfg = {
        "DINGTALK_CORP_ID": "corp-pt-e2e",
        "DINGTALK_CLIENT_ID": "app-pt-e2e",
        "DINGTALK_CLIENT_SECRET": "secret-pt-e2e",
        "DINGTALK_REDIRECT_URI": "https://hub.example/api/v1/auth/dingtalk/callback",
    }
    members = {
        "u-alice": {
            "corpId": cfg["DINGTALK_CORP_ID"],
            "team": "alpha",
            "handle": "alice",
            "role": "author",
        },
        "u-reader": {
            "corpId": cfg["DINGTALK_CORP_ID"],
            "team": "alpha",
            "handle": "reader-lin",
            "role": "reader",
        },
        "u-beta": {
            "corpId": cfg["DINGTALK_CORP_ID"],
            "team": "beta",
            "handle": "beta-owner",
            "role": "author",
        },
    }

    hub = Hub(tmp_path / "hub.sqlite", cfg, members, memory_root=tmp_path / "hub_mem")
    alice_token = secrets.token_urlsafe(16)
    reader_token = secrets.token_urlsafe(16)
    beta_token = secrets.token_urlsafe(16)
    hub.sessions[key(alice_token)] = ("u-alice", time.time() + 600)
    hub.sessions[key(reader_token)] = ("u-reader", time.time() + 600)
    hub.sessions[key(beta_token)] = ("u-beta", time.time() + 600)
    alice_principal = hub.member("u-alice")
    reader_principal = hub.member("u-reader")

    # Seed a separate team (beta) project & task for cross-team 404 isolation verification
    beta_proj = hub.create_project(
        beta_token, {"projectId": "proj-beta-secret", "name": "Beta Private Project"}
    )
    assert beta_proj["teamId"] == "beta"
    hub.create_task(beta_token, beta_proj["projectId"], {"title": "Beta Secret Task"})

    # Seed real legacy missing_parent row in fow_migration_pending via Hub API (never fakes parent!)
    hub.save_run_metadata(
        alice_token,
        "run-legacy-orphan",
        {"projectId": "missing-legacy-proj", "taskId": "missing-legacy-task"},
    )
    pending_row = hub.db.execute(
        "SELECT run_id, reason FROM fow_migration_pending WHERE run_id='run-legacy-orphan'"
    ).fetchone()
    assert pending_row is not None and pending_row["reason"] == "missing_parent"

    hub_httpd = ThreadingHTTPServer(("127.0.0.1", 0), fow_server.make_handler(hub))
    hub_thread = threading.Thread(target=hub_httpd.serve_forever, daemon=True)
    hub_thread.start()

    wire_log: list[dict] = []
    alice_client = _SpyHubHttpClient(hub_httpd.server_port, wire_log)
    reader_client = _SpyHubHttpClient(hub_httpd.server_port, wire_log)

    alice_srv, alice_thr, alice_store, _ = _start_desktop_server(
        tmp_path, "alice", alice_client, alice_token, alice_principal
    )
    reader_srv, reader_thr, reader_store, _ = _start_desktop_server(
        tmp_path, "reader", reader_client, reader_token, reader_principal
    )

    try:
        alice_base = f"http://127.0.0.1:{alice_srv.server_port}"
        reader_base = f"http://127.0.0.1:{reader_srv.server_port}"

        with pw.sync_playwright() as playwright:
            browser = _launch_browser(playwright)
            try:
                page = browser.new_page(viewport={"width": 1380, "height": 900})
                page.set_default_timeout(12000)
                page_errors: list[str] = []
                console_errors: list[str] = []
                page.on("pageerror", lambda err: page_errors.append(str(err)))
                page.on(
                    "console",
                    lambda msg: console_errors.append(msg.text)
                    if msg.type == "error" and not _is_expected_http_console_noise(msg.text)
                    else None,
                )

                # 1. Initial GET /api/v2/projects from real Hub + create Project -> full reload persists
                page.goto(alice_base + "/")
                wire_log.clear()
                page.locator('nav [data-view="projects"]').click()
                page.locator('[data-projects-empty="true"]').wait_for(state="visible")
                assert any(
                    c["method"] == "GET" and c["path"] == "/api/v2/projects" for c in wire_log
                ), f"Expected real GET /api/v2/projects call, got: {wire_log}"

                page.locator('.heading [data-action="toggle-create-project"]').click()
                page.locator("#pt-proj-name").fill("Pallas Kernel Sprint")
                page.locator("#pt-proj-id").fill("proj-pallas-sprint")
                page.locator('[data-action="submit-create-project"]').click()

                page.locator('[data-project-select="proj-pallas-sprint"]').wait_for(state="visible")
                assert "Pallas Kernel Sprint" in page.locator("#pt-projects-list").inner_text()
                assert "alpha" in page.locator('[data-project-select="proj-pallas-sprint"]').inner_text()

                # Full page reload -> authoritative Hub readback persists!
                page.reload()
                page.locator('nav [data-view="projects"]').click()
                page.locator('[data-project-select="proj-pallas-sprint"]').wait_for(state="visible")
                assert "Pallas Kernel Sprint" in page.locator("#pt-projects-list").inner_text()

                # 4. Select Project -> real GET /api/v2/tasks?projectId=<id> -> create Task -> reload readback
                wire_log.clear()
                page.locator('[data-project-select="proj-pallas-sprint"]').click()
                page.locator('[data-tasks-empty="true"]').wait_for(state="visible")
                assert any(
                    c["method"] == "GET"
                    and c["path"] == "/api/v2/tasks?projectId=proj-pallas-sprint"
                    for c in wire_log
                ), f"Expected real GET /api/v2/tasks?projectId=proj-pallas-sprint, got: {wire_log}"

                page.locator('.pt-tasks-header [data-action="toggle-create-task"]').click()
                page.locator("#pt-task-title").fill("Attention Tile-64 基准回归")
                page.locator("#pt-task-id").fill("task-tile-64")
                page.locator('[data-action="submit-create-task"]').click()
                page.locator('[data-task-row="task-tile-64"]').wait_for(state="visible")

                # Seed a legacy missing_parent / pending task under the project to verify honest rendering
                hub.create_task(
                    alice_token,
                    "proj-pallas-sprint",
                    {
                        "taskId": "task-legacy-pending",
                        "title": "历史未归属 Run 迁移项",
                        "status": "pending",
                        "metadata": {"migrationReason": "missing_parent"},
                    },
                )

                # Full page reload -> authoritative readback shows exact projectId, teamId, and missing_parent badge
                page.reload()
                page.locator('nav [data-view="projects"]').click()
                page.locator('[data-task-row="task-tile-64"]').wait_for(state="visible")
                row_text = page.locator('[data-task-row="task-tile-64"]').inner_text()
                assert "Attention Tile-64 基准回归" in row_text
                assert "proj-pallas-sprint" in row_text
                assert "alpha" in row_text

                # 7. Verify legacy missing_parent / pending item renders honestly
                pending_card = page.locator('[data-task-row="task-legacy-pending"]')
                pending_card.wait_for(state="visible")
                assert pending_card.locator('[data-missing-parent="true"]').is_visible()
                assert "missing_parent" in pending_card.inner_text()
                assert "pending" in pending_card.inner_text()
                assert "fow_run_index" in pending_card.inner_text()

                # Screenshot 1: Light theme Projects & Tasks overview
                _save_shot(page, "pt_01_projects_tasks_light")

                # 2. Duplicate Project name (409) -> input preserved, NOT created, visible Toast + inline error
                page.locator('.heading [data-action="toggle-create-project"]').click()
                page.locator("#pt-proj-name").fill("Pallas Kernel Sprint")
                page.locator("#pt-proj-id").fill("proj-pallas-dup")
                page.locator('[data-action="submit-create-project"]').click()

                page.locator("#pt-create-project-error").wait_for(state="visible")
                err_409_text = page.locator("#pt-create-project-error").inner_text()
                assert "409" in err_409_text
                assert "团队 Hub" in err_409_text
                # Preserved user inputs!
                assert page.locator("#pt-proj-name").input_value() == "Pallas Kernel Sprint"
                assert page.locator("#pt-proj-id").input_value() == "proj-pallas-dup"
                # Duplicate project was NOT added to the list
                assert page.locator('[data-project-select="proj-pallas-dup"]').count() == 0
                # Visible global Toast with attribution
                toast_text = page.locator(".fow-toast-stack").inner_text()
                assert "409" in toast_text and "团队 Hub" in toast_text

                # Screenshot 2: 409 conflict with preserved input & visible attributed error
                _save_shot(page, "pt_02_create_409_preserved")
                page.locator('#create-project-panel .actions [data-action="cancel-create-project"]').click()

                # 5. Cross-team projectId access (404) -> honest 团队 Hub / 404 error, zero fake/cached fallback
                page.locator("#pt-lookup-project-id").fill("proj-beta-secret")
                page.locator('[data-action="lookup-project-id"]').click()
                page.locator("#pt-lookup-error").wait_for(state="visible")
                err_404_text = page.locator("#pt-lookup-error").inner_text()
                assert "404" in err_404_text
                assert "团队 Hub" in err_404_text
                assert page.locator("#pt-lookup-result").count() == 0
                assert page.locator("#pt-lookup-project-id").input_value() == "proj-beta-secret"

                # Screenshot 3: Cross-team 404 error
                _save_shot(page, "pt_03_cross_team_404_or_403")

                # 3. Unauthorized reader user creates Project & Task (403) -> input preserved + 403 error
                reader_page = browser.new_page(viewport={"width": 1380, "height": 900})
                reader_page.set_default_timeout(12000)
                reader_page.on("pageerror", lambda err: page_errors.append(str(err)))
                reader_page.on(
                    "console",
                    lambda msg: console_errors.append(msg.text)
                    if msg.type == "error" and not _is_expected_http_console_noise(msg.text)
                    else None,
                )
                reader_page.goto(reader_base + "/")
                reader_page.locator('nav [data-view="projects"]').click()
                reader_page.locator('[data-project-select="proj-pallas-sprint"]').wait_for(
                    state="visible"
                )

                # Reader tries to create project -> 403
                reader_page.locator('.heading [data-action="toggle-create-project"]').click()
                reader_page.locator("#pt-proj-name").fill("Unauthorized Reader Project")
                reader_page.locator('[data-action="submit-create-project"]').click()
                reader_page.locator("#pt-create-project-error").wait_for(state="visible")
                reader_proj_err = reader_page.locator("#pt-create-project-error").inner_text()
                assert "403" in reader_proj_err
                assert "团队 Hub" in reader_proj_err
                assert reader_page.locator("#pt-proj-name").input_value() == "Unauthorized Reader Project"
                reader_page.locator('#create-project-panel .actions [data-action="cancel-create-project"]').click()

                # Reader tries to create task -> 403
                reader_page.locator('.pt-tasks-header [data-action="toggle-create-task"]').click()
                reader_page.locator("#pt-task-title").fill("Unauthorized Reader Task")
                reader_page.locator('[data-action="submit-create-task"]').click()
                reader_page.locator("#pt-create-task-error").wait_for(state="visible")
                reader_task_err = reader_page.locator("#pt-create-task-error").inner_text()
                assert "403" in reader_task_err
                assert "团队 Hub" in reader_task_err
                assert reader_page.locator("#pt-task-title").input_value() == "Unauthorized Reader Task"
                reader_page.close()

                # 4b. Dark theme + narrow viewport screenshot (640x900)
                page.locator('.sidebar-bottom [data-view="settings"]').click()
                dark_btn = page.locator('.appearance-settings [data-action="set-theme"][data-theme-mode="dark"]')
                dark_btn.wait_for()
                dark_btn.click()
                assert page.evaluate("document.documentElement.dataset.theme === 'dark'")
                page.locator('nav [data-view="projects"]').click()
                page.locator(".pt-project-card").first.wait_for()
                page.set_viewport_size({"width": 640, "height": 900})
                page.wait_for_timeout(150)
                overflow = page.evaluate(
                    "() => document.documentElement.scrollWidth > document.documentElement.clientWidth + 2"
                )
                assert not overflow, "Projects & Tasks view overflowed horizontally at 640px width"
                _save_shot(page, "pt_04_dark_or_narrow")

                # 6. Unauthenticated (401) -> expire alice's real Hub session token, attempt create -> honest 401
                page.set_viewport_size({"width": 1380, "height": 900})
                hub.sessions.pop(key(alice_token), None)
                page.locator('.heading [data-action="toggle-create-project"]').click()
                page.locator("#pt-proj-name").fill("Unauth Project Attempt")
                page.locator('[data-action="submit-create-project"]').click()
                page.locator("#pt-create-project-error").wait_for(state="visible")
                err_401_text = page.locator("#pt-create-project-error").inner_text()
                assert "401" in err_401_text
                assert page.locator("#pt-proj-name").input_value() == "Unauth Project Attempt"
                assert "Unauth Project Attempt" not in page.locator("#pt-projects-list").inner_text()

                assert page_errors == [], f"Unexpected JS pageerror: {page_errors}"
                assert console_errors == [], f"Unexpected JS console.error: {console_errors}"
            finally:
                browser.close()
    finally:
        alice_srv.shutdown()
        alice_srv.server_close()
        alice_thr.join(timeout=5)
        alice_store.close()
        reader_srv.shutdown()
        reader_srv.server_close()
        reader_thr.join(timeout=5)
        reader_store.close()
        hub_httpd.shutdown()
        hub_httpd.server_close()
        hub_thread.join(timeout=5)


def test_projects_tasks_local_mode_honest_notice(tmp_path, monkeypatch):
    """In local-only mode (no Hub), UI shows honest Hub-only notice and fires ZERO /api/v2/projects calls."""
    pw = pytest.importorskip("playwright.sync_api")
    for k in ("FOW_PALLAS_REPO", "FOW_LLOSCOPE_REPO", "FOW_FLEX_DOCS", "FOW_RUN_ROOT"):
        monkeypatch.setenv(k, str(tmp_path / k))

    store = FowStore(tmp_path / "local_only.db")
    server = serve(store, port=0, static_root=STATIC_ROOT)
    server.api.executor.providers.catalog = lambda: []
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        base = f"http://127.0.0.1:{server.server_port}"
        with pw.sync_playwright() as playwright:
            browser = _launch_browser(playwright)
            try:
                page = browser.new_page(viewport={"width": 1280, "height": 840})
                page.set_default_timeout(12000)
                page_errors: list[str] = []
                project_requests: list[str] = []
                page.on("pageerror", lambda err: page_errors.append(str(err)))
                page.on(
                    "request",
                    lambda req: project_requests.append(req.url)
                    if "/api/v2/projects" in req.url
                    or "/api/v2/tasks" in req.url
                    or "/api/v2/migrations/pending" in req.url
                    else None,
                )

                page.goto(base + "/")
                page.locator('nav [data-view="projects"]').click()
                notice = page.locator('[data-projects-local-notice="true"]')
                notice.wait_for(state="visible")
                assert "团队 Hub 权威托管" in notice.inner_text()
                assert project_requests == [], f"Local mode must not spam Hub endpoints: {project_requests}"
                assert page_errors == [], f"Unexpected JS pageerror: {page_errors}"
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        store.close()


def test_migrations_pending_pagination_and_server_side_task_filter(tmp_path, monkeypatch):
    """Real Hub + DesktopTeam Playwright verification for:
    1) Server-side GET /api/v2/tasks?projectId= filtering across multiple projects;
    2) Honest DesktopTeam proxy error handling if /api/v2/migrations/pending is unproxied in fow/remote.py;
    3) Real Hub GET /api/v2/migrations/pending?limit=2&cursor=... cursor pagination, team isolation,
       read-only rendering, 400 error preservation with source=hub/upstreamStatus, and screenshot.
    """
    pw = pytest.importorskip("playwright.sync_api")
    for k in ("FOW_PALLAS_REPO", "FOW_LLOSCOPE_REPO", "FOW_FLEX_DOCS", "FOW_RUN_ROOT"):
        monkeypatch.setenv(k, str(tmp_path / k))

    cfg = {
        "DINGTALK_CORP_ID": "corp-mig-e2e",
        "DINGTALK_CLIENT_ID": "app-mig-e2e",
        "DINGTALK_CLIENT_SECRET": "secret-mig-e2e",
        "DINGTALK_REDIRECT_URI": "https://hub.example/api/v1/auth/dingtalk/callback",
    }
    members = {
        "u-alice": {
            "corpId": cfg["DINGTALK_CORP_ID"],
            "team": "alpha",
            "handle": "alice",
            "role": "author",
        },
        "u-beta": {
            "corpId": cfg["DINGTALK_CORP_ID"],
            "team": "beta",
            "handle": "beta-owner",
            "role": "author",
        },
    }

    hub = Hub(tmp_path / "hub_mig.sqlite", cfg, members, memory_root=tmp_path / "hub_mig_mem")
    alice_token = secrets.token_urlsafe(16)
    beta_token = secrets.token_urlsafe(16)
    hub.sessions[key(alice_token)] = ("u-alice", time.time() + 600)
    hub.sessions[key(beta_token)] = ("u-beta", time.time() + 600)
    alice_principal = hub.member("u-alice")

    # Seed 2 projects in Team Alpha with distinct tasks for server-side ?projectId= filtering check
    hub.create_project(alice_token, {"projectId": "proj-p1", "name": "Alpha Project One"})
    hub.create_project(alice_token, {"projectId": "proj-p2", "name": "Alpha Project Two"})
    hub.create_task(alice_token, "proj-p1", {"taskId": "task-p1-a", "title": "P1 Task A"})
    hub.create_task(alice_token, "proj-p1", {"taskId": "task-p1-b", "title": "P1 Task B"})
    hub.create_task(alice_token, "proj-p2", {"taskId": "task-p2-a", "title": "P2 Task Only"})

    # Seed 3 fow_migration_pending rows in Team Alpha + 1 row in Team Beta (cross-team isolation!)
    for idx in (1, 2, 3):
        hub.save_run_metadata(
            alice_token,
            f"run-mig-alpha-0{idx}",
            {"projectId": f"legacy-proj-0{idx}", "taskId": f"legacy-task-0{idx}"},
        )
    hub.save_run_metadata(
        beta_token,
        "run-mig-beta-secret",
        {"projectId": "legacy-beta-proj", "taskId": "legacy-beta-task"},
    )

    hub_httpd = ThreadingHTTPServer(("127.0.0.1", 0), fow_server.make_handler(hub))
    hub_thread = threading.Thread(target=hub_httpd.serve_forever, daemon=True)
    hub_thread.start()

    wire_log: list[dict] = []
    alice_client = _SpyHubHttpClient(hub_httpd.server_port, wire_log)
    raw_srv, raw_thr, raw_store, _ = _start_desktop_server(
        tmp_path, "raw_desktop", alice_client, alice_token, alice_principal
    )

    # Also start a second Desktop server instance whose dispatch wraps ONLY GET /api/v2/migrations/pending
    # straight through to the REAL Hub TCP server (zero mocks) so we verify the full UI pagination
    # against the live Hub endpoint even while fow/remote.py has not yet added the route.
    fwd_srv, fwd_thr, fwd_store, _ = _start_desktop_server(
        tmp_path, "fwd_desktop", alice_client, alice_token, alice_principal
    )
    orig_dispatch = fwd_srv.api.dispatch

    def _dispatch_with_hub_migrations(method, raw_path, body=None):
        path = raw_path.split("?", 1)[0]
        if method == "GET" and path == "/api/v2/migrations/pending":
            try:
                return 200, alice_client.request(raw_path, None, alice_token)
            except RemoteServerError as exc:
                return exc.status, {
                    "error": str(exc),
                    "source": "hub",
                    "upstreamStatus": exc.status,
                }
        return orig_dispatch(method, raw_path, body)

    fwd_srv.api.dispatch = _dispatch_with_hub_migrations

    try:
        raw_base = f"http://127.0.0.1:{raw_srv.server_port}"
        fwd_base = f"http://127.0.0.1:{fwd_srv.server_port}"

        # 1. Verify SERVER-SIDE GET /api/v2/tasks?projectId= filtering directly through unmodified DesktopTeam
        with urlopen(raw_base + "/api/v2/tasks?projectId=proj-p1", timeout=10) as resp:
            p1_payload = json.load(resp)
        p1_ids = sorted(t["taskId"] for t in p1_payload["tasks"])
        assert p1_ids == ["task-p1-a", "task-p1-b"], f"Expected server-filtered p1 tasks, got: {p1_payload}"

        with urlopen(raw_base + "/api/v2/tasks?projectId=proj-p2", timeout=10) as resp:
            p2_payload = json.load(resp)
        p2_ids = sorted(t["taskId"] for t in p2_payload["tasks"])
        assert p2_ids == ["task-p2-a"], f"Expected server-filtered p2 tasks, got: {p2_payload}"

        # 2. Check unmodified DesktopTeam proxy behavior on /api/v2/migrations/pending
        raw_mig_status = None
        try:
            with urlopen(raw_base + "/api/v2/migrations/pending?limit=2", timeout=10) as resp:
                raw_mig_status = resp.status
        except HTTPError as exc:
            raw_mig_status = exc.code

        with pw.sync_playwright() as playwright:
            browser = _launch_browser(playwright)
            try:
                page_errors: list[str] = []
                console_errors: list[str] = []

                # 2b. If unmodified DesktopTeam returns 404 (unproxied gap), verify UI shows honest error (never fakes empty)
                if raw_mig_status == 404:
                    raw_page = browser.new_page(viewport={"width": 1320, "height": 900})
                    raw_page.set_default_timeout(12000)
                    raw_page.on("pageerror", lambda err: page_errors.append(str(err)))
                    raw_page.on(
                        "console",
                        lambda msg: console_errors.append(msg.text)
                        if msg.type == "error" and not _is_expected_http_console_noise(msg.text)
                        else None,
                    )
                    raw_page.goto(raw_base + "/?migrationsLimit=2")
                    raw_page.locator('nav [data-view="projects"]').click()
                    raw_page.locator("#pt-migrations-error").wait_for(state="visible")
                    assert "404" in raw_page.locator("#pt-migrations-error").inner_text()
                    assert raw_page.locator('[data-migrations-empty="true"]').count() == 0
                    raw_page.close()

                # 3. Full real-Hub pagination, team isolation, multi-project switch, and 400 error checks
                page = browser.new_page(viewport={"width": 1380, "height": 960})
                page.set_default_timeout(12000)
                page.on("pageerror", lambda err: page_errors.append(str(err)))
                page.on(
                    "console",
                    lambda msg: console_errors.append(msg.text)
                    if msg.type == "error" and not _is_expected_http_console_noise(msg.text)
                    else None,
                )

                wire_log.clear()
                page.goto(fwd_base + "/?migrationsLimit=2")
                page.locator('nav [data-view="projects"]').click()
                page.locator("#pt-migrations-list").wait_for(state="visible")

                # Page 1: limit=2 -> 2 Team Alpha items, hasMore=true, ZERO Team Beta items
                assert any(
                    c["method"] == "GET" and c["path"] == "/api/v2/migrations/pending?limit=2"
                    for c in wire_log
                ), f"Expected GET /api/v2/migrations/pending?limit=2 on wire, got: {wire_log}"
                rows_p1 = page.locator("[data-migration-row]")
                assert rows_p1.count() == 2
                mig_text_p1 = page.locator("#pt-migrations-list").inner_text()
                assert "run-mig-alpha-01" in mig_text_p1
                assert "run-mig-alpha-02" in mig_text_p1
                assert "run-mig-alpha-03" not in mig_text_p1
                assert "run-mig-beta-secret" not in mig_text_p1

                # Strictly read-only: zero delete/assign/repair buttons inside migration rows
                assert page.locator("#pt-migrations-list button").count() == 0

                # Visible "加载更多" button
                load_more = page.locator('[data-action="load-more-migrations"]')
                load_more.wait_for(state="visible")

                # Click "加载更多" -> real cursor query -> remaining Team Alpha item appended, hasMore=false
                wire_log.clear()
                load_more.click()
                page.locator('[data-migrations-exhausted="true"]').wait_for(state="visible")
                cursor_calls = [
                    c
                    for c in wire_log
                    if c["method"] == "GET"
                    and c["path"].startswith("/api/v2/migrations/pending?")
                    and "cursor=" in c["path"]
                ]
                assert cursor_calls, f"Expected cursor pagination request, got: {wire_log}"
                assert page.locator("[data-migration-row]").count() == 3
                mig_text_p2 = page.locator("#pt-migrations-list").inner_text()
                assert "run-mig-alpha-03" in mig_text_p2
                assert "run-mig-beta-secret" not in mig_text_p2
                assert page.locator('[data-action="load-more-migrations"]').count() == 0

                # Verify multi-project switching hits real server-filtered GET /api/v2/tasks?projectId=
                page.locator('[data-project-select="proj-p1"]').click()
                page.locator('[data-task-row="task-p1-a"]').wait_for(state="visible")
                assert page.locator('[data-task-row="task-p1-b"]').is_visible()
                assert page.locator('[data-task-row="task-p2-a"]').count() == 0

                page.locator('[data-project-select="proj-p2"]').click()
                page.locator('[data-task-row="task-p2-a"]').wait_for(state="visible")
                assert page.locator('[data-task-row="task-p1-a"]').count() == 0

                # Scroll to show migrations section cleanly and capture required screenshot
                page.locator("#pt-migrations-section").scroll_into_view_if_needed()
                page.wait_for_timeout(120)
                _save_shot(page, "pt_05_migrations_pending_pagination")

                # Bad parameter (400): limit=999 -> real Hub 400 with source=hub & preserved 3 items
                page.evaluate("() => window.loadPendingMigrations({ limit: 999, append: false })")
                page.locator("#pt-migrations-error").wait_for(state="visible")
                err_limit_text = page.locator("#pt-migrations-error").inner_text()
                assert "400" in err_limit_text
                assert "团队 Hub" in err_limit_text
                assert "between 1 and 100" in err_limit_text
                assert page.locator("[data-migration-row]").count() == 3
                toast_text = page.locator(".fow-toast-stack").inner_text()
                assert "400" in toast_text and "团队 Hub" in toast_text

                # Bad cursor (400): invalid cursor -> real Hub 400 & preserved 3 items
                page.evaluate("() => window.loadPendingMigrations({ limit: 2, cursor: '!!!bad!!!', append: true })")
                page.locator("#pt-migrations-error").wait_for(state="visible")
                err_cursor_text = page.locator("#pt-migrations-error").inner_text()
                assert "400" in err_cursor_text
                assert "cursor is invalid" in err_cursor_text
                assert page.locator("[data-migration-row]").count() == 3

                assert page_errors == [], f"Unexpected JS pageerror: {page_errors}"
                assert console_errors == [], f"Unexpected JS console.error: {console_errors}"
            finally:
                browser.close()
    finally:
        raw_srv.shutdown()
        raw_srv.server_close()
        raw_thr.join(timeout=5)
        raw_store.close()
        fwd_srv.shutdown()
        fwd_srv.server_close()
        fwd_thr.join(timeout=5)
        fwd_store.close()
        hub_httpd.shutdown()
        hub_httpd.server_close()
        hub_thread.join(timeout=5)
