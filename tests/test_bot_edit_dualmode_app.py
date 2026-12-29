"""Dual-mode (Local FowApi + Team Hub/DesktopTeam) Bot create/edit/version tests.

Pure App scope: verifies local SQLite FowApi and team Hub + DesktopTeam.dispatch()
end-to-end without any Flex dependencies.
"""

from __future__ import annotations

import json
import re
import secrets
import threading
import time
from http.server import ThreadingHTTPServer
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from fow import FowStore
from fow.api.http import FowApi, serve
from fow.remote import DesktopTeam, RemoteServerError
from server import fow_server
from server.fow_server import Hub, key


class _LocalHttpHubClient:
    """HTTP client matching RemoteSyncClient.request() against a real local Hub server."""

    def __init__(self, port: int) -> None:
        self.base = f"http://127.0.0.1:{port}"

    def request(self, path: str, body=None, token: str | None = None, timeout: int = 5):
        raw = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = "Bearer " + token
        req = Request(
            self.base + path,
            data=raw,
            method="GET" if body is None else "POST",
            headers=headers,
        )
        try:
            with urlopen(req, timeout=timeout) as resp:
                data = json.load(resp)
                if resp.status != 200:
                    raise RemoteServerError(resp.status, data.get("error", "请求失败"))
                return data
        except HTTPError as exc:
            try:
                err_data = json.loads(exc.read().decode("utf-8"))
                msg = err_data.get("error", "请求失败")
            except (ValueError, OSError):
                msg = "请求失败"
            raise RemoteServerError(exc.code, msg) from None


def _http_local(server, method: str, path: str, payload=None):
    raw = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = Request(
        f"http://127.0.0.1:{server.server_port}{path}",
        data=raw,
        method=method,
        headers={
            "Content-Type": "application/json",
            "Origin": f"http://127.0.0.1:{server.server_port}",
        },
    )
    try:
        with urlopen(req, timeout=5) as resp:
            return resp.status, json.load(resp)
    except HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def _make_hub_fixture(tmp_path):
    cfg = {
        "DINGTALK_CORP_ID": "corp-dualmode",
        "DINGTALK_CLIENT_ID": "app-dualmode",
        "DINGTALK_CLIENT_SECRET": "secret-dualmode",
        "DINGTALK_REDIRECT_URI": "https://hub.example/api/v1/auth/dingtalk/callback",
    }
    members = {
        "u-owner": {"corpId": cfg["DINGTALK_CORP_ID"], "team": "team-a", "handle": "owner", "role": "author"},
        "u-editor-reader": {
            "corpId": cfg["DINGTALK_CORP_ID"],
            "team": "team-a",
            "handle": "editor-reader",
            "role": "reader",
        },
        "u-plain-reader": {
            "corpId": cfg["DINGTALK_CORP_ID"],
            "team": "team-a",
            "handle": "plain-reader",
            "role": "reader",
        },
        "u-other-team": {
            "corpId": cfg["DINGTALK_CORP_ID"],
            "team": "team-b",
            "handle": "other-author",
            "role": "author",
        },
    }
    db_path = tmp_path / "hub.sqlite"
    hub = Hub(db_path, cfg, members, memory_root=tmp_path / "hub_memory")
    tokens = {}
    principals = {}
    for uid in members:
        tok = secrets.token_urlsafe(16)
        hub.sessions[key(tok)] = (uid, time.time() + 600)
        tokens[uid] = tok
        principals[uid] = hub.member(uid)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), fow_server.make_handler(hub))
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return hub, httpd, thread, db_path, cfg, members, tokens, principals


def _make_desktop(legacy_store: FowStore, client: _LocalHttpHubClient, token: str, principal: dict):
    local_hits: list[tuple[str, str]] = []

    def fail_local(method, path, body):
        local_hits.append((method, path))
        return 500, {"error": f"team bot call leaked to local api: {method} {path}"}

    desktop = DesktopTeam(legacy_store, client, lambda db, actor: FowApi(db, actor=actor))
    desktop.session = SimpleNamespace(
        client=client,
        token=token,
        me=principal,
        store=legacy_store,
        stop=threading.Event(),
        expires=time.monotonic() + 600,
        api=SimpleNamespace(dispatch=fail_local),
        wake=SimpleNamespace(set=lambda: None),
        state=lambda include=False: {"cursor": 0, "error": "", "principal": principal},
        close=lambda: None,
    )
    return desktop, local_hits


# ---------------------------------------------------------------------------
# 1 & 2. Local Mode (FowApi + real serve() HTTP + SQLite reopen)
# ---------------------------------------------------------------------------


def test_local_mode_create_empty_id_and_null_avatar_exposes_authoritative_fields(tmp_path):
    db_path = tmp_path / "local_bots.db"
    store = FowStore(db_path)
    api = FowApi(store, actor="local-user")
    try:
        # 1a. Omitted bot_id + avatar: None
        st, created = api.dispatch(
            "POST",
            "/api/v2/bots",
            {
                "name": "Roofline Analyst",
                "domain": "PallasKernels",
                "execution_mode": "agent",
                "avatar": None,
                "soul": "专注 Roofline 瓶颈定位。",
                "runtime": {
                    "agent": "codex",
                    "agentSource": "cc-codex",
                    "model": "gpt-5.4",
                    "reasoningEffort": "high",
                },
                "memory_ref": "memory://pallas/roofline",
                "memory_refresh_time": "21:30",
                "memory_refresh_timezone": "Asia/Shanghai",
                "editors": ["collab-editor"],
            },
        )
        assert st == 201
        bot = created["bot"]
        assert re.fullmatch(r"bot-roofline-analyst-[0-9a-f]{6}", bot["bot_id"])
        assert bot["version"] == 1
        assert bot["avatar"] == "avatar-01"
        assert bot["owner"] == "local-user"
        assert bot["created_by"] == "local-user"
        assert bot["author"] == "local-user"
        assert bot["editors"] == ["collab-editor"]
        assert bot["editorIds"] == ["collab-editor"]
        assert bot["can_edit"] is True
        assert bot["editable"] is True
        assert bot["runtime"]["model"] == "gpt-5.4"
        assert bot["runtime"]["reasoningEffort"] == "high"
        assert bot["memory_ref"] == "memory://pallas/roofline"
        assert bot["memory_refresh_time"] == "21:30"
        assert bot["memory_refresh_timezone"] == "Asia/Shanghai"

        # 1b. Explicit blank bot_id + blank avatar
        st2, created2 = api.dispatch(
            "POST",
            "/api/v2/bots",
            {
                "bot_id": "   ",
                "name": "中文助手",
                "avatar": "",
                "execution_mode": "agent",
            },
        )
        assert st2 == 201
        assert re.fullmatch(r"bot-custom-[0-9a-f]{6}", created2["bot"]["bot_id"])
        assert created2["bot"]["avatar"] == "avatar-01"
        assert created2["bot"]["can_edit"] is True

        # 1c. Invalid non-empty avatar strictly rejected with 400
        st_bad_av, _ = api.dispatch(
            "POST",
            "/api/v2/bots",
            {"name": "Bad Avatar Bot", "avatar": "avatar-21"},
        )
        assert st_bad_av == 400

        # 1d. Forged server-managed fields strictly rejected with 400
        for field_name, val in (
            ("owner", "forged"),
            ("created_by", "forged"),
            ("author", "forged"),
            ("can_edit", True),
            ("editable", True),
        ):
            st_forged, _ = api.dispatch(
                "POST",
                "/api/v2/bots",
                {"name": "Forged Bot", field_name: val},
            )
            assert st_forged == 400

        # 1e. GET /api/v2/bots exposes full authoritative fields + persisted config
        st_list, listed = api.dispatch("GET", "/api/v2/bots", None)
        assert st_list == 200
        found = next(b for b in listed["bots"] if b["bot_id"] == bot["bot_id"])
        assert found["owner"] == "local-user"
        assert found["created_by"] == "local-user"
        assert found["author"] == "local-user"
        assert found["editors"] == ["collab-editor"]
        assert found["editorIds"] == ["collab-editor"]
        assert found["can_edit"] is True
        assert found["editable"] is True
        assert found["avatar"] == "avatar-01"
        assert found["runtime"]["model"] == "gpt-5.4"
        assert found["runtime"]["reasoningEffort"] == "high"
        assert found["memory_ref"] == "memory://pallas/roofline"
        assert found["memory_refresh_time"] == "21:30"
        assert found["memory_refresh_timezone"] == "Asia/Shanghai"
    finally:
        api.executor.close()
        store.close()


def test_local_mode_detail_versions_publish_locks_permissions_and_reopen(tmp_path):
    db_path = tmp_path / "local_versions.db"
    store = FowStore(db_path)
    server = serve(store, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        # Create v1 over real HTTP
        st, created = _http_local(
            server,
            "POST",
            "/api/v2/bots",
            {
                "bot_id": "dual-local-bot",
                "name": "本地双模 Bot",
                "domain": "PallasKernels",
                "execution_mode": "agent",
                "avatar": "avatar-05",
                "soul": "初版灵魂",
                "runtime": {
                    "agent": "codex",
                    "agentSource": "src-1",
                    "model": "gpt-5.4",
                    "reasoningEffort": "high",
                },
                "memory_ref": "memory://pallas/v1",
                "memory_refresh_time": "21:30",
                "memory_refresh_timezone": "Asia/Shanghai",
                "editors": ["collab-editor"],
            },
        )
        assert st == 201
        assert created["bot"]["version"] == 1

        # GET /api/v2/bots/{botId}
        st_detail, detail = _http_local(server, "GET", "/api/v2/bots/dual-local-bot")
        assert st_detail == 200
        assert detail["bot"]["bot_id"] == "dual-local-bot"
        assert detail["bot"]["owner"] == "local-user"
        assert detail["bot"]["can_edit"] is True
        assert detail["bot"]["avatar"] == "avatar-05"
        assert detail["bot"]["runtime"]["model"] == "gpt-5.4"
        assert detail["bot"]["runtime"]["reasoningEffort"] == "high"
        assert detail["bot"]["memory_refresh_time"] == "21:30"

        # GET /api/v2/bots/{botId}/versions
        st_vers, vers = _http_local(server, "GET", "/api/v2/bots/dual-local-bot/versions")
        assert st_vers == 200
        assert vers["botId"] == "dual-local-bot"
        assert [v["version"] for v in vers["versions"]] == [1]

        # POST /api/v2/bots/{botId}/versions -> v2 updating model, effort, avatar, memory
        st_v2, v2_res = _http_local(
            server,
            "POST",
            "/api/v2/bots/dual-local-bot/versions",
            {
                "base_version": 1,
                "name": "本地双模 Bot v2",
                "domain": "PallasKernels",
                "visibility": "team",
                "execution_mode": "agent",
                "avatar": "avatar-14",
                "soul": "二版灵魂",
                "runtime": {
                    "agent": "codex",
                    "agentSource": "src-2",
                    "model": "gpt-5.4-mini",
                    "reasoningEffort": "medium",
                },
                "memory_ref": "memory://pallas/v2",
                "memory_refresh_time": "06:30",
                "memory_refresh_timezone": "UTC",
            },
        )
        assert st_v2 == 201
        v2 = v2_res["bot"]
        assert v2["version"] == 2
        assert v2["latest_version"] == 2
        assert v2["owner"] == "local-user"
        assert v2["created_by"] == "local-user"
        assert v2["author"] == "local-user"
        assert v2["editors"] == ["collab-editor"]
        assert v2["can_edit"] is True
        assert v2["editable"] is True
        assert v2["avatar"] == "avatar-14"
        assert v2["runtime"]["model"] == "gpt-5.4-mini"
        assert v2["runtime"]["reasoningEffort"] == "medium"
        assert v2["memory_ref"] == "memory://pallas/v2"
        assert v2["memory_refresh_time"] == "06:30"
        assert v2["memory_refresh_timezone"] == "UTC"

        # Publish v3 with avatar: None -> preserves v2 avatar ("avatar-14")
        st_v3, v3_res = _http_local(
            server,
            "POST",
            "/api/v2/bots/dual-local-bot/versions",
            {"baseVersion": 2, "avatar": None, "soul": "三版灵魂"},
        )
        assert st_v3 == 201
        assert v3_res["bot"]["version"] == 3
        assert v3_res["bot"]["avatar"] == "avatar-14"
        assert v3_res["bot"]["runtime"]["model"] == "gpt-5.4-mini"
        assert v3_res["bot"]["runtime"]["reasoningEffort"] == "medium"

        # Stale base_version -> 409
        st_stale, _ = _http_local(
            server,
            "POST",
            "/api/v2/bots/dual-local-bot/versions",
            {"base_version": 1, "name": "Stale"},
        )
        assert st_stale == 409

        # Missing base_version -> 400
        st_nobase, _ = _http_local(
            server,
            "POST",
            "/api/v2/bots/dual-local-bot/versions",
            {"name": "No Base"},
        )
        assert st_nobase == 400

        # Protected server-managed fields -> 400
        st_forged, _ = _http_local(
            server,
            "POST",
            "/api/v2/bots/dual-local-bot/versions",
            {"base_version": 3, "owner": "hacker"},
        )
        assert st_forged == 400

        # Authorized editor can publish v4 (owner stays local-user, author becomes collab-editor)
        server.api.actor = "collab-editor"
        st_v4, v4_res = _http_local(
            server,
            "POST",
            "/api/v2/bots/dual-local-bot/versions",
            {"base_version": 3, "soul": "协作者编辑 v4"},
        )
        assert st_v4 == 201
        assert v4_res["bot"]["version"] == 4
        assert v4_res["bot"]["owner"] == "local-user"
        assert v4_res["bot"]["created_by"] == "local-user"
        assert v4_res["bot"]["author"] == "collab-editor"
        assert v4_res["bot"]["can_edit"] is True

        # Editor cannot modify editors list -> 403
        st_ed_acl, _ = _http_local(
            server,
            "POST",
            "/api/v2/bots/dual-local-bot/versions",
            {"base_version": 4, "editors": ["collab-editor", "stranger"]},
        )
        assert st_ed_acl == 403

        # Unauthorized actor -> 403 on write, can_edit=False on read
        server.api.actor = "stranger"
        st_forbid, _ = _http_local(
            server,
            "POST",
            "/api/v2/bots/dual-local-bot/versions",
            {"base_version": 4, "soul": "unauthorized"},
        )
        assert st_forbid == 403
        st_ro_detail, ro_detail = _http_local(server, "GET", "/api/v2/bots/dual-local-bot")
        assert st_ro_detail == 200
        assert ro_detail["bot"]["can_edit"] is False
        assert ro_detail["bot"]["editable"] is False

        # Builtin bot -> 403, missing bot -> 404
        server.api.actor = "local-user"
        st_builtin, _ = _http_local(
            server,
            "POST",
            "/api/v2/bots/flex-initial/versions",
            {"base_version": 1, "name": "Hacked Builtin"},
        )
        assert st_builtin == 403
        st_missing, _ = _http_local(server, "GET", "/api/v2/bots/does-not-exist")
        assert st_missing == 404
        st_missing_v, _ = _http_local(
            server,
            "POST",
            "/api/v2/bots/does-not-exist/versions",
            {"base_version": 1, "name": "Missing"},
        )
        assert st_missing_v == 404
    finally:
        server.shutdown()
        thread.join(2)
        server.server_close()
        server.executor.close()
        store.close()

    # Reopen SQLite from scratch (simulate app restart / page reopen) and verify exact persistence
    reopened_store = FowStore(db_path)
    reopened_api = FowApi(reopened_store, actor="local-user")
    try:
        st_list, listed = reopened_api.dispatch("GET", "/api/v2/bots", None)
        assert st_list == 200
        matches = [b for b in listed["bots"] if b["bot_id"] == "dual-local-bot"]
        assert len(matches) == 1
        reloaded = matches[0]
        assert reloaded["version"] == 4
        assert reloaded["avatar"] == "avatar-14"
        assert reloaded["runtime"]["model"] == "gpt-5.4-mini"
        assert reloaded["runtime"]["reasoningEffort"] == "medium"
        assert reloaded["memory_ref"] == "memory://pallas/v2"
        assert reloaded["memory_refresh_time"] == "06:30"
        assert reloaded["memory_refresh_timezone"] == "UTC"
        assert reloaded["owner"] == "local-user"
        assert reloaded["author"] == "collab-editor"
        assert reloaded["can_edit"] is True

        st_d, det = reopened_api.dispatch("GET", "/api/v2/bots/dual-local-bot", None)
        assert st_d == 200
        assert det["bot"]["version"] == 4
        assert det["bot"]["avatar"] == "avatar-14"
        assert det["bot"]["runtime"]["model"] == "gpt-5.4-mini"
        assert det["bot"]["runtime"]["reasoningEffort"] == "medium"

        st_h, hist = reopened_api.dispatch("GET", "/api/v2/bots/dual-local-bot/versions", None)
        assert st_h == 200
        assert [v["version"] for v in hist["versions"]] == [1, 2, 3, 4]
        assert [v["author"] for v in hist["versions"]] == [
            "local-user",
            "local-user",
            "local-user",
            "collab-editor",
        ]
        assert hist["versions"][0]["avatar"] == "avatar-05"
        assert hist["versions"][0]["runtime"]["model"] == "gpt-5.4"
        assert hist["versions"][0]["runtime"]["reasoningEffort"] == "high"
        assert hist["versions"][3]["avatar"] == "avatar-14"
        assert hist["versions"][3]["runtime"]["model"] == "gpt-5.4-mini"
        assert hist["versions"][3]["runtime"]["reasoningEffort"] == "medium"
    finally:
        reopened_api.executor.close()
        reopened_store.close()


# ---------------------------------------------------------------------------
# 3 & 4. Team Mode (Real Hub + DesktopTeam.dispatch())
# ---------------------------------------------------------------------------


def test_team_mode_desktop_team_create_edit_version_permissions_and_cross_team(tmp_path):
    hub, httpd, thread, db_path, cfg, members, tokens, principals = _make_hub_fixture(tmp_path)
    legacy = FowStore(tmp_path / "legacy.db")
    try:
        client = _LocalHttpHubClient(httpd.server_port)
        owner_id = principals["u-owner"]["member"]
        editor_reader_id = principals["u-editor-reader"]["member"]

        desktop_owner, owner_local_hits = _make_desktop(
            legacy, client, tokens["u-owner"], principals["u-owner"]
        )
        desktop_editor_reader, editor_local_hits = _make_desktop(
            legacy, client, tokens["u-editor-reader"], principals["u-editor-reader"]
        )
        desktop_plain_reader, plain_local_hits = _make_desktop(
            legacy, client, tokens["u-plain-reader"], principals["u-plain-reader"]
        )
        desktop_other_team, other_local_hits = _make_desktop(
            legacy, client, tokens["u-other-team"], principals["u-other-team"]
        )

        # 3a. Create Bot via DesktopTeam with blank bot_id + avatar: None -> reaches Hub
        st, created = desktop_owner.dispatch(
            "POST",
            "/api/v2/bots",
            {
                "bot_id": "",
                "name": "Team Roofline Bot",
                "domain": "PallasKernels",
                "visibility": "team",
                "execution_mode": "agent",
                "avatar": None,
                "soul": "团队初版灵魂",
                "runtime": {
                    "agent": "codex",
                    "agentSource": "hub-src",
                    "model": "gpt-5.4",
                    "reasoningEffort": "high",
                },
                "memory_ref": "team-roofline-mem",
                "memory_refresh_time": "21:30",
                "memory_refresh_timezone": "Asia/Shanghai",
                "editors": [editor_reader_id],
            },
        )
        assert st == 200
        bot = created["bot"]
        bot_id = bot["bot_id"]
        assert re.fullmatch(r"bot-team-roofline-bot-[0-9a-f]{6}", bot_id)
        assert bot["version"] == 1
        assert bot["avatar"] == "avatar-01"
        assert bot["owner"] == owner_id
        assert bot["created_by"] == owner_id
        assert bot["author"] == owner_id
        assert bot["editors"] == [editor_reader_id]
        assert bot["can_edit"] is True
        assert bot["editable"] is True

        # Immediately visible in GET /api/v2/bots & GET /api/v2/bots/{botId}
        st_list, listed = desktop_owner.dispatch("GET", "/api/v2/bots", None)
        assert st_list == 200
        listed_bot = next(b for b in listed["bots"] if b["bot_id"] == bot_id)
        assert listed_bot["avatar"] == "avatar-01"
        assert listed_bot["runtime"]["model"] == "gpt-5.4"
        assert listed_bot["runtime"]["reasoningEffort"] == "high"
        assert listed_bot["memory_ref"] == "team-roofline-mem"
        assert listed_bot["memory_refresh_time"] == "21:30"
        assert listed_bot["memory_refresh_timezone"] == "Asia/Shanghai"
        assert listed_bot["memory_refresh_enabled_runtime"] is True
        assert listed_bot["memory_refresh_status"] == "scheduled"

        st_det, det = desktop_owner.dispatch("GET", f"/api/v2/bots/{bot_id}", None)
        assert st_det == 200
        assert det["bot"]["bot_id"] == bot_id
        assert det["bot"]["avatar"] == "avatar-01"

        # Non-editor reader cannot create bots (rejected by Hub with 403, never hits local API)
        st_reader_create, _ = desktop_plain_reader.dispatch(
            "POST",
            "/api/v2/bots",
            {"name": "Reader Attempt", "avatar": None},
        )
        assert st_reader_create == 403

        # Invalid non-empty avatar rejected with 400
        st_bad_av, _ = desktop_owner.dispatch(
            "POST",
            "/api/v2/bots",
            {"name": "Bad Avatar", "avatar": "avatar-21"},
        )
        assert st_bad_av == 400

        # code_only bot with runtime: None must not crash GET /api/v2/bots projection
        st_code, code_res = desktop_owner.dispatch(
            "POST",
            "/api/v2/bots",
            {
                "name": "Team Code Bot",
                "execution_mode": "code_only",
                "code_entrypoint": "fow.check:run",
                "runtime": None,
                "avatar": None,
            },
        )
        assert st_code == 200
        assert code_res["bot"]["avatar"] == "avatar-01"
        st_list_code, listed_after_code = desktop_owner.dispatch("GET", "/api/v2/bots", None)
        assert st_list_code == 200
        assert any(b["bot_id"] == code_res["bot"]["bot_id"] for b in listed_after_code["bots"])

        # 4a. Owner publishes v2 updating model, reasoningEffort, avatar, memory
        st_v2, v2_res = desktop_owner.dispatch(
            "POST",
            f"/api/v2/bots/{bot_id}/versions",
            {
                "base_version": 1,
                "name": "Team Roofline Bot v2",
                "avatar": "avatar-12",
                "soul": "团队二版灵魂",
                "runtime": {
                    "agent": "codex",
                    "agentSource": "hub-src-2",
                    "model": "gpt-5.4-mini",
                    "reasoningEffort": "medium",
                },
                "memory_ref": "team-roofline-mem-v2",
                "memory_refresh_time": "08:15",
                "memory_refresh_timezone": "Asia/Shanghai",
            },
        )
        assert st_v2 == 200
        assert v2_res["bot"]["version"] == 2
        assert v2_res["bot"]["avatar"] == "avatar-12"
        assert v2_res["bot"]["runtime"]["model"] == "gpt-5.4-mini"
        assert v2_res["bot"]["runtime"]["reasoningEffort"] == "medium"

        # 4b. Reader listed in editors publishes v3 with avatar: None -> succeeds & preserves avatar-12!
        st_v3, v3_res = desktop_editor_reader.dispatch(
            "POST",
            f"/api/v2/bots/{bot_id}/versions",
            {
                "base_version": 2,
                "avatar": None,
                "soul": "reader 协作者发布 v3",
            },
        )
        assert st_v3 == 200
        assert v3_res["bot"]["version"] == 3
        assert v3_res["bot"]["avatar"] == "avatar-12"
        assert v3_res["bot"]["owner"] == owner_id
        assert v3_res["bot"]["created_by"] == owner_id
        assert v3_res["bot"]["author"] == editor_reader_id

        # 4c. Reader listed in editors can also publish via POST /api/v2/bots/{botId}
        st_v4, v4_res = desktop_editor_reader.dispatch(
            "POST",
            f"/api/v2/bots/{bot_id}",
            {"base_version": 3, "avatar": "", "soul": "reader 协作者直写 v4"},
        )
        assert st_v4 == 200
        assert v4_res["bot"]["version"] == 4
        assert v4_res["bot"]["avatar"] == "avatar-12"
        assert v4_res["bot"]["author"] == editor_reader_id

        # Editor reader cannot change editors list -> 403
        st_ed_acl, _ = desktop_editor_reader.dispatch(
            "POST",
            f"/api/v2/bots/{bot_id}/versions",
            {"base_version": 4, "editors": [editor_reader_id]},
        )
        assert st_ed_acl == 403

        # 4d. Non-editor reader is rejected by Hub with 403 (and sees can_edit=False on GET)
        st_plain_v, _ = desktop_plain_reader.dispatch(
            "POST",
            f"/api/v2/bots/{bot_id}/versions",
            {"base_version": 4, "soul": "forbidden"},
        )
        assert st_plain_v == 403
        st_plain_det, plain_det = desktop_plain_reader.dispatch("GET", f"/api/v2/bots/{bot_id}", None)
        assert st_plain_det == 200
        assert plain_det["bot"]["can_edit"] is False
        assert plain_det["bot"]["editable"] is False

        # 4e. Cross-team author is rejected with 403 on write and 404 on read
        st_cross_ver, _ = desktop_other_team.dispatch(
            "POST",
            f"/api/v2/bots/{bot_id}/versions",
            {"base_version": 4, "soul": "cross team"},
        )
        assert st_cross_ver == 403
        st_cross_put, _ = desktop_other_team.dispatch(
            "POST",
            f"/api/v2/bots/{bot_id}",
            {"base_version": 4, "soul": "cross team direct"},
        )
        assert st_cross_put == 403
        st_cross_get, _ = desktop_other_team.dispatch("GET", f"/api/v2/bots/{bot_id}", None)
        assert st_cross_get == 404

        # Cross-team member cannot be added to editors -> 403
        st_cross_ed, _ = desktop_owner.dispatch(
            "POST",
            f"/api/v2/bots/{bot_id}/versions",
            {"base_version": 4, "editors": [principals["u-other-team"]["member"]]},
        )
        assert st_cross_ed == 403

        # 4f. Stale base_version -> 409; forged server-managed fields -> 400
        st_stale, _ = desktop_owner.dispatch(
            "POST",
            f"/api/v2/bots/{bot_id}/versions",
            {"base_version": 1, "soul": "stale"},
        )
        assert st_stale == 409
        st_forged, _ = desktop_owner.dispatch(
            "POST",
            f"/api/v2/bots/{bot_id}/versions",
            {"base_version": 4, "created_by": "forged"},
        )
        assert st_forged == 400

        # Verify version history & zero leakage to local FowApi
        st_hist, hist = desktop_owner.dispatch("GET", f"/api/v2/bots/{bot_id}/versions", None)
        assert st_hist == 200
        assert hist["botId"] == bot_id
        assert [v["version"] for v in hist["versions"]] == [1, 2, 3, 4]
        assert [v["author"] for v in hist["versions"]] == [
            owner_id,
            owner_id,
            editor_reader_id,
            editor_reader_id,
        ]
        assert not owner_local_hits
        assert not editor_local_hits
        assert not plain_local_hits
        assert not other_local_hits
    finally:
        httpd.shutdown()
        thread.join(2)
        httpd.server_close()
        hub.close()
        legacy.close()

    # Reopen Hub SQLite DB to verify persistence across restart/reopen
    hub2 = Hub(db_path, cfg, members, memory_root=tmp_path / "hub_memory")
    try:
        tok2 = secrets.token_urlsafe(16)
        hub2.sessions[key(tok2)] = ("u-owner", time.time() + 600)
        reloaded_list = hub2.bots(tok2)["bots"]
        reloaded = next(b for b in reloaded_list if b["bot_id"] == bot_id)
        assert reloaded["version"] == 4
        assert reloaded["avatar"] == "avatar-12"
        assert reloaded["runtime"]["model"] == "gpt-5.4-mini"
        assert reloaded["runtime"]["reasoningEffort"] == "medium"
        assert reloaded["memory_ref"] == "team-roofline-mem-v2"
        assert reloaded["memory_refresh_time"] == "08:15"
        assert reloaded["memory_refresh_timezone"] == "Asia/Shanghai"
        assert reloaded["owner"] == owner_id
        assert reloaded["author"] == editor_reader_id
        assert reloaded["editors"] == [editor_reader_id]
        assert reloaded["can_edit"] is True
    finally:
        hub2.close()
