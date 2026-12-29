"""Hub-owned memory refresh storage and the real write service.

The Bot package owns scheduling.  This module owns enterprise authorization,
team/Bot/memory isolation, atomic writes, and durable refresh receipts.
"""

from __future__ import annotations

import json
import os
import re
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping
from zoneinfo import ZoneInfo

from fow.memory_refresh import MemoryRefreshExecution, MemoryRefreshRequest


_SAFE_COMPONENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")


def _safe_component(value: str, label: str) -> str:
    value = str(value or "")
    if not _SAFE_COMPONENT.fullmatch(value) or value in {".", ".."}:
        raise ValueError(f"invalid {label}")
    return value


class HubMemoryRefreshStore:
    """Durable authorization/material/receipt store backed by Hub's SQLite DB."""

    def __init__(self, connection, memory_root: str | Path):
        self.connection = connection
        self.memory_root = Path(memory_root).resolve()
        self.memory_root.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS memory_refresh_materials(
                corp TEXT NOT NULL, team TEXT NOT NULL, material_id TEXT NOT NULL,
                version INTEGER NOT NULL, memory_ref TEXT NOT NULL, content TEXT NOT NULL,
                source_member TEXT NOT NULL, retired INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                PRIMARY KEY(corp,team,material_id,version)
            );
            CREATE TABLE IF NOT EXISTS memory_refresh_authorizations(
                corp TEXT NOT NULL, team TEXT NOT NULL, bot_id TEXT NOT NULL,
                memory_ref TEXT NOT NULL, material_id TEXT NOT NULL, material_version INTEGER NOT NULL,
                approval_id TEXT NOT NULL, approved_by TEXT NOT NULL, status TEXT NOT NULL,
                expires_at TEXT, revoked_at TEXT, created_at TEXT NOT NULL,
                PRIMARY KEY(corp,team,bot_id,memory_ref,material_id,material_version),
                UNIQUE(approval_id)
            );
            CREATE TABLE IF NOT EXISTS memory_refresh_receipts(
                refresh_key TEXT PRIMARY KEY, corp TEXT NOT NULL, team TEXT NOT NULL,
                bot_id TEXT NOT NULL, status TEXT NOT NULL, last_refreshed_at TEXT,
                next_refresh_at TEXT, last_refresh_error TEXT, last_refresh_entry_count INTEGER,
                scheduled_for TEXT, updated_at TEXT NOT NULL, details_json TEXT NOT NULL DEFAULT '{}'
            );
            """
        )
        self.connection.commit()

    def add_material(self, *, corp: str, team: str, material_id: str, version: int,
                     memory_ref: str, content: Mapping[str, Any] | str,
                     source_member: str, retired: bool = False) -> dict[str, Any]:
        _safe_component(corp, "corp")
        _safe_component(team, "team")
        _safe_component(material_id, "material_id")
        _safe_component(memory_ref, "memory_ref")
        if type(version) is not int or version < 1:
            raise ValueError("version must be a positive integer")
        if not str(source_member).strip():
            raise ValueError("source_member is required")
        encoded = json.dumps(content, sort_keys=True, separators=(",", ":")) if isinstance(content, (dict, list)) else str(content)
        if not encoded.strip():
            raise ValueError("material content must not be empty")
        now = datetime.now(timezone.utc).isoformat()
        with self.lock, self.connection:
            self.connection.execute(
                "INSERT OR REPLACE INTO memory_refresh_materials VALUES(?,?,?,?,?,?,?,?,?)",
                (corp, team, material_id, version, memory_ref, encoded, source_member, int(retired), now),
            )
        return {"materialId": material_id, "version": version, "memoryRef": memory_ref}

    def authorize(self, *, corp: str, team: str, bot_id: str, memory_ref: str,
                  material_id: str, material_version: int, approval_id: str,
                  approved_by: str, expires_at: str | None = None) -> dict[str, Any]:
        for value, label in ((corp, "corp"), (team, "team"), (bot_id, "bot_id"),
                             (memory_ref, "memory_ref"), (material_id, "material_id"),
                             (approval_id, "approval_id"), (approved_by, "approved_by")):
            _safe_component(value, label)
        if type(material_version) is not int or material_version < 1:
            raise ValueError("material_version must be a positive integer")
        with self.lock:
            material = self.connection.execute(
                "SELECT memory_ref, retired FROM memory_refresh_materials WHERE corp=? AND team=? AND material_id=? AND version=?",
                (corp, team, material_id, material_version),
            ).fetchone()
            if not material or material["retired"] or material["memory_ref"] != memory_ref:
                raise KeyError("material not found or retired")
            now = datetime.now(timezone.utc).isoformat()
            with self.connection:
                self.connection.execute(
                    "INSERT OR REPLACE INTO memory_refresh_authorizations VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                    (corp, team, bot_id, memory_ref, material_id, material_version,
                     approval_id, approved_by, "approved", expires_at, None, now),
                )
        return {"approvalId": approval_id, "status": "approved", "approvedBy": approved_by}

    def revoke(self, *, corp: str, team: str, bot_id: str, memory_ref: str,
               material_id: str, material_version: int) -> None:
        with self.lock, self.connection:
            self.connection.execute(
                "UPDATE memory_refresh_authorizations SET status='revoked', revoked_at=? WHERE corp=? AND team=? AND bot_id=? AND memory_ref=? AND material_id=? AND material_version=?",
                (datetime.now(timezone.utc).isoformat(), corp, team, bot_id, memory_ref, material_id, material_version),
            )

    def approved_materials(self, *, corp: str, team: str, bot_id: str,
                           memory_ref: str, now: datetime | None = None) -> list[dict[str, Any]]:
        current = (now or datetime.now(timezone.utc)).isoformat()
        with self.lock:
            rows = self.connection.execute(
                """
                SELECT m.material_id, m.version, m.memory_ref, m.content
                FROM memory_refresh_materials m
                JOIN memory_refresh_authorizations a
                  ON a.corp=m.corp AND a.team=m.team AND a.material_id=m.material_id
                 AND a.material_version=m.version AND a.memory_ref=m.memory_ref
                WHERE m.corp=? AND m.team=? AND a.bot_id=? AND m.memory_ref=?
                  AND m.retired=0 AND a.status='approved' AND a.revoked_at IS NULL
                  AND (a.expires_at IS NULL OR a.expires_at>?)
                ORDER BY m.material_id, m.version
                """,
                (corp, team, bot_id, memory_ref, current),
            ).fetchall()
        return [dict(row) for row in rows]

    def receipt(self, refresh_key: str) -> dict[str, Any] | None:
        with self.lock:
            row = self.connection.execute(
                "SELECT * FROM memory_refresh_receipts WHERE refresh_key=?", (refresh_key,)
            ).fetchone()
        if not row:
            return None
        result = dict(row)
        result["details"] = json.loads(result.pop("details_json") or "{}")
        return result

    def latest_receipt(self, *, corp: str, team: str, bot_id: str) -> dict[str, Any] | None:
        with self.lock:
            row = self.connection.execute(
                "SELECT * FROM memory_refresh_receipts WHERE corp=? AND team=? AND bot_id=? ORDER BY updated_at DESC LIMIT 1",
                (corp, team, bot_id),
            ).fetchone()
        if not row:
            return None
        result = dict(row)
        result["details"] = json.loads(result.pop("details_json") or "{}")
        return result

    def record_receipt(self, *, refresh_key: str, corp: str, team: str, bot_id: str,
                       status: str, scheduled_for: str | None = None,
                       last_refreshed_at: str | None = None,
                       next_refresh_at: str | None = None,
                       error: str | None = None, entry_count: int | None = None,
                       details: Mapping[str, Any] | None = None) -> None:
        with self.lock, self.connection:
            self.connection.execute(
                """
                INSERT INTO memory_refresh_receipts
                (refresh_key,corp,team,bot_id,status,last_refreshed_at,next_refresh_at,last_refresh_error,last_refresh_entry_count,scheduled_for,updated_at,details_json)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(refresh_key) DO UPDATE SET status=excluded.status,
                  last_refreshed_at=COALESCE(excluded.last_refreshed_at,memory_refresh_receipts.last_refreshed_at),
                  next_refresh_at=excluded.next_refresh_at,last_refresh_error=excluded.last_refresh_error,
                  last_refresh_entry_count=excluded.last_refresh_entry_count,scheduled_for=excluded.scheduled_for,
                  updated_at=excluded.updated_at,details_json=excluded.details_json
                """,
                (refresh_key, corp, team, bot_id, status, last_refreshed_at, next_refresh_at,
                 error, entry_count, scheduled_for, datetime.now(timezone.utc).isoformat(),
                 json.dumps(dict(details or {}), sort_keys=True)),
            )


class HubMemoryRefreshService:
    """Read approved Hub materials and atomically write one isolated memory file."""

    def __init__(self, store: HubMemoryRefreshStore, *, corp: str, team: str,
                 memory_root: str | Path | None = None, clock=None):
        self.store = store
        self.corp = corp
        self.team = team
        self.memory_root = Path(memory_root).resolve() if memory_root else store.memory_root
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self._locks: dict[Path, threading.Lock] = {}
        self._locks_guard = threading.Lock()

    def _target(self, bot_id: str, memory_ref: str) -> Path:
        corp = _safe_component(self.corp, "corp")
        team = _safe_component(self.team, "team")
        bot = _safe_component(bot_id, "bot_id")
        ref = _safe_component(memory_ref, "memory_ref")
        root = self.memory_root
        target = (root / corp / team / bot / f"{ref}.json").resolve()
        if root not in target.parents:
            raise ValueError("memory target escapes root")
        return target

    def __call__(self, request: MemoryRefreshRequest) -> MemoryRefreshExecution:
        bot = request.bot
        if not bot.memory_ref:
            return MemoryRefreshExecution(False, True, {"count": 0, "error": "memory_ref is not configured"})
        materials = self.store.approved_materials(
            corp=self.corp, team=self.team, bot_id=bot.bot_id,
            memory_ref=bot.memory_ref, now=self.clock(),
        )
        if not materials:
            return MemoryRefreshExecution(False, True, {"count": 0, "error": "no approved active material"})
        target = self._target(bot.bot_id, bot.memory_ref)
        payload = {
            "corp": self.corp,
            "team": self.team,
            "botId": bot.bot_id,
            "memoryRef": bot.memory_ref,
            "refreshKey": request.refresh_key,
            "entries": [
                {"materialId": row["material_id"], "version": row["version"], "content": json.loads(row["content"]) if row["content"].startswith(("{", "[")) else row["content"]}
                for row in materials
            ],
        }
        with self._locks_guard:
            lock = self._locks.setdefault(target, threading.Lock())
        target.parent.mkdir(parents=True, exist_ok=True)
        with lock:
            temp = target.with_name(f".{target.name}.{os.getpid()}.{threading.get_ident()}.tmp")
            temp.write_text(json.dumps(payload, ensure_ascii=False, sort_keys=True), encoding="utf-8")
            os.replace(temp, target)
        return MemoryRefreshExecution(True, True, {"count": len(materials), "path": str(target)})


def next_refresh_at(bot, now: datetime) -> datetime | None:
    if bot.memory_refresh_time is None or bot.memory_refresh_timezone is None:
        return None
    local = now.astimezone(ZoneInfo(bot.memory_refresh_timezone))
    hour, minute = (int(part) for part in bot.memory_refresh_time.split(":"))
    due = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if local >= due:
        due += timedelta(days=1)
    return due
