"""Real isolated DesktopTeam proxy + Hub Playwright E2E verification for Cognitive Review UI.

ZERO fetch mocks — exercises real HTTP traffic end-to-end:
  Playwright Browser -> Local serve() + DesktopTeam proxy -> Real Hub (server/fow_server.py)

Verifies:
1. Authorized publisher submits cognitive review from Bot Drawer UI:
   - Wire JSON body sent to Hub contains ONLY { runId, observation } (zero actor/team/account/bot/version/confirm)
   - UI shows status="pending" (待审核 · 不可注入) and latest snapshot remains NOT injectable
2. Non-2xx create (invalid runId -> 404) preserves typed observation inputs & shows attributed Hub error
3. Unauthorized member (author without publish permission) clicks "批准":
   - Hub returns 403 with source="hub" / upstreamStatus=403
   - UI does NOT mark approved, row stays pending, visible error Toast + inline error displayed
4. Authorized publisher clicks "批准":
   - Hub returns 200 -> full page.reload() -> authoritative readback shows status="approved"
   - GET .../snapshots/latest?botId=&botVersion= matches exact version -> UI shows 可注入（精确版本）
   - Direct Hub query for non-matching botVersion=2 returns 404 (strict exact-version isolation)
5. Authorized publisher clicks "撤回":
   - Hub returns 200 -> full page.reload() -> authoritative readback shows status="revoked"
   - GET .../snapshots/latest returns 404 -> UI shows 暂无可注入快照 (no longer injectable)
6. Zero JS pageerror / non-4xx console.error, zero credentials or local paths in DOM, real screenshots captured.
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
        "FOW_COG_SHOT_DIR",
        r"C:\Users\qihang\AppData\Roaming\orca\chat-scratch\632de3dab2a92f652b8609e6219b0ef8\wave1_screenshots",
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


class _SpyHubHttpClient:
    """Real HTTP client talking to the local Hub server while recording wire requests for strict contract checks."""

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


def _start_desktop_server(tmp_path: Path, name: str, client: _SpyHubHttpClient, token: str, principal: dict):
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


def test_real_hub_and_desktop_proxy_cognitive_review_e2e(tmp_path, monkeypatch):
    pw = pytest.importorskip("playwright.sync_api")
    for k in ("FOW_PALLAS_REPO", "FOW_LLOSCOPE_REPO", "FOW_FLEX_DOCS", "FOW_RUN_ROOT"):
        monkeypatch.setenv(k, str(tmp_path / k))

    cfg = {
        "DINGTALK_CORP_ID": "corp-cog-e2e",
        "DINGTALK_CLIENT_ID": "app-cog-e2e",
        "DINGTALK_CLIENT_SECRET": "secret-cog-e2e",
        "DINGTALK_REDIRECT_URI": "https://hub.example/api/v1/auth/dingtalk/callback",
    }
    members = {
        "u-publisher": {
            "corpId": cfg["DINGTALK_CORP_ID"],
            "team": "team-cog",
            "handle": "approver-alice",
            "role": "publisher",
        },
        "u-author": {
            "corpId": cfg["DINGTALK_CORP_ID"],
            "team": "team-cog",
            "handle": "member-bob",
            "role": "author",
        },
    }

    hub = Hub(tmp_path / "hub.sqlite", cfg, members, memory_root=tmp_path / "hub_mem")
    pub_token = secrets.token_urlsafe(16)
    auth_token = secrets.token_urlsafe(16)
    hub.sessions[key(pub_token)] = ("u-publisher", time.time() + 600)
    hub.sessions[key(auth_token)] = ("u-author", time.time() + 600)
    pub_principal = hub.member("u-publisher")
    auth_principal = hub.member("u-author")

    # Seed real Hub Bot + Run + trusted server execution binding (zero faked client events)
    created_bot = hub.put_bot(
        pub_token,
        None,
        {
            "bot_id": "cog-analyst",
            "name": "认知审核联调 Bot",
            "domain": "PallasKernels",
            "visibility": "team",
            "execution_mode": "agent",
            "avatar": "avatar-06",
            "soul": "专注 Roofline 瓶颈诊断，绝不自动改写灵魂。",
        },
    )["bot"]
    assert created_bot["bot_id"] == "cog-analyst"
    assert created_bot["version"] == 1

    hub.save_run_metadata(pub_token, "run_trusted_001", {"taskId": "task_trusted_001", "projectId": "pallas-proj"})
    hub.record_trusted_run_execution(
        team_id="team-cog",
        run_id="run_trusted_001",
        task_id="task_trusted_001",
        bot_id="cog-analyst",
        bot_version=1,
    )

    hub_httpd = ThreadingHTTPServer(("127.0.0.1", 0), fow_server.make_handler(hub))
    hub_thread = threading.Thread(target=hub_httpd.serve_forever, daemon=True)
    hub_thread.start()

    wire_log: list[dict] = []
    pub_client = _SpyHubHttpClient(hub_httpd.server_port, wire_log)
    auth_client = _SpyHubHttpClient(hub_httpd.server_port, wire_log)

    pub_srv, pub_thr, pub_store, pub_api = _start_desktop_server(
        tmp_path, "pub", pub_client, pub_token, pub_principal
    )
    auth_srv, auth_thr, auth_store, auth_api = _start_desktop_server(
        tmp_path, "auth", auth_client, auth_token, auth_principal
    )

    try:
        pub_base = f"http://127.0.0.1:{pub_srv.server_port}"
        auth_base = f"http://127.0.0.1:{auth_srv.server_port}"

        with pw.sync_playwright() as playwright:
            browser = _launch_browser(playwright)
            try:
                pub_page = browser.new_page(viewport={"width": 1380, "height": 900})
                pub_page.set_default_timeout(12000)
                page_errors: list[str] = []
                console_errors: list[str] = []
                pub_page.on("pageerror", lambda err: page_errors.append(str(err)))
                pub_page.on(
                    "console",
                    lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
                )

                # 1. Authorized publisher opens Bot Library -> selects cog-analyst -> submits cognitive review
                pub_page.goto(pub_base + "/")
                pub_page.locator('nav [data-view="bots"]').click()
                pub_page.locator('[data-bot-select="cog-analyst"]').wait_for()
                pub_page.locator('[data-bot-select="cog-analyst"]').click()
                pub_page.locator("#cognitive-review-form").wait_for()

                # Initially no injectable snapshot for v1
                assert pub_page.locator("[data-cognitive-latest]").get_attribute("data-cognitive-injectable") == "false"

                pub_page.locator("#cog-run-id").fill("run_trusted_001")
                pub_page.locator("#cog-obs-condition").fill("HBM 带宽受限且序列长度达到 8192")
                pub_page.locator("#cog-obs-action").fill("优先尝试 8 头分组并校验 Roofline 达成率")
                pub_page.locator("#cog-obs-evidence").fill("v6e 实测主核提速 1.24x 且数值误差通过")

                wire_log.clear()
                pub_page.locator('[data-action="submit-cognitive-review"]').click()
                pub_page.locator('[data-cognitive-status="pending"]').wait_for(state="visible")

                # STRICT WIRE CONTRACT ASSERTION: POST /reviews body contains ONLY { runId, observation }!
                create_calls = [
                    item
                    for item in wire_log
                    if item["method"] == "POST" and item["path"] == "/api/v2/teams/team-cog/cognitive/reviews"
                ]
                assert len(create_calls) == 1, f"Expected 1 POST /reviews call, got {create_calls}"
                sent_body = create_calls[0]["body"]
                assert set(sent_body.keys()) == {"runId", "observation"}, f"Forbidden keys in POST /reviews: {sent_body}"
                for forbidden in ("actor", "team", "account", "bot", "botId", "version", "botVersion", "confirm"):
                    assert forbidden not in sent_body
                assert sent_body["runId"] == "run_trusted_001"
                assert sent_body["observation"]["condition"] == "HBM 带宽受限且序列长度达到 8192"

                # Pending review is strictly NOT injectable
                assert "待审核（不可注入）" in pub_page.locator('[data-cognitive-status="pending"]').inner_text()
                assert pub_page.locator("[data-cognitive-latest]").get_attribute("data-cognitive-injectable") == "false"
                _save_shot(pub_page, "cog_01_pending_not_injectable")

                # 2. Non-2xx on create (invalid runId -> Hub 404) preserves typed observation input & shows Hub error
                pub_page.locator("#cog-run-id").fill("run_nonexistent_999")
                pub_page.locator("#cog-obs-condition").fill("保留输入测试条件")
                pub_page.locator("#cog-obs-action").fill("保留输入测试做法")
                pub_page.locator('[data-action="submit-cognitive-review"]').click()
                pub_page.locator("#cog-review-error").wait_for(state="visible")
                err_txt = pub_page.locator("#cog-review-error").inner_text()
                assert "团队 Hub" in err_txt
                assert "404" in err_txt
                assert pub_page.locator("#cog-run-id").input_value() == "run_nonexistent_999"
                assert pub_page.locator("#cog-obs-condition").input_value() == "保留输入测试条件"
                assert pub_page.locator("#cog-obs-action").input_value() == "保留输入测试做法"

                # 3. Unauthorized member (author without publish perm) clicks Approve -> Hub 403, stays pending!
                auth_page = browser.new_page(viewport={"width": 1380, "height": 900})
                auth_page.set_default_timeout(12000)
                auth_page.on("pageerror", lambda err: page_errors.append(str(err)))
                auth_page.on(
                    "console",
                    lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
                )
                auth_page.goto(auth_base + "/")
                auth_page.locator('nav [data-view="bots"]').click()
                auth_page.locator('[data-bot-select="cog-analyst"]').wait_for()
                auth_page.locator('[data-bot-select="cog-analyst"]').click()
                auth_page.locator('[data-cognitive-status="pending"]').wait_for(state="visible")

                auth_page.locator('[data-action="approve-cognitive-review"]').click()
                auth_page.locator("#cog-review-error").wait_for(state="visible")
                auth_err = auth_page.locator("#cog-review-error").inner_text()
                assert "团队 Hub" in auth_err
                assert "403" in auth_err
                err_toast = auth_page.locator('.fow-toast[data-toast-variant="err"]').last
                err_toast.wait_for(state="visible")
                assert "团队 Hub" in err_toast.inner_text()
                assert "403" in err_toast.inner_text()
                # Strictly stays pending and NOT injectable!
                assert auth_page.locator('[data-cognitive-status="pending"]').is_visible()
                assert auth_page.locator('[data-cognitive-status="approved"]').count() == 0
                assert auth_page.locator("[data-cognitive-latest]").get_attribute("data-cognitive-injectable") == "false"
                _save_shot(auth_page, "cog_02_unauthorized_403")
                auth_page.close()

                # 4. Authorized publisher approves -> reload/reopen -> authoritative readback shows approved & injectable!
                pub_page.locator('[data-action="approve-cognitive-review"]').click()
                pub_page.locator('[data-cognitive-status="approved"]').wait_for(state="visible")
                assert pub_page.locator("[data-cognitive-latest]").get_attribute("data-cognitive-injectable") == "true"

                # Full page reload/reopen persistence check
                pub_page.reload()
                pub_page.locator('nav [data-view="bots"]').click()
                pub_page.locator('[data-bot-select="cog-analyst"]').click()
                pub_page.locator('[data-cognitive-status="approved"]').wait_for(state="visible")
                assert "已批准 · 可注入（精确版本）" in pub_page.locator('[data-cognitive-status="approved"]').inner_text()
                assert pub_page.locator("[data-cognitive-latest]").get_attribute("data-cognitive-injectable") == "true"
                assert "HBM 带宽受限且序列长度达到 8192" in pub_page.locator("[data-cognitive-latest]").inner_text()
                _save_shot(pub_page, "cog_03_approved_injectable_reloaded")

                # Verify exact-version snapshot isolation directly on Hub (v1 exists, v2 -> 404)
                v1_snap = pub_client.request(
                    "/api/v2/teams/team-cog/cognitive/snapshots/latest?botId=cog-analyst&botVersion=1",
                    None,
                    pub_token,
                )
                assert v1_snap["botId"] == "cog-analyst" and v1_snap["botVersion"] == 1
                with pytest.raises(RemoteServerError) as v2_exc:
                    pub_client.request(
                        "/api/v2/teams/team-cog/cognitive/snapshots/latest?botId=cog-analyst&botVersion=2",
                        None,
                        pub_token,
                    )
                assert v2_exc.value.status == 404

                # 5. Authorized publisher revokes -> reload/reopen -> authoritative readback shows revoked & NOT injectable!
                pub_page.locator('[data-action="revoke-cognitive-review"]').click()
                pub_page.locator('[data-cognitive-status="revoked"]').wait_for(state="visible")

                pub_page.reload()
                pub_page.locator('nav [data-view="bots"]').click()
                pub_page.locator('[data-bot-select="cog-analyst"]').click()
                pub_page.locator('[data-cognitive-status="revoked"]').wait_for(state="visible")
                assert "已撤回（已停用注入）" in pub_page.locator('[data-cognitive-status="revoked"]').inner_text()
                assert pub_page.locator("[data-cognitive-latest]").get_attribute("data-cognitive-injectable") == "false"
                _save_shot(pub_page, "cog_04_revoked_not_injectable")

                # Verify Hub snapshots/latest now returns 404 after revoke
                with pytest.raises(RemoteServerError) as rev_exc:
                    pub_client.request(
                        "/api/v2/teams/team-cog/cognitive/snapshots/latest?botId=cog-analyst&botVersion=1",
                        None,
                        pub_token,
                    )
                assert rev_exc.value.status == 404

                # Ensure zero credentials or local paths leaked into Bot Drawer DOM
                drawer_text = pub_page.locator(".bot-drawer").inner_text()
                assert "secret-cog-e2e" not in drawer_text
                assert pub_token not in drawer_text
                assert "C:\\" not in drawer_text and "D:\\" not in drawer_text

                assert not page_errors, page_errors
                js_console = [m for m in console_errors if "Failed to load resource" not in m]
                assert not js_console, js_console
            finally:
                browser.close()
    finally:
        for srv, thr, st, lapi in (
            (pub_srv, pub_thr, pub_store, pub_api),
            (auth_srv, auth_thr, auth_store, auth_api),
        ):
            srv.shutdown()
            thr.join(2)
            srv.server_close()
            lapi.executor.close()
            st.close()
        hub_httpd.shutdown()
        hub_thread.join(2)
        hub_httpd.server_close()
        hub.close()
