"""Single-tenant pilot. OAuth is the only way to obtain a session over the network."""

import hashlib
import json
import os
import re
import secrets
import sqlite3
import ssl
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fow.domain import BotDefinition, canonical_json, utc_now
from fow.memory_refresh import MemoryRefreshScheduler, SQLiteRefreshLedger
from fow.sharing import validate
from server.memory_refresh_hub import (
    HubMemoryRefreshService,
    HubMemoryRefreshStore,
    next_refresh_at,
)

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config"
CALLBACK = "/api/v1/auth/dingtalk/callback"
LOGIN = "https://login.dingtalk.com/oauth2/auth"
API = "https://api.dingtalk.com/v1.0"

VALID_PERMISSIONS = frozenset({"read", "execute", "edit", "publish", "accept", "download", "admin"})
BOT_SERVER_FIELDS = frozenset(
    {
        "owner", "owner_id", "ownerId", "created_by", "createdBy",
        "created_at", "createdAt", "author", "can_edit", "canEdit", "editable",
    }
)
BOT_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{1,48}\Z")
AVATAR_ID = re.compile(r"avatar-(?:0[1-9]|1[0-9]|20)\Z")
CLOCK_TIME = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]\Z")


def skypilot_dashboard_config(cfg, principal=None):
    """Return a safe dashboard link only for an explicitly bound team."""
    if not principal:
        return {"configured": False, "reason": "missing_team_binding"}
    raw_map = cfg.get("FOW_SKYPILOT_TEAMS_JSON", "")
    try:
        mapping = raw_map if isinstance(raw_map, dict) else json.loads(raw_map or "{}")
    except (TypeError, ValueError, json.JSONDecodeError):
        return {"configured": False, "reason": "invalid"}
    if not isinstance(mapping, dict):
        return {"configured": False, "reason": "invalid"}
    team_key = f"{principal['corpId']}:{principal['teamId']}"
    binding = mapping.get(team_key)
    if not isinstance(binding, dict):
        return {"configured": False, "reason": "missing"}
    if binding.get("enabled") is not True:
        return {"configured": False, "reason": "disabled"}
    raw = str(binding.get("url", "")).strip()
    if not raw:
        return {"configured": False, "reason": "missing"}
    parsed = urlsplit(raw)
    host = parsed.hostname or ""
    try:
        port = parsed.port
    except ValueError:
        return {"configured": False, "reason": "invalid"}
    if (
        parsed.scheme != "https"
        or not host
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or port is None and ":" in parsed.netloc
    ):
        return {"configured": False, "reason": "invalid"}
    return {
        "configured": True,
        "url": parsed.geturl(),
        "scheme": parsed.scheme,
        "transportSecure": parsed.scheme == "https",
        "readOnly": True,
    }


def key(value):
    return hashlib.sha256(value.encode()).hexdigest()


class Problem(Exception):
    def __init__(self, status, message):
        self.status = status
        super().__init__(message)


def ding_identity(cfg, code):
    body = {
        "clientId": cfg["DINGTALK_CLIENT_ID"],
        "clientSecret": cfg["DINGTALK_CLIENT_SECRET"],
        "code": code,
        "grantType": "authorization_code",
    }
    req = Request(
        API + "/oauth2/userAccessToken",
        json.dumps(body).encode(),
        {"Content-Type": "application/json"},
    )
    with urlopen(req, timeout=8) as response:
        token = json.load(response)
    if token.get("corpId") != cfg["DINGTALK_CORP_ID"]:
        raise Problem(403, "企业不匹配")
    req = Request(
        API + "/contact/users/me", headers={"x-acs-dingtalk-access-token": token["accessToken"]}
    )
    with urlopen(req, timeout=8) as response:
        return json.load(response)["unionId"]


class Hub:
    DEFAULT_PERMISSIONS = {
        "reader": frozenset({"read", "download"}),
        "author": frozenset({"read", "execute", "edit", "download"}),
        "publisher": frozenset({"read", "execute", "edit", "publish", "accept", "download"}),
    }

    def __init__(self, path, cfg, members, *, clock=None, scan_interval=None, memory_root=None):
        self.cfg = cfg
        self.corp = cfg.get("DINGTALK_CORP_ID", "")
        self.members = members
        self.changed = threading.Condition()
        self.bot_lock = threading.Lock()
        self.pending = {}
        self.sessions = {}
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.scan_interval = float(scan_interval if scan_interval is not None else cfg.get("FOW_MEMORY_REFRESH_SCAN_SECONDS", 30))
        if self.scan_interval <= 0:
            raise ValueError("scan_interval must be positive")
        self._refresh_stop = threading.Event()
        self._refresh_thread = None
        self._closed = False
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""PRAGMA journal_mode=WAL;
        PRAGMA temp_store=MEMORY;
        CREATE TABLE IF NOT EXISTS changes(
         seq INTEGER PRIMARY KEY AUTOINCREMENT, corp TEXT, team TEXT, owner TEXT, handle TEXT,
         item TEXT, version INTEGER, content TEXT, updated TEXT);
        CREATE INDEX IF NOT EXISTS team_cursor ON changes(corp,team,seq);
        CREATE INDEX IF NOT EXISTS team_item ON changes(corp,team,item,seq);
        CREATE TABLE IF NOT EXISTS run_events(
         corp TEXT, team TEXT, run_id TEXT, event_id TEXT, seq INTEGER,
         content TEXT, updated TEXT, PRIMARY KEY(corp,team,run_id,event_id));
        CREATE UNIQUE INDEX IF NOT EXISTS run_event_seq ON run_events(corp,team,run_id,seq);
        CREATE TABLE IF NOT EXISTS run_artifacts(
         corp TEXT, team TEXT, artifact_id TEXT, run_id TEXT, content TEXT, updated TEXT,
         PRIMARY KEY(corp,team,artifact_id));
        CREATE TABLE IF NOT EXISTS run_runs(
         corp TEXT, team TEXT, run_id TEXT, content TEXT, updated TEXT,
         PRIMARY KEY(corp,team,run_id));
        CREATE TABLE IF NOT EXISTS bots(
         corp TEXT, team TEXT, bot_id TEXT, version INTEGER, owner TEXT, author TEXT,
         editors TEXT NOT NULL DEFAULT '[]', content TEXT, created_at TEXT,
         PRIMARY KEY(corp,team,bot_id,version));
        """)
        db_path = Path(path) if str(path) != ":memory:" else ROOT / "data"
        self.memory_refresh_store = HubMemoryRefreshStore(
            self.db,
            memory_root or cfg.get("FOW_MEMORY_ROOT") or db_path.parent / "memory",
        )
        self.memory_refresh_ledger = SQLiteRefreshLedger(self.db)

    def ready(self):
        uri = urlsplit(self.cfg.get("DINGTALK_REDIRECT_URI", ""))
        return bool(
            self.corp
            and self.cfg.get("DINGTALK_CLIENT_ID")
            and self.cfg.get("DINGTALK_CLIENT_SECRET")
            and uri.scheme == "https"
            and uri.hostname
            and uri.path == CALLBACK
            and not uri.query
            and not uri.fragment
            and self.members
        )

    def member(self, uid):
        entry = self.members.get(uid)
        team = entry.get("teamId", entry.get("team")) if entry else None
        if (
            not uid
            or not entry
            or not isinstance(team, str)
            or not team.strip()
            or not entry.get("handle")
            or entry.get("corpId") != self.corp
            or entry.get("role") not in ("reader", "author", "publisher")
        ):
            raise Problem(403, "不在试点名单或账号已停用")
        if "permissions" in entry:
            permissions = entry["permissions"]
            if not isinstance(permissions, list) or any(
                not isinstance(item, str) or item not in VALID_PERMISSIONS for item in permissions
            ):
                raise Problem(403, "账号权限配置无效")
        else:
            permissions = self.DEFAULT_PERMISSIONS[entry["role"]]
        return {
            "member": key(self.corp + "\0" + uid),
            "corpId": self.corp,
            "teamId": team,
            "team": team,
            "role": entry["role"],
            "handle": entry["handle"],
            "permissions": sorted(set(permissions)),
        }

    @classmethod
    def can(cls, principal, action):
        return action in set(principal.get("permissions", ()))

    def principal(self, token):
        uid, until = self.sessions.get(key(token), ("", 0))
        if until <= time.time():
            self.sessions.pop(key(token), None)
            raise Problem(401, "请登录钉钉")
        return self.member(uid)

    def start(self):
        if not self.ready():
            raise Problem(503, "等待管理员配置钉钉应用和试点成员")
        with self.changed:
            self.pending = {k: v for k, v in self.pending.items() if v["until"] > time.time()}
            if len(self.pending) >= 500:
                raise Problem(429, "请稍后重试")
            state, proof = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
            self.pending[state] = {
                "proof": key(proof),
                "until": time.time() + 300,
                "status": "pending",
            }
        query = urlencode(
            {
                "client_id": self.cfg["DINGTALK_CLIENT_ID"],
                "redirect_uri": self.cfg["DINGTALK_REDIRECT_URI"],
                "scope": "openid corpid",
                "response_type": "code",
                "prompt": "consent",
                "state": state,
                "corpId": self.corp,
            }
        )
        return {"authorizationUrl": LOGIN + "?" + query, "state": state, "proof": proof}

    def callback(self, state, code):
        with self.changed:
            pair = self.pending.get(state)
            if not pair or pair["until"] <= time.time() or pair["status"] != "pending":
                raise Problem(400, "授权已失效，请返回 FOW 重试。")
            pair["status"] = "exchanging"
        try:
            if not code:
                raise Problem(400, "授权已取消")
            uid = ding_identity(self.cfg, code)
            self.member(uid)
        except Exception as exc:
            with self.changed:
                pair["status"] = "denied"
            if isinstance(exc, Problem):
                raise
            raise Problem(502, "钉钉换码失败，请检查应用权限或网络。") from None
        with self.changed:
            pair.update(status="ready", uid=uid)
        return "钉钉授权完成，请返回 Frame Our Work。"

    def finish(self, body):
        with self.changed:
            state = body["state"]
            pair = self.pending.get(state)
            if (
                not pair
                or pair["until"] <= time.time()
                or not secrets.compare_digest(pair["proof"], key(body["proof"]))
            ):
                raise Problem(401, "登录已失效，请重试")
            if pair["status"] in ("pending", "exchanging"):
                return {"pending": True}
            del self.pending[state]
            if pair["status"] != "ready":
                raise Problem(403, "授权未完成或不在试点名单，请联系管理员")
            principal = self.member(pair["uid"])
            token = secrets.token_urlsafe(32)
            self.sessions = {k: v for k, v in self.sessions.items() if v[1] > time.time()}
            self.sessions[key(token)] = (pair["uid"], time.time() + 8 * 3600)
            return {"token": token, "principal": principal}

    def put(self, token, rows):
        if not isinstance(rows, list) or not 1 <= len(rows) <= 64:
            raise ValueError
        for row in rows:
            validate(row)
        with self.changed, self.db:
            p = self.principal(token)
            if not self.can(p, "edit"):
                raise Problem(403, "当前成员没有编辑权限")
            changed = 0
            for item in rows:
                prev = self.db.execute(
                    "SELECT * FROM changes WHERE corp=? AND team=? AND item=? ORDER BY seq DESC LIMIT 1",
                    (self.corp, p["team"], item["id"]),
                ).fetchone()
                if item.get("published") and not self.can(p, "publish"):
                    raise Problem(403, "当前成员没有发布权限")
                if item.get("accepted") and not self.can(p, "accept"):
                    raise Problem(403, "当前成员没有验收权限")
                content = canonical_json(item)
                if prev:
                    release = (item.get("published") and self.can(p, "publish")) or (item.get("accepted") and self.can(p, "accept"))
                    if prev["owner"] != p["member"] and not release:
                        raise Problem(403, "只允许更新本人记录")
                    if prev["content"] == content:
                        continue
                    old = json.loads(prev["content"])
                    retire = old.get("retired") is False and item == dict(old, retired=True)
                    if (
                        old["kind"] != item["kind"]
                        or old.get("retired")
                        or (not retire and item["version"] <= prev["version"])
                    ):
                        raise Problem(409, "版本冲突，未覆盖团队记录")
                self.db.execute(
                    "INSERT INTO changes(corp,team,owner,handle,item,version,content,updated) VALUES(?,?,?,?,?,?,?,?)",
                    (
                        self.corp,
                        p["team"],
                        p["member"],
                        p["handle"],
                        item["id"],
                        item["version"],
                        content,
                        utc_now(),
                    ),
                )
                changed += 1
            if changed:
                self.changed.notify_all()
            return {"changed": changed}

    def pull(self, token, after, wait):
        if after < 0:
            raise ValueError
        deadline = time.monotonic() + min(wait, 20)
        with self.changed:
            while True:
                p = self.principal(token)
                if not self.can(p, "read"):
                    raise Problem(403, "当前成员没有读取权限")
                rows = self.db.execute(
                    "SELECT * FROM changes WHERE corp=? AND team=? AND seq>? ORDER BY seq LIMIT 65",
                    (self.corp, p["team"], after),
                ).fetchall()
                remaining = deadline - time.monotonic()
                if rows or remaining <= 0:
                    break
                self.changed.wait(remaining)
            entries = [
                dict(
                    json.loads(r["content"]),
                    owner=r["owner"],
                    handle=r["handle"],
                    updated=r["updated"],
                )
                for r in rows[:64]
            ]
            return {
                "records": entries,
                "cursor": rows[len(entries) - 1]["seq"] if entries else after,
                "more": len(rows) > 64,
            }

    def assets(self, token, kind=None, asset_id=None, *, require_read=True):
        p = self.principal(token)
        if require_read and not self.can(p, "read"):
            raise Problem(403, "当前成员没有读取权限")
        rows = self.db.execute(
            "SELECT c.content FROM changes c JOIN (SELECT item, MAX(seq) AS seq FROM changes WHERE corp=? AND team=? GROUP BY item) latest ON latest.item=c.item AND latest.seq=c.seq WHERE c.corp=? AND c.team=? ORDER BY c.seq DESC",
            (self.corp, p["team"], self.corp, p["team"]),
        ).fetchall()
        result = [json.loads(row[0]) for row in rows]
        if kind:
            result = [row for row in result if row.get("kind") == kind]
        if asset_id:
            result = [row for row in result if row.get("id") == asset_id]
        return result

    @staticmethod
    def _validate_bot_fields(data):
        avatar = data.get("avatar", "avatar-01")
        if not isinstance(avatar, str) or not AVATAR_ID.fullmatch(avatar):
            raise ValueError("avatar must be avatar-01 through avatar-20")
        refresh = data.get("memory_refresh_time")
        if refresh is not None and (
            not isinstance(refresh, str) or not CLOCK_TIME.fullmatch(refresh)
        ):
            raise ValueError("memory_refresh_time must use HH:MM")
        timezone_name = data.get("memory_refresh_timezone")
        if timezone_name is not None:
            if not isinstance(timezone_name, str) or not timezone_name.strip():
                raise ValueError("memory_refresh_timezone must be an IANA timezone")
            try:
                ZoneInfo(timezone_name)
            except ZoneInfoNotFoundError as exc:
                raise ValueError("memory_refresh_timezone must be an IANA timezone") from exc
        if refresh is not None and timezone_name is None:
            raise ValueError("memory_refresh_timezone is required")
        editors = data.get("editors", data.get("editorIds", []))
        if not isinstance(editors, list) or any(
            not isinstance(editor, str) or not editor.strip() for editor in editors
        ):
            raise ValueError("editors must be a list of member ids")
        if len(set(editors)) != len(editors):
            raise ValueError("editors must not contain duplicates")

    def _team_member_ids(self, team):
        return {
            key(self.corp + "\0" + uid)
            for uid, entry in self.members.items()
            if entry.get("corpId") == self.corp
            and entry.get("teamId", entry.get("team")) == team
            and entry.get("handle")
            and entry.get("role") in ("reader", "author", "publisher")
        }

    def _bot_editors(self, row):
        try:
            editors = json.loads(row["editors"] or "[]")
        except (TypeError, ValueError):
            raise Problem(500, "stored bot editor metadata is invalid")
        if not isinstance(editors, list):
            raise Problem(500, "stored bot editor metadata is invalid")
        return editors

    def _bot_can_edit(self, principal, row):
        return principal["member"] == row["owner"] or principal["member"] in self._bot_editors(row)

    def bots(self, token):
        principal = self.principal(token)
        if not self.can(principal, "read"):
            raise Problem(403, "current account cannot read bots")
        rows = self.db.execute(
            """
            SELECT b.* FROM bots b
            JOIN (
                SELECT bot_id, MAX(version) AS version
                FROM bots WHERE corp=? AND team=? GROUP BY bot_id
            ) latest ON latest.bot_id=b.bot_id AND latest.version=b.version
            WHERE b.corp=? AND b.team=? ORDER BY b.bot_id
            """,
            (self.corp, principal["team"], self.corp, principal["team"]),
        ).fetchall()
        result = []
        for row in rows:
            bot = json.loads(row["content"])
            if bot.get("visibility") == "private" and not self._bot_can_edit(principal, row):
                continue
            editable = self._bot_can_edit(principal, row)
            bot.update(
                created_by=row["owner"],
                owner=row["owner"],
                author=row["author"],
                editors=self._bot_editors(row),
                editorIds=self._bot_editors(row),
                can_edit=editable,
                editable=editable,
            )
            bot.update(self._refresh_projection(principal, bot))
            result.append(bot)
        return {"bots": result}

    def bot_versions(self, token, bot_id):
        principal = self.principal(token)
        if not self.can(principal, "read"):
            raise Problem(403, "current account cannot read bots")
        rows = self.db.execute(
            "SELECT * FROM bots WHERE corp=? AND team=? AND bot_id=? ORDER BY version",
            (self.corp, principal["team"], bot_id),
        ).fetchall()
        if not rows:
            raise Problem(404, "bot not found")
        if any(json.loads(row["content"]).get("visibility") == "private" and not self._bot_can_edit(principal, row) for row in rows):
            raise Problem(404, "bot not found")
        versions = []
        for row in rows:
            bot = json.loads(row["content"])
            bot.update(
                owner=row["owner"],
                created_by=row["owner"],
                author=row["author"],
                editors=self._bot_editors(row),
                editorIds=self._bot_editors(row),
                can_edit=self._bot_can_edit(principal, row),
                editable=self._bot_can_edit(principal, row),
            )
            versions.append(bot)
        return {"botId": bot_id, "versions": versions}

    def put_bot(self, token, bot_id, data, base_version=None):
        principal = self.principal(token)
        if not isinstance(data, dict):
            raise ValueError
        if BOT_SERVER_FIELDS.intersection(data):
            raise ValueError("ownership and edit metadata are server-managed")
        if bot_id is not None:
            if not isinstance(bot_id, str):
                raise ValueError("invalid bot id")
            bot_id = bot_id.strip()
        else:
            raw_bot_id = data.get("bot_id") if data.get("bot_id") is not None else data.get("botId")
            if raw_bot_id is None or (isinstance(raw_bot_id, str) and not raw_bot_id.strip()):
                raw_name = data.get("name")
                name_str = raw_name if isinstance(raw_name, str) else ""
                slug = re.sub(r"[^a-z0-9]+", "-", name_str.lower()).strip("-")[:24]
                bot_id = f"bot-{slug or 'custom'}-{secrets.token_hex(3)}"
            elif isinstance(raw_bot_id, str):
                bot_id = raw_bot_id.strip()
            else:
                raise ValueError("invalid bot id")
        if not BOT_ID.fullmatch(bot_id):
            raise ValueError("invalid bot id")
        requested_editors = data.get("editors", data.get("editorIds", []))
        if not isinstance(requested_editors, list):
            raise ValueError("editors must be a list of member ids")
        with self.bot_lock, self.db:
            latest = self.db.execute(
                "SELECT * FROM bots WHERE corp=? AND team=? AND bot_id=? ORDER BY version DESC LIMIT 1",
                (self.corp, principal["team"], bot_id),
            ).fetchone()
            if latest:
                if not self._bot_can_edit(principal, latest):
                    raise Problem(403, "bot is not editable by this account")
                try:
                    requested = int(
                        base_version
                        if base_version is not None
                        else data.get("base_version", data.get("baseVersion"))
                    )
                except (TypeError, ValueError):
                    raise ValueError("base_version is required") from None
                if requested != int(latest["version"]):
                    raise Problem(409, "bot base version is stale")
                current = json.loads(latest["content"])
                version = int(latest["version"]) + 1
                owner = latest["owner"]
                editors = requested_editors if "editors" in data or "editorIds" in data else self._bot_editors(latest)
            else:
                if not self.can(principal, "edit"):
                    raise Problem(403, "current account cannot create bots")
                other_team = self.db.execute(
                    "SELECT 1 FROM bots WHERE corp=? AND bot_id=? AND team<>? LIMIT 1",
                    (self.corp, bot_id, principal["team"]),
                ).fetchone()
                if other_team:
                    raise Problem(403, "bot belongs to another team")
                current = {}
                version = 1
                owner = principal["member"]
                editors = requested_editors
            if not isinstance(editors, list) or any(
                not isinstance(editor, str) or not editor.strip() for editor in editors
            ):
                raise ValueError("editors must be a list of member ids")
            if len(set(editors)) != len(editors):
                raise ValueError("editors must not contain duplicates")
            if any(editor not in self._team_member_ids(principal["team"]) for editor in editors):
                raise Problem(403, "bot editor must belong to the current team")
            if latest and ("editors" in data or "editorIds" in data) and principal["member"] != owner:
                raise Problem(403, "only the bot owner can change editors")
            merged = dict(current)
            merged.update(data)
            merged.pop("base_version", None)
            merged.pop("baseVersion", None)
            merged.pop("editors", None)
            merged.pop("editorIds", None)
            merged.pop("botId", None)
            if any(k in data for k in ("avatar", "avatar_id", "avatarId")):
                raw_avatar = None
                for key_name in ("avatar", "avatar_id", "avatarId"):
                    if key_name not in data:
                        continue
                    candidate = data[key_name]
                    if candidate is None or (isinstance(candidate, str) and not candidate.strip()):
                        continue
                    raw_avatar = candidate
                    break
                if raw_avatar is None:
                    merged["avatar"] = current.get("avatar") or "avatar-01"
                elif isinstance(raw_avatar, str):
                    merged["avatar"] = raw_avatar.strip()
                else:
                    merged["avatar"] = raw_avatar
            elif not merged.get("avatar"):
                merged["avatar"] = "avatar-01"
            merged.pop("avatarId", None)
            merged.pop("avatar_id", None)
            if "memory_ref" not in data and "memoryRef" in data:
                merged["memory_ref"] = data["memoryRef"]
            merged.pop("memoryRef", None)
            if "memory_refresh_time" not in data and "memoryRefreshTime" in data:
                merged["memory_refresh_time"] = data["memoryRefreshTime"]
            merged.pop("memoryRefreshTime", None)
            if "memory_refresh_timezone" not in data and "memoryRefreshTimezone" in data:
                merged["memory_refresh_timezone"] = data["memoryRefreshTimezone"]
            merged.pop("memoryRefreshTimezone", None)
            merged["bot_id"] = bot_id
            merged["version"] = version
            merged["created_by"] = owner
            merged["author"] = principal["member"]
            merged["created_at"] = utc_now()
            self._validate_bot_fields(dict(merged, editors=editors))
            self.db.execute(
                "INSERT INTO bots(corp,team,bot_id,version,owner,author,editors,content,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    self.corp, principal["team"], bot_id, version, owner, principal["member"],
                    canonical_json(editors), canonical_json(merged), merged["created_at"],
                ),
            )
        merged.update(
            owner=owner, created_by=owner, author=principal["member"],
            editors=editors, editorIds=editors, can_edit=True, editable=True,
        )
        return {"bot": merged}

    def bot_activity(self, token):
        rows = self.bots(token)["bots"]
        for bot in rows:
            bot.update(status="idle", active_run_count=0, invocation_count=0, active_runs=[])
        return {"generated_at": utc_now(), "bots": rows}

    def _latest_bot_row(self, principal, bot_id):
        row = self.db.execute(
            "SELECT * FROM bots WHERE corp=? AND team=? AND bot_id=? ORDER BY version DESC LIMIT 1",
            (self.corp, principal["team"], bot_id),
        ).fetchone()
        if not row:
            raise Problem(404, "bot not found")
        return row

    @staticmethod
    def _bot_definition_from_stored(bot):
        normalized = dict(bot)
        if normalized.get("runtime") is None:
            normalized["runtime"] = {}
        if (
            normalized.get("execution_mode", "agent") != "code_only"
            and not normalized.get("agent")
            and isinstance(normalized.get("runtime"), dict)
            and normalized["runtime"].get("agent")
        ):
            normalized["agent"] = normalized["runtime"]["agent"]
        return BotDefinition.from_server_dict(normalized)

    def _refresh_projection(self, principal, bot):
        try:
            definition = self._bot_definition_from_stored(bot)
        except (TypeError, ValueError):
            return {
                "memory_refresh_enabled_runtime": False,
                "memory_refresh_status": "unavailable",
                "last_refreshed_at": None,
                "next_refresh_at": None,
                "last_refresh_error": "invalid bot refresh configuration",
                "last_refresh_entry_count": 0,
            }
        runtime_enabled = bool(definition.memory_refresh_enabled and definition.memory_ref)
        receipt = self.memory_refresh_store.latest_receipt(
            corp=self.corp, team=principal["team"], bot_id=definition.bot_id
        )
        if not runtime_enabled:
            status = "disabled" if not definition.memory_refresh_enabled else "unavailable"
        elif receipt and receipt["status"] in {"running", "failed", "unavailable", "succeeded"}:
            status = receipt["status"]
        else:
            status = "scheduled"
        next_at = next_refresh_at(definition, self.clock()) if runtime_enabled else None
        return {
            "memory_refresh_enabled_runtime": runtime_enabled,
            "memory_refresh_status": status,
            "last_refreshed_at": receipt.get("last_refreshed_at") if receipt else None,
            "next_refresh_at": next_at.isoformat() if next_at else None,
            "last_refresh_error": receipt.get("last_refresh_error") if receipt else None,
            "last_refresh_entry_count": receipt.get("last_refresh_entry_count", 0) if receipt else 0,
        }

    def record_memory_material(self, token, team_id, body):
        principal = self.principal(token)
        if team_id != principal["team"]:
            raise Problem(404, "team not found")
        if not self.can(principal, "edit"):
            raise Problem(403, "current account cannot record memory material")
        if not isinstance(body, dict):
            raise ValueError
        try:
            return self.memory_refresh_store.add_material(
                corp=self.corp, team=principal["team"],
                material_id=str(body["materialId"]), version=int(body["version"]),
                memory_ref=str(body["memoryRef"]), content=body["content"],
                source_member=principal["member"], retired=bool(body.get("retired", False)),
            )
        except KeyError as exc:
            raise ValueError(str(exc)) from None

    def authorize_memory_material(self, token, bot_id, body):
        principal = self.principal(token)
        if not self.can(principal, "accept"):
            raise Problem(403, "current account cannot authorize memory material")
        if not isinstance(body, dict):
            raise ValueError
        row = self._latest_bot_row(principal, bot_id)
        bot = json.loads(row["content"])
        memory_ref = bot.get("memoryRef", bot.get("memory_ref"))
        if not memory_ref:
            raise Problem(409, "bot memory_ref is not configured")
        try:
            material_id = str(body["materialId"])
            material_version = int(body["version"])
            approval_id = "approval_" + secrets.token_urlsafe(18)
            return self.memory_refresh_store.authorize(
                corp=self.corp, team=principal["team"], bot_id=bot_id,
                memory_ref=memory_ref, material_id=material_id,
                material_version=material_version, approval_id=approval_id,
                approved_by=principal["member"], expires_at=body.get("expiresAt"),
            )
        except KeyError:
            raise Problem(404, "memory material not found or retired") from None

    def refresh_bot(self, token, bot_id, *, manual=False):
        principal = self.principal(token)
        if not self.can(principal, "execute"):
            raise Problem(403, "current account cannot trigger memory refresh")
        row = self._latest_bot_row(principal, bot_id)
        bot = json.loads(row["content"])
        return self._run_bot_refresh(principal["team"], bot, manual=manual)

    def _run_bot_refresh(self, team, bot_data, *, manual=False):
        definition = self._bot_definition_from_stored(bot_data)
        scope = f"{self.corp}:{team}"
        service = HubMemoryRefreshService(
            self.memory_refresh_store, corp=self.corp, team=team, clock=self.clock
        )
        scheduler = MemoryRefreshScheduler(
            service, self.memory_refresh_ledger, clock=self.clock, scope=scope
        )
        now = self.clock()
        if manual and hasattr(scheduler, "run_manual"):
            result = scheduler.run_manual(definition, now=now)
        elif manual:
            due = next_refresh_at(definition, now)
            if due is None:
                result = scheduler.run_once(definition, now=now)
            else:
                result = scheduler.run_once(definition, now=due)
        else:
            result = scheduler.run_once(definition, now=now)
        local_date = result.local_date or now.date().isoformat()
        refresh_key = f"{scope}:{definition.bot_id}:{local_date}"
        execution = result.execution
        details = dict(execution.details) if execution else {}
        if result.status == "refreshed":
            status, error = "succeeded", None
        elif result.status in {"disabled", "not_due", "skipped_duplicate"}:
            status, error = "scheduled", None
        elif result.status == "unavailable":
            status, error = "unavailable", result.reason
        else:
            status, error = "failed", result.reason or details.get("error") or "refresh failed"
        when = now.isoformat() if status == "succeeded" else None
        previous = self.memory_refresh_store.receipt(refresh_key)
        if result.status == "skipped_duplicate" and previous and previous["status"] == "succeeded":
            return {
                "status": "succeeded",
                "botId": definition.bot_id,
                "version": definition.version,
                "refreshKey": refresh_key,
                "last_refreshed_at": previous.get("last_refreshed_at"),
                "next_refresh_at": previous.get("next_refresh_at"),
                "last_refresh_error": None,
                "last_refresh_entry_count": previous.get("last_refresh_entry_count", 0),
            }
        self.memory_refresh_store.record_receipt(
            refresh_key=refresh_key, corp=self.corp, team=team, bot_id=definition.bot_id,
            status=status, scheduled_for=result.scheduled_for,
            last_refreshed_at=when, next_refresh_at=(next_refresh_at(definition, now) or now).isoformat(),
            error=error, entry_count=details.get("count", 0), details=details,
        )
        return {
            "status": status,
            "botId": definition.bot_id,
            "version": definition.version,
            "refreshKey": refresh_key,
            "last_refreshed_at": when,
            "next_refresh_at": (next_refresh_at(definition, now) or now).isoformat(),
            "last_refresh_error": error,
            "last_refresh_entry_count": details.get("count", 0),
        }

    def refresh_tick(self):
        rows = self.db.execute(
            "SELECT b.* FROM bots b JOIN (SELECT corp,team,bot_id,MAX(version) version FROM bots GROUP BY corp,team,bot_id) latest ON latest.corp=b.corp AND latest.team=b.team AND latest.bot_id=b.bot_id AND latest.version=b.version WHERE b.corp=?",
            (self.corp,),
        ).fetchall()
        for row in rows:
            try:
                self._run_bot_refresh(row["team"], json.loads(row["content"]))
            except Exception as exc:
                now = self.clock()
                self.memory_refresh_store.record_receipt(
                    refresh_key=f"{self.corp}:{row['team']}:{row['bot_id']}:{now.date().isoformat()}",
                    corp=self.corp, team=row["team"], bot_id=row["bot_id"], status="failed",
                    error=str(exc), entry_count=0, next_refresh_at=now.isoformat(),
                )

    def _refresh_loop(self):
        while not self._refresh_stop.is_set():
            try:
                self.refresh_tick()
            except Exception:
                pass
            self._refresh_stop.wait(self.scan_interval)

    def start_background(self):
        if self._closed:
            raise RuntimeError("Hub is closed")
        if self._refresh_thread and self._refresh_thread.is_alive():
            return
        self._refresh_stop.clear()
        self._refresh_thread = threading.Thread(
            target=self._refresh_loop, name="fow-memory-refresh", daemon=True
        )
        self._refresh_thread.start()

    def stop_background(self):
        thread = self._refresh_thread
        if not thread:
            return
        self._refresh_stop.set()
        if thread is not threading.current_thread():
            thread.join()
        if not thread.is_alive():
            self._refresh_thread = None

    def close(self):
        self.stop_background()
        if self._refresh_thread and self._refresh_thread.is_alive():
            return
        if not self._closed:
            self.db.close()
            self._closed = True

    def put_asset(self, token, team_id, row, action=None):
        p = self.principal(token)
        if team_id != p["team"]:
            raise Problem(404, "team not found")
        latest = self.assets(token, asset_id=row.get("id"), require_read=False) if row.get("id") else []
        if action in ("publish", "accept") and latest:
            row = dict(row, version=max(int(row.get("version", 0)), int(latest[0]["version"]) + 1))
        if action == "publish":
            row = dict(row, published=True)
        elif action == "accept":
            row = dict(row, accepted=True)
        self.put(token, [row])
        return self.assets(token, asset_id=row["id"], require_read=False)[0]

    def append_run_event(self, token, run_id, event):
        p = self.principal(token)
        if not self.can(p, "execute"):
            raise Problem(403, "当前成员没有执行权限")
        if not isinstance(event, dict) or not event.get("eventId"):
            raise ValueError
        with self.changed, self.db:
            existing = self.db.execute(
                "SELECT content FROM run_events WHERE corp=? AND team=? AND run_id=? AND event_id=?",
                (self.corp, p["team"], run_id, event["eventId"]),
            ).fetchone()
            if existing:
                return json.loads(existing["content"])
            seq = self.db.execute(
                "SELECT COALESCE(MAX(seq),0)+1 FROM run_events WHERE corp=? AND team=? AND run_id=?",
                (self.corp, p["team"], run_id),
            ).fetchone()[0]
            saved = dict(event, runId=run_id, seq=seq, actor=event.get("actor") or p["member"], updated=utc_now())
            self.db.execute(
                "INSERT OR IGNORE INTO run_runs VALUES(?,?,?,?,?)",
                (self.corp, p["team"], run_id, canonical_json({"runId": run_id}), saved["updated"]),
            )
            self.db.execute(
                "INSERT INTO run_events VALUES(?,?,?,?,?,?,?)",
                (self.corp, p["team"], run_id, saved["eventId"], seq, canonical_json(saved), saved["updated"]),
            )
            self._publish_run_change(p, run_id)
            self.changed.notify_all()
            return saved

    def _run_summary_for(self, principal, run_id):
        row = self.db.execute("SELECT content FROM run_runs WHERE corp=? AND team=? AND run_id=?", (self.corp, principal["team"], run_id)).fetchone()
        if not row:
            raise Problem(404, "run not found")
        result = json.loads(row[0])
        result["events"] = [
            json.loads(item[0])
            for item in self.db.execute(
                "SELECT content FROM run_events WHERE corp=? AND team=? AND run_id=? ORDER BY seq",
                (self.corp, principal["team"], run_id),
            )
        ]
        result["artifacts"] = [
            json.loads(item[0])
            for item in self.db.execute(
                "SELECT content FROM run_artifacts WHERE corp=? AND team=? AND run_id=? ORDER BY updated",
                (self.corp, principal["team"], run_id),
            )
        ]
        return result

    def _publish_run_change(self, principal, run_id):
        result = self._run_summary_for(principal, run_id)
        item = f"run:{run_id}"
        previous = self.db.execute(
            "SELECT COALESCE(MAX(version),0) FROM changes WHERE corp=? AND team=? AND item=?",
            (self.corp, principal["team"], item),
        ).fetchone()[0]
        version = int(previous) + 1
        record = dict(result, kind="run", id=item, version=version)
        self.db.execute(
            "INSERT INTO changes(corp,team,owner,handle,item,version,content,updated) VALUES(?,?,?,?,?,?,?,?)",
            (
                self.corp,
                principal["team"],
                principal["member"],
                principal["handle"],
                item,
                version,
                canonical_json(record),
                utc_now(),
            ),
        )

    def run_summary(self, token, run_id):
        p = self.principal(token)
        if not self.can(p, "read"):
            raise Problem(403, "当前成员没有读取权限")
        return self._run_summary_for(p, run_id)

    def save_run_metadata(self, token, run_id, payload):
        p = self.principal(token)
        if not self.can(p, "edit"):
            raise Problem(403, "当前成员没有编辑权限")
        if not isinstance(payload, dict):
            raise ValueError
        with self.changed, self.db:
            existing = self.db.execute("SELECT content FROM run_runs WHERE corp=? AND team=? AND run_id=?", (self.corp, p["team"], run_id)).fetchone()
            data = json.loads(existing[0]) if existing else {"runId": run_id}
            data.update(payload)
            self.db.execute("INSERT OR REPLACE INTO run_runs VALUES(?,?,?,?,?)", (self.corp, p["team"], run_id, canonical_json(data), utc_now()))
            self._publish_run_change(p, run_id)
            self.changed.notify_all()
        return data

    def run_events(self, token, run_id, after, limit):
        p = self.principal(token)
        if not self.can(p, "read"):
            raise Problem(403, "当前成员没有读取权限")
        if after < 0 or limit < 1:
            raise ValueError
        rows = self.db.execute(
            "SELECT content FROM run_events WHERE corp=? AND team=? AND run_id=? AND seq>? ORDER BY seq LIMIT ?",
            (self.corp, p["team"], run_id, after, min(limit, 500) + 1),
        ).fetchall()
        items = [json.loads(row[0]) for row in rows[: min(limit, 500)]]
        return {"runId": run_id, "events": items, "afterSeq": after, "nextSeq": items[-1]["seq"] if items else after, "hasMore": len(rows) > len(items)}

    def put_artifact(self, token, run_id, artifact):
        p = self.principal(token)
        if not self.can(p, "execute"):
            raise Problem(403, "当前成员没有执行权限")
        if not isinstance(artifact, dict) or not artifact.get("artifactId"):
            raise ValueError
        with self.changed, self.db:
            row = dict(artifact, runId=run_id, updated=utc_now())
            self.db.execute(
                "INSERT OR IGNORE INTO run_runs VALUES(?,?,?,?,?)",
                (self.corp, p["team"], run_id, canonical_json({"runId": run_id}), row["updated"]),
            )
            self.db.execute(
                "INSERT OR REPLACE INTO run_artifacts VALUES(?,?,?,?,?,?)",
                (self.corp, p["team"], row["artifactId"], run_id, canonical_json(row), row["updated"]),
            )
            self._publish_run_change(p, run_id)
            self.changed.notify_all()
        return row

    def artifact(self, token, artifact_id, run_id=None):
        p = self.principal(token)
        row = self.db.execute(
            "SELECT content FROM run_artifacts WHERE corp=? AND team=? AND artifact_id=?",
            (self.corp, p["team"], artifact_id),
        ).fetchone()
        if not row:
            raise Problem(404, "artifact not found")
        if not self.can(p, "download"):
            raise Problem(403, "当前成员没有下载权限")
        artifact = json.loads(row[0])
        if run_id is not None and artifact.get("runId") != run_id:
            raise Problem(404, "artifact not found")
        if not artifact.get("shared", artifact.get("downloadable", False)):
            raise Problem(403, "artifact is local-only")
        return artifact


def make_handler(hub):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass  # callbacks include codes

        def handle_request(self):
            self.connection.settimeout(15)
            url = urlsplit(self.path)
            path = url.path
            q = parse_qs(url.query)
            get = self.command == "GET"
            if get and path == "/health":
                return {
                    "ok": True,
                    "mode": "team",
                    "authRequired": True,
                    "dingtalkConfigured": hub.ready(),
                }
            if get and path == CALLBACK:
                return hub.callback(
                    q.get("state", [""])[0], q.get("authCode", q.get("code", [""]))[0]
                )
            if not get:
                n = int(self.headers.get("Content-Length", "0"))
                if (
                    not 0 < n <= 1048576
                    or self.headers.get("Transfer-Encoding")
                    or self.headers.get_content_type() != "application/json"
                ):
                    raise ValueError
                body = json.loads(self.rfile.read(n))
                if not isinstance(body, dict):
                    raise ValueError
                if path == "/api/v1/auth/dingtalk/start":
                    return hub.start()
                if path == "/api/v1/auth/dingtalk/finish":
                    return hub.finish(body)
            auth = self.headers.get("Authorization", "")
            token = auth[7:] if auth.startswith("Bearer ") else ""
            with hub.changed:
                principal = hub.principal(token)
                if get and path == "/api/v1/session":
                    return principal
                if get and path == "/api/v1/skypilot/dashboard":
                    if not hub.can(principal, "execute"):
                        raise Problem(403, "褰撳墠鎴愬憳娌℃湁 SkyPilot 鍏ュ彛鏉冮檺")
                    requested_team = q.get("teamId", [principal["teamId"]])[0]
                    if requested_team != principal["teamId"]:
                        raise Problem(403, "team binding does not match the session")
                    return skypilot_dashboard_config(hub.cfg, principal)
                if not get and path == "/api/v1/auth/logout":
                    hub.sessions.pop(key(token), None)
                    hub.changed.notify_all()
                    return {"ok": True}
            if path == "/api/v2/bots" and get:
                return hub.bots(token)
            if path == "/api/v2/bots" and not get:
                return hub.put_bot(token, None, body)
            if path == "/api/v2/bots/activity" and get:
                return hub.bot_activity(token)
            if path.startswith("/api/v2/bots/") and not get:
                parts = path.split("/")
                if len(parts) == 7 and parts[5] == "memory" and parts[6] == "refresh":
                    return hub.refresh_bot(token, parts[4], manual=True)
                if len(parts) == 7 and parts[5] == "memory" and parts[6] == "authorizations":
                    return hub.authorize_memory_material(token, parts[4], body)
            if path.startswith("/api/v2/bots/") and not get:
                parts = path.split("/")
                if len(parts) == 6 and parts[5] == "versions":
                    return hub.put_bot(token, parts[4], body)
                if len(parts) == 5:
                    return hub.put_bot(token, parts[4], body)
            if path.startswith("/api/v2/bots/") and get:
                parts = path.split("/")
                if len(parts) == 6 and parts[5] == "versions":
                    return hub.bot_versions(token, parts[4])
                bot_id = parts[4]
                rows = [bot for bot in hub.bots(token)["bots"] if bot.get("bot_id") == bot_id]
                if not rows:
                    raise Problem(404, "bot not found")
                return {"bot": rows[0]}
            if path.startswith("/api/v2/teams/"):
                parts = path.split("/")
                if len(parts) == 6 and parts[5] == "memory-materials" and not get:
                    return hub.record_memory_material(token, parts[4], body)
                if len(parts) >= 6 and parts[5] == "assets":
                    team_id = parts[4]
                    if len(parts) == 6 and get:
                        return {"teamId": team_id, "assets": hub.assets(token, kind=q.get("kind", [None])[0])}
                    if len(parts) == 7 and get:
                        rows = hub.assets(token, asset_id=parts[6])
                        if not rows:
                            raise Problem(404, "asset not found")
                        return rows[0]
                    if len(parts) == 7 and not get:
                        return hub.put_asset(token, team_id, body)
                    if len(parts) == 8 and not get and parts[7] in ("publish", "accept"):
                        return hub.put_asset(token, team_id, body, parts[7])
                    if len(parts) == 8 and not get and parts[7] == "execute":
                        p = hub.principal(token)
                        if not hub.can(p, "execute"):
                            raise Problem(403, "当前成员没有执行权限")
                        rows = hub.assets(token, asset_id=parts[6])
                        if not rows:
                            raise Problem(404, "asset not found")
                        return {"authorized": True, "asset": rows[0]}
                    if len(parts) == 8 and get and parts[7] == "download":
                        p = hub.principal(token)
                        if not hub.can(p, "download"):
                            raise Problem(403, "当前成员没有下载权限")
                        rows = hub.assets(token, asset_id=parts[6])
                        if not rows or not rows[0].get("downloadable", False):
                            raise Problem(403, "asset is not downloadable")
                        return rows[0]
                raise Problem(404, "not found")
            if get and path == "/api/v1/sync/pull" and not set(q) - {"after", "wait"}:
                return hub.pull(token, int(q.get("after", ["0"])[0]), int(q.get("wait", ["0"])[0]))
            if get and path.startswith(("/api/v1/runs/", "/api/v2/runs/")) and path.endswith("/events"):
                run_id = path.split("/")[4]
                return hub.run_events(token, run_id, int(q.get("afterSeq", ["0"])[0]), int(q.get("limit", ["100"])[0]))
            if get and path.startswith("/api/v2/runs/") and path.count("/") == 4:
                return hub.run_summary(token, path.split("/")[4])
            if get and path.startswith("/api/v2/runs/") and path.endswith("/metrics"):
                run = hub.run_summary(token, path.split("/")[4])
                return {"runId": run["runId"], "metrics": run.get("metrics", {})}
            if get and path.startswith(("/api/v1/artifacts/", "/api/v2/artifacts/")):
                return hub.artifact(token, path.rsplit("/", 1)[1])
            if get and path.startswith("/api/v2/runs/") and "/artifacts/" in path:
                parts = path.split("/")
                return hub.artifact(token, parts[6], parts[4])
            if not get and path == "/api/v1/sync/push" and set(body) == {"records"}:
                return hub.put(token, body["records"])
            if not get and path.startswith(("/api/v1/runs/", "/api/v2/runs/")) and path.endswith("/events"):
                run_id = path.split("/")[4]
                return hub.append_run_event(token, run_id, body)
            if not get and path.startswith("/api/v2/runs/") and path.endswith("/metrics"):
                return hub.save_run_metadata(token, path.split("/")[4], {"metrics": body.get("metrics", body)})
            if not get and path.startswith("/api/v2/runs/") and path.endswith("/metadata"):
                return hub.save_run_metadata(token, path.split("/")[4], body)
            if not get and path.startswith(("/api/v1/runs/", "/api/v2/runs/")) and path.endswith("/artifacts"):
                run_id = path.split("/")[4]
                return hub.put_artifact(token, run_id, body)
            raise Problem(404, "not found")

        def respond(self):
            try:
                status, data = 200, self.handle_request()
            except Problem as exc:
                status, data = exc.status, {"error": str(exc)}
            except (ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError):
                status, data = 400, {"error": "提交格式无效"}
            except Exception:
                status, data = 500, {"error": "服务端处理失败"}
            text = urlsplit(self.path).path == CALLBACK
            raw = (
                data if isinstance(data, str) else data["error"] if text else canonical_json(data)
            ).encode()
            self.send_response(status)
            self.send_header(
                "Content-Type", ("text/plain" if text else "application/json") + "; charset=utf-8"
            )
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        do_GET = do_POST = do_PUT = respond

    return Handler


class TeamServer(ThreadingHTTPServer):
    request_queue_size = 128

    def get_request(self):
        sock, addr = super().get_request()
        sock.settimeout(10)
        return self.context.wrap_socket(sock, server_side=True, do_handshake_on_connect=False), addr


def main():
    os.umask(0o077)
    cfg = dict(
        line.strip().split("=", 1)
        for line in (CONFIG / ".env").read_text(encoding="utf-8-sig").splitlines()
        if line and not line.startswith("#")
    )
    members = CONFIG / "members.json"
    hub = Hub(
        ROOT / "data" / "team.sqlite3",
        cfg,
        json.loads(members.read_text(encoding="utf-8-sig")) if members.exists() else {},
    )
    try:
        with TeamServer(
            (cfg["FOW_SERVER_HOST"], int(cfg["FOW_SERVER_PORT"])), make_handler(hub)
        ) as server:
            try:
                server.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                server.context.load_cert_chain(CONFIG / "tls.crt", CONFIG / "tls.key")
                (ROOT / "data" / "server.pid").write_text(str(os.getpid()))
                hub.start_background()
                print("FOW team API ready (TLS, authentication required)", flush=True)
                server.serve_forever()
            finally:
                hub.stop_background()
    finally:
        hub.close()


if __name__ == "__main__":
    main()
