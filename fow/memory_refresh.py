"""Injected, idempotent scheduling and local trusted execution for Bot memory refreshes.

Provides:
- Timezone-aware daily due calculation, same-day restart catch-up, concurrent
  claim with 300s lease recovery, cross-restart/cross-version deduplication,
  and failure retry via :class:`MemoryRefreshScheduler`.
- Thread-safe :class:`SQLiteRefreshLedger` using short-lived WAL connections
  (with busy_timeout) when given a file path, plus backwards-compatible support
  for an injected ``sqlite3.Connection``.
- Strict approved-only local refresh service (:class:`LocalApprovedMemoryRefreshService`)
  that reads only explicitly approved, non-revoked, same-scope, bot-associated
  local learning/memory entries, isolates persistence by ``scope + bot_id + memory_ref``,
  rejects path traversal, re-verifies write permissions before writing, and never
  reports ``succeeded`` or updates ``last_refreshed_at`` on empty/unapproved/failed runs.
- Clean local runtime factory (:func:`create_local_memory_refresh_runtime`) and
  Hub-exclusion predicate (:func:`is_local_refresh_bot`).
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
import uuid
from collections.abc import Callable, Iterable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import unquote
from zoneinfo import ZoneInfo

from .domain import BotDefinition, canonical_json, digest_json

__all__ = [
    "DEFAULT_LEASE_SECONDS",
    "DEFAULT_TICK_INTERVAL_SECONDS",
    "InMemoryRefreshLedger",
    "LocalApprovedMemoryRefreshService",
    "LocalMemoryRefreshRuntime",
    "MEMORY_REFRESH_STATUSES",
    "MemoryRefreshCancelledError",
    "MemoryRefreshExecution",
    "MemoryRefreshReceipt",
    "MemoryRefreshRequest",
    "MemoryRefreshResult",
    "MemoryRefreshScheduler",
    "RefreshLedger",
    "SQLiteRefreshLedger",
    "compute_next_refresh_at",
    "create_local_memory_refresh_runtime",
    "is_local_refresh_bot",
    "normalize_memory_ref_key",
]


class MemoryRefreshCancelledError(RuntimeError):
    """Raised inside a write transaction when shutdown cancellation aborts commit."""

DEFAULT_LEASE_SECONDS = 300
DEFAULT_TICK_INTERVAL_SECONDS = 30.0
MEMORY_REFRESH_STATUSES = (
    "disabled",
    "scheduled",
    "running",
    "succeeded",
    "failed",
    "unavailable",
)

_NON_LOCAL_SOURCES = frozenset({"hub", "remote", "server", "team", "team_hub", "synced"})
_SAFE_SCOPE_OR_ID = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}\Z")
_SAFE_LOGICAL_REF = re.compile(r"^(?:(?:memory|work)://|(?:builtin|asset):)?[a-zA-Z0-9][a-zA-Z0-9._:/-]{0,255}\Z")
_WINDOWS_DRIVE = re.compile(r"^[a-zA-Z]:[/\\]")


def _ensure_aware(dt: datetime) -> datetime:
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError("clock must return an aware datetime")
    return dt


def _parse_iso_aware(value: str | None) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _get_field(obj: BotDefinition | Mapping[str, Any], *names: str, default: Any = None) -> Any:
    if isinstance(obj, Mapping):
        for name in names:
            if name in obj and obj[name] is not None:
                return obj[name]
        return default
    for name in names:
        if hasattr(obj, name):
            val = getattr(obj, name)
            if val is not None:
                return val
    return default


def is_local_refresh_bot(
    bot: BotDefinition | Mapping[str, Any] | None,
    *,
    local_team_id: str | None = None,
) -> bool:
    """Return True iff *bot* is eligible for local memory refresh scheduling.

    Strictly excludes Hub/team-managed bots so the local background scheduler
    never duplicates refreshes owned by ``server/fow_server.py``.
    """
    if bot is None:
        return False
    bot_id = _get_field(bot, "bot_id", "botId")
    if not isinstance(bot_id, str) or not bot_id.strip():
        return False

    if isinstance(bot, BotDefinition):
        authority = bot.execution_policy.get("authority") or bot.constraints.get("authority")
        if isinstance(authority, str) and authority.strip().lower() != "local":
            return False
        if bot.constraints.get("hub_managed") or bot.execution_policy.get("hub_managed"):
            return False
        memory_ref = bot.memory_ref or ""
        if memory_ref.startswith(("hub://", "remote://", "team-hub://")):
            return False
        return True

    if not isinstance(bot, Mapping):
        return False

    source = str(bot.get("source") or "").strip().lower()
    if source in _NON_LOCAL_SOURCES:
        return False

    for flag in (
        "hub_managed",
        "hubManaged",
        "managed_by_hub",
        "managedByHub",
        "remote",
        "is_remote",
        "isRemote",
        "is_team_bot",
        "isTeamBot",
        "synced_from_hub",
        "syncedFromHub",
    ):
        if bot.get(flag):
            return False

    for corp_field in ("corp", "corp_id", "corpId"):
        val = bot.get(corp_field)
        if isinstance(val, str) and val.strip():
            return False

    authority = bot.get("authority") or bot.get("refresh_authority") or bot.get("refreshAuthority")
    if isinstance(authority, str) and authority.strip() and authority.strip().lower() != "local":
        return False

    if local_team_id is not None:
        bot_team = bot.get("team_id") or bot.get("teamId") or bot.get("team")
        if isinstance(bot_team, str) and bot_team.strip() and bot_team.strip() != local_team_id:
            return False

    memory_ref = str(bot.get("memory_ref") or bot.get("memoryRef") or "").strip()
    if memory_ref.startswith(("hub://", "remote://", "team-hub://")):
        return False

    return True


def normalize_memory_ref_key(scope: str, bot_id: str, memory_ref: str | None) -> tuple[str, str]:
    """Validate and build an isolated ``(storage_key, normalized_ref)`` pair.

    Strictly rejects path traversal (``..``, encoded ``%2e%2e``), backslashes,
    null bytes, ``file://`` URIs, and absolute filesystem paths.
    """
    if not isinstance(scope, str) or not _SAFE_SCOPE_OR_ID.fullmatch(scope):
        raise ValueError("invalid scope for memory refresh isolation")
    if not isinstance(bot_id, str) or not _SAFE_SCOPE_OR_ID.fullmatch(bot_id):
        raise ValueError("invalid bot_id for memory refresh isolation")

    if memory_ref is None or (isinstance(memory_ref, str) and not memory_ref.strip()):
        normalized = f"memory://{scope}/bots/{bot_id}"
        return f"scope:{scope}|bot:{bot_id}|ref:{normalized}", normalized

    if not isinstance(memory_ref, str):
        raise ValueError("memory_ref must be a string or null")

    raw = memory_ref.strip()
    decoded = unquote(raw)
    if (
        len(raw) > 256
        or "\x00" in raw
        or "\x00" in decoded
        or "\n" in raw
        or "\r" in raw
        or "\\" in raw
        or "\\" in decoded
        or raw.startswith("/")
        or decoded.startswith("/")
        or raw.startswith("//")
        or decoded.startswith("//")
        or _WINDOWS_DRIVE.match(raw)
        or _WINDOWS_DRIVE.match(decoded)
        or raw.lower().startswith("file:")
        or decoded.lower().startswith("file:")
    ):
        raise ValueError("invalid memory_ref: path traversal or unsafe path is forbidden")

    # Check every path segment after removing optional logical scheme.
    body = re.sub(r"^(?:(?:memory|work)://|(?:builtin|asset):)", "", decoded)
    raw_body = re.sub(r"^(?:(?:memory|work)://|(?:builtin|asset):)", "", raw)
    for candidate_body in (body, raw_body):
        segments = [seg for seg in candidate_body.split("/") if seg != ""]
        if any(seg in (".", "..") or ".." in seg for seg in segments):
            raise ValueError("invalid memory_ref: path traversal is forbidden")

    if not _SAFE_LOGICAL_REF.fullmatch(raw):
        raise ValueError("invalid memory_ref: unsupported characters or scheme")

    return f"scope:{scope}|bot:{bot_id}|ref:{raw}", raw


def compute_next_refresh_at(
    memory_refresh_time: str | None,
    memory_refresh_timezone: str | None,
    *,
    now: datetime | None = None,
    already_succeeded_today: bool = False,
) -> str | None:
    """Compute the next scheduled daily refresh ISO8601 timestamp in bot's IANA timezone."""
    if not memory_refresh_time or not memory_refresh_timezone:
        return None
    current = _ensure_aware(now or datetime.now(timezone.utc))
    zone = ZoneInfo(memory_refresh_timezone)
    local = current.astimezone(zone)
    hour, minute = (int(part) for part in memory_refresh_time.split(":"))
    today_due = datetime(local.year, local.month, local.day, hour, minute, tzinfo=zone)
    if already_succeeded_today:
        tomorrow = local.date() + timedelta(days=1)
        return datetime(tomorrow.year, tomorrow.month, tomorrow.day, hour, minute, tzinfo=zone).isoformat()
    return today_due.isoformat()


def _bot_to_definition(bot: BotDefinition | Mapping[str, Any]) -> BotDefinition:
    if isinstance(bot, BotDefinition):
        return bot
    if not isinstance(bot, Mapping):
        raise TypeError("bot must be a BotDefinition or mapping")
    data = dict(bot)
    # Normalize local dict shape (e.g. from FowApi._list_bots) into BotDefinition
    mode = data.get("execution_mode") or data.get("executionMode") or "agent"
    if mode == "agent":
        rt = data.get("runtime") if isinstance(data.get("runtime"), Mapping) else {}
        if not data.get("agent"):
            data["agent"] = rt.get("agent") or "codex"
        data["code_entrypoint"] = None
        data["codeEntrypoint"] = None
    else:
        data["agent"] = None
        data["runtime"] = {}
        data.pop("agentSource", None)
        data.pop("agent_source", None)
        data.pop("model", None)
        data.pop("reasoningEffort", None)
        data.pop("reasoning_effort", None)
        if not (data.get("code_entrypoint") or data.get("codeEntrypoint")):
            data["code_entrypoint"] = f"local:{data.get('bot_id') or data.get('botId')}"
    if not data.get("avatar") and not data.get("avatar_id") and not data.get("avatarId"):
        data["avatar"] = "avatar-01"
    return BotDefinition.from_dict(data)


@dataclass(frozen=True)
class MemoryRefreshRequest:
    """Input supplied to an injected refresh service."""

    bot: BotDefinition
    scheduled_for: datetime
    local_date: str
    refresh_key: str
    trigger: str = "scheduled"
    actor: str | None = None
    requested_at: datetime | None = None
    cancel_event: threading.Event | None = None
    commit_lock: threading.Lock | None = None

    def is_cancelled(self) -> bool:
        return bool(self.cancel_event is not None and self.cancel_event.is_set())


@dataclass(frozen=True)
class MemoryRefreshExecution:
    """A service receipt; ``refreshed`` is true only after the write succeeds."""

    refreshed: bool
    approved_only: bool
    details: Mapping[str, Any] = field(default_factory=dict)
    entry_count: int | None = None
    refreshed_at: str | None = None
    error: str | None = None
    committed_before_cancel: bool = False

    @classmethod
    def from_value(
        cls, value: "MemoryRefreshExecution | Mapping[str, Any]"
    ) -> "MemoryRefreshExecution":
        if isinstance(value, cls):
            return value
        if not isinstance(value, Mapping):
            raise TypeError("refresh service must return MemoryRefreshExecution or a mapping")
        refreshed = value.get("refreshed")
        approved_only = value.get("approved_only", value.get("approvedOnly"))
        if type(refreshed) is not bool or type(approved_only) is not bool:
            raise ValueError("refresh service must report boolean refreshed and approved_only")
        details = dict(value.get("details") or {})
        raw_count = value.get(
            "entry_count",
            value.get("entryCount", details.get("entry_count", details.get("count"))),
        )
        entry_count = raw_count if type(raw_count) is int and raw_count >= 0 else None
        refreshed_at = value.get("refreshed_at", value.get("refreshedAt"))
        error = value.get("error", details.get("error", details.get("reason")))
        return cls(
            refreshed=refreshed,
            approved_only=approved_only,
            details=details,
            entry_count=entry_count,
            refreshed_at=str(refreshed_at) if refreshed_at else None,
            error=str(error) if error else None,
        )


@dataclass(frozen=True)
class MemoryRefreshReceipt:
    """Unified ISO8601 receipt projected onto Bot list/activity/manual APIs."""

    bot_id: str
    scope: str
    memory_refresh_enabled_runtime: bool
    memory_refresh_status: str
    last_refreshed_at: str | None = None
    next_refresh_at: str | None = None
    last_refresh_error: str | None = None
    last_refresh_entry_count: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "memory_refresh_enabled_runtime": self.memory_refresh_enabled_runtime,
            "memory_refresh_status": self.memory_refresh_status,
            "last_refreshed_at": self.last_refreshed_at,
            "next_refresh_at": self.next_refresh_at,
            "last_refresh_error": self.last_refresh_error,
            "last_refresh_entry_count": self.last_refresh_entry_count,
        }


@dataclass(frozen=True)
class MemoryRefreshResult:
    """Scheduler outcome, separate from the Bot's saved configuration."""

    status: str
    bot_id: str
    version: int
    local_date: str | None = None
    scheduled_for: str | None = None
    execution: MemoryRefreshExecution | None = None
    reason: str | None = None
    refresh_key: str | None = None
    receipt: MemoryRefreshReceipt | None = None


class RefreshLedger(Protocol):
    """Durable claim/receipt interface used to prevent duplicate daily runs."""

    def claim(
        self, key: str, scheduled_for: datetime, now: datetime | None = None
    ) -> bool: ...

    def finish(self, key: str, status: str, details: Mapping[str, Any] = ()) -> None: ...


class InMemoryRefreshLedger:
    """Small deterministic ledger for tests and single-process development."""

    def __init__(self, *, lease_seconds: int = DEFAULT_LEASE_SECONDS) -> None:
        self._lease_seconds = lease_seconds
        self._rows: dict[str, dict[str, Any]] = {}
        self._states: dict[tuple[str, str], dict[str, Any]] = {}
        self._lock = threading.Lock()

    def claim(
        self,
        key: str,
        scheduled_for: datetime,
        now: datetime | None = None,
        *,
        scope: str | None = None,
        bot_id: str | None = None,
        trigger: str = "scheduled",
    ) -> bool:
        current_dt = _ensure_aware(now or datetime.now(timezone.utc))
        current = current_dt.timestamp()
        with self._lock:
            row = self._rows.get(key)
            if row and row["status"] == "succeeded":
                return False
            if row and row["status"] == "running" and current - row["claimed_ts"] < self._lease_seconds:
                return False
            self._rows[key] = {
                "refresh_key": key,
                "status": "running",
                "scheduled_for": scheduled_for.isoformat(),
                "claimed_at": current_dt.isoformat(),
                "claimed_ts": current,
                "scope": scope,
                "bot_id": bot_id,
                "trigger": trigger,
                "finished_at": None,
                "entry_count": None,
                "error": None,
                "details": {},
            }
            if scope and bot_id:
                prev = self._states.get((scope, bot_id), {})
                self._states[(scope, bot_id)] = {
                    "scope": scope,
                    "bot_id": bot_id,
                    "last_refreshed_at": prev.get("last_refreshed_at"),
                    "last_refresh_status": "running",
                    "last_refresh_error": prev.get("last_refresh_error"),
                    "last_refresh_entry_count": prev.get("last_refresh_entry_count"),
                    "last_refresh_key": key,
                    "last_succeeded_local_date": prev.get("last_succeeded_local_date"),
                    "updated_at": current_dt.isoformat(),
                }
            return True

    def finish(
        self,
        key: str,
        status: str,
        details: Mapping[str, Any] = (),
        *,
        finished_at: datetime | None = None,
        scope: str | None = None,
        bot_id: str | None = None,
        trigger: str = "scheduled",
        entry_count: int | None = None,
        error: str | None = None,
        local_date: str | None = None,
    ) -> None:
        done_dt = _ensure_aware(finished_at or datetime.now(timezone.utc))
        done_iso = done_dt.isoformat()
        details_dict = dict(details)
        with self._lock:
            row = self._rows.setdefault(key, {"refresh_key": key})
            row.update(
                status=status,
                claimed_ts=time.time(),
                finished_at=done_iso,
                entry_count=entry_count,
                error=error,
                details=details_dict,
            )
            eff_scope = scope or row.get("scope")
            eff_bot = bot_id or row.get("bot_id")
            eff_trigger = trigger or row.get("trigger") or "scheduled"
            if eff_scope and eff_bot:
                prev = self._states.get((eff_scope, eff_bot), {})
                if status == "succeeded":
                    self._states[(eff_scope, eff_bot)] = {
                        "scope": eff_scope,
                        "bot_id": eff_bot,
                        "last_refreshed_at": done_iso,
                        "last_refresh_status": "succeeded",
                        "last_refresh_error": None,
                        "last_refresh_entry_count": entry_count,
                        "last_refresh_key": key,
                        "last_succeeded_local_date": (
                            local_date
                            if eff_trigger == "scheduled" and local_date
                            else prev.get("last_succeeded_local_date")
                        ),
                        "updated_at": done_iso,
                    }
                else:
                    err_text = error or details_dict.get("error") or details_dict.get("reason")
                    prev_count = prev.get("last_refresh_entry_count")
                    keep_count = prev_count if prev.get("last_refreshed_at") else entry_count
                    self._states[(eff_scope, eff_bot)] = {
                        "scope": eff_scope,
                        "bot_id": eff_bot,
                        "last_refreshed_at": prev.get("last_refreshed_at"),
                        "last_refresh_status": "failed",
                        "last_refresh_error": str(err_text) if err_text else "refresh failed",
                        "last_refresh_entry_count": keep_count,
                        "last_refresh_key": key,
                        "last_succeeded_local_date": prev.get("last_succeeded_local_date"),
                        "updated_at": done_iso,
                    }

    def get_state(self, scope: str, bot_id: str) -> dict[str, Any] | None:
        with self._lock:
            state = self._states.get((scope, bot_id))
            return dict(state) if state else None

    def has_succeeded(self, key: str) -> bool:
        with self._lock:
            row = self._rows.get(key)
            return bool(row and row.get("status") == "succeeded")

    def is_running(self, key: str, now: datetime | None = None) -> bool:
        current = _ensure_aware(now or datetime.now(timezone.utc)).timestamp()
        with self._lock:
            row = self._rows.get(key)
            return bool(
                row
                and row.get("status") == "running"
                and (current - float(row.get("claimed_ts", 0))) < self._lease_seconds
            )

    def get_run(self, key: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._rows.get(key)
            return dict(row) if row else None


class _SQLiteAccess:
    """Thread-safe SQLite access helper.

    When backed by a file path, opens a fresh short-lived connection per
    operation with WAL + busy_timeout so no ``sqlite3.Connection`` is ever
    shared across threads. When backed by an injected connection (e.g.
    ``:memory:`` tests), serializes access with an ``RLock``.
    """

    def __init__(
        self,
        db_or_connection: sqlite3.Connection | str | Path,
        *,
        busy_timeout_ms: int = 5000,
        lock: threading.RLock | None = None,
    ) -> None:
        self._busy_timeout_ms = int(busy_timeout_ms)
        self._lock = lock or threading.RLock()
        if isinstance(db_or_connection, sqlite3.Connection):
            self._connection: sqlite3.Connection | None = db_or_connection
            self._db_path: Path | None = None
        else:
            raw = str(db_or_connection)
            if raw == ":memory:":
                conn = sqlite3.connect(":memory:", check_same_thread=False)
                conn.row_factory = sqlite3.Row
                self._connection = conn
                self._db_path = None
            else:
                self._db_path = Path(raw)
                self._db_path.parent.mkdir(parents=True, exist_ok=True)
                self._connection = None

    @property
    def uses_short_connections(self) -> bool:
        return self._db_path is not None

    @contextmanager
    def connect(self, *, write: bool = False, auto_commit: bool = True):
        if self._db_path is not None:
            conn = sqlite3.connect(
                str(self._db_path),
                timeout=self._busy_timeout_ms / 1000.0,
                isolation_level=None,
            )
            conn.row_factory = sqlite3.Row
            try:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute(f"PRAGMA busy_timeout={self._busy_timeout_ms}")
                conn.execute("PRAGMA synchronous=NORMAL")
                if write:
                    conn.execute("BEGIN IMMEDIATE")
                try:
                    yield conn
                    if write and conn.in_transaction:
                        if auto_commit:
                            conn.execute("COMMIT")
                        else:
                            conn.execute("ROLLBACK")
                except Exception:
                    if write and conn.in_transaction:
                        conn.execute("ROLLBACK")
                    raise
            finally:
                conn.close()
        else:
            assert self._connection is not None
            with self._lock:
                conn = self._connection
                prev_factory = conn.row_factory
                conn.row_factory = sqlite3.Row
                owns_tx = write and not conn.in_transaction
                try:
                    if owns_tx:
                        conn.execute("BEGIN IMMEDIATE")
                    yield conn
                    if owns_tx and conn.in_transaction:
                        if auto_commit:
                            conn.commit()
                        else:
                            conn.rollback()
                except Exception:
                    if owns_tx and conn.in_transaction:
                        conn.rollback()
                    raise
                finally:
                    conn.row_factory = prev_factory


class SQLiteRefreshLedger:
    """Persistent thread-safe ledger for daily & manual Bot memory refresh receipts.

    Accepts either a file path (preferred; opens short-lived WAL connections per
    operation with ``busy_timeout`` and never shares a Connection across threads)
    or an existing ``sqlite3.Connection`` (for backwards compatibility).
    """

    def __init__(
        self,
        db_or_connection: sqlite3.Connection | str | Path,
        *,
        lease_seconds: int = DEFAULT_LEASE_SECONDS,
        busy_timeout_ms: int = 5000,
        lock: threading.RLock | None = None,
    ) -> None:
        self._lease_seconds = int(lease_seconds)
        self._access = _SQLiteAccess(
            db_or_connection, busy_timeout_ms=busy_timeout_ms, lock=lock
        )
        self._init_schema()

    @property
    def uses_short_connections(self) -> bool:
        return self._access.uses_short_connections

    def _init_schema(self) -> None:
        with self._access.connect(write=True) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS bot_memory_refresh_runs (
                    refresh_key TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    scheduled_for TEXT NOT NULL,
                    claimed_at TEXT NOT NULL,
                    finished_at TEXT,
                    scope TEXT,
                    bot_id TEXT,
                    trigger TEXT NOT NULL DEFAULT 'scheduled',
                    entry_count INTEGER,
                    error TEXT,
                    details_json TEXT NOT NULL DEFAULT '{}'
                )
                """
            )
            columns = {
                row[1] for row in conn.execute("PRAGMA table_info(bot_memory_refresh_runs)")
            }
            migrations = {
                "claimed_at": "TEXT NOT NULL DEFAULT ''",
                "finished_at": "TEXT",
                "scope": "TEXT",
                "bot_id": "TEXT",
                "trigger": "TEXT NOT NULL DEFAULT 'scheduled'",
                "entry_count": "INTEGER",
                "error": "TEXT",
            }
            for col_name, col_def in migrations.items():
                if col_name not in columns:
                    conn.execute(
                        f"ALTER TABLE bot_memory_refresh_runs ADD COLUMN {col_name} {col_def}"
                    )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS bot_memory_refresh_state (
                    scope TEXT NOT NULL,
                    bot_id TEXT NOT NULL,
                    last_refreshed_at TEXT,
                    last_refresh_status TEXT NOT NULL,
                    last_refresh_error TEXT,
                    last_refresh_entry_count INTEGER,
                    last_refresh_key TEXT,
                    last_succeeded_local_date TEXT,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (scope, bot_id)
                )
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_refresh_runs_scope_bot
                ON bot_memory_refresh_runs(scope, bot_id, claimed_at DESC)
                """
            )

    def claim(
        self,
        key: str,
        scheduled_for: datetime,
        now: datetime | None = None,
        *,
        scope: str | None = None,
        bot_id: str | None = None,
        trigger: str = "scheduled",
    ) -> bool:
        current = _ensure_aware(now or datetime.now(timezone.utc))
        with self._access.connect(write=True) as conn:
            row = conn.execute(
                "SELECT status, claimed_at FROM bot_memory_refresh_runs WHERE refresh_key=?",
                (key,),
            ).fetchone()
            if row and row["status"] == "succeeded":
                return False
            if row and row["status"] == "running" and row["claimed_at"]:
                claimed_at = _parse_iso_aware(row["claimed_at"])
                if claimed_at and (current - claimed_at).total_seconds() < self._lease_seconds:
                    return False
            if row:
                conn.execute(
                    """
                    UPDATE bot_memory_refresh_runs
                    SET status='running', scheduled_for=?, claimed_at=?, finished_at=NULL,
                        scope=COALESCE(?, scope), bot_id=COALESCE(?, bot_id),
                        trigger=?, error=NULL
                    WHERE refresh_key=?
                    """,
                    (
                        scheduled_for.isoformat(),
                        current.isoformat(),
                        scope,
                        bot_id,
                        trigger,
                        key,
                    ),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO bot_memory_refresh_runs(
                        refresh_key, status, scheduled_for, claimed_at, scope, bot_id, trigger
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        key,
                        "running",
                        scheduled_for.isoformat(),
                        current.isoformat(),
                        scope,
                        bot_id,
                        trigger,
                    ),
                )
            if scope and bot_id:
                existing_state = conn.execute(
                    "SELECT * FROM bot_memory_refresh_state WHERE scope=? AND bot_id=?",
                    (scope, bot_id),
                ).fetchone()
                if existing_state:
                    conn.execute(
                        """
                        UPDATE bot_memory_refresh_state
                        SET last_refresh_status='running', last_refresh_key=?, updated_at=?
                        WHERE scope=? AND bot_id=?
                        """,
                        (key, current.isoformat(), scope, bot_id),
                    )
                else:
                    conn.execute(
                        """
                        INSERT INTO bot_memory_refresh_state(
                            scope, bot_id, last_refreshed_at, last_refresh_status,
                            last_refresh_error, last_refresh_entry_count, last_refresh_key,
                            last_succeeded_local_date, updated_at
                        ) VALUES (?, ?, NULL, 'running', NULL, NULL, ?, NULL, ?)
                        """,
                        (scope, bot_id, key, current.isoformat()),
                    )
            return True

    def finish(
        self,
        key: str,
        status: str,
        details: Mapping[str, Any] = (),
        *,
        finished_at: datetime | None = None,
        scope: str | None = None,
        bot_id: str | None = None,
        trigger: str = "scheduled",
        entry_count: int | None = None,
        error: str | None = None,
        local_date: str | None = None,
    ) -> None:
        done = _ensure_aware(finished_at or datetime.now(timezone.utc)).isoformat()
        details_dict = dict(details)
        err_text = error or details_dict.get("error") or details_dict.get("reason")
        err_str = str(err_text) if err_text and status != "succeeded" else None

        with self._access.connect(write=True) as conn:
            row = conn.execute(
                "SELECT scope, bot_id, trigger FROM bot_memory_refresh_runs WHERE refresh_key=?",
                (key,),
            ).fetchone()
            eff_scope = scope or (row["scope"] if row else None)
            eff_bot = bot_id or (row["bot_id"] if row else None)
            eff_trigger = trigger or (row["trigger"] if row else "scheduled")

            conn.execute(
                """
                UPDATE bot_memory_refresh_runs
                SET status=?, finished_at=?, entry_count=?, error=?, details_json=?
                WHERE refresh_key=?
                """,
                (
                    status,
                    done,
                    entry_count,
                    err_str,
                    json.dumps(details_dict, sort_keys=True, ensure_ascii=False),
                    key,
                ),
            )
            if eff_scope and eff_bot:
                prev = conn.execute(
                    "SELECT * FROM bot_memory_refresh_state WHERE scope=? AND bot_id=?",
                    (eff_scope, eff_bot),
                ).fetchone()
                if status == "succeeded":
                    next_local_date = (
                        local_date
                        if eff_trigger == "scheduled" and local_date
                        else (prev["last_succeeded_local_date"] if prev else None)
                    )
                    if prev:
                        conn.execute(
                            """
                            UPDATE bot_memory_refresh_state
                            SET last_refreshed_at=?, last_refresh_status='succeeded',
                                last_refresh_error=NULL, last_refresh_entry_count=?,
                                last_refresh_key=?, last_succeeded_local_date=?, updated_at=?
                            WHERE scope=? AND bot_id=?
                            """,
                            (
                                done,
                                entry_count,
                                key,
                                next_local_date,
                                done,
                                eff_scope,
                                eff_bot,
                            ),
                        )
                    else:
                        conn.execute(
                            """
                            INSERT INTO bot_memory_refresh_state(
                                scope, bot_id, last_refreshed_at, last_refresh_status,
                                last_refresh_error, last_refresh_entry_count, last_refresh_key,
                                last_succeeded_local_date, updated_at
                            ) VALUES (?, ?, ?, 'succeeded', NULL, ?, ?, ?, ?)
                            """,
                            (
                                eff_scope,
                                eff_bot,
                                done,
                                entry_count,
                                key,
                                next_local_date,
                                done,
                            ),
                        )
                else:
                    # NEVER update last_refreshed_at or last_succeeded_local_date on failure!
                    fail_err = err_str or "refresh failed"
                    if prev:
                        keep_count = (
                            prev["last_refresh_entry_count"]
                            if prev["last_refreshed_at"]
                            else entry_count
                        )
                        conn.execute(
                            """
                            UPDATE bot_memory_refresh_state
                            SET last_refresh_status='failed', last_refresh_error=?,
                                last_refresh_entry_count=?, last_refresh_key=?, updated_at=?
                            WHERE scope=? AND bot_id=?
                            """,
                            (fail_err, keep_count, key, done, eff_scope, eff_bot),
                        )
                    else:
                        conn.execute(
                            """
                            INSERT INTO bot_memory_refresh_state(
                                scope, bot_id, last_refreshed_at, last_refresh_status,
                                last_refresh_error, last_refresh_entry_count, last_refresh_key,
                                last_succeeded_local_date, updated_at
                            ) VALUES (?, ?, NULL, 'failed', ?, ?, ?, NULL, ?)
                            """,
                            (eff_scope, eff_bot, fail_err, entry_count, key, done),
                        )

    def get_state(self, scope: str, bot_id: str) -> dict[str, Any] | None:
        with self._access.connect(write=False) as conn:
            row = conn.execute(
                "SELECT * FROM bot_memory_refresh_state WHERE scope=? AND bot_id=?",
                (scope, bot_id),
            ).fetchone()
            return dict(row) if row else None

    def has_succeeded(self, key: str) -> bool:
        with self._access.connect(write=False) as conn:
            row = conn.execute(
                "SELECT status FROM bot_memory_refresh_runs WHERE refresh_key=?",
                (key,),
            ).fetchone()
            return bool(row and row["status"] == "succeeded")

    def is_running(self, key: str, now: datetime | None = None) -> bool:
        current = _ensure_aware(now or datetime.now(timezone.utc))
        with self._access.connect(write=False) as conn:
            row = conn.execute(
                "SELECT status, claimed_at FROM bot_memory_refresh_runs WHERE refresh_key=?",
                (key,),
            ).fetchone()
            if not row or row["status"] != "running" or not row["claimed_at"]:
                return False
            claimed_at = _parse_iso_aware(row["claimed_at"])
            return bool(claimed_at and (current - claimed_at).total_seconds() < self._lease_seconds)

    def has_active_running_for_bot(
        self, scope: str, bot_id: str, now: datetime | None = None
    ) -> bool:
        current = _ensure_aware(now or datetime.now(timezone.utc))
        with self._access.connect(write=False) as conn:
            rows = conn.execute(
                """
                SELECT claimed_at FROM bot_memory_refresh_runs
                WHERE scope=? AND bot_id=? AND status='running'
                """,
                (scope, bot_id),
            ).fetchall()
            for row in rows:
                claimed_at = _parse_iso_aware(row["claimed_at"])
                if claimed_at and (current - claimed_at).total_seconds() < self._lease_seconds:
                    return True
            return False

    def get_run(self, key: str) -> dict[str, Any] | None:
        with self._access.connect(write=False) as conn:
            row = conn.execute(
                "SELECT * FROM bot_memory_refresh_runs WHERE refresh_key=?",
                (key,),
            ).fetchone()
            if not row:
                return None
            result = dict(row)
            result["details"] = json.loads(result.get("details_json") or "{}")
            return result


class MemoryRefreshScheduler:
    """Run a Bot's daily or manual refresh once, with retry after failed execution.

    ``refresh_service`` has the signature
    ``Callable[[MemoryRefreshRequest], MemoryRefreshExecution | Mapping[str, Any]]``.
    It must source only approved memory and return ``approved_only=True`` and
    ``refreshed=True`` only after a successful write.  No service means
    ``unavailable`` rather than a fake refresh result.
    """

    def __init__(
        self,
        refresh_service: Callable[
            [MemoryRefreshRequest], MemoryRefreshExecution | Mapping[str, Any]
        ]
        | None,
        ledger: RefreshLedger,
        *,
        clock: Callable[[], datetime] | None = None,
        scope: str = "global",
        cancel_event: threading.Event | None = None,
        commit_lock: threading.Lock | None = None,
    ) -> None:
        if not isinstance(scope, str) or not scope.strip():
            raise ValueError("scope must be a non-empty team or global identifier")
        self.refresh_service = refresh_service
        self.ledger = ledger
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.scope = scope
        self.cancel_event = cancel_event
        self.commit_lock = commit_lock

    def _claim(
        self,
        key: str,
        scheduled_for: datetime,
        current: datetime,
        *,
        bot_id: str,
        trigger: str,
    ) -> bool:
        try:
            return self.ledger.claim(
                key,
                scheduled_for,
                current,
                scope=self.scope,
                bot_id=bot_id,
                trigger=trigger,
            )
        except TypeError:
            return self.ledger.claim(key, scheduled_for, current)

    def _finish(
        self,
        key: str,
        status: str,
        details: Mapping[str, Any] = (),
        *,
        finished_at: datetime,
        bot_id: str,
        trigger: str,
        entry_count: int | None = None,
        error: str | None = None,
        local_date: str | None = None,
    ) -> None:
        try:
            self.ledger.finish(
                key,
                status,
                details,
                finished_at=finished_at,
                scope=self.scope,
                bot_id=bot_id,
                trigger=trigger,
                entry_count=entry_count,
                error=error,
                local_date=local_date,
            )
        except TypeError:
            self.ledger.finish(key, status, details)

    def _finish_cancelled(
        self,
        request: MemoryRefreshRequest,
        *,
        current: datetime,
        scheduled_for_iso: str,
        runtime_active: bool,
        execution: MemoryRefreshExecution | None = None,
        err: str = "memory refresh cancelled during shutdown",
    ) -> MemoryRefreshResult:
        bot = request.bot
        key = request.refresh_key
        self._finish(
            key,
            "failed",
            {"reason": "cancelled_on_shutdown", "error": err},
            finished_at=current,
            bot_id=bot.bot_id,
            trigger=request.trigger,
            entry_count=None,
            error=err,
            local_date=request.local_date,
        )
        receipt = self.status_for(bot, now=current, runtime_active=runtime_active)
        return MemoryRefreshResult(
            "cancelled",
            bot.bot_id,
            bot.version,
            request.local_date,
            scheduled_for_iso,
            execution,
            err,
            refresh_key=key,
            receipt=receipt,
        )

    def _execute_claimed(
        self,
        request: MemoryRefreshRequest,
        *,
        current: datetime,
        scheduled_for_iso: str,
        runtime_active: bool = False,
    ) -> MemoryRefreshResult:
        bot = request.bot
        key = request.refresh_key
        assert self.refresh_service is not None
        if request.is_cancelled():
            return self._finish_cancelled(
                request,
                current=current,
                scheduled_for_iso=scheduled_for_iso,
                runtime_active=runtime_active,
            )
        try:
            execution = MemoryRefreshExecution.from_value(self.refresh_service(request))
            if request.is_cancelled() and not execution.committed_before_cancel:
                return self._finish_cancelled(
                    request,
                    current=current,
                    scheduled_for_iso=scheduled_for_iso,
                    runtime_active=runtime_active,
                    execution=execution,
                )
            if not execution.approved_only:
                err = execution.error or "refresh service did not confirm approved-only content"
                self._finish(
                    key,
                    "failed",
                    {"reason": "unapproved content", "error": err, **dict(execution.details)},
                    finished_at=current,
                    bot_id=bot.bot_id,
                    trigger=request.trigger,
                    entry_count=execution.entry_count,
                    error=err,
                    local_date=request.local_date,
                )
                receipt = self.status_for(bot, now=current, runtime_active=runtime_active)
                return MemoryRefreshResult(
                    "rejected_unapproved",
                    bot.bot_id,
                    bot.version,
                    request.local_date,
                    scheduled_for_iso,
                    execution,
                    err,
                    refresh_key=key,
                    receipt=receipt,
                )
            if not execution.refreshed:
                err = execution.error or "refresh service did not confirm a write"
                self._finish(
                    key,
                    "failed",
                    {"error": err, **dict(execution.details)},
                    finished_at=current,
                    bot_id=bot.bot_id,
                    trigger=request.trigger,
                    entry_count=execution.entry_count,
                    error=err,
                    local_date=request.local_date,
                )
                receipt = self.status_for(bot, now=current, runtime_active=runtime_active)
                return MemoryRefreshResult(
                    "failed",
                    bot.bot_id,
                    bot.version,
                    request.local_date,
                    scheduled_for_iso,
                    execution,
                    err,
                    refresh_key=key,
                    receipt=receipt,
                )
            done_dt = _parse_iso_aware(execution.refreshed_at) or current
            self._finish(
                key,
                "succeeded",
                execution.details,
                finished_at=done_dt,
                bot_id=bot.bot_id,
                trigger=request.trigger,
                entry_count=execution.entry_count,
                error=None,
                local_date=request.local_date,
            )
            receipt = self.status_for(bot, now=done_dt, runtime_active=runtime_active)
            return MemoryRefreshResult(
                "refreshed",
                bot.bot_id,
                bot.version,
                request.local_date,
                scheduled_for_iso,
                execution,
                refresh_key=key,
                receipt=receipt,
            )
        except MemoryRefreshCancelledError as exc:
            return self._finish_cancelled(
                request,
                current=current,
                scheduled_for_iso=scheduled_for_iso,
                runtime_active=runtime_active,
                err=str(exc) or "memory refresh cancelled during shutdown",
            )
        except Exception as exc:
            if request.is_cancelled():
                return self._finish_cancelled(
                    request,
                    current=current,
                    scheduled_for_iso=scheduled_for_iso,
                    runtime_active=runtime_active,
                )
            err = str(exc) or type(exc).__name__
            self._finish(
                key,
                "failed",
                {"error": err, "exception": type(exc).__name__},
                finished_at=current,
                bot_id=bot.bot_id,
                trigger=request.trigger,
                entry_count=None,
                error=err,
                local_date=request.local_date,
            )
            receipt = self.status_for(bot, now=current, runtime_active=runtime_active)
            return MemoryRefreshResult(
                "failed",
                bot.bot_id,
                bot.version,
                request.local_date,
                scheduled_for_iso,
                reason=err,
                refresh_key=key,
                receipt=receipt,
            )

    def run_once(
        self,
        bot: BotDefinition,
        now: datetime | None = None,
        *,
        runtime_active: bool = False,
        cancel_event: threading.Event | None = None,
    ) -> MemoryRefreshResult:
        eff_cancel = cancel_event if cancel_event is not None else self.cancel_event
        if bot.memory_refresh_time is None:
            return MemoryRefreshResult("disabled", bot.bot_id, bot.version, reason="not configured")
        if self.refresh_service is None:
            return MemoryRefreshResult(
                "unavailable", bot.bot_id, bot.version, reason="no refresh service"
            )
        if eff_cancel is not None and eff_cancel.is_set():
            return MemoryRefreshResult(
                "cancelled",
                bot.bot_id,
                bot.version,
                reason="memory refresh cancelled during shutdown",
            )
        current = _ensure_aware(now or self.clock())
        zone = ZoneInfo(bot.memory_refresh_timezone)
        local = current.astimezone(zone)
        hour, minute = (int(part) for part in bot.memory_refresh_time.split(":"))
        due = datetime(local.year, local.month, local.day, hour, minute, tzinfo=zone)
        local_date = local.date().isoformat()
        if local < due:
            return MemoryRefreshResult(
                "not_due", bot.bot_id, bot.version, local_date, due.isoformat()
            )
        key = f"{self.scope}:{bot.bot_id}:{local_date}"
        if not self._claim(key, due, current, bot_id=bot.bot_id, trigger="scheduled"):
            return MemoryRefreshResult(
                "skipped_duplicate",
                bot.bot_id,
                bot.version,
                local_date,
                due.isoformat(),
                refresh_key=key,
            )
        request = MemoryRefreshRequest(
            bot=bot,
            scheduled_for=due,
            local_date=local_date,
            refresh_key=key,
            trigger="scheduled",
            actor=None,
            requested_at=current,
            cancel_event=eff_cancel,
            commit_lock=self.commit_lock,
        )
        return self._execute_claimed(
            request,
            current=current,
            scheduled_for_iso=due.isoformat(),
            runtime_active=runtime_active,
        )

    def run_manual(
        self,
        bot: BotDefinition,
        *,
        now: datetime | None = None,
        actor: str | None = None,
        refresh_key: str | None = None,
        runtime_active: bool = False,
        cancel_event: threading.Event | None = None,
    ) -> MemoryRefreshResult:
        """Execute an explicit manual refresh without disturbing daily scheduled dedupe."""
        eff_cancel = cancel_event if cancel_event is not None else self.cancel_event
        current = _ensure_aware(now or self.clock())
        if self.refresh_service is None:
            receipt = self.status_for(bot, now=current, runtime_active=runtime_active)
            return MemoryRefreshResult(
                "unavailable",
                bot.bot_id,
                bot.version,
                reason="no refresh service",
                receipt=receipt,
            )
        if eff_cancel is not None and eff_cancel.is_set():
            receipt = self.status_for(bot, now=current, runtime_active=runtime_active)
            return MemoryRefreshResult(
                "cancelled",
                bot.bot_id,
                bot.version,
                reason="memory refresh cancelled during shutdown",
                receipt=receipt,
            )
        tz_name = bot.memory_refresh_timezone or "UTC"
        local = current.astimezone(ZoneInfo(tz_name))
        local_date = local.date().isoformat()
        suffix = (
            refresh_key.strip()
            if isinstance(refresh_key, str) and refresh_key.strip()
            else uuid.uuid4().hex
        )
        key = f"{self.scope}:{bot.bot_id}:manual:{suffix}"
        if not self._claim(key, current, current, bot_id=bot.bot_id, trigger="manual"):
            receipt = self.status_for(bot, now=current, runtime_active=runtime_active)
            return MemoryRefreshResult(
                "skipped_duplicate",
                bot.bot_id,
                bot.version,
                local_date,
                current.isoformat(),
                refresh_key=key,
                receipt=receipt,
            )
        request = MemoryRefreshRequest(
            bot=bot,
            scheduled_for=current,
            local_date=local_date,
            refresh_key=key,
            trigger="manual",
            actor=actor,
            requested_at=current,
            cancel_event=eff_cancel,
            commit_lock=self.commit_lock,
        )
        return self._execute_claimed(
            request,
            current=current,
            scheduled_for_iso=current.isoformat(),
            runtime_active=runtime_active,
        )

    def status_for(
        self,
        bot: BotDefinition,
        *,
        now: datetime | None = None,
        runtime_active: bool = False,
    ) -> MemoryRefreshReceipt:
        """Project unified ISO8601 receipt fields for *bot* from durable ledger state."""
        current = _ensure_aware(now or self.clock())
        enabled_runtime = bool(runtime_active and self.refresh_service is not None)

        state: dict[str, Any] | None = None
        if hasattr(self.ledger, "get_state"):
            state = self.ledger.get_state(self.scope, bot.bot_id)

        last_refreshed_at = state.get("last_refreshed_at") if state else None
        last_refresh_error = state.get("last_refresh_error") if state else None
        last_refresh_entry_count = state.get("last_refresh_entry_count") if state else None
        raw_status = state.get("last_refresh_status") if state else None

        succeeded_today = False
        next_refresh_at: str | None = None
        if bot.memory_refresh_time and bot.memory_refresh_timezone:
            zone = ZoneInfo(bot.memory_refresh_timezone)
            local_date = current.astimezone(zone).date().isoformat()
            daily_key = f"{self.scope}:{bot.bot_id}:{local_date}"
            if hasattr(self.ledger, "has_succeeded") and self.ledger.has_succeeded(daily_key):
                succeeded_today = True
            elif state and state.get("last_succeeded_local_date") == local_date:
                succeeded_today = True
            next_refresh_at = compute_next_refresh_at(
                bot.memory_refresh_time,
                bot.memory_refresh_timezone,
                now=current,
                already_succeeded_today=succeeded_today,
            )

        is_actively_running = False
        if hasattr(self.ledger, "has_active_running_for_bot"):
            is_actively_running = self.ledger.has_active_running_for_bot(
                self.scope, bot.bot_id, current
            )
        elif raw_status == "running" and state and state.get("last_refresh_key"):
            if hasattr(self.ledger, "is_running"):
                is_actively_running = self.ledger.is_running(state["last_refresh_key"], current)

        if is_actively_running:
            status = "running"
        elif bot.memory_refresh_time is None:
            if raw_status == "succeeded" and last_refreshed_at:
                status = "succeeded"
            elif raw_status == "failed":
                status = "failed"
            else:
                status = "disabled"
        elif self.refresh_service is None:
            status = "unavailable"
        elif raw_status == "succeeded" and last_refreshed_at:
            status = "succeeded"
        elif raw_status == "failed":
            status = "failed"
        elif enabled_runtime:
            status = "scheduled"
        else:
            status = "unavailable"

        return MemoryRefreshReceipt(
            bot_id=bot.bot_id,
            scope=self.scope,
            memory_refresh_enabled_runtime=enabled_runtime,
            memory_refresh_status=status,
            last_refreshed_at=last_refreshed_at,
            next_refresh_at=next_refresh_at,
            last_refresh_error=last_refresh_error,
            last_refresh_entry_count=last_refresh_entry_count,
        )


class LocalApprovedMemoryRefreshService:
    """Trusted local refresh service reading only approved, bot-associated entries.

    Reads from real ``FowStore`` SQLite tables (``assets``, ``works``,
    ``approvals``, ``experiences``, ``trials``, ``v2_roundtable_members``),
    never treats ordinary run events as approval, writes idempotently by
    ``request.refresh_key`` to isolated ``bot_memory_snapshots`` keyed by
    ``scope + bot_id + memory_ref``, and re-verifies permissions before writing.
    """

    def __init__(
        self,
        db_or_connection: sqlite3.Connection | str | Path,
        *,
        scope: str = "default",
        busy_timeout_ms: int = 5000,
        lock: threading.RLock | None = None,
        clock: Callable[[], datetime] | None = None,
        permission_checker: Callable[[MemoryRefreshRequest], None] | None = None,
        snapshot_writer: Callable[[sqlite3.Connection, Mapping[str, Any]], None] | None = None,
    ) -> None:
        if not isinstance(scope, str) or not _SAFE_SCOPE_OR_ID.fullmatch(scope):
            raise ValueError("scope must be a safe non-empty identifier")
        self.scope = scope
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.permission_checker = permission_checker
        self._snapshot_writer = snapshot_writer
        self._access = _SQLiteAccess(
            db_or_connection, busy_timeout_ms=busy_timeout_ms, lock=lock
        )
        self._init_schema()

    def _init_schema(self) -> None:
        with self._access.connect(write=True) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS bot_memory_snapshots (
                    storage_key TEXT PRIMARY KEY,
                    scope TEXT NOT NULL,
                    bot_id TEXT NOT NULL,
                    memory_ref TEXT NOT NULL,
                    refresh_key TEXT NOT NULL,
                    entry_count INTEGER NOT NULL,
                    content_digest TEXT NOT NULL,
                    content_json TEXT NOT NULL,
                    refreshed_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS bot_memory_snapshot_history (
                    refresh_key TEXT PRIMARY KEY,
                    storage_key TEXT NOT NULL,
                    scope TEXT NOT NULL,
                    bot_id TEXT NOT NULL,
                    memory_ref TEXT NOT NULL,
                    entry_count INTEGER NOT NULL,
                    content_digest TEXT NOT NULL,
                    content_json TEXT NOT NULL,
                    refreshed_at TEXT NOT NULL
                )
                """
            )

    @staticmethod
    def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
        ).fetchone()
        return row is not None

    def _collect_approved_entries(
        self,
        conn: sqlite3.Connection,
        bot: BotDefinition,
        now: datetime,
    ) -> tuple[list[dict[str, Any]], str | None]:
        """Return ``(entries, rejection_reason)``.

        ``rejection_reason`` is non-None if the bot's explicit ``memory_ref``
        directly points to an unapproved, retired, or out-of-scope source.
        """
        works_by_id: dict[str, dict[str, Any]] = {}
        if self._table_exists(conn, "works"):
            for row in conn.execute("SELECT work_id, team_id, status, title FROM works"):
                works_by_id[row["work_id"]] = dict(row)

        approvals_by_work: dict[str, list[dict[str, Any]]] = {}
        if self._table_exists(conn, "approvals"):
            for row in conn.execute(
                "SELECT approval_id, work_id, candidate_id, status, approved_by, expires_at FROM approvals"
            ):
                approvals_by_work.setdefault(row["work_id"], []).append(dict(row))

        def approval_state(work_id: str | None) -> tuple[bool, bool]:
            """Return ``(has_active_approval, has_any_approval_row)``."""
            if not work_id or work_id not in approvals_by_work:
                return False, False
            rows = approvals_by_work[work_id]
            for item in rows:
                if item["status"] != "approved":
                    continue
                exp = _parse_iso_aware(item.get("expires_at"))
                if exp is not None and exp <= now:
                    continue
                return True, True
            return False, True

        passing_proof_works: set[str] = set()
        if self._table_exists(conn, "evidence"):
            for row in conn.execute(
                "SELECT work_id, kind, payload_json FROM evidence WHERE kind IN ('verification', 'regression_check')"
            ):
                try:
                    payload = json.loads(row["payload_json"] or "{}")
                except ValueError:
                    continue
                if isinstance(payload, Mapping) and payload.get("passed") is True:
                    passing_proof_works.add(row["work_id"])

        work_bots: dict[str, set[str]] = {}
        if self._table_exists(conn, "trials"):
            for row in conn.execute("SELECT work_id, bot_id FROM trials WHERE bot_id IS NOT NULL"):
                work_bots.setdefault(row["work_id"], set()).add(row["bot_id"])
        if self._table_exists(conn, "v2_roundtable_members"):
            for row in conn.execute(
                "SELECT work_id, bot_id FROM v2_roundtable_members WHERE team_id=?",
                (self.scope,),
            ):
                work_bots.setdefault(row["work_id"], set()).add(row["bot_id"])

        # Explicit memory_ref direct-source validation (work://... or asset_id)
        raw_ref = (bot.memory_ref or "").strip()
        explicit_work_ref = raw_ref[len("work://") :] if raw_ref.startswith("work://") else None
        explicit_asset_ref = (
            raw_ref[len("asset:") :]
            if raw_ref.startswith("asset:")
            else (raw_ref if raw_ref and "://" not in raw_ref and ":" not in raw_ref else None)
        )

        if explicit_work_ref:
            w = works_by_id.get(explicit_work_ref)
            if not w or w["team_id"] != self.scope:
                return [], "referenced work does not belong to this local scope"
            has_app, any_app = approval_state(explicit_work_ref)
            if w["status"] not in ("archived", "exported"):
                return [], "referenced work is not archived or approved"
            if any_app and not has_app:
                return [], "referenced work approval is revoked or expired"
            if not has_app and explicit_work_ref not in passing_proof_works:
                return [], "referenced work lacks explicit approval or verified pass proof"

        entries: list[dict[str, Any]] = []
        seen_keys: set[tuple[str, str]] = set()

        # 1. Inspect latest version of each asset across DB (to detect explicit ref violation)
        if self._table_exists(conn, "assets"):
            latest_by_team_asset: dict[tuple[str, str], dict[str, Any]] = {}
            for row in conn.execute(
                "SELECT team_id, asset_id, version, content, retired FROM assets ORDER BY version ASC"
            ):
                latest_by_team_asset[(row["team_id"], row["asset_id"])] = dict(row)

            if explicit_asset_ref:
                in_scope_row = latest_by_team_asset.get((self.scope, explicit_asset_ref))
                if in_scope_row is None:
                    # Check if it exists in another team
                    if any(aid == explicit_asset_ref for (_, aid) in latest_by_team_asset):
                        return [], "referenced memory asset belongs to another scope"
                else:
                    if in_scope_row["retired"]:
                        return [], "referenced memory asset is retired/revoked"
                    try:
                        c_obj = json.loads(in_scope_row["content"] or "{}")
                    except ValueError:
                        return [], "referenced memory asset content is invalid"
                    if not self._is_asset_approved(
                        c_obj, in_scope_row["retired"], works_by_id, approval_state, passing_proof_works, now
                    ):
                        return [], "referenced memory asset is not approved"

            for (team_id, asset_id), row in sorted(latest_by_team_asset.items()):
                if team_id != self.scope:
                    continue
                if row["retired"]:
                    continue
                try:
                    content = json.loads(row["content"] or "{}")
                except ValueError:
                    continue
                if not isinstance(content, Mapping):
                    continue
                if content.get("kind") not in ("memory", "skill", "node"):
                    continue
                if not self._is_asset_approved(
                    content, row["retired"], works_by_id, approval_state, passing_proof_works, now
                ):
                    continue

                work_id = content.get("workId") or content.get("work_id")
                associated_bots = work_bots.get(work_id, set()) if work_id else set()
                if not self._asset_matches_bot(content, asset_id, work_id, associated_bots, bot):
                    continue

                key = ("asset", f"{asset_id}@{row['version']}")
                if key in seen_keys:
                    continue
                seen_keys.add(key)
                entries.append(
                    {
                        "source": "asset",
                        "id": asset_id,
                        "version": int(row["version"]),
                        "kind": content.get("kind"),
                        "title": content.get("title") or asset_id,
                        "workId": work_id,
                        "proof": content.get("proof") or content.get("proofDigest"),
                        "text": content.get("text") or "",
                        "verified": bool(content.get("verified")),
                        "approved": True,
                    }
                )

        # 2. Inspect approved & promoted experiences in the same scope
        if self._table_exists(conn, "experiences"):
            for row in conn.execute(
                "SELECT * FROM experiences WHERE team_id=? ORDER BY created_at ASC, experience_id ASC",
                (self.scope,),
            ):
                work_id = row["work_id"]
                work = works_by_id.get(work_id)
                if not work or work["team_id"] != self.scope:
                    continue
                if work["status"] not in ("archived", "exported"):
                    continue
                has_app, _ = approval_state(work_id)
                if not has_app:
                    continue
                try:
                    scope_obj = json.loads(row["scope_json"] or "{}")
                    outcome_obj = json.loads(row["outcome_json"] or "{}")
                except ValueError:
                    continue
                associated_bots = work_bots.get(work_id, set())
                if not self._experience_matches_bot(
                    scope_obj, outcome_obj, work_id, associated_bots, bot
                ):
                    continue
                key = ("experience", row["experience_id"])
                if key in seen_keys:
                    continue
                seen_keys.add(key)
                entries.append(
                    {
                        "source": "experience",
                        "id": row["experience_id"],
                        "version": 1,
                        "kind": "experience",
                        "title": work.get("title") or row["experience_id"],
                        "workId": work_id,
                        "status": row["status"],
                        "scope": scope_obj,
                        "outcome": outcome_obj,
                        "approved": True,
                    }
                )

        return entries, None

    def _is_asset_approved(
        self,
        content: Mapping[str, Any],
        retired_flag: Any,
        works_by_id: Mapping[str, dict[str, Any]],
        approval_state: Callable[[str | None], tuple[bool, bool]],
        passing_proof_works: set[str],
        now: datetime,
    ) -> bool:
        if retired_flag or content.get("retired") is True:
            return False
        if content.get("revoked") is True or content.get("approved") is False:
            return False
        approval_status = str(content.get("approval_status") or content.get("approvalStatus") or "").strip().lower()
        if approval_status in ("pending", "rejected", "revoked", "unapproved", "draft"):
            return False
        exp = _parse_iso_aware(content.get("expires_at") or content.get("expiresAt"))
        if exp is not None and exp <= now:
            return False

        work_id = content.get("workId") or content.get("work_id")
        if work_id:
            work = works_by_id.get(work_id)
            if not work or work["team_id"] != self.scope:
                return False
            has_app, any_app = approval_state(work_id)
            if any_app and not has_app:
                # An approval row exists for this work, but it is revoked/rejected/expired.
                return False
            if work["status"] not in ("archived", "exported"):
                return False
            if content.get("verified") is True and (has_app or work_id in passing_proof_works):
                return True
            if content.get("approved") is True and has_app:
                return True
            return False

        # Standalone approved memory asset (no work_id): requires explicit approval metadata.
        approved_by = content.get("approvedBy") or content.get("approved_by")
        return bool(
            content.get("approved") is True
            and isinstance(approved_by, str)
            and approved_by.strip()
        )

    @staticmethod
    def _asset_matches_bot(
        content: Mapping[str, Any],
        asset_id: str,
        work_id: str | None,
        work_associated_bots: set[str],
        bot: BotDefinition,
    ) -> bool:
        explicit_bot = content.get("botId") or content.get("bot_id")
        explicit_bots_raw = content.get("botIds") or content.get("bot_ids")
        explicit_bots = (
            {str(x) for x in explicit_bots_raw if isinstance(x, str) and x.strip()}
            if isinstance(explicit_bots_raw, (list, tuple, set))
            else set()
        )
        explicit_ref = content.get("memoryRef") or content.get("memory_ref")

        # Hard exclusions: entry explicitly belongs to another bot or another memory_ref
        if explicit_bot and explicit_bot != bot.bot_id:
            return False
        if explicit_bots and bot.bot_id not in explicit_bots:
            return False
        if explicit_ref and bot.memory_ref and explicit_ref != bot.memory_ref:
            return False
        if work_associated_bots and bot.bot_id not in work_associated_bots and explicit_bot != bot.bot_id:
            return False

        # Positive association required: explicit bot tag, work bot linkage, or explicit memory_ref match
        if explicit_bot == bot.bot_id or bot.bot_id in explicit_bots:
            return True
        if bot.bot_id in work_associated_bots:
            return True
        if bot.memory_ref:
            ref = bot.memory_ref.strip()
            if ref in {asset_id, f"asset:{asset_id}"}:
                return True
            if work_id and ref == f"work://{work_id}":
                return True
            if explicit_ref and ref == explicit_ref:
                return True
        return False

    @staticmethod
    def _experience_matches_bot(
        scope_obj: Any,
        outcome_obj: Any,
        work_id: str,
        work_associated_bots: set[str],
        bot: BotDefinition,
    ) -> bool:
        explicit_bot = None
        if isinstance(outcome_obj, Mapping):
            explicit_bot = outcome_obj.get("botId") or outcome_obj.get("bot_id")
        if not explicit_bot and isinstance(scope_obj, Mapping):
            explicit_bot = scope_obj.get("botId") or scope_obj.get("bot_id")
        if explicit_bot and explicit_bot != bot.bot_id:
            return False
        if work_associated_bots and bot.bot_id not in work_associated_bots and explicit_bot != bot.bot_id:
            return False
        if explicit_bot == bot.bot_id or bot.bot_id in work_associated_bots:
            return True
        if bot.memory_ref and bot.memory_ref.strip() == f"work://{work_id}":
            return True
        return False

    def get_snapshot(
        self, bot_id: str, memory_ref: str | None = None
    ) -> dict[str, Any] | None:
        storage_key, _ = normalize_memory_ref_key(self.scope, bot_id, memory_ref)
        with self._access.connect(write=False) as conn:
            row = conn.execute(
                "SELECT * FROM bot_memory_snapshots WHERE storage_key=?",
                (storage_key,),
            ).fetchone()
            if not row:
                return None
            result = dict(row)
            result["content"] = json.loads(result["content_json"])
            return result

    def __call__(self, request: MemoryRefreshRequest) -> MemoryRefreshExecution:
        if request.is_cancelled():
            return MemoryRefreshExecution(
                refreshed=False,
                approved_only=True,
                entry_count=None,
                error="memory refresh cancelled during shutdown",
                details={"reason": "cancelled_on_shutdown"},
            )

        if not is_local_refresh_bot(request.bot):
            return MemoryRefreshExecution(
                refreshed=False,
                approved_only=True,
                entry_count=0,
                error="hub/team bots are excluded from local memory refresh",
                details={"reason": "non_local_bot"},
            )

        storage_key, target_ref = normalize_memory_ref_key(
            self.scope, request.bot.bot_id, request.bot.memory_ref
        )

        # Re-verify permissions / active eligibility right before read & write.
        if self.permission_checker is not None:
            self.permission_checker(request)

        now = _ensure_aware(request.requested_at or self.clock())

        with self._access.connect(write=False) as conn:
            # Fast idempotent replay check on request.refresh_key
            existing = conn.execute(
                "SELECT * FROM bot_memory_snapshot_history WHERE refresh_key=?",
                (request.refresh_key,),
            ).fetchone()
            if existing:
                return MemoryRefreshExecution(
                    refreshed=True,
                    approved_only=True,
                    entry_count=int(existing["entry_count"]),
                    refreshed_at=existing["refreshed_at"],
                    details={
                        "idempotent": True,
                        "storage_key": existing["storage_key"],
                        "memory_ref": existing["memory_ref"],
                        "content_digest": existing["content_digest"],
                        "entry_count": int(existing["entry_count"]),
                    },
                )
            entries, rejection = self._collect_approved_entries(conn, request.bot, now)

        if rejection is not None:
            return MemoryRefreshExecution(
                refreshed=False,
                approved_only=False,
                entry_count=0,
                error=rejection,
                details={
                    "reason": "unapproved_memory_source",
                    "error": rejection,
                    "storage_key": storage_key,
                },
            )

        if not entries:
            msg = "no approved memory entries available for bot"
            return MemoryRefreshExecution(
                refreshed=False,
                approved_only=True,
                entry_count=0,
                error=msg,
                details={
                    "reason": "no_approved_entries",
                    "error": msg,
                    "entry_count": 0,
                    "storage_key": storage_key,
                },
            )

        refreshed_at = now.isoformat()
        payload = {
            "schema": "fow.bot-memory-snapshot.v1",
            "scope": self.scope,
            "botId": request.bot.bot_id,
            "botVersion": request.bot.version,
            "memoryRef": target_ref,
            "storageKey": storage_key,
            "refreshKey": request.refresh_key,
            "trigger": request.trigger,
            "localDate": request.local_date,
            "refreshedAt": refreshed_at,
            "entryCount": len(entries),
            "entries": entries,
        }
        content_json = canonical_json(payload)
        content_digest = digest_json(payload)

        record = {
            "storage_key": storage_key,
            "scope": self.scope,
            "bot_id": request.bot.bot_id,
            "memory_ref": target_ref,
            "refresh_key": request.refresh_key,
            "entry_count": len(entries),
            "content_digest": content_digest,
            "content_json": content_json,
            "refreshed_at": refreshed_at,
        }

        if request.is_cancelled():
            raise MemoryRefreshCancelledError(
                "memory refresh cancelled before snapshot transaction"
            )

        with self._access.connect(write=True, auto_commit=False) as conn:
            if request.is_cancelled():
                raise MemoryRefreshCancelledError(
                    "memory refresh cancelled before snapshot write"
                )
            # Double-check idempotency inside the write transaction.
            existing = conn.execute(
                "SELECT * FROM bot_memory_snapshot_history WHERE refresh_key=?",
                (request.refresh_key,),
            ).fetchone()
            if existing:
                return MemoryRefreshExecution(
                    refreshed=True,
                    approved_only=True,
                    entry_count=int(existing["entry_count"]),
                    refreshed_at=existing["refreshed_at"],
                    details={
                        "idempotent": True,
                        "storage_key": existing["storage_key"],
                        "memory_ref": existing["memory_ref"],
                        "content_digest": existing["content_digest"],
                        "entry_count": int(existing["entry_count"]),
                    },
                )
            if request.is_cancelled():
                raise MemoryRefreshCancelledError(
                    "memory refresh cancelled before snapshot insert"
                )
            if self._snapshot_writer is not None:
                self._snapshot_writer(conn, record)
                if request.is_cancelled():
                    raise MemoryRefreshCancelledError(
                        "memory refresh cancelled after snapshot writer"
                    )
            else:
                conn.execute(
                    """
                    INSERT INTO bot_memory_snapshot_history(
                        refresh_key, storage_key, scope, bot_id, memory_ref,
                        entry_count, content_digest, content_json, refreshed_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        record["refresh_key"],
                        record["storage_key"],
                        record["scope"],
                        record["bot_id"],
                        record["memory_ref"],
                        record["entry_count"],
                        record["content_digest"],
                        record["content_json"],
                        record["refreshed_at"],
                    ),
                )
                if request.is_cancelled():
                    raise MemoryRefreshCancelledError(
                        "memory refresh cancelled after history insert"
                    )
                conn.execute(
                    """
                    INSERT INTO bot_memory_snapshots(
                        storage_key, scope, bot_id, memory_ref, refresh_key,
                        entry_count, content_digest, content_json, refreshed_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(storage_key) DO UPDATE SET
                        refresh_key=excluded.refresh_key,
                        entry_count=excluded.entry_count,
                        content_digest=excluded.content_digest,
                        content_json=excluded.content_json,
                        refreshed_at=excluded.refreshed_at
                    """,
                    (
                        record["storage_key"],
                        record["scope"],
                        record["bot_id"],
                        record["memory_ref"],
                        record["refresh_key"],
                        record["entry_count"],
                        record["content_digest"],
                        record["content_json"],
                        record["refreshed_at"],
                    ),
                )
                if request.is_cancelled():
                    raise MemoryRefreshCancelledError(
                        "memory refresh cancelled after snapshot upsert"
                    )

            # Atomic final cancel-check + COMMIT critical section.
            # Lock is NEVER held during INSERTs so trace/blocking writes cannot
            # deadlock with request_stop().
            commit_lock = request.commit_lock
            if commit_lock is not None:
                with commit_lock:
                    if request.is_cancelled():
                        raise MemoryRefreshCancelledError(
                            "memory refresh cancelled before commit"
                        )
                    self._commit_tx(conn)
            else:
                if request.is_cancelled():
                    raise MemoryRefreshCancelledError(
                        "memory refresh cancelled before commit"
                    )
                self._commit_tx(conn)

        return MemoryRefreshExecution(
            refreshed=True,
            approved_only=True,
            entry_count=len(entries),
            refreshed_at=refreshed_at,
            details={
                "storage_key": storage_key,
                "memory_ref": target_ref,
                "content_digest": content_digest,
                "entry_count": len(entries),
            },
            committed_before_cancel=True,
        )

    @staticmethod
    def _commit_tx(conn: sqlite3.Connection) -> None:
        if conn.isolation_level is None:
            conn.execute("COMMIT")
        else:
            conn.commit()


class LocalMemoryRefreshRuntime:
    """Managed local memory-refresh runtime with background tick loop & receipt queries."""

    def __init__(
        self,
        *,
        scope: str,
        scheduler: MemoryRefreshScheduler,
        ledger: SQLiteRefreshLedger,
        service: Callable[[MemoryRefreshRequest], MemoryRefreshExecution | Mapping[str, Any]] | None,
        bot_provider: Callable[[], Iterable[BotDefinition | Mapping[str, Any]]] | None = None,
        clock: Callable[[], datetime] | None = None,
        interval_seconds: float = DEFAULT_TICK_INTERVAL_SECONDS,
    ) -> None:
        if interval_seconds <= 0:
            raise ValueError("interval_seconds must be positive")
        self.scope = scope
        self.scheduler = scheduler
        self.ledger = ledger
        self.service = service
        self.bot_provider = bot_provider
        self.clock = clock or scheduler.clock
        self.interval_seconds = float(interval_seconds)
        self._active = False
        self._stopping = False
        self._lifecycle_lock = threading.Lock()
        self._commit_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        if self.scheduler.cancel_event is None:
            self.scheduler.cancel_event = self._stop_event
        if self.scheduler.commit_lock is None:
            self.scheduler.commit_lock = self._commit_lock

    @property
    def is_thread_alive(self) -> bool:
        with self._lifecycle_lock:
            return bool(self._thread is not None and self._thread.is_alive())

    @property
    def is_stopping(self) -> bool:
        with self._lifecycle_lock:
            return bool(
                self._stopping and self._thread is not None and self._thread.is_alive()
            )

    @property
    def is_runtime_active(self) -> bool:
        with self._lifecycle_lock:
            if self._thread is not None and self._thread.is_alive():
                return True
            return self._active

    def set_runtime_active(self, active: bool) -> None:
        if type(active) is not bool:
            raise ValueError("active must be a boolean")
        with self._lifecycle_lock:
            if not active and self._thread is not None and self._thread.is_alive():
                raise RuntimeError("cannot mark runtime inactive while background thread is alive")
            self._active = active

    def request_stop(self) -> None:
        """Signal shutdown and arm the in-flight cancellation barrier without blocking."""
        with self._commit_lock:
            self._stop_event.set()
        with self._lifecycle_lock:
            if self._thread is not None and self._thread.is_alive():
                self._stopping = True
            else:
                self._thread = None
                self._stopping = False
                self._active = False

    def tick_once(self, now: datetime | None = None) -> list[MemoryRefreshResult]:
        """Run one due-check pass over all eligible local bots."""
        if self.bot_provider is None or self._stop_event.is_set():
            return []
        current = _ensure_aware(now or self.clock())
        results: list[MemoryRefreshResult] = []
        seen_bot_ids: set[str] = set()
        for raw_bot in self.bot_provider():
            if self._stop_event.is_set():
                break
            if not is_local_refresh_bot(raw_bot, local_team_id=self.scope):
                continue
            try:
                bot_def = _bot_to_definition(raw_bot)
            except (TypeError, ValueError):
                continue
            if bot_def.bot_id in seen_bot_ids:
                continue
            seen_bot_ids.add(bot_def.bot_id)
            if bot_def.memory_refresh_time is None:
                continue
            results.append(
                self.scheduler.run_once(
                    bot_def,
                    current,
                    runtime_active=self.is_runtime_active,
                    cancel_event=self._stop_event,
                )
            )
        return results

    def run_manual(
        self,
        bot: BotDefinition | Mapping[str, Any],
        *,
        actor: str | None = None,
        now: datetime | None = None,
        refresh_key: str | None = None,
    ) -> MemoryRefreshResult:
        if not is_local_refresh_bot(bot, local_team_id=self.scope):
            bot_id = str(_get_field(bot, "bot_id", "botId") or "unknown")
            version = int(_get_field(bot, "version") or 1)
            return MemoryRefreshResult(
                "failed",
                bot_id,
                version,
                reason="hub/team bots are excluded from local memory refresh",
            )
        bot_def = _bot_to_definition(bot)
        current = _ensure_aware(now or self.clock())
        return self.scheduler.run_manual(
            bot_def,
            now=current,
            actor=actor,
            refresh_key=refresh_key,
            runtime_active=self.is_runtime_active,
            cancel_event=self._stop_event,
        )

    def status_for_bot(
        self,
        bot: BotDefinition | Mapping[str, Any],
        *,
        now: datetime | None = None,
    ) -> MemoryRefreshReceipt:
        current = _ensure_aware(now or self.clock())
        bot_id = str(_get_field(bot, "bot_id", "botId") or "")
        if not is_local_refresh_bot(bot, local_team_id=self.scope):
            return MemoryRefreshReceipt(
                bot_id=bot_id,
                scope=self.scope,
                memory_refresh_enabled_runtime=False,
                memory_refresh_status="unavailable",
                last_refreshed_at=None,
                next_refresh_at=None,
                last_refresh_error=None,
                last_refresh_entry_count=None,
            )
        try:
            bot_def = _bot_to_definition(bot)
        except (TypeError, ValueError):
            return MemoryRefreshReceipt(
                bot_id=bot_id,
                scope=self.scope,
                memory_refresh_enabled_runtime=False,
                memory_refresh_status="disabled",
                last_refreshed_at=None,
                next_refresh_at=None,
                last_refresh_error=None,
                last_refresh_entry_count=None,
            )
        return self.scheduler.status_for(
            bot_def, now=current, runtime_active=self.is_runtime_active
        )

    def _loop(self) -> None:
        try:
            while not self._stop_event.is_set():
                try:
                    self.tick_once()
                except Exception:
                    pass
                if self._stop_event.wait(self.interval_seconds):
                    break
        finally:
            with self._lifecycle_lock:
                if self._thread is threading.current_thread():
                    self._thread = None
                    self._stopping = False
                    if self._stop_event.is_set():
                        self._active = False

    def start(self) -> None:
        """Start the background tick thread idempotently and mark runtime active."""
        with self._lifecycle_lock:
            if self._thread is not None and self._thread.is_alive():
                if self._stopping:
                    raise RuntimeError("memory refresh runtime is still stopping")
                self._active = True
                return
            self._stop_event.clear()
            self._stopping = False
            self._active = True
            self._thread = threading.Thread(
                target=self._loop,
                name=f"fow-memory-refresh-{self.scope}",
                daemon=True,
            )
            self._thread.start()

    def stop(self, timeout: float | None = None) -> bool:
        """Signal shutdown and wait for the background worker to exit.

        Never clears ``self._thread`` or claims inactive while ``thread.is_alive()``
        is still ``True``. Returns ``True`` once no worker thread remains alive,
        or ``False`` if *timeout* elapsed before the worker exited.
        """
        with self._commit_lock:
            self._stop_event.set()
        with self._lifecycle_lock:
            thread = self._thread
            if thread is None or not thread.is_alive():
                self._thread = None
                self._stopping = False
                self._active = False
                return True
            self._stopping = True
        if thread is threading.current_thread():
            return False
        thread.join(timeout=timeout)
        with self._lifecycle_lock:
            if thread.is_alive():
                # Keep self._thread and active/stopping state intact so callers
                # can observe still-stopping status and retry stop()/join().
                return False
            if self._thread is thread:
                self._thread = None
            self._stopping = False
            self._active = False
            return True


def _default_local_bot_provider(
    access: _SQLiteAccess, scope: str
) -> Callable[[], list[dict[str, Any]]]:
    def load_bots() -> list[dict[str, Any]]:
        with access.connect(write=False) as conn:
            exists = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='v2_bots'"
            ).fetchone()
            if not exists:
                return []
            cols = {row[1] for row in conn.execute("PRAGMA table_info(v2_bots)")}
            has_auth = "owner" in cols and "editors" in cols
            sql = (
                "SELECT bot_id, version, content, owner, editors FROM v2_bots WHERE team_id=? ORDER BY bot_id, version DESC"
                if has_auth
                else "SELECT bot_id, version, content FROM v2_bots WHERE team_id=? ORDER BY bot_id, version DESC"
            )
            seen: set[str] = set()
            result: list[dict[str, Any]] = []
            for row in conn.execute(sql, (scope,)):
                bid = row["bot_id"]
                if bid in seen:
                    continue
                seen.add(bid)
                try:
                    doc = json.loads(row["content"] or "{}")
                except ValueError:
                    continue
                if not isinstance(doc, dict):
                    continue
                doc.setdefault("bot_id", bid)
                doc.setdefault("version", int(row["version"]))
                doc.setdefault("source", "custom")
                doc.setdefault("team_id", scope)
                if has_auth:
                    if row["owner"]:
                        doc["_owner"] = row["owner"]
                    try:
                        doc["_editors"] = json.loads(row["editors"] or "[]")
                    except ValueError:
                        doc["_editors"] = []
                result.append(doc)
            return result

    return load_bots


def _default_permission_checker(
    access: _SQLiteAccess, scope: str
) -> Callable[[MemoryRefreshRequest], None]:
    def verify(request: MemoryRefreshRequest) -> None:
        with access.connect(write=False) as conn:
            exists = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='v2_bots'"
            ).fetchone()
            if not exists:
                return
            cols = {row[1] for row in conn.execute("PRAGMA table_info(v2_bots)")}
            has_auth = "owner" in cols and "editors" in cols
            sql = (
                "SELECT version, content, owner, editors FROM v2_bots WHERE team_id=? AND bot_id=? ORDER BY version DESC LIMIT 1"
                if has_auth
                else "SELECT version, content FROM v2_bots WHERE team_id=? AND bot_id=? ORDER BY version DESC LIMIT 1"
            )
            row = conn.execute(sql, (scope, request.bot.bot_id)).fetchone()
            if not row:
                return
            try:
                latest = json.loads(row["content"] or "{}")
            except ValueError:
                raise PermissionError("stored bot definition is invalid") from None
            if not is_local_refresh_bot(latest, local_team_id=scope):
                raise PermissionError("hub/team bots are excluded from local memory refresh")
            if request.trigger == "scheduled":
                refresh_time = latest.get("memory_refresh_time") or latest.get("memoryRefreshTime")
                if not refresh_time:
                    raise RuntimeError("memory refresh was disabled before execution")
            elif request.trigger == "manual" and has_auth and request.actor is not None:
                owner = row["owner"]
                try:
                    editors = json.loads(row["editors"] or "[]")
                except ValueError:
                    editors = []
                if not isinstance(editors, list):
                    editors = []
                if owner is not None and request.actor != owner and request.actor not in editors:
                    raise PermissionError("actor is not authorized to refresh this bot")

    return verify


def create_local_memory_refresh_runtime(
    db_path: str | Path,
    *,
    scope: str = "default",
    bot_provider: Callable[[], Iterable[BotDefinition | Mapping[str, Any]]] | None = None,
    refresh_service: Callable[
        [MemoryRefreshRequest], MemoryRefreshExecution | Mapping[str, Any]
    ]
    | None = None,
    clock: Callable[[], datetime] | None = None,
    interval_seconds: float = DEFAULT_TICK_INTERVAL_SECONDS,
    lease_seconds: int = DEFAULT_LEASE_SECONDS,
    busy_timeout_ms: int = 5000,
    permission_checker: Callable[[MemoryRefreshRequest], None] | None = None,
    connection: sqlite3.Connection | None = None,
    lock: threading.RLock | None = None,
    disable_service: bool = False,
) -> LocalMemoryRefreshRuntime:
    """Factory creating a thread-safe local Bot memory refresh runtime.

    For file-backed SQLite databases (``db_path != ':memory:'``), both the
    ledger and the default local refresh service use short-lived WAL connections
    with ``busy_timeout`` and never share a ``sqlite3.Connection`` across threads.

    The returned runtime starts with ``is_runtime_active == False`` until the
    caller invokes ``runtime.start()`` or ``runtime.set_runtime_active(True)``.
    """
    eff_clock = clock or (lambda: datetime.now(timezone.utc))
    target: sqlite3.Connection | str | Path = (
        connection if str(db_path) == ":memory:" and connection is not None else db_path
    )
    access = _SQLiteAccess(target, busy_timeout_ms=busy_timeout_ms, lock=lock)
    eff_provider = bot_provider or _default_local_bot_provider(access, scope)
    eff_perm_checker = (
        permission_checker
        if permission_checker is not None
        else _default_permission_checker(access, scope)
    )
    ledger = SQLiteRefreshLedger(
        target,
        lease_seconds=lease_seconds,
        busy_timeout_ms=busy_timeout_ms,
        lock=lock,
    )
    if disable_service:
        service = None
    elif refresh_service is not None:
        service = refresh_service
    else:
        service = LocalApprovedMemoryRefreshService(
            target,
            scope=scope,
            busy_timeout_ms=busy_timeout_ms,
            lock=lock,
            clock=eff_clock,
            permission_checker=eff_perm_checker,
        )
    scheduler = MemoryRefreshScheduler(
        service,
        ledger,
        clock=eff_clock,
        scope=scope,
    )
    return LocalMemoryRefreshRuntime(
        scope=scope,
        scheduler=scheduler,
        ledger=ledger,
        service=service,
        bot_provider=eff_provider,
        clock=eff_clock,
        interval_seconds=interval_seconds,
    )
