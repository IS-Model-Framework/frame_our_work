"""Tenant-safe projections shared by the local store and the Hub bridge."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping

from .domain import canonical_json, utc_now

SENSITIVE_KEYS = frozenset(
    {
        "api_key",
        "apikey",
        "authorization",
        "cookie",
        "credential",
        "password",
        "secret",
        "token",
        "private_key",
        "agent_source",
        "agentSource",
        "route_id",
        "routeId",
        "path",
        "local_path",
        "localPath",
    }
)
_ABSOLUTE_PATH = re.compile(r"^(?:[A-Za-z]:[\\/]|/|\\\\)")


def _is_sensitive_key(key: object) -> bool:
    normalized = str(key).replace("-", "_").lower()
    return normalized in {item.lower() for item in SENSITIVE_KEYS} or normalized.endswith(
        ("_token", "_secret", "_password", "_key")
    )


def redact(value):
    """Drop secret/path fields while preserving safe event context."""
    if isinstance(value, Mapping):
        return {
            str(key): redact(item)
            for key, item in value.items()
            if not _is_sensitive_key(key)
        }
    if isinstance(value, list):
        return [redact(item) for item in value]
    if isinstance(value, str) and _ABSOLUTE_PATH.match(value.strip()):
        return "[redacted]"
    return value


def validate_safe_projection(value) -> None:
    if isinstance(value, Mapping):
        for key, item in value.items():
            if _is_sensitive_key(key):
                raise ValueError(f"sensitive field is not shareable: {key}")
            validate_safe_projection(item)
    elif isinstance(value, list):
        for item in value:
            validate_safe_projection(item)
    elif isinstance(value, str) and _ABSOLUTE_PATH.match(value.strip()):
        raise ValueError("absolute paths are not shareable")


def project_artifact(payload: Mapping, *, team_id: str, run_id: str | None = None) -> dict:
    """Return an index-only artifact DTO; content and local paths never cross the Hub boundary."""
    if not isinstance(payload, Mapping):
        raise ValueError("artifact must be an object")
    artifact_id = str(payload.get("artifactId") or payload.get("artifact_id") or payload.get("id") or "").strip()
    if not artifact_id:
        raise ValueError("artifactId is required")
    for key in ("content", "path", "localPath", "credentials", "apiKey", "token"):
        if key in payload:
            raise ValueError(f"artifact field is not shareable: {key}")
    ref = payload.get("ref")
    if ref is not None:
        validate_safe_projection({"ref": ref})
    size = payload.get("size", payload.get("byteSize"))
    if size is not None and (type(size) is not int or size < 0):
        raise ValueError("artifact size is invalid")
    return {
        "artifactId": artifact_id,
        "teamId": team_id,
        "runId": run_id or payload.get("runId"),
        "taskId": payload.get("taskId"),
        "caseId": payload.get("caseId"),
        "attemptId": payload.get("attemptId"),
        "name": str(payload.get("name") or artifact_id),
        "size": size,
        "sha256": payload.get("sha256"),
        "contentType": str(payload.get("contentType") or "application/octet-stream"),
        "scope": str(payload.get("scope") or ("team" if payload.get("shared") else "private")),
        "availability": str(
            payload.get("availability")
            or ("available" if payload.get("shared", False) else "local_only")
        ),
        "range": redact(payload.get("range")),
        "ref": ref,
        "updated": utc_now(),
    }


def invitation_key(body: Mapping) -> str:
    """Generate a stable compatibility key for old UI requests without requestId."""
    explicit = body.get("requestId")
    if explicit:
        return str(explicit)
    stable = {
        key: body.get(key)
        for key in ("botId", "botVersion", "memberId", "inviteeMemberId")
        if body.get(key) is not None
    }
    if not stable.get("botId"):
        raise ValueError("botId is required")
    return "compat-" + hashlib.sha256(canonical_json(stable).encode()).hexdigest()


def ensure_team_data_schema(conn) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS fow_run_index(
            corp TEXT NOT NULL, team TEXT NOT NULL, project_id TEXT, task_id TEXT,
            run_id TEXT NOT NULL, case_id TEXT, attempt_id TEXT, updated TEXT NOT NULL,
            PRIMARY KEY(corp, team, run_id)
        );
        CREATE INDEX IF NOT EXISTS fow_run_index_task
            ON fow_run_index(corp, team, task_id, run_id);
        CREATE TABLE IF NOT EXISTS fow_roundtable_members(
            corp TEXT NOT NULL, team TEXT NOT NULL, run_id TEXT NOT NULL,
            member_id TEXT NOT NULL, bot_id TEXT NOT NULL, bot_version INTEGER,
            source TEXT NOT NULL, invited_by TEXT NOT NULL, request_id TEXT NOT NULL,
            request_body TEXT NOT NULL, receipt_id TEXT NOT NULL, created_at TEXT NOT NULL,
            PRIMARY KEY(corp, team, run_id, member_id),
            UNIQUE(corp, team, run_id, request_id)
        );
        CREATE TABLE IF NOT EXISTS fow_cognitive_records(
            record_id TEXT PRIMARY KEY, team_id TEXT NOT NULL, account_id TEXT NOT NULL,
            task_id TEXT NOT NULL, bot_id TEXT NOT NULL, bot_version INTEGER NOT NULL,
            scope TEXT NOT NULL, status TEXT NOT NULL, evidence_digest TEXT NOT NULL,
            observation TEXT NOT NULL, created_at TEXT NOT NULL, approved_by TEXT,
            snapshot_id TEXT, version INTEGER NOT NULL DEFAULT 1,
            UNIQUE(team_id, account_id, scope, task_id)
        );
        CREATE TABLE IF NOT EXISTS fow_cognitive_snapshots(
            snapshot_id TEXT PRIMARY KEY, corp TEXT NOT NULL, team TEXT NOT NULL,
            task_id TEXT NOT NULL, record_id TEXT NOT NULL, bot_id TEXT, bot_version INTEGER,
            version INTEGER NOT NULL,
            content TEXT NOT NULL, approved_by TEXT NOT NULL, visible INTEGER NOT NULL DEFAULT 1,
            revoked INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL,
            UNIQUE(corp, team, task_id, record_id, version)
        );
        CREATE TABLE IF NOT EXISTS fow_cognitive_bindings(
            record_id TEXT PRIMARY KEY, corp TEXT NOT NULL, team TEXT NOT NULL,
            account_id TEXT NOT NULL, task_id TEXT NOT NULL, bot_id TEXT NOT NULL,
            bot_version INTEGER NOT NULL, approved_by TEXT NOT NULL, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS fow_cognitive_reviews(
            review_id TEXT PRIMARY KEY, corp TEXT NOT NULL, team TEXT NOT NULL,
            run_id TEXT NOT NULL, task_id TEXT NOT NULL, record_id TEXT NOT NULL,
            bot_id TEXT NOT NULL, bot_version INTEGER NOT NULL,
            evidence_digest TEXT NOT NULL, observation TEXT NOT NULL,
            status TEXT NOT NULL, submitted_by TEXT NOT NULL, approved_by TEXT,
            snapshot_id TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
            UNIQUE(corp, team, run_id, task_id)
        );
        CREATE INDEX IF NOT EXISTS fow_cognitive_reviews_team_status
            ON fow_cognitive_reviews(corp, team, status, created_at);
        CREATE TABLE IF NOT EXISTS fow_trusted_run_bindings(
            corp TEXT NOT NULL, team TEXT NOT NULL, run_id TEXT NOT NULL,
            task_id TEXT NOT NULL, bot_id TEXT NOT NULL, bot_version INTEGER NOT NULL,
            source_kind TEXT NOT NULL, source_digest TEXT NOT NULL, created_at TEXT NOT NULL,
            PRIMARY KEY(corp, team, run_id)
        );
        CREATE TABLE IF NOT EXISTS fow_trusted_executions(
            execution_id TEXT PRIMARY KEY, binding_id TEXT UNIQUE,
            corp TEXT NOT NULL, team TEXT NOT NULL, service_id TEXT NOT NULL,
            run_id TEXT NOT NULL, task_id TEXT NOT NULL, case_id TEXT,
            attempt_id TEXT NOT NULL, node_id TEXT NOT NULL,
            bot_id TEXT NOT NULL, bot_version INTEGER NOT NULL,
            graph_digest TEXT NOT NULL, status TEXT NOT NULL,
            created_at TEXT NOT NULL, bound_at TEXT, revoked_at TEXT,
            UNIQUE(corp, team, run_id, attempt_id, node_id)
        );
        CREATE INDEX IF NOT EXISTS fow_trusted_executions_run
            ON fow_trusted_executions(corp, team, run_id, status);
        CREATE TABLE IF NOT EXISTS fow_artifact_blobs(
            corp TEXT NOT NULL, team TEXT NOT NULL, sha256 TEXT NOT NULL,
            size INTEGER NOT NULL, content_type TEXT NOT NULL, content_blob BLOB NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY(corp, team, sha256)
        );
        CREATE TABLE IF NOT EXISTS fow_artifact_content(
            corp TEXT NOT NULL, team TEXT NOT NULL, artifact_id TEXT NOT NULL,
            run_id TEXT NOT NULL, sha256 TEXT NOT NULL, created_at TEXT NOT NULL,
            PRIMARY KEY(corp, team, run_id, artifact_id),
            FOREIGN KEY(corp, team, sha256) REFERENCES fow_artifact_blobs(corp, team, sha256)
        );
        CREATE INDEX IF NOT EXISTS fow_artifact_content_team_time
            ON fow_artifact_content(corp, team, created_at);
        """
    )
    artifact_content_pk = {
        row[1]: row[5]
        for row in conn.execute("PRAGMA table_info(fow_artifact_content)")
    }
    if artifact_content_pk and artifact_content_pk.get("artifact_id") != 4:
        conn.executescript(
            """
            ALTER TABLE fow_artifact_content RENAME TO fow_artifact_content_legacy;
            CREATE TABLE fow_artifact_content(
                corp TEXT NOT NULL, team TEXT NOT NULL, artifact_id TEXT NOT NULL,
                run_id TEXT NOT NULL, sha256 TEXT NOT NULL, created_at TEXT NOT NULL,
                PRIMARY KEY(corp, team, run_id, artifact_id),
                FOREIGN KEY(corp, team, sha256) REFERENCES fow_artifact_blobs(corp, team, sha256)
            );
            INSERT INTO fow_artifact_content(corp,team,artifact_id,run_id,sha256,created_at)
                SELECT corp,team,artifact_id,run_id,sha256,created_at FROM fow_artifact_content_legacy;
            DROP TABLE fow_artifact_content_legacy;
            CREATE INDEX IF NOT EXISTS fow_artifact_content_team_time
                ON fow_artifact_content(corp, team, created_at);
            """
        )
    columns = {row[1] for row in conn.execute("PRAGMA table_info(fow_cognitive_snapshots)")}
    if "bot_id" not in columns:
        conn.execute("ALTER TABLE fow_cognitive_snapshots ADD COLUMN bot_id TEXT")
    if "bot_version" not in columns:
        conn.execute("ALTER TABLE fow_cognitive_snapshots ADD COLUMN bot_version INTEGER")
    binding_columns = {row[1] for row in conn.execute("PRAGMA table_info(fow_cognitive_bindings)")}
    for name, definition in (
        ("run_id", "TEXT"),
        ("source_kind", "TEXT"),
        ("source_digest", "TEXT"),
        ("review_id", "TEXT"),
    ):
        if name not in binding_columns:
            conn.execute(f"ALTER TABLE fow_cognitive_bindings ADD COLUMN {name} {definition}")


def cognitive_record_dto(record: Mapping) -> dict:
    aliases = {
        "recordId": "record_id", "taskId": "task_id", "botId": "bot_id", "botVersion": "bot_version",
        "evidenceDigest": "evidence_digest", "createdAt": "created_at", "approvedBy": "approved_by",
        "snapshotId": "snapshot_id",
    }
    required = ("recordId", "taskId", "botId", "botVersion", "scope", "status", "evidenceDigest", "observation", "createdAt", "approvedBy", "snapshotId", "version")
    return {key: record.get(key, record.get(aliases.get(key, ""))) for key in required}


def cognitive_snapshot_dto(snapshot: Mapping) -> dict:
    def value(name):
        aliases = {
            "snapshotId": "snapshot_id", "recordId": "record_id", "taskId": "task_id",
            "botId": "bot_id", "approvedBy": "approved_by", "createdAt": "created_at",
        }
        return snapshot.get(name, snapshot.get(aliases.get(name, "")))

    return {
        "snapshotId": value("snapshotId"),
        "recordId": value("recordId"),
        "taskId": value("taskId"),
        "botId": value("botId"),
        "botVersion": snapshot.get("botVersion", snapshot.get("bot_version")),
        "version": snapshot.get("version"),
        "observation": redact(snapshot.get("observation")),
        "approvedBy": value("approvedBy"),
        "createdAt": value("createdAt"),
        "revoked": bool(snapshot.get("revoked", snapshot.get("revoked", False))),
    }


def cognitive_review_dto(review: Mapping) -> dict:
    def value(name):
        aliases = {
            "reviewId": "review_id", "runId": "run_id", "taskId": "task_id",
            "recordId": "record_id", "botId": "bot_id", "botVersion": "bot_version",
            "evidenceDigest": "evidence_digest", "submittedBy": "submitted_by",
            "approvedBy": "approved_by", "snapshotId": "snapshot_id",
            "createdAt": "created_at", "updatedAt": "updated_at",
        }
        return review.get(name, review.get(aliases.get(name, "")))

    return {
        "reviewId": value("reviewId"),
        "runId": value("runId"),
        "taskId": value("taskId"),
        "recordId": value("recordId"),
        "botId": value("botId"),
        "botVersion": value("botVersion"),
        "evidenceDigest": value("evidenceDigest"),
        "observation": redact(review.get("observation")),
        "status": value("status"),
        "submittedBy": value("submittedBy"),
        "approvedBy": value("approvedBy"),
        "snapshotId": value("snapshotId"),
        "createdAt": value("createdAt"),
        "updatedAt": value("updatedAt"),
    }
