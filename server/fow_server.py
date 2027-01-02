"""Single-tenant pilot. OAuth is the only way to obtain a session over the network."""

import base64
import binascii
import hashlib
import json
import logging
import os
import re
import secrets
import sqlite3
import ssl
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fow.domain import BotDefinition, canonical_json, utc_now
from fow.memory_refresh import MemoryRefreshScheduler, SQLiteRefreshLedger
from fow.sharing import validate
from fow.team_data import (
    cognitive_review_dto,
    cognitive_snapshot_dto,
    ensure_team_data_schema,
    invitation_key,
    project_artifact,
    redact,
    validate_safe_projection,
)
from server.memory_refresh_hub import (
    HubMemoryRefreshService,
    HubMemoryRefreshStore,
    next_refresh_at,
)
from server.trusted_execution import (
    TrustedServiceIdentity,
    authorize_mtls_row,
    authorize_row,
    configured_credentials,
    configured_mtls_identities,
)
from server.trusted_execution import (
    enabled as trusted_enabled,
)
from server.trusted_execution import (
    parse_time as trusted_parse_time,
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


def _enabled(value):
    return value is True or str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def load_config(path=CONFIG / ".env"):
    """Load service configuration with a loopback-only default."""
    cfg = {
        "FOW_SERVER_HOST": "127.0.0.1",
        "FOW_SERVER_PORT": "8080",
        "FOW_SERVER_TLS": "false",
        "FOW_SERVER_MTLS": "false",
        "FOW_SERVER_ALLOW_PUBLIC": "false",
    }
    if path.exists():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                name, value = line.split("=", 1)
                cfg[name.strip()] = value.strip()
    host = str(cfg.get("FOW_SERVER_HOST", "127.0.0.1")).strip()
    if host not in {"127.0.0.1", "::1", "localhost"} and not _enabled(cfg.get("FOW_SERVER_ALLOW_PUBLIC")):
        raise ValueError("public server binding requires FOW_SERVER_ALLOW_PUBLIC=true")
    try:
        port = int(cfg.get("FOW_SERVER_PORT", 8080))
    except (TypeError, ValueError):
        raise ValueError("FOW_SERVER_PORT must be an integer") from None
    if not 0 <= port <= 65535:
        raise ValueError("FOW_SERVER_PORT must be between 0 and 65535")
    cfg["FOW_SERVER_PORT"] = str(port)
    return cfg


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


_DEV_AUTH_ENVIRONMENTS = frozenset({"development", "test"})


def _auth_environment(cfg):
    return str(cfg.get("FOW_ENV", "")).strip().lower()


def _mock_auth_requested(cfg):
    return _enabled(cfg.get("FOW_MOCK_AUTH_ENABLED"))


class AuthProvider:
    """Provider boundary for login, identity resolution, and session issuance."""

    name = "unknown"
    tenant_id = ""
    team_members_are_authoritative = False

    def ready(self):
        raise NotImplementedError

    def start(self):
        raise NotImplementedError

    def callback(self, state, code):
        raise NotImplementedError

    def finish(self, body):
        raise NotImplementedError

    def principal(self, token):
        raise NotImplementedError

    def team_members(self, team_id):
        return ()


class DingTalkAuthProvider(AuthProvider):
    name = "dingtalk"

    def __init__(self, cfg, member_lookup, pending, sessions, *, tenant_id):
        self.cfg = cfg
        self.member_lookup = member_lookup
        self.pending = pending
        self.sessions = sessions
        self.tenant_id = tenant_id

    def ready(self):
        uri = urlsplit(self.cfg.get("DINGTALK_REDIRECT_URI", ""))
        return bool(
            self.tenant_id
            and self.cfg.get("DINGTALK_CLIENT_ID")
            and self.cfg.get("DINGTALK_CLIENT_SECRET")
            and uri.scheme == "https"
            and uri.hostname
            and uri.path == CALLBACK
            and not uri.query
            and not uri.fragment
        )

    def principal(self, token):
        uid, until = self.sessions.get(key(token), ("", 0))
        if until <= time.time():
            self.sessions.pop(key(token), None)
            raise Problem(401, "请登录钉钉")
        return self.member_lookup(uid)

    def start(self):
        if not self.ready():
            raise Problem(503, "DingTalk login is not configured")
        self.pending.update(
            {k: v for k, v in self.pending.items() if v["until"] > time.time()}
        )
        if len(self.pending) >= 500:
            raise Problem(429, "too many login attempts")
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
                "corpId": self.tenant_id,
            }
        )
        return {"authorizationUrl": LOGIN + "?" + query, "state": state, "proof": proof}

    def callback(self, state, code):
        pair = self.pending.get(state)
        if not pair or pair["until"] <= time.time() or pair["status"] != "pending":
            raise Problem(400, "authorization expired")
        pair["status"] = "exchanging"
        try:
            if not code:
                raise Problem(400, "authorization cancelled")
            uid = ding_identity(self.cfg, code)
            self.member_lookup(uid)
        except Exception as exc:
            pair["status"] = "denied"
            if isinstance(exc, Problem):
                raise
            raise Problem(502, "DingTalk code exchange failed") from None
        pair.update(status="ready", uid=uid)
        return "DingTalk authorization complete; return to Frame Our Work"

    def finish(self, body):
        state = body["state"]
        pair = self.pending.get(state)
        if (
            not pair
            or pair["until"] <= time.time()
            or not secrets.compare_digest(pair["proof"], key(body["proof"]))
        ):
            raise Problem(401, "login expired")
        if pair["status"] in ("pending", "exchanging"):
            return {"pending": True}
        del self.pending[state]
        if pair["status"] != "ready":
            raise Problem(403, "authorization was not completed")
        principal = self.member_lookup(pair["uid"])
        token = secrets.token_urlsafe(32)
        self.sessions.update(
            {k: v for k, v in self.sessions.items() if v[1] > time.time()}
        )
        self.sessions[key(token)] = (pair["uid"], time.time() + 8 * 3600)
        return {"token": token, "principal": principal}


class MockAuthProvider(AuthProvider):
    """Deterministic login provider for development and test environments only."""

    name = "mock"
    team_members_are_authoritative = True

    def __init__(self, cfg, pending, sessions, *, tenant_id):
        self.cfg = cfg
        self.pending = pending
        self.sessions = sessions
        self.tenant_id = tenant_id
        self.subject = str(cfg.get("FOW_MOCK_AUTH_USER_ID", "mock-user")).strip()
        self.team_id = str(cfg.get("FOW_MOCK_AUTH_TEAM_ID", "mock-team")).strip()
        self.handle = str(cfg.get("FOW_MOCK_AUTH_HANDLE", self.subject)).strip()
        self.role = str(cfg.get("FOW_MOCK_AUTH_ROLE", "author")).strip()
        permissions = cfg.get("FOW_MOCK_AUTH_PERMISSIONS")
        if permissions is None:
            permissions = Hub.DEFAULT_PERMISSIONS.get(self.role, frozenset())
        elif isinstance(permissions, str):
            permissions = [item.strip() for item in permissions.split(",") if item.strip()]
        if not self.subject or not self.team_id or not self.handle:
            raise ValueError("mock auth identity fields must be non-empty")
        if self.role not in Hub.DEFAULT_PERMISSIONS:
            raise ValueError("FOW_MOCK_AUTH_ROLE must be reader, author, or publisher")
        if not isinstance(permissions, (list, tuple, set, frozenset)):
            raise ValueError("FOW_MOCK_AUTH_PERMISSIONS must be a list or comma-separated string")
        if any(not isinstance(item, str) or item not in VALID_PERMISSIONS for item in permissions):
            raise ValueError("FOW_MOCK_AUTH_PERMISSIONS contains an unknown permission")
        self.permissions = sorted(set(permissions))

    def ready(self):
        return True

    def _principal(self, subject=None):
        subject = subject or self.subject
        return {
            "member": key(self.tenant_id + "\0" + subject),
            "corpId": self.tenant_id,
            "teamId": self.team_id,
            "team": self.team_id,
            "role": self.role,
            "handle": self.handle,
            "permissions": list(self.permissions),
        }

    def principal(self, token):
        subject, until = self.sessions.get(key(token), ("", 0))
        if until <= time.time():
            self.sessions.pop(key(token), None)
            raise Problem(401, "请重新登录")
        if subject != self.subject:
            raise Problem(401, "mock session subject is invalid")
        return self._principal(subject)

    def team_members(self, team_id):
        return (self._principal(),) if team_id == self.team_id else ()

    def start(self):
        state, proof = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        self.pending.update(
            {k: v for k, v in self.pending.items() if v["until"] > time.time()}
        )
        if len(self.pending) >= 500:
            raise Problem(429, "too many login attempts")
        self.pending[state] = {
            "proof": key(proof),
            "until": time.time() + 300,
            "status": "ready",
            "uid": self.subject,
        }
        return {
            "provider": self.name,
            "authorizationUrl": "mock://login?state=" + state,
            "state": state,
            "proof": proof,
        }

    def callback(self, state, code):
        pair = self.pending.get(state)
        if not pair or pair["until"] <= time.time() or pair["status"] != "ready":
            raise Problem(400, "mock authorization expired")
        if not code:
            raise Problem(400, "mock authorization cancelled")
        return "Mock authorization complete; return to Frame Our Work"

    def finish(self, body):
        state = body["state"]
        pair = self.pending.get(state)
        if (
            not pair
            or pair["until"] <= time.time()
            or not secrets.compare_digest(pair["proof"], key(body["proof"]))
        ):
            raise Problem(401, "login expired")
        del self.pending[state]
        if pair["status"] != "ready":
            raise Problem(403, "mock authorization was not completed")
        token = secrets.token_urlsafe(32)
        self.sessions.update(
            {k: v for k, v in self.sessions.items() if v[1] > time.time()}
        )
        self.sessions[key(token)] = (self.subject, time.time() + 8 * 3600)
        return {"token": token, "principal": self._principal()}


def make_auth_provider(cfg, member_lookup, pending, sessions, *, tenant_id):
    if _mock_auth_requested(cfg):
        if _auth_environment(cfg) not in _DEV_AUTH_ENVIRONMENTS:
            raise ValueError("mock auth requires FOW_ENV=development or test")
        return MockAuthProvider(cfg, pending, sessions, tenant_id=tenant_id or "mock-corp")
    return DingTalkAuthProvider(cfg, member_lookup, pending, sessions, tenant_id=tenant_id)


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
        if _mock_auth_requested(cfg):
            self.corp = str(cfg.get("FOW_MOCK_AUTH_TENANT", "mock-corp")).strip() or "mock-corp"
        self.auth_provider = make_auth_provider(
            cfg,
            self.member,
            self.pending,
            self.sessions,
            tenant_id=self.corp,
        )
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
        PRAGMA busy_timeout=5000;
        PRAGMA temp_store=MEMORY;
        CREATE TABLE IF NOT EXISTS fow_schema_migrations(
         version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS fow_projects(
         corp TEXT NOT NULL, team TEXT NOT NULL, project_id TEXT NOT NULL,
         account_id TEXT NOT NULL, name TEXT NOT NULL, status TEXT NOT NULL,
         metadata TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
         PRIMARY KEY(corp,team,project_id), UNIQUE(corp,team,name));
        CREATE TABLE IF NOT EXISTS fow_tasks(
         corp TEXT NOT NULL, team TEXT NOT NULL, task_id TEXT NOT NULL,
         project_id TEXT NOT NULL, account_id TEXT NOT NULL, title TEXT NOT NULL,
         status TEXT NOT NULL, metadata TEXT NOT NULL DEFAULT '{}',
         created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
         PRIMARY KEY(corp,team,task_id),
         FOREIGN KEY(corp,team,project_id) REFERENCES fow_projects(corp,team,project_id));
        CREATE INDEX IF NOT EXISTS fow_tasks_project ON fow_tasks(corp,team,project_id,updated_at);
        CREATE TABLE IF NOT EXISTS fow_migration_pending(
         corp TEXT NOT NULL, team TEXT NOT NULL, run_id TEXT NOT NULL,
         project_id TEXT, task_id TEXT, reason TEXT NOT NULL, created_at TEXT NOT NULL,
         PRIMARY KEY(corp,team,run_id));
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
        CREATE TABLE IF NOT EXISTS fow_sessions(
         token_hash TEXT PRIMARY KEY, subject TEXT NOT NULL, expires_at REAL NOT NULL,
         created_at TEXT NOT NULL);
        """)
        run_artifact_pk = {
            row[1]: row[5]
            for row in self.db.execute("PRAGMA table_info(run_artifacts)")
        }
        if run_artifact_pk and run_artifact_pk.get("artifact_id") == 3:
            self.db.executescript(
                """
                ALTER TABLE run_artifacts RENAME TO run_artifacts_legacy;
                CREATE TABLE run_artifacts(
                    corp TEXT, team TEXT, artifact_id TEXT, run_id TEXT, content TEXT, updated TEXT,
                    PRIMARY KEY(corp,team,run_id,artifact_id));
                INSERT INTO run_artifacts(corp,team,artifact_id,run_id,content,updated)
                    SELECT corp,team,artifact_id,run_id,content,updated FROM run_artifacts_legacy;
                DROP TABLE run_artifacts_legacy;
                """
            )
        db_path = Path(path) if str(path) != ":memory:" else ROOT / "data"
        with self.db:
            ensure_team_data_schema(self.db)
            self._ensure_trusted_execution_schema()
            self._ensure_projects_tasks_migration()
            self.db.execute("DELETE FROM fow_sessions WHERE expires_at<=?", (time.time(),))
            for row in self.db.execute("SELECT token_hash,subject,expires_at FROM fow_sessions"):
                self.sessions[row["token_hash"]] = (row["subject"], float(row["expires_at"]))
        if self._enabled(self.cfg.get("FOW_TRUSTED_EXECUTION_ENABLED")) and not self._enabled(self.cfg.get("FOW_TRUSTED_EXECUTION_INTERNAL_ENABLED")):
            configured_credentials(self.cfg)
        if self._enabled(self.cfg.get("FOW_TRUSTED_EXECUTION_INTERNAL_ENABLED")):
            if not configured_mtls_identities(self.cfg):
                raise ValueError("trusted execution internal listener requires FOW_TRUSTED_EXECUTION_MTLS_IDENTITIES_JSON")
            self._sync_trusted_mtls_identities()
        self.memory_refresh_store = HubMemoryRefreshStore(
            self.db,
            memory_root or cfg.get("FOW_MEMORY_ROOT") or db_path.parent / "memory",
        )
        self.memory_refresh_ledger = SQLiteRefreshLedger(self.db)

    def _ensure_projects_tasks_migration(self):
        """Create authoritative parents without inventing legacy ownership."""
        applied = self.db.execute(
            "SELECT 1 FROM fow_schema_migrations WHERE version=1"
        ).fetchone()
        if applied:
            return
        rows = self.db.execute(
            "SELECT corp,team,run_id,project_id,task_id FROM fow_run_index"
        ).fetchall()
        for row in rows:
            self.db.execute(
                "INSERT OR IGNORE INTO fow_migration_pending"
                "(corp,team,run_id,project_id,task_id,reason,created_at) VALUES(?,?,?,?,?,?,?)",
                (row["corp"], row["team"], row["run_id"], row["project_id"], row["task_id"],
                 "legacy_parent_unproven", utc_now()),
            )
        self.db.execute(
            "INSERT INTO fow_schema_migrations(version,applied_at) VALUES(1,?)", (utc_now(),)
        )

    def _ensure_trusted_execution_schema(self):
        self.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS fow_trusted_service_credentials(
                credential_id TEXT PRIMARY KEY, service_id TEXT NOT NULL,
                token_hash TEXT NOT NULL, teams TEXT NOT NULL, permissions TEXT NOT NULL,
                expires_at TEXT, revoked INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL, revoked_at TEXT
            );
            CREATE INDEX IF NOT EXISTS fow_trusted_service_credentials_service
                ON fow_trusted_service_credentials(service_id, revoked, expires_at);
            CREATE TABLE IF NOT EXISTS fow_trusted_mtls_identities(
                fingerprint TEXT PRIMARY KEY, credential_id TEXT NOT NULL,
                service_id TEXT NOT NULL, teams TEXT NOT NULL, permissions TEXT NOT NULL,
                expires_at TEXT, status TEXT NOT NULL DEFAULT 'active',
                source TEXT NOT NULL DEFAULT 'config', created_at TEXT NOT NULL,
                revoked_at TEXT
            );
            CREATE INDEX IF NOT EXISTS fow_trusted_mtls_identities_credential
                ON fow_trusted_mtls_identities(credential_id, status, expires_at);
            """
        )
        columns = {
            row[1] for row in self.db.execute("PRAGMA table_info(fow_trusted_executions)")
        }
        for name, definition in (
            ("credential_id", "TEXT"),
            ("issued_at", "TEXT"),
            ("expires_at", "TEXT"),
            ("revision", "TEXT"),
            ("fingerprint", "TEXT"),
        ):
            if name not in columns:
                self.db.execute(f"ALTER TABLE fow_trusted_executions ADD COLUMN {name} {definition}")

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

    def _artifact_max_bytes(self):
        try:
            value = int(self.cfg.get("FOW_ARTIFACT_MAX_BYTES", 524288))
        except (TypeError, ValueError):
            value = 524288
        return max(1, min(value, 524288))

    def _artifact_quota_bytes(self):
        try:
            value = int(self.cfg.get("FOW_ARTIFACT_QUOTA_BYTES", 10485760))
        except (TypeError, ValueError):
            value = 10485760
        return max(0, value)

    def _artifact_retention_seconds(self):
        try:
            value = int(self.cfg.get("FOW_ARTIFACT_RETENTION_SECONDS", 2592000))
        except (TypeError, ValueError):
            value = 2592000
        return max(0, value)

    @staticmethod
    def _enabled(value):
        return trusted_enabled(value)

    def _sync_trusted_service_credentials(self):
        configured, active = configured_credentials(self.cfg)
        if not configured:
            return None
        now = utc_now()
        with self.db:
            prior = {
                row["credential_id"]: row
                for row in self.db.execute("SELECT * FROM fow_trusted_service_credentials")
            }
            seen = set()
            for item in configured:
                credential_id = item["key_id"]
                seen.add(credential_id)
                old = prior.get(credential_id)
                revoked = item["revoked"] or credential_id != active
                if old and old["revoked"] and old["token_hash"] == item["token_hash"]:
                    revoked = True
                self.db.execute(
                    """INSERT INTO fow_trusted_service_credentials
                    (credential_id,service_id,token_hash,teams,permissions,expires_at,revoked,created_at,revoked_at)
                    VALUES(?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(credential_id) DO UPDATE SET
                        service_id=excluded.service_id, token_hash=excluded.token_hash,
                        teams=excluded.teams, permissions=excluded.permissions,
                        expires_at=excluded.expires_at, revoked=excluded.revoked,
                        revoked_at=CASE WHEN excluded.revoked THEN COALESCE(fow_trusted_service_credentials.revoked_at, excluded.created_at) ELSE NULL END""",
                    (
                        credential_id, item["service_id"], item["token_hash"],
                        canonical_json(item["teams"]), canonical_json(item["permissions"]),
                        item["expires_at"], int(revoked), now, now if revoked else None,
                    ),
                )
            for credential_id in set(prior) - seen:
                self.db.execute(
                    "UPDATE fow_trusted_service_credentials SET revoked=1,revoked_at=COALESCE(revoked_at,?) WHERE credential_id=?",
                    (now, credential_id),
                )
            row = self.db.execute(
                "SELECT * FROM fow_trusted_service_credentials WHERE credential_id=?", (active,)
            ).fetchone()
        return row

    def _sync_trusted_mtls_identities(self):
        configured = configured_mtls_identities(self.cfg)
        now = utc_now()
        with self.db:
            prior = {
                row["fingerprint"]: row
                for row in self.db.execute("SELECT * FROM fow_trusted_mtls_identities")
            }
            seen = set()
            for item in configured:
                fingerprint = item["fingerprint"]
                seen.add(fingerprint)
                old = prior.get(fingerprint)
                status = "revoked" if item["revoked"] else "active"
                if old and old["status"] == "revoked":
                    status = "revoked"
                self.db.execute(
                    """INSERT INTO fow_trusted_mtls_identities
                    (fingerprint,credential_id,service_id,teams,permissions,expires_at,status,source,created_at,revoked_at)
                    VALUES(?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(fingerprint) DO UPDATE SET
                        credential_id=excluded.credential_id, service_id=excluded.service_id,
                        teams=excluded.teams, permissions=excluded.permissions,
                        expires_at=excluded.expires_at, status=excluded.status,
                        source=excluded.source,
                        revoked_at=CASE WHEN excluded.status='revoked' THEN COALESCE(fow_trusted_mtls_identities.revoked_at, excluded.created_at) ELSE NULL END""",
                    (
                        fingerprint, item["credential_id"], item["service_id"],
                        canonical_json(item["teams"]), canonical_json(item["permissions"]),
                        item["expires_at"], status, "config", now,
                        now if status == "revoked" else None,
                    ),
                )
            for fingerprint in set(prior) - seen:
                self.db.execute(
                    "UPDATE fow_trusted_mtls_identities SET status='revoked',revoked_at=COALESCE(revoked_at,?) WHERE fingerprint=?",
                    (now, fingerprint),
                )

    def revoke_trusted_mtls_identity(self, credential_id):
        """Revoke an mTLS identity from the trusted management boundary."""
        with self.db:
            changed = self.db.execute(
                "UPDATE fow_trusted_mtls_identities SET status='revoked',revoked_at=COALESCE(revoked_at,?) WHERE credential_id=? AND status='active'",
                (utc_now(), str(credential_id)),
            ).rowcount
        return {"credentialId": str(credential_id), "revoked": bool(changed)}

    def _authorize_internal_execution(self, headers, client_address, peer_fingerprint=None, *, require_mtls=False):
        """Authorize only a loopback trusted service, never a desktop session."""
        if not self._enabled(self.cfg.get("FOW_TRUSTED_EXECUTION_ENABLED")):
            raise Problem(404, "not found")
        host = client_address[0] if isinstance(client_address, tuple) else str(client_address or "")
        if host not in {"127.0.0.1", "::1"}:
            raise Problem(403, "execution service must use loopback")
        if require_mtls:
            if headers.get("Authorization") or any(
                headers.get(name)
                for name in (
                    "X-FOW-Service-Identity",
                    "X-Client-Cert",
                    "X-SSL-Client-Cert",
                    "X-Forwarded-Client-Cert",
                )
            ):
                raise Problem(401, "mTLS trusted execution does not accept bearer or proxy identity")
            if not peer_fingerprint:
                raise Problem(401, "trusted execution client certificate required")
            self._sync_trusted_mtls_identities()
            normalized = str(peer_fingerprint).replace(":", "").replace(" ", "").lower()
            row = self.db.execute(
                "SELECT * FROM fow_trusted_mtls_identities WHERE fingerprint=?", (normalized,)
            ).fetchone()
            identity = authorize_mtls_row(row, self.clock())
            if identity is None:
                raise Problem(401, "trusted execution client certificate is not authorized")
            return identity
        auth = str(headers.get("Authorization", ""))
        if not auth.startswith("Service ") or not auth[8:]:
            raise Problem(401, "trusted execution service authentication required")
        row = self._sync_trusted_service_credentials()
        if row is None:
            raise Problem(503, "trusted execution service credentials are invalid")
        identity = authorize_row(row, auth[8:], self.clock())
        if identity is None:
            raise Problem(401, "trusted execution service authentication required")
        return identity

    def _trusted_execution_teams(self):
        raw = self.cfg.get("FOW_TRUSTED_EXECUTION_TEAMS", "")
        if isinstance(raw, (list, tuple, set)):
            return {str(item).strip() for item in raw if str(item).strip()}
        return {item.strip() for item in str(raw).split(",") if item.strip()}

    def ready(self):
        return self.auth_provider.ready() and (
            self.auth_provider.name == "mock" or bool(self.members)
        )

    def dingtalk_configured(self):
        return self.auth_provider.name == "dingtalk" and self.ready()

    # Keep the Hub-facing auth contract stable while allowing provider replacement.
    def principal(self, token):
        return self.auth_provider.principal(token)

    def start(self):
        with self.changed:
            return self.auth_provider.start()

    def callback(self, state, code):
        with self.changed:
            return self.auth_provider.callback(state, code)

    def finish(self, body):
        with self.changed:
            before = set(self.sessions)
            result = self.auth_provider.finish(body)
            with self.db:
                for token_hash in set(self.sessions) - before:
                    subject, expires_at = self.sessions[token_hash]
                    self.db.execute(
                        "INSERT OR REPLACE INTO fow_sessions(token_hash,subject,expires_at,created_at) VALUES(?,?,?,?)",
                        (token_hash, subject, float(expires_at), utc_now()),
                    )
            return result

    def logout(self, token):
        token_hash = key(token)
        self.sessions.pop(token_hash, None)
        with self.db:
            self.db.execute("DELETE FROM fow_sessions WHERE token_hash=?", (token_hash,))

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
            entries = []
            for r in rows[:64]:
                item = dict(redact(json.loads(r["content"])), owner=r["owner"], handle=r["handle"], updated=r["updated"])
                if item.get("kind") == "run":
                    item["events"] = [redact(event) for event in item.get("events", [])]
                    item["artifacts"] = [
                        project_artifact(
                            {key: value for key, value in artifact.items() if key not in ("content", "path", "localPath")},
                            team_id=p["team"], run_id=item.get("runId"),
                        )
                        for artifact in item.get("artifacts", [])
                    ]
                entries.append(item)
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
        provider_members = self.auth_provider.team_members(team)
        if self.auth_provider.team_members_are_authoritative:
            return {member["member"] for member in provider_members}
        result = {
            key(self.corp + "\0" + uid)
            for uid, entry in self.members.items()
            if entry.get("corpId") == self.corp
            and entry.get("teamId", entry.get("team")) == team
            and entry.get("handle")
            and entry.get("role") in ("reader", "author", "publisher")
        }
        result.update(member["member"] for member in provider_members)
        return result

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
        principal = self.principal(token)
        runs = {}
        for row in self.db.execute(
            "SELECT run_id,content FROM run_runs WHERE corp=? AND team=?",
            (self.corp, principal["team"]),
        ):
            runs[row["run_id"]] = json.loads(row["content"] or "{}")
        event_rows = self.db.execute(
            "SELECT run_id,content FROM run_events WHERE corp=? AND team=? ORDER BY seq",
            (self.corp, principal["team"]),
        ).fetchall()
        activity = {}
        for row in event_rows or ():
            try:
                event = json.loads(row["content"] or "{}")
            except (TypeError, ValueError, json.JSONDecodeError):
                continue
            if not isinstance(event, dict):
                continue
            bot_id = event.get("botId") or event.get("bot_id")
            if not bot_id:
                payload = event.get("data") or event.get("payload") or {}
                bot_id = (
                    payload.get("botId") or payload.get("bot_id")
                    if isinstance(payload, dict)
                    else None
                )
            if not bot_id:
                continue
            item = activity.setdefault(bot_id, {"count": 0, "runs": set(), "last": None})
            item["count"] += 1
            item["runs"].add(row["run_id"])
            item["last"] = event.get("updated") or event.get("createdAt") or item["last"]
        terminal = {"archived", "exported", "cancelled", "failed", "completed"}
        for bot in rows:
            item = activity.get(bot["bot_id"], {"count": 0, "runs": set(), "last": None})
            active_runs = [
                {"runId": run_id, "status": (runs.get(run_id) or {}).get("status", "running")}
                for run_id in sorted(item["runs"])
                if str((runs.get(run_id) or {}).get("status", "running")) not in terminal
            ]
            status = "busy" if active_runs else "idle"
            bot.update(
                status=status,
                active_run_count=len(active_runs),
                invocation_count=item["count"],
                active_runs=active_runs,
                last_active_at=item["last"],
                idle_since=None if active_runs else item["last"],
            )
        return {
            "generated_at": utc_now(),
            "summary": {
                "total": len(rows),
                "busy": sum(bot["status"] == "busy" for bot in rows),
                "waiting_acceptance": 0,
                "idle": sum(bot["status"] == "idle" for bot in rows),
            },
            "bots": rows,
        }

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
        run_id = self._resolve_run_id(p, run_id)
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
            saved = dict(redact(event), runId=run_id, seq=seq, actor=p["member"], updated=utc_now())
            self.db.execute(
                "INSERT OR IGNORE INTO run_runs VALUES(?,?,?,?,?)",
                (self.corp, p["team"], run_id, canonical_json({"runId": run_id}), saved["updated"]),
            )
            self._run_index(p, run_id, saved)
            self.db.execute(
                "INSERT INTO run_events VALUES(?,?,?,?,?,?,?)",
                (self.corp, p["team"], run_id, saved["eventId"], seq, canonical_json(saved), saved["updated"]),
            )
            self._publish_run_change(p, run_id)
            self.changed.notify_all()
            return saved

    def _run_summary_for(self, principal, run_id):
        requested_id = str(run_id)
        storage_ids = self._run_storage_ids(principal, requested_id)
        if len(storage_ids) > 1:
            rows = [
                self.db.execute(
                    "SELECT content FROM run_runs WHERE corp=? AND team=? AND run_id=?",
                    (self.corp, principal["team"], storage_id),
                ).fetchone()
                for storage_id in storage_ids
            ]
            rows = [row for row in rows if row]
            if not rows:
                raise Problem(404, "run not found")
            result = redact(json.loads(rows[-1][0] or "{}"))
            events = []
            artifacts = []
            for storage_id in storage_ids:
                events.extend(
                    redact(json.loads(item[0] or "{}"))
                    for item in self.db.execute(
                        "SELECT content FROM run_events WHERE corp=? AND team=? AND run_id=? ORDER BY seq",
                        (self.corp, principal["team"], storage_id),
                    )
                )
                artifacts.extend(
                    project_artifact(
                        {key: value for key, value in json.loads(item[0] or "{}").items()
                         if key not in ("content", "path", "localPath")},
                        team_id=principal["team"], run_id=storage_id,
                    )
                    for item in self.db.execute(
                        "SELECT content FROM run_artifacts WHERE corp=? AND team=? AND run_id=? ORDER BY updated,artifact_id",
                        (self.corp, principal["team"], storage_id),
                    )
                )
            events.sort(key=lambda item: (item.get("updated", ""), item.get("seq", 0)))
            for seq, event in enumerate(events, 1):
                event["seq"] = seq
                event.setdefault("trialId", event.get("runId"))
                event["runId"] = requested_id
            result["runId"] = requested_id
            result["workId"] = requested_id
            result["trialIds"] = storage_ids
            result["events"] = events
            result["artifacts"] = artifacts
            return result
        run_id = storage_ids[0]
        row = self.db.execute("SELECT content FROM run_runs WHERE corp=? AND team=? AND run_id=?", (self.corp, principal["team"], run_id)).fetchone()
        if not row:
            raise Problem(404, "run not found")
        result = redact(json.loads(row[0]))
        result["events"] = [
            redact(json.loads(item[0]))
            for item in self.db.execute(
                "SELECT content FROM run_events WHERE corp=? AND team=? AND run_id=? ORDER BY seq",
                (self.corp, principal["team"], run_id),
            )
        ]
        result["artifacts"] = [
            project_artifact(
                {key: value for key, value in json.loads(item[0]).items() if key not in ("content", "path", "localPath")},
                team_id=principal["team"], run_id=run_id,
            )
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

    def _run_storage_ids(self, principal, run_id):
        requested = str(run_id).strip()
        rows = self.db.execute(
            "SELECT run_id,content FROM run_runs WHERE corp=? AND team=? ORDER BY updated,run_id",
            (self.corp, principal["team"]),
        ).fetchall()
        decoded = []
        for row in rows:
            try:
                decoded.append((row["run_id"], json.loads(row["content"] or "{}")))
            except (TypeError, ValueError, json.JSONDecodeError):
                decoded.append((row["run_id"], {}))
        trial_matches = [storage_id for storage_id, data in decoded if data.get("trialId") == requested]
        if trial_matches:
            return trial_matches
        work_matches = [storage_id for storage_id, data in decoded if data.get("workId") == requested]
        if work_matches:
            return work_matches
        if any(storage_id == requested for storage_id, _ in decoded):
            return [requested]
        return [requested]

    def _resolve_run_id(self, principal, run_id):
        return self._run_storage_ids(principal, run_id)[0]

    def compare_runs(self, token, run_ids=()):
        p = self.principal(token)
        if not self.can(p, "read"):
            raise Problem(403, "当前成员没有读取权限")
        ids = [str(run_id).strip() for run_id in run_ids if str(run_id).strip()]
        if not ids:
            ids = [
                row["run_id"]
                for row in self.db.execute(
                    "SELECT run_id FROM run_runs WHERE corp=? AND team=? ORDER BY updated",
                    (self.corp, p["team"]),
                )
            ]
        runs = [self._run_summary_for(p, run_id) for run_id in ids]
        groups = {}
        for run in runs:
            metrics = run.get("metrics") or {}
            group_key = tuple(
                metrics.get(name)
                for name in ("kernel", "shape", "dtype", "hardware", "measurement_basis", "baseline_version")
            )
            groups.setdefault(group_key, []).append({"runId": run["runId"], "metrics": metrics})
        return {
            "runs": runs,
            "groups": [
                {
                    "kernel": group[0],
                    "shape": group[1],
                    "dtype": group[2],
                    "hardware": group[3],
                    "measurementBasis": group[4],
                    "baselineVersion": group[5],
                    "runs": values,
                }
                for group, values in groups.items()
            ],
        }

    def save_run_metadata(self, token, run_id, payload):
        p = self.principal(token)
        if not self.can(p, "edit"):
            raise Problem(403, "当前成员没有编辑权限")
        if not isinstance(payload, dict):
            raise ValueError
        with self.changed, self.db:
            existing = self.db.execute("SELECT content FROM run_runs WHERE corp=? AND team=? AND run_id=?", (self.corp, p["team"], run_id)).fetchone()
            data = json.loads(existing[0]) if existing else {"runId": run_id}
            data.update(redact(payload))
            self.db.execute("INSERT OR REPLACE INTO run_runs VALUES(?,?,?,?,?)", (self.corp, p["team"], run_id, canonical_json(data), utc_now()))
            self._run_index(p, run_id, data)
            self._publish_run_change(p, run_id)
            self.changed.notify_all()
        return data

    def run_events(self, token, run_id, after, limit):
        p = self.principal(token)
        if not self.can(p, "read"):
            raise Problem(403, "当前成员没有读取权限")
        if after < 0 or limit < 1:
            raise ValueError
        requested_id = str(run_id)
        storage_ids = self._run_storage_ids(p, requested_id)
        if len(storage_ids) > 1:
            events = []
            for storage_id in storage_ids:
                events.extend(
                    redact(json.loads(row[0] or "{}"))
                    for row in self.db.execute(
                        "SELECT content FROM run_events WHERE corp=? AND team=? AND run_id=? ORDER BY seq",
                        (self.corp, p["team"], storage_id),
                    )
                )
            events.sort(key=lambda item: (item.get("updated", ""), item.get("seq", 0)))
            for seq, event in enumerate(events, 1):
                event["seq"] = seq
                event.setdefault("trialId", event.get("runId"))
                event["runId"] = requested_id
            items = events[after : after + min(limit, 500)]
            return {
                "runId": requested_id,
                "events": items,
                "afterSeq": after,
                "nextSeq": items[-1]["seq"] if items else after,
                "hasMore": len(events) > after + len(items),
            }
        run_id = storage_ids[0]
        rows = self.db.execute(
            "SELECT content FROM run_events WHERE corp=? AND team=? AND run_id=? AND seq>? ORDER BY seq LIMIT ?",
            (self.corp, p["team"], run_id, after, min(limit, 500) + 1),
        ).fetchall()
        items = [redact(json.loads(row[0])) for row in rows[: min(limit, 500)]]
        return {"runId": run_id, "events": items, "afterSeq": after, "nextSeq": items[-1]["seq"] if items else after, "hasMore": len(rows) > len(items)}

    def teams(self, token, team_id=None):
        p = self.principal(token)
        if not self.can(p, "read"):
            raise Problem(403, "team read permission required")
        if team_id is not None and team_id != p["teamId"]:
            raise Problem(404, "team not found")
        team = {
            "teamId": p["teamId"],
            "accountId": p["member"],
            "handle": p["handle"],
            "role": p["role"],
        }
        if team_id is None:
            return {"teams": [team]}
        provider_members = self.auth_provider.team_members(p["teamId"])
        if self.auth_provider.team_members_are_authoritative:
            members = [
                {
                    "memberId": member["member"],
                    "handle": member["handle"],
                    "role": member["role"],
                }
                for member in provider_members
            ]
        else:
            members = []
            for uid, entry in self.members.items():
                if entry.get("teamId", entry.get("team")) == p["teamId"] and entry.get("corpId") == self.corp:
                    members.append({"memberId": key(self.corp + "\0" + uid), "handle": entry.get("handle"), "role": entry.get("role")})
            members.extend(
                {
                    "memberId": member["member"],
                    "handle": member["handle"],
                    "role": member["role"],
                }
                for member in provider_members
            )
        return {**team, "members": members}

    @staticmethod
    def _project_dto(row):
        return {
            "projectId": row["project_id"], "teamId": row["team"],
            "accountId": row["account_id"], "name": row["name"],
            "status": row["status"], "metadata": json.loads(row["metadata"] or "{}"),
            "createdAt": row["created_at"], "updatedAt": row["updated_at"],
        }

    @staticmethod
    def _task_dto(row):
        return {
            "taskId": row["task_id"], "projectId": row["project_id"],
            "teamId": row["team"], "accountId": row["account_id"],
            "title": row["title"], "status": row["status"],
            "metadata": json.loads(row["metadata"] or "{}"),
            "createdAt": row["created_at"], "updatedAt": row["updated_at"],
        }

    def _team_principal(self, token, action="read"):
        p = self.principal(token)
        if not self.can(p, action):
            raise Problem(403, f"team {action} permission required")
        return p

    def create_project(self, token, body):
        p = self._team_principal(token, "edit")
        if not isinstance(body, dict):
            raise ValueError
        project_id = str(body.get("projectId") or ("project_" + uuid.uuid4().hex[:12])).strip()
        name = str(body.get("name") or "").strip()
        if not project_id or not name:
            raise ValueError("projectId and name are required")
        status = str(body.get("status") or "active").strip()
        metadata = body.get("metadata", {})
        if not isinstance(metadata, dict):
            raise ValueError("metadata must be an object")
        now = utc_now()
        try:
            with self.changed, self.db:
                self.db.execute(
                    "INSERT INTO fow_projects VALUES(?,?,?,?,?,?,?,?,?)",
                    (self.corp, p["team"], project_id, p["member"], name, status,
                     canonical_json(metadata), now, now),
                )
        except sqlite3.IntegrityError:
            raise Problem(409, "project already exists") from None
        return self._project_dto(self.db.execute(
            "SELECT * FROM fow_projects WHERE corp=? AND team=? AND project_id=?",
            (self.corp, p["team"], project_id),
        ).fetchone())

    def list_projects(self, token):
        p = self._team_principal(token)
        rows = self.db.execute(
            "SELECT * FROM fow_projects WHERE corp=? AND team=? ORDER BY updated_at DESC",
            (self.corp, p["team"]),
        ).fetchall()
        return {"projects": [self._project_dto(row) for row in rows]}

    def get_project(self, token, project_id):
        p = self._team_principal(token)
        row = self.db.execute(
            "SELECT * FROM fow_projects WHERE corp=? AND team=? AND project_id=?",
            (self.corp, p["team"], project_id),
        ).fetchone()
        if not row:
            raise Problem(404, "project not found")
        return self._project_dto(row)

    def project_overview(self, token, project_id):
        """Return only project-owned records; local FOW development records never enter this view."""
        p = self._team_principal(token)
        project_row = self.db.execute(
            "SELECT * FROM fow_projects WHERE corp=? AND team=? AND project_id=?",
            (self.corp, p["team"], project_id),
        ).fetchone()
        if not project_row:
            raise Problem(404, "project not found")

        project = self._project_dto(project_row)
        metadata = project["metadata"]
        tasks = self.db.execute(
            "SELECT * FROM fow_tasks WHERE corp=? AND team=? AND project_id=? ORDER BY updated_at DESC",
            (self.corp, p["team"], project_id),
        ).fetchall()
        run_rows = self.db.execute(
            """SELECT i.run_id,i.task_id,i.case_id,i.attempt_id,i.updated,r.content
               FROM fow_run_index i
               LEFT JOIN run_runs r ON r.corp=i.corp AND r.team=i.team AND r.run_id=i.run_id
               WHERE i.corp=? AND i.team=? AND i.project_id=?
                 AND NOT EXISTS (
                     SELECT 1 FROM fow_migration_pending p
                     WHERE p.corp=i.corp AND p.team=i.team AND p.run_id=i.run_id
                 )
               ORDER BY i.updated DESC""",
            (self.corp, p["team"], project_id),
        ).fetchall()

        def metadata_list(*keys):
            for key in keys:
                value = metadata.get(key)
                if isinstance(value, list):
                    return value
            return []

        runs = []
        for row in run_rows:
            record = {
                "runId": row["run_id"],
                "taskId": row["task_id"],
                "caseId": row["case_id"],
                "attemptId": row["attempt_id"],
                "updatedAt": row["updated"],
            }
            if row["content"]:
                payload = json.loads(row["content"])
                if isinstance(payload, dict):
                    for key in ("title", "status", "owner", "evidence", "artifacts", "nextActions", "needsHuman"):
                        if key in payload:
                            record[key] = payload[key]
            runs.append(record)

        return {
            "scope": "project",
            "project": project,
            "supportedFeatureStatuses": ["planned", "in_progress", "blocked", "verified", "released"],
            "features": metadata_list("features"),
            "backlog": metadata_list("backlog", "backlogItems"),
            "evidence": metadata_list("evidence"),
            "artifacts": metadata_list("artifacts"),
            "nextActions": metadata_list("nextActions", "next_actions"),
            "owner": metadata.get("owner"),
            "needsHuman": metadata.get("needsHuman", metadata.get("needs_human", [])),
            "tasks": [self._task_dto(row) for row in tasks],
            "runs": runs,
        }

    def update_project(self, token, project_id, body):
        p = self._team_principal(token, "edit")
        if not isinstance(body, dict):
            raise ValueError
        current = self.db.execute(
            "SELECT * FROM fow_projects WHERE corp=? AND team=? AND project_id=?",
            (self.corp, p["team"], project_id),
        ).fetchone()
        if not current:
            raise Problem(404, "project not found")
        name = str(body.get("name", current["name"])).strip()
        status = str(body.get("status", current["status"])).strip()
        metadata = body.get("metadata", json.loads(current["metadata"] or "{}"))
        if not name or not isinstance(metadata, dict):
            raise ValueError
        try:
            with self.changed, self.db:
                self.db.execute(
                    "UPDATE fow_projects SET name=?,status=?,metadata=?,updated_at=? WHERE corp=? AND team=? AND project_id=?",
                    (name, status, canonical_json(metadata), utc_now(), self.corp, p["team"], project_id),
                )
        except sqlite3.IntegrityError:
            raise Problem(409, "project name already exists") from None
        return self.get_project(token, project_id)

    def create_task(self, token, project_id, body):
        p = self._team_principal(token, "edit")
        if not isinstance(body, dict):
            raise ValueError
        project = self.db.execute(
            "SELECT 1 FROM fow_projects WHERE corp=? AND team=? AND project_id=?",
            (self.corp, p["team"], project_id),
        ).fetchone()
        if not project:
            raise Problem(404, "project not found")
        task_id = str(body.get("taskId") or ("task_" + uuid.uuid4().hex[:12])).strip()
        title = str(body.get("title") or "").strip()
        if not task_id or not title:
            raise ValueError("taskId and title are required")
        metadata = body.get("metadata", {})
        if not isinstance(metadata, dict):
            raise ValueError("metadata must be an object")
        now = utc_now()
        try:
            with self.changed, self.db:
                self.db.execute(
                    "INSERT INTO fow_tasks VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (self.corp, p["team"], task_id, project_id, p["member"], title,
                     str(body.get("status") or "open"), canonical_json(metadata), now, now),
                )
        except sqlite3.IntegrityError:
            raise Problem(409, "task already exists") from None
        return self.get_task(token, task_id)

    def list_tasks(self, token, project_id=None):
        p = self._team_principal(token)
        if project_id is None:
            rows = self.db.execute(
                "SELECT * FROM fow_tasks WHERE corp=? AND team=? ORDER BY updated_at DESC",
                (self.corp, p["team"]),
            ).fetchall()
        else:
            rows = self.db.execute(
                "SELECT * FROM fow_tasks WHERE corp=? AND team=? AND project_id=? ORDER BY updated_at DESC",
                (self.corp, p["team"], project_id),
            ).fetchall()
        return {"tasks": [self._task_dto(row) for row in rows]}

    def list_migration_pending(self, token, *, cursor=None, limit=50):
        """Read-only, team-scoped view of unresolved legacy parent links."""
        p = self._team_principal(token)
        try:
            limit = int(limit)
        except (TypeError, ValueError):
            raise Problem(400, "limit must be an integer") from None
        if not 1 <= limit <= 100:
            raise Problem(400, "limit must be between 1 and 100")
        params = [self.corp, p["team"]]
        where = "corp=? AND team=?"
        if cursor:
            try:
                raw = base64.urlsafe_b64decode(str(cursor) + "===").decode("utf-8")
                created_at, run_id = json.loads(raw)
                if not isinstance(created_at, str) or not isinstance(run_id, str):
                    raise ValueError
            except (ValueError, TypeError, json.JSONDecodeError, UnicodeDecodeError, binascii.Error):
                raise Problem(400, "cursor is invalid") from None
            where += " AND (created_at > ? OR (created_at = ? AND run_id > ?))"
            params.extend((created_at, created_at, run_id))
        rows = self.db.execute(
            f"SELECT run_id,project_id,task_id,reason,created_at FROM fow_migration_pending "
            f"WHERE {where} ORDER BY created_at,run_id LIMIT ?",
            (*params, limit + 1),
        ).fetchall()
        more = len(rows) > limit
        rows = rows[:limit]
        items = [
            {
                "runId": row["run_id"], "projectId": row["project_id"],
                "taskId": row["task_id"], "reason": row["reason"],
                "status": "pending", "createdAt": row["created_at"],
            }
            for row in rows
        ]
        next_cursor = None
        if more and rows:
            last = rows[-1]
            encoded = json.dumps([last["created_at"], last["run_id"]], separators=(",", ":")).encode()
            next_cursor = base64.urlsafe_b64encode(encoded).decode().rstrip("=")
        return {"items": items, "limit": limit, "hasMore": more, "nextCursor": next_cursor}

    def get_task(self, token, task_id):
        p = self._team_principal(token)
        row = self.db.execute(
            "SELECT * FROM fow_tasks WHERE corp=? AND team=? AND task_id=?",
            (self.corp, p["team"], task_id),
        ).fetchone()
        if not row:
            raise Problem(404, "task not found")
        return self._task_dto(row)

    def update_task(self, token, task_id, body):
        p = self._team_principal(token, "edit")
        if not isinstance(body, dict):
            raise ValueError
        current = self.db.execute(
            "SELECT * FROM fow_tasks WHERE corp=? AND team=? AND task_id=?",
            (self.corp, p["team"], task_id),
        ).fetchone()
        if not current:
            raise Problem(404, "task not found")
        title = str(body.get("title", current["title"])).strip()
        status = str(body.get("status", current["status"])).strip()
        metadata = body.get("metadata", json.loads(current["metadata"] or "{}"))
        if not title or not isinstance(metadata, dict):
            raise ValueError
        with self.changed, self.db:
            self.db.execute(
                "UPDATE fow_tasks SET title=?,status=?,metadata=?,updated_at=? WHERE corp=? AND team=? AND task_id=?",
                (title, status, canonical_json(metadata), utc_now(), self.corp, p["team"], task_id),
            )
        return self.get_task(token, task_id)

    def _run_index(self, principal, run_id, payload=None):
        run_id = self._resolve_run_id(principal, run_id)
        row = self.db.execute(
            "SELECT * FROM run_runs WHERE corp=? AND team=? AND run_id=?",
            (self.corp, principal["team"], run_id),
        ).fetchone()
        if not row:
            raise Problem(404, "run not found")
        data = json.loads(row["content"] or "{}")
        data.update(payload or {})
        project_id = str(data.get("projectId") or data.get("project_id") or "").strip() or None
        task_id = str(data.get("taskId") or data.get("task_id") or "").strip() or None
        parent_ok = bool(project_id or task_id)
        if project_id:
            parent_ok = bool(self.db.execute(
                "SELECT 1 FROM fow_projects WHERE corp=? AND team=? AND project_id=?",
                (self.corp, principal["team"], project_id),
            ).fetchone())
        if task_id:
            task = self.db.execute(
                "SELECT project_id FROM fow_tasks WHERE corp=? AND team=? AND task_id=?",
                (self.corp, principal["team"], task_id),
            ).fetchone()
            parent_ok = bool(task) and parent_ok and (not project_id or task["project_id"] == project_id)
        case_id = str(data.get("caseId") or data.get("case_id") or "").strip() or None
        attempt_id = str(data.get("attemptId") or data.get("attempt_id") or "").strip() or None
        with self.changed, self.db:
            self.db.execute(
                """INSERT INTO fow_run_index(corp,team,project_id,task_id,run_id,case_id,attempt_id,updated)
                VALUES(?,?,?,?,?,?,?,?)
                ON CONFLICT(corp,team,run_id) DO UPDATE SET
                    project_id=COALESCE(excluded.project_id,fow_run_index.project_id),
                    task_id=COALESCE(excluded.task_id,fow_run_index.task_id),
                    case_id=COALESCE(excluded.case_id,fow_run_index.case_id),
                    attempt_id=COALESCE(excluded.attempt_id,fow_run_index.attempt_id),
                    updated=excluded.updated""",
                (self.corp, principal["team"], project_id, task_id, run_id,
                 case_id, attempt_id, utc_now()),
            )
            if not parent_ok:
                self.db.execute(
                    "INSERT OR REPLACE INTO fow_migration_pending"
                    "(corp,team,run_id,project_id,task_id,reason,created_at) VALUES(?,?,?,?,?,?,?)",
                    (self.corp, principal["team"], run_id, project_id, task_id,
                     "missing_parent", utc_now()),
                )
            else:
                self.db.execute(
                    "DELETE FROM fow_migration_pending WHERE corp=? AND team=? AND run_id=?",
                    (self.corp, principal["team"], run_id),
                )
        return self.db.execute(
            "SELECT * FROM fow_run_index WHERE corp=? AND team=? AND run_id=?",
            (self.corp, principal["team"], run_id),
        ).fetchone()

    def record_trusted_run_execution(self, *, team_id, run_id, task_id, bot_id, bot_version):
        """Record the server execution hook used for trusted cognitive binding.

        This method is deliberately not routed from HTTP. The execution service calls it
        after it has created the Run; client-submitted events never establish this row.
        """
        team_id = str(team_id or "").strip()
        run_id = str(run_id or "").strip()
        task_id = str(task_id or "").strip()
        bot_id = str(bot_id or "").strip()
        if not team_id or not run_id or not task_id or not bot_id:
            raise Problem(400, "trusted Run execution fields are required")
        try:
            bot_version = int(bot_version)
        except (TypeError, ValueError):
            raise Problem(400, "trusted Bot version is invalid") from None
        if bot_version < 1:
            raise Problem(400, "trusted Bot version is invalid")
        run = self.db.execute(
            "SELECT content FROM run_runs WHERE corp=? AND team=? AND run_id=?",
            (self.corp, team_id, run_id),
        ).fetchone()
        if not run:
            raise Problem(404, "run not found")
        run_data = json.loads(run["content"] or "{}")
        if run_data.get("taskId") != task_id:
            raise Problem(409, "trusted task/run binding required")
        bot = self.db.execute(
            "SELECT * FROM bots WHERE corp=? AND team=? AND bot_id=? AND version=?",
            (self.corp, team_id, bot_id, bot_version),
        ).fetchone()
        if not bot:
            raise Problem(409, "trusted Bot version required")
        definition = json.loads(bot["content"] or "{}")
        if (
            definition.get("bot_id", definition.get("botId")) != bot_id
            or int(definition.get("version", -1)) != bot_version
        ):
            raise Problem(409, "stored Bot version is inconsistent")
        source = {
            "corp": self.corp,
            "team": team_id,
            "runId": run_id,
            "taskId": task_id,
            "botId": bot_id,
            "botVersion": bot_version,
            "sourceKind": "server_execution",
        }
        source_digest = hashlib.sha256(canonical_json(source).encode()).hexdigest()
        now = utc_now()
        with self.changed, self.db:
            existing = self.db.execute(
                "SELECT * FROM fow_trusted_run_bindings WHERE corp=? AND team=? AND run_id=?",
                (self.corp, team_id, run_id),
            ).fetchone()
            if existing:
                if any(
                    existing[key] != value
                    for key, value in (
                        ("task_id", task_id),
                        ("bot_id", bot_id),
                        ("bot_version", bot_version),
                        ("source_digest", source_digest),
                    )
                ):
                    raise Problem(409, "trusted Run binding conflict")
                return {
                    "runId": run_id,
                    "taskId": existing["task_id"],
                    "botId": existing["bot_id"],
                    "botVersion": existing["bot_version"],
                    "sourceKind": existing["source_kind"],
                    "sourceDigest": existing["source_digest"],
                    "duplicate": True,
                }
            self.db.execute(
                """INSERT INTO fow_trusted_run_bindings
                (corp,team,run_id,task_id,bot_id,bot_version,source_kind,source_digest,created_at)
                VALUES(?,?,?,?,?,?,?,?,?)""",
                (self.corp, team_id, run_id, task_id, bot_id, bot_version,
                 "server_execution", source_digest, now),
            )
        return {
            "runId": run_id,
            "taskId": task_id,
            "botId": bot_id,
            "botVersion": bot_version,
            "sourceKind": "server_execution",
            "sourceDigest": source_digest,
            "duplicate": False,
        }

    def _trusted_identity_allows(self, identity, team_id, permission):
        if not isinstance(identity, TrustedServiceIdentity) or not identity._authenticated:
            raise Problem(401, "trusted execution identity required")
        if identity.get("serviceId") != identity.get("serviceId", "").strip():
            raise Problem(401, "trusted execution identity required")
        permissions = set(identity.get("permissions", ()))
        if permission not in permissions and "admin" not in permissions:
            raise Problem(403, "trusted execution service is not authorized")
        teams = set(identity.get("teams", ()))
        if team_id not in teams:
            raise Problem(403, "execution service is not authorized for this team")

    def _trusted_run_context(self, identity, run_id, graph_digest, expected_revision):
        if not str(run_id or "").strip():
            raise Problem(400, "run_id is required")
        teams = set(identity.get("teams", ()))
        if not teams:
            raise Problem(403, "execution service has no team authorization")
        placeholders = ",".join("?" for _ in teams)
        row = self.db.execute(
            f"SELECT * FROM run_runs WHERE corp=? AND run_id=? AND team IN ({placeholders})",
            (self.corp, run_id, *sorted(teams)),
        ).fetchall()
        if not row:
            exists = self.db.execute(
                "SELECT 1 FROM run_runs WHERE corp=? AND run_id=? LIMIT 1", (self.corp, run_id)
            ).fetchone()
            raise Problem(403 if exists else 404, "execution service is not authorized for this Run" if exists else "run not found")
        if len(row) != 1:
            raise Problem(409, "run is ambiguous across authorized teams")
        run = row[0]
        data = json.loads(run["content"] or "{}")
        if not (data.get("frozen") is True or data.get("executionFrozen") is True or data.get("status") == "frozen"):
            raise Problem(409, "Run/Graph is not frozen")
        team_id = run["team"]
        self._trusted_identity_allows(identity, team_id, "allocate")
        index = self.db.execute(
            "SELECT * FROM fow_run_index WHERE corp=? AND team=? AND run_id=?",
            (self.corp, team_id, run_id),
        ).fetchone()
        task_id = str(data.get("taskId") or (index["task_id"] if index else "") or "").strip()
        bot_id = str(data.get("botId", data.get("bot_id", "")) or "").strip()
        attempt_id = str(data.get("attemptId", data.get("attempt_id", "")) or "").strip()
        node_id = str(data.get("nodeId", data.get("node_id", "")) or "").strip()
        revision = str(data.get("revision", data.get("graphRevision", "")) or "").strip()
        fingerprint = str(data.get("graphDigest", data.get("graph_digest", "")) or "").strip().lower()
        if not all((task_id, bot_id, attempt_id, node_id, revision, fingerprint)):
            raise Problem(409, "frozen Run/Graph allocation is incomplete")
        if len(fingerprint) != 64 or any(char not in "0123456789abcdef" for char in fingerprint):
            raise Problem(409, "frozen graph fingerprint is invalid")
        if graph_digest not in (None, "") and str(graph_digest).strip().lower() != fingerprint:
            raise Problem(409, "frozen graph fingerprint conflict")
        if expected_revision not in (None, "") and str(expected_revision).strip() != revision:
            raise Problem(409, "frozen revision conflict")
        try:
            bot_version = int(data.get("botVersion", data.get("bot_version")))
        except (TypeError, ValueError):
            raise Problem(409, "frozen Bot version is invalid") from None
        if bot_version < 1:
            raise Problem(409, "frozen Bot version is invalid")
        bot = self.db.execute(
            "SELECT * FROM bots WHERE corp=? AND team=? AND bot_id=? AND version=?",
            (self.corp, team_id, bot_id, bot_version),
        ).fetchone()
        if not bot:
            raise Problem(409, "frozen Bot version required")
        definition = json.loads(bot["content"] or "{}")
        if definition.get("bot_id", definition.get("botId")) != bot_id or int(definition.get("version", -1)) != bot_version:
            raise Problem(409, "stored Bot version is inconsistent")
        try:
            capacity = int(data.get("executionCapacity", data.get("executionSlots", 1)))
        except (TypeError, ValueError):
            raise Problem(409, "execution allocation capacity is invalid") from None
        if capacity < 1:
            raise Problem(409, "execution allocation is insufficient")
        binding_fingerprint = hashlib.sha256(canonical_json({
            "corp": self.corp, "teamId": team_id, "runId": run_id, "taskId": task_id,
            "botId": bot_id, "botVersion": bot_version, "revision": revision,
            "graphDigest": fingerprint, "attemptId": attempt_id, "nodeId": node_id,
        }).encode()).hexdigest()
        return {
            "team_id": team_id, "run_id": run_id, "task_id": task_id, "bot_id": bot_id,
            "bot_version": bot_version, "attempt_id": attempt_id, "node_id": node_id,
            "revision": revision, "graph_digest": fingerprint, "fingerprint": binding_fingerprint, "capacity": capacity,
            "case_id": data.get("caseId", data.get("case_id")),
        }

    def freeze_and_allocate_execution(self, service_identity, run_id, graph_digest=None, expected_revision=None):
        """Freeze a persisted Run/Graph and allocate an opaque execution ID."""
        if not self._enabled(self.cfg.get("FOW_TRUSTED_EXECUTION_ENABLED")):
            raise Problem(503, "trusted execution service is disabled")
        if not isinstance(service_identity, dict):
            raise Problem(401, "trusted execution identity required")
        if expected_revision in (None, ""):
            raise Problem(400, "expected_revision is required")
        context = self._trusted_run_context(service_identity, run_id, graph_digest, expected_revision)
        now = self.clock().astimezone(timezone.utc)
        ttl = int(self.cfg.get("FOW_TRUSTED_EXECUTION_BINDING_TTL_SECONDS", 3600))
        if ttl <= 0:
            raise Problem(503, "trusted execution binding lifetime is invalid")
        expires_at = (now + timedelta(seconds=ttl)).isoformat()
        with self.changed, self.db:
            prior = self.db.execute(
                """SELECT * FROM fow_trusted_executions
                WHERE corp=? AND team=? AND run_id=? AND attempt_id=? AND node_id=?""",
                (self.corp, context["team_id"], context["run_id"], context["attempt_id"], context["node_id"]),
            ).fetchone()
            if prior:
                if any(prior[key] != value for key, value in (("service_id", service_identity["serviceId"]), ("task_id", context["task_id"]), ("bot_id", context["bot_id"]), ("bot_version", context["bot_version"]), ("graph_digest", context["graph_digest"]), ("revision", context["revision"]), ("fingerprint", context["fingerprint"]))):
                    raise Problem(409, "frozen execution assignment conflict")
                return self._trusted_execution_dto(prior, duplicate=True)
            active_count = self.db.execute(
                """SELECT COUNT(*) FROM fow_trusted_executions
                WHERE corp=? AND team=? AND run_id=? AND status IN ('allocated','bound')
                AND (expires_at IS NULL OR expires_at>?)""",
                (self.corp, context["team_id"], context["run_id"], now.isoformat()),
            ).fetchone()[0]
            if active_count >= context["capacity"]:
                raise Problem(409, "execution allocation is insufficient")
            execution_id = "exec_" + uuid.uuid4().hex
            self.db.execute(
                """INSERT INTO fow_trusted_executions
                (execution_id,binding_id,corp,team,service_id,credential_id,run_id,task_id,case_id,
                 attempt_id,node_id,bot_id,bot_version,graph_digest,status,created_at,bound_at,revoked_at,
                 issued_at,expires_at,revision,fingerprint)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (execution_id, None, self.corp, context["team_id"], service_identity["serviceId"],
                 service_identity["credentialId"], context["run_id"], context["task_id"], context["case_id"], context["attempt_id"],
                 context["node_id"], context["bot_id"], context["bot_version"], context["graph_digest"],
                 "allocated", now.isoformat(), None, None, now.isoformat(), expires_at,
                 context["revision"], context["fingerprint"]),
            )
            row = self.db.execute("SELECT * FROM fow_trusted_executions WHERE execution_id=?", (execution_id,)).fetchone()
        return self._trusted_execution_dto(row)

    def allocate_execution_request(self, service_identity, body):
        if not isinstance(body, dict) or set(body) != {"runId", "expectedRevision", "graphDigest"}:
            raise Problem(400, "allocator body must contain only runId, expectedRevision and graphDigest")
        if any(not isinstance(body[key], str) or not body[key].strip() for key in body):
            raise Problem(400, "allocator fields must be non-empty strings")
        return self.freeze_and_allocate_execution(
            service_identity,
            body["runId"],
            body["graphDigest"],
            body["expectedRevision"],
        )

    @staticmethod
    def _trusted_execution_dto(row, *, duplicate=False):
        return {
            "executionId": row["execution_id"],
            "bindingId": row["binding_id"],
            "teamId": row["team"],
            "runId": row["run_id"],
            "taskId": row["task_id"],
            "caseId": row["case_id"],
            "attemptId": row["attempt_id"],
            "nodeId": row["node_id"],
            "botId": row["bot_id"],
            "botVersion": row["bot_version"],
            "graphDigest": row["graph_digest"],
            "issuedAt": row["issued_at"] or row["created_at"],
            "expiresAt": row["expires_at"],
            "revision": row["revision"],
            "fingerprint": row["fingerprint"] or row["graph_digest"],
            "status": row["status"],
            "duplicate": bool(duplicate),
        }

    def bind_trusted_execution(self, service_identity, execution_id):
        service_id = service_identity.get("serviceId") if isinstance(service_identity, dict) else None
        with self.changed, self.db:
            row = self.db.execute(
                "SELECT * FROM fow_trusted_executions WHERE execution_id=? AND service_id=?",
                (execution_id, service_id),
            ).fetchone()
            if not row:
                raise Problem(404, "execution not found")
            self._trusted_identity_allows(service_identity, row["team"], "bind")
            if row["credential_id"] and row["credential_id"] != service_identity.get("credentialId"):
                raise Problem(409, "execution credential has been rotated")
            if row["expires_at"] and trusted_parse_time(row["expires_at"]) <= self.clock():
                self.db.execute("UPDATE fow_trusted_executions SET status='expired' WHERE execution_id=?", (execution_id,))
                raise Problem(409, "execution has expired")
            if row["status"] == "revoked":
                raise Problem(409, "execution has been revoked")
            if row["status"] == "expired":
                raise Problem(409, "execution has expired")
            if row["status"] == "bound":
                return self._trusted_execution_dto(row, duplicate=True)
            binding_id = "binding_" + uuid.uuid4().hex
            now = utc_now()
            changed = self.db.execute(
                """UPDATE fow_trusted_executions
                SET binding_id=?,status='bound',bound_at=?
                WHERE execution_id=? AND service_id=? AND status='allocated'""",
                (binding_id, now, execution_id, service_id),
            ).rowcount
            if not changed:
                row = self.db.execute(
                    "SELECT * FROM fow_trusted_executions WHERE execution_id=? AND service_id=?",
                    (execution_id, service_id),
                ).fetchone()
                if row and row["status"] == "bound":
                    return self._trusted_execution_dto(row, duplicate=True)
                raise Problem(409, "execution binding conflict")
            row = self.db.execute(
                "SELECT * FROM fow_trusted_executions WHERE execution_id=?", (execution_id,)
            ).fetchone()
        return self._trusted_execution_dto(row)

    def revoke_trusted_execution(self, service_identity, execution_id):
        service_id = service_identity.get("serviceId") if isinstance(service_identity, dict) else None
        with self.changed, self.db:
            row = self.db.execute(
                "SELECT * FROM fow_trusted_executions WHERE execution_id=? AND service_id=?",
                (execution_id, service_id),
            ).fetchone()
            if not row:
                raise Problem(404, "execution not found")
            self._trusted_identity_allows(service_identity, row["team"], "revoke")
            if row["status"] == "revoked":
                return self._trusted_execution_dto(row, duplicate=True)
            self.db.execute(
                "UPDATE fow_trusted_executions SET status='revoked',revoked_at=? WHERE execution_id=?",
                (utc_now(), execution_id),
            )
            row = self.db.execute(
                "SELECT * FROM fow_trusted_executions WHERE execution_id=?", (execution_id,)
            ).fetchone()
        return self._trusted_execution_dto(row)
    def roundtable(self, token, run_id, after=0, limit=100):
        p = self.principal(token)
        if not self.can(p, "read"):
            raise Problem(403, "team read permission required")
        requested_id = str(run_id)
        storage_ids = self._run_storage_ids(p, requested_id)
        if not self.db.execute(
            "SELECT 1 FROM run_runs WHERE corp=? AND team=? AND run_id IN (%s) LIMIT 1"
            % ",".join("?" for _ in storage_ids),
            (self.corp, p["team"], *storage_ids),
        ).fetchone():
            raise Problem(404, "run not found")
        rows = self.db.execute(
            "SELECT * FROM fow_roundtable_members WHERE corp=? AND team=? AND run_id IN (%s) ORDER BY created_at,member_id LIMIT ? OFFSET ?"
            % ",".join("?" for _ in storage_ids),
            (self.corp, p["team"], *storage_ids, min(max(int(limit), 1), 500), max(int(after), 0)),
        ).fetchall()
        members = [
            {"memberId": r["member_id"], "botId": r["bot_id"], "botVersion": r["bot_version"], "source": r["source"], "invitedBy": r["invited_by"], "receiptId": r["receipt_id"], "createdAt": r["created_at"]}
            for r in rows
        ]
        return {"runId": requested_id, "members": members, "after": max(int(after), 0), "next": max(int(after), 0) + len(members)}

    def invite_roundtable(self, token, run_id, body):
        p = self.principal(token)
        if not (self.can(p, "edit") or self.can(p, "execute")):
            raise Problem(403, "roundtable invite permission required")
        self._run_index(p, run_id)
        if not isinstance(body, dict):
            raise ValueError
        bot_id = str(body.get("botId") or "").strip()
        if not bot_id:
            raise ValueError("botId is required")
        visible = [item for item in self.bots(token)["bots"] if item.get("bot_id") == bot_id]
        if not visible:
            raise Problem(404, "bot not visible to this team")
        requested_version = body.get("botVersion")
        bot = next((item for item in visible if requested_version is None or item.get("version") == requested_version), None)
        if not bot:
            raise Problem(404, "bot version not visible to this team")
        member_id = str(body.get("inviteeMemberId") or body.get("memberId") or bot_id)
        request_id = invitation_key(body)
        request_body = canonical_json(redact(body))
        with self.changed, self.db:
            prior = self.db.execute(
                "SELECT * FROM fow_roundtable_members WHERE corp=? AND team=? AND run_id=? AND request_id=?",
                (self.corp, p["team"], run_id, request_id),
            ).fetchone()
            if prior:
                if prior["request_body"] != request_body:
                    raise Problem(409, "idempotency key payload conflict")
                return {"receiptId": prior["receipt_id"], "requestId": request_id, "duplicate": True, "member": {"memberId": prior["member_id"], "botId": prior["bot_id"], "botVersion": prior["bot_version"], "source": prior["source"]}}
            prior = self.db.execute(
                "SELECT * FROM fow_roundtable_members WHERE corp=? AND team=? AND run_id=? AND member_id=?",
                (self.corp, p["team"], run_id, member_id),
            ).fetchone()
            if prior:
                return {"receiptId": prior["receipt_id"], "requestId": request_id, "duplicate": True, "member": {"memberId": prior["member_id"], "botId": prior["bot_id"], "botVersion": prior["bot_version"], "source": prior["source"]}}
            receipt_id = uuid.uuid4().hex
            self.db.execute(
                "INSERT INTO fow_roundtable_members VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (self.corp, p["team"], run_id, member_id, bot_id, bot.get("version"), "dynamic", p["member"], request_id, request_body, receipt_id, utc_now()),
            )
        return {"receiptId": receipt_id, "requestId": request_id, "duplicate": False, "member": {"memberId": member_id, "botId": bot_id, "botVersion": bot.get("version"), "source": "dynamic"}}

    def artifact_indexes(self, token, run_id):
        p = self.principal(token)
        if not self.can(p, "read"):
            raise Problem(403, "team read permission required")
        requested_id = str(run_id)
        storage_ids = self._run_storage_ids(p, requested_id)
        if not self.db.execute(
            "SELECT 1 FROM run_runs WHERE corp=? AND team=? AND run_id IN (%s) LIMIT 1"
            % ",".join("?" for _ in storage_ids),
            (self.corp, p["team"], *storage_ids),
        ).fetchone():
            raise Problem(404, "run not found")
        rows = self.db.execute(
            "SELECT content,run_id FROM run_artifacts WHERE corp=? AND team=? AND run_id IN (%s) ORDER BY updated,artifact_id"
            % ",".join("?" for _ in storage_ids),
            (self.corp, p["team"], *storage_ids),
        ).fetchall()
        return {
            "runId": run_id,
            "artifacts": [
                project_artifact(
                    {key: value for key, value in json.loads(row[0]).items() if key not in ("content", "path", "localPath")},
                    team_id=p["team"], run_id=row["run_id"],
                )
                for row in rows
            ],
        }

    def _trusted_cognitive_source(self, principal, run_id):
        execution = self.db.execute(
            """SELECT * FROM fow_trusted_executions
            WHERE corp=? AND team=? AND run_id=? ORDER BY created_at DESC LIMIT 1""",
            (self.corp, principal["team"], run_id),
        ).fetchone()
        if execution:
            if execution["status"] != "bound" or (
                execution["expires_at"]
                and trusted_parse_time(execution["expires_at"]) <= self.clock()
            ):
                raise Problem(409, "trusted Run Bot binding required")
            bot = self.db.execute(
                "SELECT * FROM bots WHERE corp=? AND team=? AND bot_id=? AND version=?",
                (self.corp, principal["team"], execution["bot_id"], execution["bot_version"]),
            ).fetchone()
            if not bot:
                raise Problem(409, "trusted Bot version required")
            definition = json.loads(bot["content"] or "{}")
            if (
                definition.get("bot_id", definition.get("botId")) != execution["bot_id"]
                or int(definition.get("version", -1)) != execution["bot_version"]
            ):
                raise Problem(409, "stored Bot version is inconsistent")
            return {
                "taskId": execution["task_id"],
                "botId": execution["bot_id"],
                "botVersion": execution["bot_version"],
                "sourceDigest": execution["graph_digest"],
                "sourceKind": "trusted_execution",
                "executionId": execution["execution_id"],
                "attemptId": execution["attempt_id"],
                "nodeId": execution["node_id"],
            }
        self._run_index(principal, run_id)
        index = self.db.execute(
            "SELECT * FROM fow_run_index WHERE corp=? AND team=? AND run_id=?",
            (self.corp, principal["team"], run_id),
        ).fetchone()
        if not index or not index["task_id"]:
            raise Problem(409, "trusted task/run binding required")
        binding = self.db.execute(
            "SELECT * FROM fow_trusted_run_bindings WHERE corp=? AND team=? AND run_id=?",
            (self.corp, principal["team"], run_id),
        ).fetchone()
        if not binding:
            raise Problem(409, "trusted Run Bot binding required")
        task_id = binding["task_id"]
        if index["task_id"] != task_id:
            raise Problem(409, "trusted task/run binding is inconsistent")
        bot_id = binding["bot_id"]
        bot_version = binding["bot_version"]
        bot = self.db.execute(
            "SELECT * FROM bots WHERE corp=? AND team=? AND bot_id=? AND version=?",
            (self.corp, principal["team"], str(bot_id), bot_version),
        ).fetchone()
        if not bot:
            raise Problem(409, "trusted Bot version required")
        definition = json.loads(bot["content"] or "{}")
        if definition.get("bot_id", definition.get("botId")) != str(bot_id) or int(definition.get("version", -1)) != bot_version:
            raise Problem(409, "stored Bot version is inconsistent")
        expected_digest = hashlib.sha256(canonical_json({
            "corp": self.corp,
            "team": principal["team"],
            "runId": run_id,
            "taskId": task_id,
            "botId": str(bot_id),
            "botVersion": bot_version,
            "sourceKind": binding["source_kind"],
        }).encode()).hexdigest()
        if binding["source_digest"] != expected_digest:
            raise Problem(409, "trusted Run binding is inconsistent")
        return {
            "taskId": task_id,
            "botId": str(bot_id),
            "botVersion": bot_version,
            "sourceDigest": binding["source_digest"],
            "sourceKind": binding["source_kind"],
        }

    @staticmethod
    def _cognitive_review_result(row, *, duplicate=False):
        result = cognitive_review_dto(dict(row, observation=json.loads(row["observation"])))
        result["duplicate"] = bool(duplicate)
        return result

    def create_cognitive_review(self, token, team_id, body):
        principal = self.principal(token)
        if team_id != principal["teamId"]:
            raise Problem(404, "team not found")
        if not (self.can(principal, "execute") or self.can(principal, "edit")):
            raise Problem(403, "cognitive review submission permission required")
        if not isinstance(body, dict):
            raise ValueError
        run_id = str(body.get("runId") or "").strip()
        observation = body.get("observation")
        if not run_id or not isinstance(observation, dict) or not observation:
            raise Problem(400, "runId and a redacted observation are required")
        validate_safe_projection(observation)
        source = self._trusted_cognitive_source(principal, run_id)
        digest_input = {"source": source["sourceDigest"], "observation": observation}
        evidence_digest = hashlib.sha256(canonical_json(digest_input).encode()).hexdigest()
        with self.changed, self.db:
            existing = self.db.execute(
                "SELECT * FROM fow_cognitive_reviews WHERE corp=? AND team=? AND run_id=? AND task_id=?",
                (self.corp, team_id, run_id, source["taskId"]),
            ).fetchone()
            if existing:
                if existing["evidence_digest"] != evidence_digest:
                    raise Problem(409, "cognitive review payload conflict")
                return self._cognitive_review_result(existing, duplicate=True)
            review_id = "review_" + uuid.uuid4().hex
            record_id = "cognitive_" + review_id
            now = utc_now()
            self.db.execute(
                """INSERT INTO fow_cognitive_reviews
                (review_id,corp,team,run_id,task_id,record_id,bot_id,bot_version,
                 evidence_digest,observation,status,submitted_by,approved_by,snapshot_id,created_at,updated_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (review_id, self.corp, team_id, run_id, source["taskId"], record_id,
                 source["botId"], source["botVersion"], evidence_digest,
                 canonical_json(observation), "pending", principal["member"], None, None, now, now),
            )
            self.db.execute(
                """INSERT INTO fow_cognitive_bindings
                (record_id,corp,team,account_id,task_id,bot_id,bot_version,approved_by,created_at,
                 run_id,source_kind,source_digest,review_id)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (record_id, self.corp, team_id, principal["member"], source["taskId"],
                 source["botId"], source["botVersion"], "pending", now, run_id,
                source.get("sourceKind", "run_created"), source["sourceDigest"], review_id),
            )
            row = self.db.execute(
                "SELECT * FROM fow_cognitive_reviews WHERE review_id=?", (review_id,)
            ).fetchone()
        return self._cognitive_review_result(row)

    def get_cognitive_review(self, token, team_id, review_id):
        principal = self.principal(token)
        if team_id != principal["teamId"]:
            raise Problem(404, "team not found")
        if not self.can(principal, "read"):
            raise Problem(403, "cognitive review read permission required")
        row = self.db.execute(
            "SELECT * FROM fow_cognitive_reviews WHERE corp=? AND team=? AND review_id=?",
            (self.corp, team_id, review_id),
        ).fetchone()
        if not row:
            raise Problem(404, "cognitive review not found")
        return self._cognitive_review_result(row)

    def list_cognitive_reviews(self, token, team_id):
        principal = self.principal(token)
        if team_id != principal["teamId"]:
            raise Problem(404, "team not found")
        if not self.can(principal, "read"):
            raise Problem(403, "cognitive review read permission required")
        rows = self.db.execute(
            "SELECT * FROM fow_cognitive_reviews WHERE corp=? AND team=? ORDER BY created_at,review_id",
            (self.corp, team_id),
        ).fetchall()
        return {"teamId": team_id, "reviews": [self._cognitive_review_result(row) for row in rows]}

    def approve_cognitive_review(self, token, team_id, review_id):
        principal = self.principal(token)
        if team_id != principal["teamId"]:
            raise Problem(404, "team not found")
        if not self.can(principal, "publish"):
            raise Problem(403, "cognitive review approval permission required")
        with self.changed, self.db:
            row = self.db.execute(
                "SELECT * FROM fow_cognitive_reviews WHERE corp=? AND team=? AND review_id=?",
                (self.corp, team_id, review_id),
            ).fetchone()
            if not row:
                raise Problem(404, "cognitive review not found")
            if row["status"] == "revoked":
                raise Problem(409, "revoked cognitive review cannot be approved")
            if row["status"] == "approved":
                result = self._cognitive_review_result(row, duplicate=True)
                result["snapshotId"] = row["snapshot_id"]
                return result
            snapshot_id = "snapshot_" + review_id
            now = utc_now()
            self.db.execute(
                """INSERT INTO fow_cognitive_snapshots
                (snapshot_id,corp,team,task_id,record_id,bot_id,bot_version,version,content,
                 approved_by,visible,revoked,created_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (snapshot_id, self.corp, team_id, row["task_id"], row["record_id"], row["bot_id"],
                 row["bot_version"], 1, row["observation"], principal["member"], 1, 0, now),
            )
            self.db.execute(
                "UPDATE fow_cognitive_reviews SET status='approved',approved_by=?,snapshot_id=?,updated_at=? WHERE review_id=?",
                (principal["member"], snapshot_id, now, review_id),
            )
            self.db.execute(
                "UPDATE fow_cognitive_bindings SET approved_by=? WHERE review_id=?",
                (principal["member"], review_id),
            )
            row = self.db.execute(
                "SELECT * FROM fow_cognitive_reviews WHERE review_id=?", (review_id,)
            ).fetchone()
        result = self._cognitive_review_result(row)
        result["snapshotId"] = row["snapshot_id"]
        return result

    def revoke_cognitive_review(self, token, team_id, review_id):
        principal = self.principal(token)
        if team_id != principal["teamId"]:
            raise Problem(404, "team not found")
        if not self.can(principal, "publish"):
            raise Problem(403, "cognitive review revoke permission required")
        with self.changed, self.db:
            row = self.db.execute(
                "SELECT * FROM fow_cognitive_reviews WHERE corp=? AND team=? AND review_id=?",
                (self.corp, team_id, review_id),
            ).fetchone()
            if not row:
                raise Problem(404, "cognitive review not found")
            if row["status"] == "revoked":
                return self._cognitive_review_result(row, duplicate=True)
            if row["status"] != "approved" or not row["snapshot_id"]:
                raise Problem(409, "only an approved cognitive review can be revoked")
            now = utc_now()
            self.db.execute(
                "UPDATE fow_cognitive_snapshots SET revoked=1 WHERE snapshot_id=? AND corp=? AND team=?",
                (row["snapshot_id"], self.corp, team_id),
            )
            self.db.execute(
                "UPDATE fow_cognitive_reviews SET status='revoked',updated_at=? WHERE review_id=?",
                (now, review_id),
            )
            row = self.db.execute(
                "SELECT * FROM fow_cognitive_reviews WHERE review_id=?", (review_id,)
            ).fetchone()
        return self._cognitive_review_result(row)

    def publish_cognitive_snapshot(self, token, team_id, body):
        p = self.principal(token)
        if team_id != p["teamId"]:
            raise Problem(404, "team not found")
        if not (self.can(p, "publish") or self.can(p, "edit")):
            raise Problem(403, "cognitive publish permission required")
        if not isinstance(body, dict) or body.get("confirm") is not True:
            raise Problem(400, "explicit confirmation is required")
        record_id = str(body.get("recordId") or "")
        task_id = str(body.get("taskId") or "")
        if not record_id or not task_id:
            raise Problem(400, "recordId and taskId are required")
        binding = self.db.execute(
            "SELECT * FROM fow_cognitive_bindings WHERE corp=? AND team=? AND record_id=? AND task_id=?",
            (self.corp, team_id, record_id, task_id),
        ).fetchone()
        if not binding:
            raise Problem(409, "authoritative cognitive binding required")
        observation = redact(body.get("observation"))
        validate_safe_projection(observation)
        snapshot_id = str(body.get("snapshotId") or uuid.uuid4().hex)
        version = int(body.get("version") or 1)
        with self.changed, self.db:
            prior = self.db.execute("SELECT * FROM fow_cognitive_snapshots WHERE snapshot_id=?", (snapshot_id,)).fetchone()
            if prior:
                return cognitive_snapshot_dto(dict(prior, observation=json.loads(prior["content"])))
            self.db.execute(
                "INSERT INTO fow_cognitive_snapshots(snapshot_id,corp,team,task_id,record_id,bot_id,bot_version,version,content,approved_by,visible,revoked,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (snapshot_id, self.corp, team_id, task_id, record_id, binding["bot_id"], binding["bot_version"], version, canonical_json(observation), p["member"], 1, 0, utc_now()),
            )
        return {"snapshotId": snapshot_id, "recordId": record_id, "taskId": task_id, "botId": binding["bot_id"], "botVersion": binding["bot_version"], "version": version, "observation": observation, "approvedBy": p["member"], "revoked": False}

    def register_cognitive_binding(self, *, team_id, account_id, record_id, task_id, bot_id, bot_version, approved_by):
        """Internal service hook; raw observations never enter the Hub."""
        bot = self.db.execute(
            "SELECT 1 FROM bots WHERE corp=? AND team=? AND bot_id=? AND version=?",
            (self.corp, team_id, bot_id, int(bot_version)),
        ).fetchone()
        if not bot:
            raise Problem(404, "bot version not found")
        with self.changed, self.db:
            self.db.execute(
                """INSERT OR REPLACE INTO fow_cognitive_bindings
                (record_id,corp,team,account_id,task_id,bot_id,bot_version,approved_by,created_at)
                VALUES(?,?,?,?,?,?,?,?,?)""",
                (record_id, self.corp, team_id, account_id, task_id, bot_id, int(bot_version), approved_by, utc_now()),
            )

    def latest_cognitive_snapshot(self, token, team_id, bot_id, bot_version):
        p = self.principal(token)
        if team_id != p["teamId"]:
            raise Problem(404, "team not found")
        if not self.can(p, "read"):
            raise Problem(403, "team read permission required")
        row = self.db.execute(
            "SELECT * FROM fow_cognitive_snapshots WHERE corp=? AND team=? AND bot_id=? AND bot_version=? AND visible=1 AND revoked=0 ORDER BY version DESC,created_at DESC LIMIT 1",
            (self.corp, team_id, bot_id, int(bot_version)),
        ).fetchone()
        if not row:
            raise Problem(404, "cognitive snapshot not found")
        return cognitive_snapshot_dto(dict(row, observation=json.loads(row["content"])))

    def cognitive_snapshots(self, token, team_id):
        p = self.principal(token)
        if team_id != p["teamId"]:
            raise Problem(404, "team not found")
        if not self.can(p, "read"):
            raise Problem(403, "team read permission required")
        rows = self.db.execute("SELECT * FROM fow_cognitive_snapshots WHERE corp=? AND team=? AND visible=1 AND revoked=0 ORDER BY created_at", (self.corp, team_id)).fetchall()
        return {"snapshots": [cognitive_snapshot_dto(dict(row, observation=json.loads(row["content"]))) for row in rows]}

    def revoke_cognitive_snapshot(self, token, team_id, snapshot_id):
        p = self.principal(token)
        if team_id != p["teamId"]:
            raise Problem(404, "team not found")
        if not self.can(p, "edit"):
            raise Problem(403, "cognitive revoke permission required")
        with self.changed, self.db:
            changed = self.db.execute("UPDATE fow_cognitive_snapshots SET revoked=1 WHERE corp=? AND team=? AND snapshot_id=? AND revoked=0", (self.corp, team_id, snapshot_id)).rowcount
            if not changed:
                raise Problem(404, "cognitive snapshot not found")
        return {"snapshotId": snapshot_id, "revoked": True}

    def put_artifact(self, token, run_id, artifact):
        p = self.principal(token)
        if not self.can(p, "execute"):
            raise Problem(403, "当前成员没有执行权限")
        if not isinstance(artifact, dict) or not artifact.get("artifactId"):
            raise ValueError
        requested_id = str(run_id)
        storage_ids = self._run_storage_ids(p, requested_id)
        if len(storage_ids) > 1 and artifact.get("artifactId"):
            existing = self.db.execute(
                "SELECT run_id FROM run_artifacts WHERE corp=? AND team=? AND artifact_id=? AND run_id IN (%s) LIMIT 1"
                % ",".join("?" for _ in storage_ids),
                (self.corp, p["team"], artifact["artifactId"], *storage_ids),
            ).fetchone()
            run_id = existing["run_id"] if existing else storage_ids[0]
        else:
            run_id = storage_ids[0]
        self._run_index(p, run_id)
        row = project_artifact(artifact, team_id=p["team"], run_id=run_id)
        with self.changed, self.db:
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

    def put_artifact_content(self, token, run_id, artifact_id, body):
        p = self.principal(token)
        if not self.can(p, "execute"):
            raise Problem(403, "artifact content write permission required")
        if not isinstance(body, dict) or set(body) != {"contentBase64"}:
            raise ValueError("contentBase64 is required")
        encoded = body.get("contentBase64")
        if not isinstance(encoded, str):
            raise ValueError("contentBase64 is required")
        try:
            content = base64.b64decode(encoded.encode("ascii"), validate=True)
        except (UnicodeEncodeError, binascii.Error):
            raise ValueError("contentBase64 is invalid") from None
        if not content or len(content) > self._artifact_max_bytes():
            raise Problem(413, "artifact content exceeds the configured limit")
        requested_id = str(run_id)
        storage_ids = self._run_storage_ids(p, requested_id)
        if len(storage_ids) > 1:
            existing = self.db.execute(
                "SELECT run_id FROM run_artifacts WHERE corp=? AND team=? AND artifact_id=? AND run_id IN (%s) LIMIT 1"
                % ",".join("?" for _ in storage_ids),
                (self.corp, p["team"], artifact_id, *storage_ids),
            ).fetchone()
            run_id = existing["run_id"] if existing else storage_ids[0]
        else:
            run_id = storage_ids[0]
        with self.changed, self.db:
            self._run_index(p, run_id)
            row = self.db.execute(
                "SELECT content FROM run_artifacts WHERE corp=? AND team=? AND artifact_id=? AND run_id=?",
                (self.corp, p["team"], artifact_id, run_id),
            ).fetchone()
            if not row:
                raise Problem(404, "artifact not found")
            metadata = json.loads(row[0])
            if metadata.get("scope", "private") != "team" and not metadata.get("shared"):
                raise Problem(403, "artifact is local-only")
            digest = hashlib.sha256(content).hexdigest()
            declared = metadata.get("sha256")
            if declared and declared != digest:
                raise Problem(409, "artifact digest does not match content")
            prior = self.db.execute(
                "SELECT sha256 FROM fow_artifact_content WHERE corp=? AND team=? AND run_id=? AND artifact_id=?",
                (self.corp, p["team"], run_id, artifact_id),
            ).fetchone()
            if prior and prior["sha256"] != digest:
                raise Problem(409, "artifact content is already bound to another digest")
            blob = self.db.execute(
                "SELECT size, content_type FROM fow_artifact_blobs WHERE corp=? AND team=? AND sha256=?",
                (self.corp, p["team"], digest),
            ).fetchone()
            if not blob:
                used = self.db.execute(
                    "SELECT COALESCE(SUM(size),0) FROM fow_artifact_blobs WHERE corp=? AND team=?",
                    (self.corp, p["team"]),
                ).fetchone()[0]
                if int(used) + len(content) > self._artifact_quota_bytes():
                    raise Problem(413, "artifact team quota exceeded")
                content_type = str(metadata.get("contentType") or "application/octet-stream")
                self.db.execute(
                    "INSERT INTO fow_artifact_blobs(corp,team,sha256,size,content_type,content_blob,created_at) VALUES(?,?,?,?,?,?,?)",
                    (self.corp, p["team"], digest, len(content), content_type, content, utc_now()),
                )
            if not prior:
                self.db.execute(
                    "INSERT INTO fow_artifact_content(corp,team,artifact_id,run_id,sha256,created_at) VALUES(?,?,?,?,?,?)",
                    (self.corp, p["team"], artifact_id, run_id, digest, utc_now()),
                )
            metadata = project_artifact(
                {key: value for key, value in metadata.items() if key not in ("content", "path", "localPath")},
                team_id=p["team"], run_id=run_id,
            )
            metadata.update({"sha256": digest, "size": len(content), "availability": "available", "scope": "team"})
            self.db.execute(
                "UPDATE run_artifacts SET content=?,updated=? WHERE corp=? AND team=? AND run_id=? AND artifact_id=?",
                (canonical_json(metadata), utc_now(), self.corp, p["team"], run_id, artifact_id),
            )
            self._publish_run_change(p, run_id)
            self.changed.notify_all()
        return {"artifact": metadata, "deduplicated": bool(blob or prior)}

    def get_artifact_content(self, token, run_id, artifact_id):
        p = self.principal(token)
        if not self.can(p, "download"):
            raise Problem(403, "artifact content read permission required")
        requested_id = str(run_id)
        storage_ids = self._run_storage_ids(p, requested_id)
        row = self.db.execute(
            """SELECT b.sha256,b.size,b.content_type,b.content_blob,c.created_at,c.run_id
               FROM fow_artifact_content c JOIN fow_artifact_blobs b
                 ON b.corp=c.corp AND b.team=c.team AND b.sha256=c.sha256
               WHERE c.corp=? AND c.team=? AND c.artifact_id=? AND c.run_id IN (%s)
               ORDER BY c.created_at DESC LIMIT 1""" % ",".join("?" for _ in storage_ids),
            (self.corp, p["team"], artifact_id, *storage_ids),
        ).fetchone()
        if not row:
            raise Problem(404, "artifact not found")
        return {
            "artifactId": artifact_id,
            "runId": row["run_id"],
            "sha256": row["sha256"],
            "size": row["size"],
            "contentType": row["content_type"],
            "contentBase64": base64.b64encode(row["content_blob"]).decode("ascii"),
            "createdAt": row["created_at"],
        }

    def artifact_retention_preview(self, token, team_id):
        p = self.principal(token)
        if team_id != p["teamId"]:
            raise Problem(404, "team not found")
        if not self.can(p, "read"):
            raise Problem(403, "team read permission required")
        quota = self._artifact_quota_bytes()
        used = self.db.execute(
            "SELECT COALESCE(SUM(size),0) FROM fow_artifact_blobs WHERE corp=? AND team=?",
            (self.corp, team_id),
        ).fetchone()[0]
        cutoff = self.clock() - timedelta(seconds=self._artifact_retention_seconds())
        candidates = []
        rows = self.db.execute(
            """SELECT c.artifact_id,c.run_id,c.sha256,c.created_at,b.size
               FROM fow_artifact_content c JOIN fow_artifact_blobs b
                 ON b.corp=c.corp AND b.team=c.team AND b.sha256=c.sha256
               WHERE c.corp=? AND c.team=? ORDER BY c.created_at,c.artifact_id""",
            (self.corp, team_id),
        ).fetchall()
        active_shas = set()
        for row in rows:
            try:
                created = datetime.fromisoformat(row["created_at"])
            except (TypeError, ValueError):
                active_shas.add(row["sha256"])
                continue
            if created <= cutoff:
                candidates.append({
                    "artifactId": row["artifact_id"], "runId": row["run_id"],
                    "sha256": row["sha256"], "size": row["size"], "createdAt": row["created_at"],
                })
            else:
                active_shas.add(row["sha256"])
        for item in candidates:
            item["reclaimable"] = item["sha256"] not in active_shas
        return {
            "previewOnly": True,
            "teamId": team_id,
            "quotaBytes": quota,
            "usedBytes": int(used),
            "remainingBytes": max(0, quota - int(used)),
            "retentionSeconds": self._artifact_retention_seconds(),
            "candidates": candidates,
            "wouldReclaimBytes": sum({item["sha256"]: item["size"] for item in candidates if item["reclaimable"]}.values()),
        }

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
        raw = json.loads(row[0])
        artifact = project_artifact(
            {key: value for key, value in raw.items() if key not in ("content", "path", "localPath")},
            team_id=p["team"], run_id=raw.get("runId"),
        )
        if run_id is not None and artifact.get("runId") != run_id:
            raise Problem(404, "artifact not found")
        if artifact.get("availability") not in ("available", "shared"):
            raise Problem(403, "artifact is local-only")
        return artifact


def make_handler(hub, service=None, *, internal=None):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass  # callbacks include codes

        def handle_request(self):
            self.connection.settimeout(15)
            url = urlsplit(self.path)
            path = url.path
            q = parse_qs(url.query)
            get = self.command == "GET"
            body = None
            is_internal_path = path.startswith("/internal/v1/executions/")
            if internal is not None and internal != is_internal_path:
                raise Problem(404, "not found")
            if get and path == "/health":
                health = service.health() if service else {
                    "ok": True, "mode": "team", "authRequired": True,
                    "dingtalkConfigured": hub.dingtalk_configured(),
                }
                if not service and hub.auth_provider.name != "dingtalk":
                    health.update(authProvider=hub.auth_provider.name, authConfigured=hub.ready())
                return health
            if get and path in ("/live", "/health/live"):
                return service.liveness() if service else {"ok": True, "status": "live"}
            if get and path in ("/ready", "/health/ready"):
                return service.readiness() if service else {"ok": hub.ready(), "status": "ready" if hub.ready() else "not_ready"}
            if get and path == CALLBACK:
                return hub.callback(
                    q.get("state", [""])[0], q.get("authCode", q.get("code", [""]))[0]
                )
            if not get:
                n = int(self.headers.get("Content-Length", "0"))
                internal_path = path.startswith("/internal/v1/executions/")
                if internal_path and n == 0 and not self.headers.get("Transfer-Encoding"):
                    body = {}
                elif (
                    not 0 < n <= 1048576
                    or self.headers.get("Transfer-Encoding")
                    or self.headers.get_content_type() != "application/json"
                ):
                    raise ValueError
                else:
                    body = json.loads(self.rfile.read(n))
                    if not isinstance(body, dict):
                        raise ValueError
                if path == "/api/v1/auth/dingtalk/start":
                    return hub.start()
                if path == "/api/v1/auth/dingtalk/finish":
                    return hub.finish(body)
            if path.startswith("/internal/v1/executions/"):
                parts = path.split("/")
                allocate = len(parts) == 5 and parts[4] == "allocate"
                if allocate:
                    if get:
                        raise Problem(400, "allocator requires POST")
                elif get or not isinstance(body, dict) or body:
                    raise Problem(400, "trusted execution requests require an empty POST body")
                if allocate:
                    action = "allocate"
                elif len(parts) == 6 and parts[5] == "trusted-run-binding":
                    action = "bind"
                elif len(parts) == 7 and parts[5] == "trusted-run-binding" and parts[6] == "revoke":
                    action = "revoke"
                else:
                    raise Problem(404, "not found")
                peer_fingerprint = None
                if isinstance(self.connection, ssl.SSLSocket):
                    peer_certificate = self.connection.getpeercert(binary_form=True)
                    if peer_certificate:
                        peer_fingerprint = hashlib.sha256(peer_certificate).hexdigest()
                service_identity = hub._authorize_internal_execution(
                    self.headers, self.client_address, peer_fingerprint,
                    require_mtls=internal is True,
                )
                if action == "bind":
                    return hub.bind_trusted_execution(service_identity, parts[4])
                if action == "allocate":
                    return hub.allocate_execution_request(service_identity, body)
                return hub.revoke_trusted_execution(service_identity, parts[4])
            auth = self.headers.get("Authorization", "")
            token = auth[7:] if auth.startswith("Bearer ") else ""
            with hub.changed:
                principal = hub.principal(token)
                if get and path == "/api/v1/session":
                    return principal
                if get and path == "/api/v1/skypilot/dashboard":
                    if not hub.can(principal, "execute"):
                        raise Problem(403, "当前成员没有 SkyPilot 入口权限")
                    requested_team = q.get("teamId", [principal["teamId"]])[0]
                    if requested_team != principal["teamId"]:
                        raise Problem(403, "team binding does not match the session")
                    return skypilot_dashboard_config(hub.cfg, principal)
                if not get and path == "/api/v1/auth/logout":
                    hub.logout(token)
                    hub.changed.notify_all()
                    return {"ok": True}
            if path == "/api/v2/projects":
                return hub.list_projects(token) if get else hub.create_project(token, body)
            if path.startswith("/api/v2/projects/"):
                parts = path.split("/")
                if len(parts) == 6 and parts[5] == "overview" and get:
                    return hub.project_overview(token, parts[4])
                if len(parts) == 5:
                    project_id = parts[4]
                    return hub.get_project(token, project_id) if get else hub.update_project(token, project_id, body)
                if len(parts) == 6 and parts[5] == "tasks":
                    project_id = parts[4]
                    return hub.list_tasks(token, project_id) if get else hub.create_task(token, project_id, body)
            if path == "/api/v2/tasks" and get:
                return hub.list_tasks(token, project_id=q.get("projectId", [None])[0] or None)
            if path.startswith("/api/v2/tasks/"):
                parts = path.split("/")
                if len(parts) == 5:
                    task_id = parts[4]
                    return hub.get_task(token, task_id) if get else hub.update_task(token, task_id, body)
            if path == "/api/v2/migrations/pending" and get:
                return hub.list_migration_pending(
                    token,
                    cursor=q.get("cursor", [None])[0],
                    limit=q.get("limit", ["50"])[0],
                )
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
            if path == "/api/v2/teams" and get:
                return hub.teams(token)
            if path.startswith("/api/v2/teams/"):
                parts = path.split("/")
                if len(parts) == 5 and get:
                    return hub.teams(token, parts[4])
                if len(parts) == 7 and parts[5] == "artifacts" and parts[6] == "retention-preview" and get:
                    return hub.artifact_retention_preview(token, parts[4])
                if len(parts) == 7 and parts[5] == "cognitive" and parts[6] == "reviews" and not get:
                    return hub.create_cognitive_review(token, parts[4], body)
                if len(parts) == 7 and parts[5] == "cognitive" and parts[6] == "reviews" and get:
                    return hub.list_cognitive_reviews(token, parts[4])
                if len(parts) == 8 and parts[5] == "cognitive" and parts[6] == "reviews" and get:
                    return hub.get_cognitive_review(token, parts[4], parts[7])
                if len(parts) == 9 and parts[5] == "cognitive" and parts[6] == "reviews" and not get:
                    if parts[8] == "approve":
                        return hub.approve_cognitive_review(token, parts[4], parts[7])
                    if parts[8] == "revoke":
                        return hub.revoke_cognitive_review(token, parts[4], parts[7])
                if len(parts) == 7 and parts[5] == "cognitive" and parts[6] == "snapshots":
                    return hub.cognitive_snapshots(token, parts[4]) if get else hub.publish_cognitive_snapshot(token, parts[4], body)
                if len(parts) == 8 and parts[5] == "cognitive" and parts[6] == "snapshots" and parts[7] == "latest" and get:
                    return hub.latest_cognitive_snapshot(token, parts[4], q.get("botId", [""])[0], q.get("botVersion", ["0"])[0])
                if len(parts) == 8 and parts[5] == "cognitive" and parts[6] == "snapshots" and parts[7] == "revoke" and not get:
                    return hub.revoke_cognitive_snapshot(token, parts[4], body.get("snapshotId", ""))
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
            if path.startswith("/api/v2/runs/") and "/roundtable" in path:
                parts = path.split("/")
                run_id = parts[4]
                if len(parts) == 6 and parts[5] == "roundtable" and get:
                    return hub.roundtable(token, run_id, int(q.get("after", ["0"])[0]), int(q.get("limit", ["100"])[0]))
                if len(parts) == 7 and parts[5] == "roundtable" and parts[6] == "invite" and not get:
                    return hub.invite_roundtable(token, run_id, body)
            if get and path == "/api/v2/runs/compare":
                ids = [item for raw in q.get("ids", []) for item in raw.split(",") if item]
                return hub.compare_runs(token, ids)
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
            if get and path.startswith("/api/v2/runs/") and path.endswith("/artifacts"):
                return hub.artifact_indexes(token, path.split("/")[4])
            if path.startswith("/api/v2/runs/") and "/artifacts/" in path:
                parts = path.split("/")
                if len(parts) == 8 and parts[5] == "artifacts" and parts[7] == "content":
                    if get:
                        return hub.get_artifact_content(token, parts[4], parts[6])
                    return hub.put_artifact_content(token, parts[4], parts[6], body)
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
        if getattr(self, "context", None) is not None:
            sock = self.context.wrap_socket(sock, server_side=True, do_handshake_on_connect=False)
        return sock, addr


class FowServer:
    """Lifecycle wrapper around the existing Hub, TeamServer and Handler."""

    def __init__(self, cfg, members=None, *, db_path=None, tls=None, logger=None):
        self.cfg = dict(cfg or {})
        self.host = str(self.cfg.get("FOW_SERVER_HOST", "127.0.0.1"))
        self.port = int(self.cfg.get("FOW_SERVER_PORT", 8080))
        if self.host not in {"127.0.0.1", "::1", "localhost"} and not _enabled(self.cfg.get("FOW_SERVER_ALLOW_PUBLIC")):
            raise ValueError("public server binding requires FOW_SERVER_ALLOW_PUBLIC=true")
        self.logger = logger or logging.getLogger("fow.server")
        self.db_path = Path(db_path or ROOT / "data" / "team.sqlite3")
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.hub = Hub(self.db_path, self.cfg, members or {})
        self.server = None
        self.internal_server = None
        self._internal_thread = None
        self._started = False
        self._serving = False
        self._tls = _enabled(self.cfg.get("FOW_SERVER_TLS")) if tls is None else bool(tls)
        self._internal_enabled = _enabled(self.cfg.get("FOW_TRUSTED_EXECUTION_INTERNAL_ENABLED"))
        self.internal_host = str(self.cfg.get("FOW_TRUSTED_EXECUTION_HOST", "127.0.0.1"))
        self.internal_port = int(self.cfg.get("FOW_TRUSTED_EXECUTION_PORT", 0))
        if self._internal_enabled:
            if self.internal_host not in {"127.0.0.1", "::1", "localhost"}:
                raise ValueError("trusted execution internal listener must use loopback")
            for name in ("FOW_TRUSTED_EXECUTION_CERT", "FOW_TRUSTED_EXECUTION_KEY", "FOW_TRUSTED_EXECUTION_CLIENT_CA"):
                if not self.cfg.get(name):
                    raise ValueError(f"trusted execution internal listener requires {name}")

    def health(self):
        health = {
            "ok": self._started,
            "status": "running" if self._started else "stopped",
            "mode": "team",
            "authRequired": True,
            "dingtalkConfigured": self.hub.dingtalk_configured(),
            "bound": self.endpoint if self._started else None,
        }
        if self.hub.auth_provider.name != "dingtalk":
            health.update(authProvider=self.hub.auth_provider.name, authConfigured=self.hub.ready())
        return health

    def liveness(self):
        return {"ok": not self.hub._closed, "status": "live" if not self.hub._closed else "closed"}

    def readiness(self):
        ready = self._started and not self.hub._closed
        return {"ok": ready, "status": "ready" if ready else "not_ready"}

    @property
    def endpoint(self):
        if not self.server:
            return None
        host, port = self.server.server_address[:2]
        return f"{host}:{port}"

    @property
    def internal_endpoint(self):
        if not self.internal_server:
            return None
        host, port = self.internal_server.server_address[:2]
        return f"{host}:{port}"

    def start(self):
        if self._started:
            return self
        try:
            self.server = TeamServer((self.host, self.port), make_handler(self.hub, self, internal=False))
            if self._tls:
                context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                cert = Path(self.cfg.get("FOW_SERVER_CERT", CONFIG / "tls.crt"))
                key_file = Path(self.cfg.get("FOW_SERVER_KEY", CONFIG / "tls.key"))
                context.load_cert_chain(cert, key_file)
                self.server.context = context
            if self._internal_enabled:
                self.internal_server = TeamServer(
                    (self.internal_host, self.internal_port), make_handler(self.hub, self, internal=True)
                )
                context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                context.load_cert_chain(
                    self.cfg["FOW_TRUSTED_EXECUTION_CERT"], self.cfg["FOW_TRUSTED_EXECUTION_KEY"]
                )
                context.verify_mode = ssl.CERT_REQUIRED
                context.load_verify_locations(cafile=self.cfg["FOW_TRUSTED_EXECUTION_CLIENT_CA"])
                self.internal_server.context = context
            self.hub.start_background()
            self._started = True
        except Exception:
            if self.internal_server:
                self.internal_server.server_close()
                self.internal_server = None
            if self.server:
                self.server.server_close()
                self.server = None
            self.hub.stop_background()
            raise
        self.logger.info("FOW server ready at %s", self.endpoint)
        return self

    def serve_forever(self):
        self.start()
        self._serving = True
        try:
            if self.internal_server:
                self._internal_thread = threading.Thread(
                    target=self.internal_server.serve_forever, daemon=True
                )
                self._internal_thread.start()
            self.server.serve_forever()
        finally:
            self._serving = False

    def stop(self):
        if self.server and self._serving:
            self.server.shutdown()
        if self.internal_server and self._internal_thread is not None:
            self.internal_server.shutdown()
            if self._internal_thread is not threading.current_thread():
                self._internal_thread.join(timeout=2)
            self._internal_thread = None
        self.hub.stop_background()
        self._started = False

    def close(self):
        self.stop()
        if self.server:
            self.server.server_close()
            self.server = None
        if self.internal_server:
            self.internal_server.server_close()
            self.internal_server = None
        self.hub.close()

    def __enter__(self):
        return self.start()

    def __exit__(self, exc_type, exc, tb):
        self.close()


def main():
    os.umask(0o077)
    cfg = load_config()
    members = CONFIG / "members.json"
    service = FowServer(
        cfg,
        json.loads(members.read_text(encoding="utf-8-sig")) if members.exists() else {},
    )
    try:
        (ROOT / "data").mkdir(exist_ok=True)
        (ROOT / "data" / "server.pid").write_text(str(os.getpid()))
        print(f"FOW team API ready ({'TLS, ' if service._tls else ''}authentication required) at {service.host}:{service.port}", flush=True)
        service.serve_forever()
    finally:
        service.close()


if __name__ == "__main__":
    main()
