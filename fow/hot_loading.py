"""Versioned, audited hot-loading for local workflow configuration.

This module only changes the selected in-process configuration record.  It does
not reload Python modules, contact a release service, or dispatch remote work.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Mapping

from .domain import canonical_json, digest_json, utc_now
from .store import FowStore, StoreError

SUPPORTED_KINDS = frozenset({"workflow", "policy", "skill", "config"})
SCHEMA_VERSION = "1"
_CHECKSUM = re.compile(r"^[0-9a-f]{64}$")
_PROTECTED_IDS = frozenset({"soul", "global-policy", "global_policy"})


class HotLoadError(StoreError):
    """Invalid or unsafe hot-load operation."""


@dataclass(frozen=True)
class HotLoadVersion:
    team_id: str
    resource_id: str
    kind: str
    version: str
    payload: Any
    checksum: str
    schema_version: str
    compatibility: Mapping[str, Any]
    protected: bool
    created_by: str
    created_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "teamId": self.team_id,
            "resourceId": self.resource_id,
            "kind": self.kind,
            "version": self.version,
            "payload": self.payload,
            "checksum": self.checksum,
            "schemaVersion": self.schema_version,
            "compatibility": dict(self.compatibility),
            "protected": self.protected,
            "createdBy": self.created_by,
            "createdAt": self.created_at,
        }


class HotLoadRegistry:
    """Persistent local registry with explicit activation and rollback."""

    def __init__(
        self,
        store: FowStore,
        *,
        team_id: str = "default",
        actor: str = "local-user",
        runtime_version: str = SCHEMA_VERSION,
    ) -> None:
        self.store = store
        self.team_id = str(team_id)
        self.actor = str(actor)
        self.runtime_version = str(runtime_version)
        self._ensure_schema()

    def _ensure_schema(self) -> None:
        with self.store.write():
            self.store._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS hot_load_versions (
                    team_id TEXT NOT NULL,
                    resource_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    version_id TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    checksum TEXT NOT NULL,
                    schema_version TEXT NOT NULL,
                    compatibility_json TEXT NOT NULL DEFAULT '{}',
                    protected INTEGER NOT NULL DEFAULT 0,
                    created_by TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY(team_id, resource_id, version_id)
                );
                CREATE TABLE IF NOT EXISTS hot_load_active (
                    team_id TEXT NOT NULL,
                    resource_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    version_id TEXT NOT NULL,
                    activated_by TEXT NOT NULL,
                    activated_at TEXT NOT NULL,
                    PRIMARY KEY(team_id, resource_id),
                    FOREIGN KEY(team_id, resource_id, version_id)
                        REFERENCES hot_load_versions(team_id, resource_id, version_id)
                );
                CREATE TABLE IF NOT EXISTS hot_load_proposals (
                    proposal_id TEXT PRIMARY KEY,
                    team_id TEXT NOT NULL,
                    resource_id TEXT NOT NULL,
                    version_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    proposed_by TEXT NOT NULL,
                    approved_by TEXT,
                    reason TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    approved_at TEXT,
                    UNIQUE(team_id, resource_id, version_id)
                );
                CREATE TABLE IF NOT EXISTS hot_load_activation_history (
                    activation_id TEXT PRIMARY KEY,
                    team_id TEXT NOT NULL,
                    resource_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    version_id TEXT NOT NULL,
                    previous_version_id TEXT,
                    action TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_hot_load_versions
                    ON hot_load_versions(team_id, resource_id, created_at);
                CREATE INDEX IF NOT EXISTS idx_hot_load_history
                    ON hot_load_activation_history(team_id, resource_id, created_at);
                """
            )

    @staticmethod
    def _checksum(payload: Any) -> str:
        return digest_json(payload)

    @staticmethod
    def _normalize_checksum(value: Any) -> str:
        checksum = str(value or "").strip().lower()
        if checksum.startswith("sha256:"):
            checksum = checksum[7:]
        if not _CHECKSUM.fullmatch(checksum):
            raise HotLoadError("checksum must be a SHA-256 hex digest")
        return checksum

    def _protected(self, resource_id: str, kind: str, payload: Any) -> bool:
        if resource_id in _PROTECTED_IDS:
            return True
        if kind == "policy" and isinstance(payload, Mapping):
            scope = str(payload.get("scope") or payload.get("policyScope") or "").lower()
            return scope == "global"
        return False

    def _validate_compatibility(
        self, kind: str, schema_version: str, compatibility: Mapping[str, Any]
    ) -> None:
        runtime = compatibility.get("runtimeVersion", compatibility.get("runtime_version"))
        if runtime is not None and str(runtime) != self.runtime_version:
            raise HotLoadError(
                f"incompatible runtime version: {runtime} (expected {self.runtime_version})"
            )
        schema = compatibility.get("schemaVersion", compatibility.get("schema_version"))
        if schema is not None and str(schema) != schema_version:
            raise HotLoadError("compatibility schemaVersion does not match schemaVersion")
        kinds = compatibility.get("kinds")
        if kinds is not None and (
            not isinstance(kinds, list) or kind not in {str(item) for item in kinds}
        ):
            raise HotLoadError(f"resource kind is not compatible: {kind}")

    def _row_to_version(self, row) -> HotLoadVersion:
        return HotLoadVersion(
            team_id=row["team_id"],
            resource_id=row["resource_id"],
            kind=row["kind"],
            version=row["version_id"],
            payload=json.loads(row["payload_json"]),
            checksum=row["checksum"],
            schema_version=row["schema_version"],
            compatibility=json.loads(row["compatibility_json"] or "{}"),
            protected=bool(row["protected"]),
            created_by=row["created_by"],
            created_at=row["created_at"],
        )

    def _get_version_locked(self, resource_id: str, version: str) -> HotLoadVersion:
        row = self.store._conn.execute(
            "SELECT * FROM hot_load_versions WHERE team_id=? AND resource_id=? AND version_id=?",
            (self.team_id, resource_id, version),
        ).fetchone()
        if row is None:
            raise HotLoadError(f"unknown hot-load version: {resource_id}@{version}")
        result = self._row_to_version(row)
        if self._checksum(result.payload) != result.checksum:
            raise HotLoadError(f"stored checksum validation failed: {resource_id}@{version}")
        return result

    def _audit_locked(self, event_type: str, resource_id: str, payload: Mapping[str, Any]) -> None:
        aggregate_id = f"{self.team_id}:{resource_id}"
        current = self.store._conn.execute(
            "SELECT COALESCE(MAX(version), 0) FROM audit_events WHERE aggregate_type=? AND aggregate_id=?",
            ("hot_load", aggregate_id),
        ).fetchone()[0]
        self.store._audit(
            self.store._conn,
            "hot_load",
            aggregate_id,
            event_type,
            dict(payload),
            int(current) + 1,
        )

    def _approved_proposal_locked(self, resource_id: str, version: str):
        return self.store._conn.execute(
            "SELECT * FROM hot_load_proposals WHERE team_id=? AND resource_id=? AND version_id=? AND status='approved'",
            (self.team_id, resource_id, version),
        ).fetchone()

    def _activate_locked(
        self, item: HotLoadVersion, *, action: str = "activate", approval_id: str | None = None
    ) -> dict[str, Any]:
        active = self.store._conn.execute(
            "SELECT * FROM hot_load_active WHERE team_id=? AND resource_id=?",
            (self.team_id, item.resource_id),
        ).fetchone()
        previous = active["version_id"] if active else None
        if item.protected and self._approved_proposal_locked(item.resource_id, item.version) is None:
            raise HotLoadError("protected resource requires an approved proposal")
        now = utc_now()
        self.store._conn.execute(
            """INSERT INTO hot_load_active(team_id, resource_id, kind, version_id, activated_by, activated_at)
               VALUES(?,?,?,?,?,?)
               ON CONFLICT(team_id, resource_id) DO UPDATE SET kind=excluded.kind,
               version_id=excluded.version_id, activated_by=excluded.activated_by,
               activated_at=excluded.activated_at""",
            (self.team_id, item.resource_id, item.kind, item.version, self.actor, now),
        )
        self.store._conn.execute(
            "INSERT INTO hot_load_activation_history VALUES(?,?,?,?,?,?,?,?,?)",
            (
                self.store._id("hotact"),
                self.team_id,
                item.resource_id,
                item.kind,
                item.version,
                previous,
                action,
                self.actor,
                now,
            ),
        )
        self._audit_locked(
            f"hot_load.{action}",
            item.resource_id,
            {
                "version": item.version,
                "previousVersion": previous,
                "checksum": item.checksum,
                "actor": self.actor,
                "approvalId": approval_id,
            },
        )
        return self.active(item.resource_id)

    def register(
        self,
        resource_id: str,
        kind: str,
        version: str,
        payload: Any,
        *,
        checksum: str | None = None,
        schema_version: str = SCHEMA_VERSION,
        compatibility: Mapping[str, Any] | None = None,
        activate: bool = False,
        propose: bool = False,
        reason: str = "",
    ) -> dict[str, Any]:
        resource_id = str(resource_id or "").strip()
        kind = str(kind or "").strip().lower()
        version = str(version or "").strip()
        schema_version = str(schema_version or "").strip()
        if not resource_id or not version:
            raise HotLoadError("resource_id and version are required")
        if kind not in SUPPORTED_KINDS:
            raise HotLoadError(f"unsupported hot-load kind: {kind}")
        if not schema_version:
            raise HotLoadError("schema_version is required")
        compatibility = dict(compatibility or {})
        self._validate_compatibility(kind, schema_version, compatibility)
        computed = self._checksum(payload)
        if checksum is not None and self._normalize_checksum(checksum) != computed:
            raise HotLoadError("checksum does not match payload")
        protected = self._protected(resource_id, kind, payload)
        with self.store.write():
            existing = self.store._conn.execute(
                "SELECT * FROM hot_load_versions WHERE team_id=? AND resource_id=? AND version_id=?",
                (self.team_id, resource_id, version),
            ).fetchone()
            if existing:
                if existing["checksum"] != computed:
                    raise HotLoadError("version identifier already exists with a different checksum")
                item = self._row_to_version(existing)
            else:
                created_at = utc_now()
                self.store._conn.execute(
                    """INSERT INTO hot_load_versions VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        self.team_id,
                        resource_id,
                        kind,
                        version,
                        canonical_json(payload),
                        computed,
                        schema_version,
                        canonical_json(compatibility),
                        int(protected),
                        self.actor,
                        created_at,
                    ),
                )
                item = HotLoadVersion(
                    self.team_id,
                    resource_id,
                    kind,
                    version,
                    payload,
                    computed,
                    schema_version,
                    compatibility,
                    protected,
                    self.actor,
                    created_at,
                )
                self._audit_locked(
                    "hot_load.version_registered",
                    resource_id,
                    {"version": version, "kind": kind, "checksum": computed, "actor": self.actor},
                )
            proposal = None
            if (activate or propose) and protected:
                proposal = self._create_proposal_locked(item, reason)
            elif activate:
                self._activate_locked(item)
            result = item.to_dict()
            result["activation"] = self.active(resource_id) if not protected and activate else None
            result["proposal"] = proposal
            return result

    def _create_proposal_locked(self, item: HotLoadVersion, reason: str) -> dict[str, Any]:
        existing = self.store._conn.execute(
            "SELECT * FROM hot_load_proposals WHERE team_id=? AND resource_id=? AND version_id=?",
            (self.team_id, item.resource_id, item.version),
        ).fetchone()
        if existing:
            return self._proposal_dict(existing)
        proposal_id = self.store._id("hotproposal")
        created_at = utc_now()
        self.store._conn.execute(
            "INSERT INTO hot_load_proposals VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                proposal_id,
                self.team_id,
                item.resource_id,
                item.version,
                "pending",
                self.actor,
                None,
                str(reason or ""),
                created_at,
                None,
            ),
        )
        self._audit_locked(
            "hot_load.proposed",
            item.resource_id,
            {"proposalId": proposal_id, "version": item.version, "actor": self.actor},
        )
        return self._proposal_dict(
            self.store._conn.execute(
                "SELECT * FROM hot_load_proposals WHERE proposal_id=?", (proposal_id,)
            ).fetchone()
        )

    @staticmethod
    def _proposal_dict(row) -> dict[str, Any]:
        return {
            "proposalId": row["proposal_id"],
            "teamId": row["team_id"],
            "resourceId": row["resource_id"],
            "version": row["version_id"],
            "status": row["status"],
            "proposedBy": row["proposed_by"],
            "approvedBy": row["approved_by"],
            "reason": row["reason"],
            "createdAt": row["created_at"],
            "approvedAt": row["approved_at"],
        }

    def activate(self, resource_id: str, version: str) -> dict[str, Any]:
        with self.store.write():
            item = self._get_version_locked(str(resource_id), str(version))
            return self._activate_locked(item)

    def approve(self, resource_id: str, proposal_id: str) -> dict[str, Any]:
        with self.store.write():
            row = self.store._conn.execute(
                "SELECT * FROM hot_load_proposals WHERE proposal_id=? AND team_id=? AND resource_id=?",
                (str(proposal_id), self.team_id, str(resource_id)),
            ).fetchone()
            if row is None:
                raise HotLoadError("unknown hot-load proposal")
            if row["status"] != "pending":
                raise HotLoadError(f"proposal is not pending: {row['status']}")
            now = utc_now()
            self.store._conn.execute(
                "UPDATE hot_load_proposals SET status='approved', approved_by=?, approved_at=? WHERE proposal_id=?",
                (self.actor, now, proposal_id),
            )
            self._audit_locked(
                "hot_load.approved",
                resource_id,
                {"proposalId": proposal_id, "version": row["version_id"], "actor": self.actor},
            )
            item = self._get_version_locked(resource_id, row["version_id"])
            active = self._activate_locked(item, approval_id=proposal_id)
            proposal = self._proposal_dict(
                self.store._conn.execute(
                    "SELECT * FROM hot_load_proposals WHERE proposal_id=?", (proposal_id,)
                ).fetchone()
            )
            return {"proposal": proposal, "activation": active}

    def rollback(self, resource_id: str, version: str | None = None) -> dict[str, Any]:
        resource_id = str(resource_id)
        with self.store.write():
            active = self.store._conn.execute(
                "SELECT * FROM hot_load_active WHERE team_id=? AND resource_id=?",
                (self.team_id, resource_id),
            ).fetchone()
            if active is None:
                raise HotLoadError("resource has no active version")
            target = str(version) if version is not None else None
            if target is None:
                history = self.store._conn.execute(
                    """SELECT previous_version_id FROM hot_load_activation_history
                       WHERE team_id=? AND resource_id=? AND version_id=? AND previous_version_id IS NOT NULL
                       ORDER BY created_at DESC LIMIT 1""",
                    (self.team_id, resource_id, active["version_id"]),
                ).fetchone()
                target = history["previous_version_id"] if history else None
            if not target:
                raise HotLoadError("no previous hot-load version is available")
            item = self._get_version_locked(resource_id, target)
            return self._activate_locked(item, action="rollback")

    def active(self, resource_id: str | None = None) -> dict[str, Any] | list[dict[str, Any]]:
        with self.store.read():
            query = "SELECT * FROM hot_load_active WHERE team_id=?"
            args: list[Any] = [self.team_id]
            if resource_id is not None:
                query += " AND resource_id=?"
                args.append(str(resource_id))
            query += " ORDER BY resource_id"
            rows = self.store._conn.execute(query, args).fetchall()
            result = []
            for row in rows:
                item = self._get_version_locked(row["resource_id"], row["version_id"])
                result.append(
                    {
                        **item.to_dict(),
                        "activatedBy": row["activated_by"],
                        "activatedAt": row["activated_at"],
                    }
                )
            return result[0] if resource_id is not None and result else (None if resource_id else result)

    def active_payload(self, resource_id: str, *, kind: str | None = None) -> Any | None:
        """Read only the selected, checksum-validated payload for a resource."""
        item = self.active(resource_id)
        if item is None:
            return None
        if kind is not None and item["kind"] != kind:
            raise HotLoadError(f"active resource kind mismatch: {resource_id}")
        return item["payload"]

    def active_payloads(self, *, kind: str | None = None) -> list[dict[str, Any]]:
        """Return selected records for a kind so callers can overlay bounded inputs."""
        records = self.active()
        if kind is not None:
            records = [item for item in records if item["kind"] == kind]
        return records

    def versions(self, resource_id: str) -> list[dict[str, Any]]:
        with self.store.read():
            rows = self.store._conn.execute(
                "SELECT * FROM hot_load_versions WHERE team_id=? AND resource_id=? ORDER BY created_at, version_id",
                (self.team_id, str(resource_id)),
            ).fetchall()
            return [self._row_to_version(row).to_dict() for row in rows]

    def proposals(self, resource_id: str | None = None) -> list[dict[str, Any]]:
        with self.store.read():
            query = "SELECT * FROM hot_load_proposals WHERE team_id=?"
            args: list[Any] = [self.team_id]
            if resource_id is not None:
                query += " AND resource_id=?"
                args.append(str(resource_id))
            query += " ORDER BY created_at"
            return [self._proposal_dict(row) for row in self.store._conn.execute(query, args)]

    def audit(self, resource_id: str | None = None) -> list[dict[str, Any]]:
        with self.store.read():
            query = "SELECT * FROM audit_events WHERE aggregate_type=?"
            args: list[Any] = ["hot_load"]
            if resource_id is not None:
                query += " AND aggregate_id=?"
                args.append(f"{self.team_id}:{resource_id}")
            query += " ORDER BY created_at, version"
            return [
                {
                    "eventId": row["event_id"],
                    "resourceId": row["aggregate_id"].split(":", 1)[-1],
                    "version": row["version"],
                    "eventType": row["event_type"],
                    "payload": json.loads(row["payload_json"]),
                    "createdAt": row["created_at"],
                }
                for row in self.store._conn.execute(query, args)
            ]
