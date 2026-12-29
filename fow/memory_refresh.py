"""Injected, idempotent scheduling for Bot memory refreshes.

This module does not choose memory content or write a memory store.  A caller
must inject a service that reads approved entries and reports a successful
write.  The scheduler only handles local-time due checks and durable dedupe.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Protocol
from zoneinfo import ZoneInfo

from .domain import BotDefinition

__all__ = [
    "InMemoryRefreshLedger",
    "MemoryRefreshExecution",
    "MemoryRefreshRequest",
    "MemoryRefreshResult",
    "MemoryRefreshScheduler",
    "RefreshLedger",
    "SQLiteRefreshLedger",
]


@dataclass(frozen=True)
class MemoryRefreshRequest:
    """The only input supplied to an injected refresh service."""

    bot: BotDefinition
    scheduled_for: datetime
    local_date: str
    refresh_key: str


@dataclass(frozen=True)
class MemoryRefreshExecution:
    """A service receipt; ``refreshed`` is true only after the write succeeds."""

    refreshed: bool
    approved_only: bool
    details: Mapping[str, Any] = field(default_factory=dict)

    @classmethod
    def from_value(cls, value: "MemoryRefreshExecution | Mapping[str, Any]") -> "MemoryRefreshExecution":
        if isinstance(value, cls):
            return value
        if not isinstance(value, Mapping):
            raise TypeError("refresh service must return MemoryRefreshExecution or a mapping")
        refreshed = value.get("refreshed")
        approved_only = value.get("approved_only", value.get("approvedOnly"))
        if type(refreshed) is not bool or type(approved_only) is not bool:
            raise ValueError("refresh service must report boolean refreshed and approved_only")
        return cls(refreshed, approved_only, dict(value.get("details") or {}))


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


class RefreshLedger(Protocol):
    """Durable claim/receipt interface used to prevent duplicate daily runs."""

    def claim(
        self, key: str, scheduled_for: datetime, now: datetime | None = None
    ) -> bool: ...

    def finish(self, key: str, status: str, details: Mapping[str, Any] = ()) -> None: ...


class InMemoryRefreshLedger:
    """Small deterministic ledger for tests and single-process development."""

    def __init__(self) -> None:
        self._rows: dict[str, tuple[str, float]] = {}
        self._lock = threading.Lock()

    def claim(
        self, key: str, scheduled_for: datetime, now: datetime | None = None
    ) -> bool:
        del scheduled_for
        current = (now or datetime.now(timezone.utc)).timestamp()
        with self._lock:
            row = self._rows.get(key)
            if row and row[0] == "succeeded":
                return False
            if row and row[0] == "running" and current - row[1] < 300:
                return False
            self._rows[key] = ("running", current)
            return True

    def finish(self, key: str, status: str, details: Mapping[str, Any] = ()) -> None:
        del details
        with self._lock:
            self._rows[key] = (status, time.time())


class SQLiteRefreshLedger:
    """Persistent ledger that can live in a dedicated SQLite database/connection."""

    def __init__(self, connection: sqlite3.Connection, *, lease_seconds: int = 300) -> None:
        self._connection = connection
        self._lease_seconds = lease_seconds
        self._lock = threading.Lock()
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS bot_memory_refresh_runs (
                refresh_key TEXT PRIMARY KEY,
                status TEXT NOT NULL,
                scheduled_for TEXT NOT NULL,
                claimed_at TEXT NOT NULL,
                details_json TEXT NOT NULL DEFAULT '{}'
            )
            """
        )
        columns = {row[1] for row in self._connection.execute("PRAGMA table_info(bot_memory_refresh_runs)")}
        if "claimed_at" not in columns:
            self._connection.execute(
                "ALTER TABLE bot_memory_refresh_runs ADD COLUMN claimed_at TEXT NOT NULL DEFAULT ''"
            )
        self._connection.commit()

    def claim(
        self, key: str, scheduled_for: datetime, now: datetime | None = None
    ) -> bool:
        current = now or datetime.now(timezone.utc)
        with self._lock:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                row = self._connection.execute(
                    "SELECT status, claimed_at FROM bot_memory_refresh_runs WHERE refresh_key=?",
                    (key,),
                ).fetchone()
                if row and row[0] == "succeeded":
                    self._connection.commit()
                    return False
                if row and row[0] == "running" and row[1]:
                    claimed_at = datetime.fromisoformat(row[1])
                    if (current - claimed_at).total_seconds() < self._lease_seconds:
                        self._connection.commit()
                        return False
                if row:
                    self._connection.execute(
                        "UPDATE bot_memory_refresh_runs SET status='running', scheduled_for=?, claimed_at=? WHERE refresh_key=?",
                        (scheduled_for.isoformat(), current.isoformat(), key),
                    )
                else:
                    self._connection.execute(
                        "INSERT INTO bot_memory_refresh_runs(refresh_key,status,scheduled_for,claimed_at) VALUES(?,?,?,?)",
                        (key, "running", scheduled_for.isoformat(), current.isoformat()),
                    )
                self._connection.commit()
                return True
            except Exception:
                self._connection.rollback()
                raise

    def finish(self, key: str, status: str, details: Mapping[str, Any] = ()) -> None:
        import json

        with self._lock, self._connection:
            self._connection.execute(
                "UPDATE bot_memory_refresh_runs SET status=?, details_json=? WHERE refresh_key=?",
                (status, json.dumps(dict(details), sort_keys=True), key),
            )


class MemoryRefreshScheduler:
    """Run a Bot's daily refresh once, with retry after failed execution.

    ``refresh_service`` has the signature
    ``Callable[[MemoryRefreshRequest], MemoryRefreshExecution]``.  It must
    source only approved memory and return ``approved_only=True`` only after a
    successful write.  No service means ``unavailable`` rather than a fake
    refresh result.
    """

    def __init__(
        self,
        refresh_service: Callable[[MemoryRefreshRequest], MemoryRefreshExecution | Mapping[str, Any]] | None,
        ledger: RefreshLedger,
        *,
        clock: Callable[[], datetime] | None = None,
        scope: str = "global",
    ) -> None:
        if not isinstance(scope, str) or not scope.strip():
            raise ValueError("scope must be a non-empty team or global identifier")
        self.refresh_service = refresh_service
        self.ledger = ledger
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.scope = scope

    def run_once(self, bot: BotDefinition, now: datetime | None = None) -> MemoryRefreshResult:
        if bot.memory_refresh_time is None:
            return MemoryRefreshResult("disabled", bot.bot_id, bot.version, reason="not configured")
        if self.refresh_service is None:
            return MemoryRefreshResult("unavailable", bot.bot_id, bot.version, reason="no refresh service")
        current = now or self.clock()
        if current.tzinfo is None or current.utcoffset() is None:
            raise ValueError("clock must return an aware datetime")
        zone = ZoneInfo(bot.memory_refresh_timezone)
        local = current.astimezone(zone)
        hour, minute = (int(part) for part in bot.memory_refresh_time.split(":"))
        due = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if local < due:
            return MemoryRefreshResult(
                "not_due", bot.bot_id, bot.version, local.date().isoformat(), due.isoformat()
            )
        local_date = local.date().isoformat()
        key = f"{self.scope}:{bot.bot_id}:{local_date}"
        if not self.ledger.claim(key, due, current):
            return MemoryRefreshResult(
                "skipped_duplicate", bot.bot_id, bot.version, local_date, due.isoformat()
            )
        request = MemoryRefreshRequest(bot, due, local_date, key)
        try:
            execution = MemoryRefreshExecution.from_value(self.refresh_service(request))
            if not execution.approved_only:
                self.ledger.finish(key, "failed", {"reason": "unapproved content"})
                return MemoryRefreshResult(
                    "rejected_unapproved", bot.bot_id, bot.version, local_date, due.isoformat(), execution,
                    "refresh service did not confirm approved-only content",
                )
            if not execution.refreshed:
                self.ledger.finish(key, "failed", execution.details)
                return MemoryRefreshResult(
                    "failed", bot.bot_id, bot.version, local_date, due.isoformat(), execution,
                    "refresh service did not confirm a write",
                )
            self.ledger.finish(key, "succeeded", execution.details)
            return MemoryRefreshResult(
                "refreshed", bot.bot_id, bot.version, local_date, due.isoformat(), execution
            )
        except Exception as exc:
            self.ledger.finish(key, "failed", {"error": type(exc).__name__})
            return MemoryRefreshResult(
                "failed", bot.bot_id, bot.version, local_date, due.isoformat(), reason=str(exc)
            )
