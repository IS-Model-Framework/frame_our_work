"""Small, reviewable cognitive records for Bot runs.

This module keeps observations separate from shared Bot definitions.  It has no
network or model dependency; callers provide a storage implementation (the
in-memory implementation is intended for local orchestration and tests).
"""

from __future__ import annotations

import re
from collections.abc import Mapping, MutableMapping
from dataclasses import dataclass
from datetime import datetime, timezone
from types import MappingProxyType
from typing import Any, Protocol

from .domain import digest_json

__all__ = [
    "CognitiveError",
    "CognitiveRecord",
    "CognitiveStore",
    "InMemoryCognitiveStore",
    "ReadonlySnapshot",
    "SnapshotRef",
    "CognitiveManager",
]

_ABSOLUTE_PATH = re.compile(r"^(?:[A-Za-z]:[\\/]|/|\\\\)")


class CognitiveError(ValueError):
    """A review or scope rule rejected a cognitive operation."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _require_text(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise CognitiveError(f"{name} is required")
    return value.strip()


def _require_scope(value: Any) -> str:
    scope = _require_text(value, "scope")
    if not re.fullmatch(r"(?:account|team):[A-Za-z0-9][A-Za-z0-9._-]{0,127}", scope):
        raise CognitiveError("scope must be account:<id> or team:<id>")
    return scope


def _require_version(value: Any) -> int:
    if type(value) is not int or value < 1:
        raise CognitiveError("bot_version must be a positive integer")
    return value


def _redacted(value: Mapping[str, Any]) -> bool:
    """Reject obvious credential/path fields instead of silently rewriting them."""
    forbidden = (
        "api_key",
        "apikey",
        "authorization",
        "password",
        "secret",
        "token",
        "credential",
        "localref",
        "local_ref",
        "agent_source",
        "agentsource",
        "route_id",
        "routeid",
        "path",
    )
    for key, item in value.items():
        normalized = str(key).replace("-", "_").lower()
        if any(word in normalized for word in forbidden):
            return False
        if isinstance(item, Mapping) and not _redacted(item):
            return False
        if isinstance(item, (list, tuple)) and any(
            (isinstance(child, Mapping) and not _redacted(child))
            or (isinstance(child, str) and _ABSOLUTE_PATH.match(child.strip()))
            for child in item
        ):
            return False
        if isinstance(item, str) and _ABSOLUTE_PATH.match(item.strip()):
            return False
    return True


@dataclass(frozen=True)
class CognitiveRecord:
    record_id: str
    task_id: str
    bot_id: str
    bot_version: int
    scope: str
    status: str
    evidence_digest: str
    observation: Mapping[str, Any]
    created_at: str
    redacted: bool = True
    approved_by: str | None = None
    snapshot_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "recordId": self.record_id,
            "taskId": self.task_id,
            "botId": self.bot_id,
            "botVersion": self.bot_version,
            "scope": self.scope,
            "status": self.status,
            "evidenceDigest": self.evidence_digest,
            "observation": dict(self.observation),
            "createdAt": self.created_at,
            "redacted": self.redacted,
            "approvedBy": self.approved_by,
            "snapshotId": self.snapshot_id,
        }


@dataclass(frozen=True)
class SnapshotRef:
    snapshot_id: str
    bot_id: str
    bot_version: int
    scope: str
    version: int
    record_ids: tuple[str, ...]
    content_digest: str
    created_at: str
    revoked: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "snapshotId": self.snapshot_id,
            "botId": self.bot_id,
            "botVersion": self.bot_version,
            "scope": self.scope,
            "version": self.version,
            "recordIds": list(self.record_ids),
            "contentDigest": self.content_digest,
            "createdAt": self.created_at,
            "revoked": self.revoked,
        }


@dataclass(frozen=True)
class ReadonlySnapshot:
    ref: SnapshotRef
    entries: tuple[Mapping[str, Any], ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "ref": self.ref.to_dict(),
            "entries": [dict(entry) for entry in self.entries],
        }


class CognitiveStore(Protocol):
    """Minimal persistence contract for a service-backed implementation."""

    def put_record(self, record: CognitiveRecord) -> CognitiveRecord: ...

    def get_record(self, record_id: str) -> CognitiveRecord | None: ...

    def get_task_record(self, scope: str, task_id: str) -> CognitiveRecord | None: ...

    def put_snapshot(
        self, ref: SnapshotRef, entries: tuple[Mapping[str, Any], ...]
    ) -> SnapshotRef: ...

    def get_snapshot(self, snapshot_id: str) -> ReadonlySnapshot | None: ...

    def get_latest_snapshot(
        self, bot_id: str, bot_version: int, scope: str
    ) -> ReadonlySnapshot | None: ...

    def revoke_snapshot(self, snapshot_id: str) -> SnapshotRef: ...

    def put_cognitive_record(
        self,
        record: Mapping[str, Any],
        *,
        actor: str,
        team_id: str,
        account_id: str,
        publish: bool = False,
        confirm: bool = False,
    ) -> Mapping[str, Any]: ...

    def get_cognitive_record(
        self, record_id: str, *, team_id: str, account_id: str, include_private: bool = False
    ) -> Mapping[str, Any] | None: ...

    def list_cognitive_records(
        self,
        *,
        team_id: str,
        account_id: str,
        task_id: str | None = None,
        bot_id: str | None = None,
        status: str | None = None,
    ) -> list[Mapping[str, Any]]: ...

    def put_cognitive_snapshot(
        self,
        snapshot: Mapping[str, Any],
        *,
        actor: str,
        team_id: str,
        account_id: str,
        confirm: bool = True,
    ) -> Mapping[str, Any]: ...

    def get_cognitive_snapshot(
        self, snapshot_id: str, *, team_id: str, account_id: str
    ) -> Mapping[str, Any] | None: ...

    def get_latest_cognitive_snapshot(
        self,
        bot_id: str,
        bot_version: int,
        *,
        team_id: str,
        account_id: str,
    ) -> Mapping[str, Any] | None: ...

    def revoke_cognitive_snapshot(
        self, snapshot_id: str, *, actor: str, team_id: str, account_id: str
    ) -> Mapping[str, Any]: ...


class InMemoryCognitiveStore:
    """Atomic-by-lock local fake matching the service storage protocol."""

    def __init__(self) -> None:
        from threading import RLock

        self._lock = RLock()
        self._records: MutableMapping[str, CognitiveRecord] = {}
        self._tasks: MutableMapping[tuple[str, str], str] = {}
        self._snapshots: MutableMapping[str, ReadonlySnapshot] = {}

    def put_record(self, record: CognitiveRecord) -> CognitiveRecord:
        with self._lock:
            key = (record.scope, record.task_id)
            prior_id = self._tasks.get(key)
            if prior_id is not None:
                return self._records[prior_id]
            self._records[record.record_id] = record
            self._tasks[key] = record.record_id
            return record

    def get_record(self, record_id: str) -> CognitiveRecord | None:
        with self._lock:
            return self._records.get(record_id)

    def get_task_record(self, scope: str, task_id: str) -> CognitiveRecord | None:
        with self._lock:
            record_id = self._tasks.get((scope, task_id))
            return self._records.get(record_id) if record_id else None

    def put_snapshot(
        self, ref: SnapshotRef, entries: tuple[Mapping[str, Any], ...]
    ) -> SnapshotRef:
        with self._lock:
            self._snapshots[ref.snapshot_id] = ReadonlySnapshot(
                ref, tuple(MappingProxyType(dict(entry)) for entry in entries)
            )
            return ref

    def get_snapshot(self, snapshot_id: str) -> ReadonlySnapshot | None:
        with self._lock:
            return self._snapshots.get(snapshot_id)

    def get_latest_snapshot(
        self, bot_id: str, bot_version: int, scope: str
    ) -> ReadonlySnapshot | None:
        with self._lock:
            candidates = [
                item
                for item in self._snapshots.values()
                if item.ref.bot_id == bot_id
                and item.ref.bot_version == bot_version
                and item.ref.scope == scope
                and not item.ref.revoked
            ]
            return max(candidates, key=lambda item: item.ref.version, default=None)

    def revoke_snapshot(self, snapshot_id: str) -> SnapshotRef:
        with self._lock:
            current = self._snapshots.get(snapshot_id)
            if current is None:
                raise CognitiveError("unknown snapshot")
            ref = SnapshotRef(**{**current.ref.__dict__, "revoked": True})
            self._snapshots[snapshot_id] = ReadonlySnapshot(ref, current.entries)
            return ref

    # Service-facing names used by team_data/FowStore adapters.
    put_cognitive_record = put_record
    get_cognitive_record = get_record
    list_cognitive_record = get_task_record
    put_cognitive_snapshot = put_snapshot
    get_cognitive_snapshot = get_snapshot
    revoke_cognitive_snapshot = revoke_snapshot


class CognitiveManager:
    """Reviewable observe/approve/revoke/inject facade."""

    def __init__(
        self,
        store: CognitiveStore | None = None,
        *,
        actor: str | None = None,
        team_id: str | None = None,
        account_id: str | None = None,
        authorizer=None,
    ) -> None:
        self.store = store or InMemoryCognitiveStore()
        self.actor = actor
        self.team_id = team_id
        self.account_id = account_id
        self.authorizer = authorizer
        self._snapshot_refs: dict[str, SnapshotRef] = {}

    @property
    def _service_store(self) -> bool:
        return hasattr(self.store, "list_cognitive_records")

    def _context(self) -> tuple[str, str, str]:
        if not all(isinstance(value, str) and value.strip() for value in (self.actor, self.team_id, self.account_id)):
            raise CognitiveError("trusted actor, team_id and account_id are required")
        return self.actor, self.team_id, self.account_id

    @staticmethod
    def _record_from_value(value: CognitiveRecord | Mapping[str, Any] | None) -> CognitiveRecord | None:
        if value is None or isinstance(value, CognitiveRecord):
            return value
        if not isinstance(value, Mapping):
            raise CognitiveError("cognitive storage returned an invalid record")
        return CognitiveRecord(
            record_id=str(value.get("recordId", value.get("record_id"))),
            task_id=str(value.get("taskId", value.get("task_id"))),
            bot_id=str(value.get("botId", value.get("bot_id"))),
            bot_version=int(value.get("botVersion", value.get("bot_version"))),
            scope=str(value.get("scope") or "private"),
            status=str(value.get("status") or "observation"),
            evidence_digest=str(value.get("evidenceDigest", value.get("evidence_digest"))),
            observation=MappingProxyType(dict(value.get("observation") or {})),
            created_at=str(value.get("createdAt", value.get("created_at") or _now())),
            redacted=True,
            approved_by=value.get("approvedBy", value.get("approved_by")),
            snapshot_id=value.get("snapshotId", value.get("snapshot_id")),
        )

    @staticmethod
    def _snapshot_from_value(
        value: SnapshotRef | Mapping[str, Any] | None,
        *,
        scope: str | None = None,
    ) -> SnapshotRef | None:
        if value is None or isinstance(value, SnapshotRef):
            return value
        if not isinstance(value, Mapping):
            raise CognitiveError("cognitive storage returned an invalid snapshot")
        bot_id = value.get("botId", value.get("bot_id"))
        bot_version = value.get("botVersion", value.get("bot_version"))
        if not bot_id or type(bot_version) is not int:
            raise CognitiveError("cognitive snapshot is missing botId/botVersion")
        return SnapshotRef(
            snapshot_id=str(value.get("snapshotId", value.get("snapshot_id"))),
            bot_id=str(bot_id),
            bot_version=int(bot_version),
            scope=scope or str(value.get("scope") or ""),
            version=int(value.get("version") or 1),
            record_ids=(str(value.get("recordId", value.get("record_id"))),),
            content_digest=digest_json(value.get("observation") or {}),
            created_at=str(value.get("createdAt", value.get("created_at") or _now())),
            revoked=bool(value.get("revoked", False)),
        )

    def _call(self, modern: str, legacy: str, *args):
        method = getattr(self.store, modern, None) or getattr(self.store, legacy, None)
        if method is None:
            raise CognitiveError(f"cognitive storage is missing {modern}")
        return method(*args)

    def _record(self, record_id: str):
        if self._service_store:
            _, team_id, account_id = self._context()
            try:
                value = self.store.get_cognitive_record(
                    record_id,
                    team_id=team_id,
                    account_id=account_id,
                    include_private=True,
                )
            except Exception as exc:
                if exc.__class__.__name__ == "StoreError":
                    return None
                raise
            return self._record_from_value(value)
        return self._record_from_value(self._call("get_cognitive_record", "get_record", record_id))

    def _task_record(self, scope: str, task_id: str):
        if self._service_store:
            _, team_id, account_id = self._context()
            rows = self.store.list_cognitive_records(
                team_id=team_id, account_id=account_id, task_id=task_id
            )
            return self._record_from_value(rows[0]) if rows else None
        method = getattr(self.store, "get_task_record", None)
        if method is not None:
            return method(scope, task_id)
        method = getattr(self.store, "list_cognitive_record", None)
        if method is None:
            raise CognitiveError("cognitive storage is missing list_cognitive_record")
        # The service contract accepts the trusted scope and task id filter.
        result = method(scope=scope, task_id=task_id)
        if isinstance(result, (list, tuple)):
            return result[0] if result else None
        return self._record_from_value(result)

    def _authorize(self, action: str, actor: str, scope: str) -> None:
        if self.authorizer is not None and not self.authorizer(action, actor, scope):
            raise CognitiveError(f"{action} is not authorized")

    def observe(
        self,
        task_id: str,
        *,
        bot_id: str,
        bot_version: int,
        scope: str,
        evidence: Mapping[str, Any] | None = None,
    ) -> CognitiveRecord | None:
        task_id = _require_text(task_id, "task_id")
        bot_id = _require_text(bot_id, "bot_id")
        scope = _require_scope(scope)
        bot_version = _require_version(bot_version)
        existing = self._task_record(scope, task_id)
        if existing is not None:
            return existing
        if not isinstance(evidence, Mapping) or not (
            evidence.get("verified") is True or evidence.get("verifiable") is True
        ):
            return None
        if not _redacted(evidence):
            raise CognitiveError("observation must be redacted before storage")
        digest = digest_json(evidence)
        record_id = "cog_" + digest_json([scope, task_id, digest])[:24]
        record = CognitiveRecord(
            record_id=record_id,
            task_id=task_id,
            bot_id=bot_id,
            bot_version=bot_version,
            scope=scope,
            status="observation",
            evidence_digest=digest,
            observation=MappingProxyType(dict(evidence)),
            created_at=_now(),
        )
        if self._service_store:
            actor, team_id, account_id = self._context()
            payload = record.to_dict()
            payload["scope"] = "private"
            stored = self.store.put_cognitive_record(
                payload,
                actor=actor,
                team_id=team_id,
                account_id=account_id,
                publish=False,
                confirm=False,
            )
            return self._record_from_value(stored)
        return self._record_from_value(self._call("put_cognitive_record", "put_record", record))

    def complete_task(
        self,
        task_id: str,
        *,
        bot_id: str,
        bot_version: int,
        scope: str,
        evidence: Mapping[str, Any] | None = None,
    ) -> CognitiveRecord | None:
        """End-of-task hook; absent or unverifiable evidence creates nothing."""
        return self.observe(
            task_id,
            bot_id=bot_id,
            bot_version=bot_version,
            scope=scope,
            evidence=evidence,
        )

    def review(self, record_id: str) -> CognitiveRecord | None:
        """Return the immutable local record for an explicit review action."""
        return self._record(_require_text(record_id, "record_id"))

    def approve(
        self,
        record_id: str,
        *,
        actor: str,
        scope: str,
        redacted: bool = True,
        version: int | None = None,
    ) -> SnapshotRef:
        actor = _require_text(actor, "actor")
        scope = _require_scope(scope)
        self._authorize("approve", actor, scope)
        record = self._record(_require_text(record_id, "record_id"))
        if record is None:
            raise CognitiveError("unknown cognitive record")
        if record.status == "revoked":
            raise CognitiveError("revoked record cannot be approved")
        if redacted is not True or not _redacted(record.observation):
            raise CognitiveError("approval requires redacted content")
        snap_version = version if version is not None else 1
        snap_version = _require_version(snap_version)
        payload = {
            "recordId": record.record_id,
            "taskId": record.task_id,
            "botId": record.bot_id,
            "botVersion": record.bot_version,
            "scope": scope,
            "observation": dict(record.observation),
        }
        digest = digest_json(payload)
        snapshot_id = "snap_" + digest_json([record.record_id, scope, snap_version])[:24]
        ref = SnapshotRef(
            snapshot_id=snapshot_id,
            bot_id=record.bot_id,
            bot_version=record.bot_version,
            scope=scope,
            version=snap_version,
            record_ids=(record.record_id,),
            content_digest=digest,
            created_at=_now(),
        )
        if self._service_store:
            trusted_actor, _, account_id = self._context()
            if actor != trusted_actor:
                raise CognitiveError("actor does not match trusted session")
            if not scope.startswith("team:"):
                raise CognitiveError("service snapshots require a team scope")
            team_id = scope.split(":", 1)[1]
            stored = self.store.put_cognitive_snapshot(
                {
                    "snapshotId": ref.snapshot_id,
                    "recordId": record.record_id,
                    "taskId": record.task_id,
                    "version": ref.version,
                    "botId": record.bot_id,
                    "botVersion": record.bot_version,
                    "observation": dict(record.observation),
                },
                actor=trusted_actor,
                team_id=team_id,
                account_id=account_id,
                confirm=True,
            )
            result = self._snapshot_from_value(stored, scope=scope)
            if result is None:
                raise CognitiveError("cognitive storage returned no snapshot")
            self._snapshot_refs[result.snapshot_id] = result
            return result
        result = self._call("put_cognitive_snapshot", "put_snapshot", ref, (payload,))
        self._snapshot_refs[ref.snapshot_id] = ref
        return result

    def revoke(self, snapshot_id: str, *, actor: str) -> SnapshotRef | Mapping[str, Any]:
        actor = _require_text(actor, "actor")
        snapshot_id = _require_text(snapshot_id, "snapshot_id")
        if self._service_store:
            trusted_actor, team_id, account_id = self._context()
            if actor != trusted_actor:
                raise CognitiveError("actor does not match trusted session")
            self._authorize("revoke", actor, f"team:{team_id}")
            result = self.store.revoke_cognitive_snapshot(
                snapshot_id,
                actor=trusted_actor,
                team_id=team_id,
                account_id=account_id,
            )
            prior = self._snapshot_refs.get(snapshot_id)
            if prior is not None:
                revoked = SnapshotRef(**{**prior.__dict__, "revoked": True})
                self._snapshot_refs[snapshot_id] = revoked
                return revoked
            return result
        current = self._call("get_cognitive_snapshot", "get_snapshot", snapshot_id)
        if current is None:
            raise CognitiveError("unknown snapshot")
        self._authorize("revoke", actor, current.ref.scope)
        return self._call("revoke_cognitive_snapshot", "revoke_snapshot", snapshot_id)

    def inject(self, bot_id: str, bot_version: int, scope: str) -> ReadonlySnapshot | None:
        bot_id = _require_text(bot_id, "bot_id")
        scope = _require_scope(scope)
        bot_version = _require_version(bot_version)
        if self._service_store:
            _, trusted_team, account_id = self._context()
            if not scope.startswith("team:") or scope.split(":", 1)[1] != trusted_team:
                return None
            getter = getattr(self.store, "get_latest_cognitive_snapshot", None)
            if getter is None:
                raise CognitiveError(
                    "cognitive storage lacks trusted bot/version snapshot selection"
                )
            value = getter(
                bot_id,
                bot_version,
                team_id=trusted_team,
                account_id=account_id,
            )
            if value is None:
                return None
            returned_bot_id = value.get("botId", value.get("bot_id"))
            returned_version = value.get("botVersion", value.get("bot_version"))
            if returned_bot_id != bot_id or type(returned_version) is not int or returned_version != bot_version:
                raise CognitiveError("cognitive snapshot bot/version validation failed")
            ref = self._snapshot_from_value(
                value,
                scope=scope,
            )
            if ref is None or ref.bot_id != bot_id or ref.bot_version != bot_version:
                raise CognitiveError("cognitive snapshot bot/version validation failed")
            entry = MappingProxyType(
                {
                    "snapshotId": ref.snapshot_id,
                    "recordId": value.get("recordId"),
                    "taskId": value.get("taskId"),
                    "botId": ref.bot_id,
                    "botVersion": ref.bot_version,
                    "version": ref.version,
                    "observation": MappingProxyType(dict(value.get("observation") or {})),
                    "approvedBy": value.get("approvedBy"),
                    "createdAt": value.get("createdAt"),
                    "revoked": bool(value.get("revoked", False)),
                }
            )
            if ref.revoked:
                return None
            return ReadonlySnapshot(ref, (entry,))
        method = getattr(self.store, "get_latest_snapshot", None)
        if method is not None:
            snapshot = method(bot_id, bot_version, scope)
        else:
            snapshot = self._call(
                "get_cognitive_snapshot", "get_snapshot", bot_id, bot_version, scope
            )
        if snapshot is None or snapshot.ref.revoked:
            return None
        if snapshot.ref.bot_id != bot_id or snapshot.ref.bot_version != bot_version:
            raise CognitiveError("cognitive snapshot bot/version validation failed")
        return snapshot
