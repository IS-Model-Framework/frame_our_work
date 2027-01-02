from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import uuid
from collections.abc import Iterable, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .domain import (
    CandidateSpec,
    CandidateStatus,
    EvidenceKind,
    RepositoryBinding,
    TrialStatus,
    WorkContract,
    WorkStatus,
    canonical_json,
    digest_json,
    utc_now,
)
from .team_data import (
    cognitive_record_dto,
    cognitive_snapshot_dto,
    ensure_team_data_schema,
    redact,
    validate_safe_projection,
)


class StoreError(RuntimeError):
    pass


class FowStore:
    """SQLite authority for the v2 campaign domain.

    The store deliberately contains no Provider, Session, or UI concepts.
    """

    def __init__(self, path: str | Path = ":memory:") -> None:
        self.path = str(path)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        tables = {
            r[0] for r in self._conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        version = self._conn.execute("PRAGMA user_version").fetchone()[0]
        required = {
            "works",
            "repository_bindings",
            "candidates",
            "trials",
            "evidence",
            "approvals",
            "experiences",
            "audit_events",
        }
        if (tables or version) and (version != 2 or not required.issubset(tables)):
            self._conn.close()
            raise StoreError("请选择新的 --db 路径；此文件不是 FOW 实验数据库。")
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.execute("PRAGMA journal_mode = WAL")
        self._init_schema()
        with self._conn:
            ensure_team_data_schema(self._conn)
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS step_times(work_id TEXT REFERENCES works(work_id), version INTEGER, phase TEXT, elapsed_ms REAL, PRIMARY KEY(work_id,version))"
        )

    def record_step(self, wid, version, phase, elapsed):
        self._conn.execute(
            "INSERT INTO step_times VALUES (?,?,?,?)", (wid, version, phase, round(elapsed, 3))
        )

    @contextmanager
    def write(self):
        """A command and its evidence commit together. Nested helpers join its transaction."""
        with self._lock:
            if self._conn.in_transaction:
                yield
            else:
                with self._conn:
                    self._conn.execute("BEGIN IMMEDIATE")
                    yield

    @contextmanager
    def read(self):
        with self._lock:
            yield

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _init_schema(self) -> None:
        with self._conn:
            self._conn.executescript(
                """
                BEGIN IMMEDIATE;
                PRAGMA user_version = 2;
                CREATE TABLE IF NOT EXISTS repository_bindings (
                    binding_id TEXT PRIMARY KEY,
                    team_id TEXT NOT NULL,
                    name TEXT NOT NULL,
                    root TEXT NOT NULL,
                    revision TEXT NOT NULL,
                    allowed_paths_json TEXT NOT NULL,
                    execution_profile_id TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS projects (
                    project_id TEXT PRIMARY KEY,
                    team_id TEXT NOT NULL,
                    account_id TEXT NOT NULL,
                    name TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'active',
                    metadata_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(team_id, name)
                );
                CREATE TABLE IF NOT EXISTS tasks (
                    task_id TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL REFERENCES projects(project_id),
                    team_id TEXT NOT NULL,
                    account_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'open',
                    metadata_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_tasks_project ON tasks(team_id, project_id, updated_at);
                CREATE TABLE IF NOT EXISTS persistent_runs (
                    run_id TEXT PRIMARY KEY,
                    team_id TEXT NOT NULL,
                    project_id TEXT,
                    task_id TEXT,
                    title TEXT NOT NULL,
                    status TEXT NOT NULL,
                    backlog_json TEXT NOT NULL DEFAULT '[]',
                    next_actions_json TEXT NOT NULL DEFAULT '[]',
                    blocked_reason TEXT,
                    heartbeat_at TEXT,
                    last_reconciled_at TEXT,
                    gate_state_json TEXT NOT NULL DEFAULT '{}',
                    version INTEGER NOT NULL DEFAULT 0,
                    metadata_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS persistent_run_tasks (
                    task_id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL REFERENCES persistent_runs(run_id) ON DELETE CASCADE,
                    title TEXT NOT NULL,
                    status TEXT NOT NULL,
                    position INTEGER NOT NULL DEFAULT 0,
                    blocked_reason TEXT,
                    worker_id TEXT,
                    heartbeat_at TEXT,
                    result_json TEXT,
                    artifact_refs_json TEXT NOT NULL DEFAULT '[]',
                    version INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS persistent_run_events (
                    event_id TEXT NOT NULL,
                    run_id TEXT NOT NULL REFERENCES persistent_runs(run_id) ON DELETE CASCADE,
                    task_id TEXT,
                    event_type TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    payload_json TEXT NOT NULL DEFAULT '{}',
                    processed_at TEXT,
                    failure_reason TEXT,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (run_id, event_id)
                );
                CREATE TABLE IF NOT EXISTS persistent_run_checkpoints (
                    checkpoint_id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL REFERENCES persistent_runs(run_id) ON DELETE CASCADE,
                    task_id TEXT,
                    kind TEXT NOT NULL,
                    status TEXT NOT NULL,
                    source_event_id TEXT,
                    payload_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL,
                    UNIQUE(run_id, source_event_id)
                );
                CREATE INDEX IF NOT EXISTS idx_persistent_run_tasks_run ON persistent_run_tasks(run_id, position);
                CREATE INDEX IF NOT EXISTS idx_persistent_run_events_run ON persistent_run_events(run_id, created_at);
                CREATE TABLE IF NOT EXISTS works (
                    work_id TEXT PRIMARY KEY,
                    team_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    objective TEXT NOT NULL,
                    status TEXT NOT NULL,
                    contract_json TEXT,
                    contract_digest TEXT,
                    base_revision TEXT,
                    search_generation INTEGER NOT NULL DEFAULT 0,
                    max_trials INTEGER NOT NULL DEFAULT 8,
                    trials_used INTEGER NOT NULL DEFAULT 0,
                    version INTEGER NOT NULL DEFAULT 0,
                    created_by TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS drafts (
                    work_id TEXT PRIMARY KEY REFERENCES works(work_id),
                    spec TEXT NOT NULL, preview TEXT NOT NULL, digest TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS compositions (
                    team_id TEXT, profile TEXT, version INTEGER, content TEXT NOT NULL,
                    PRIMARY KEY(team_id, profile, version)
                );
                CREATE TABLE IF NOT EXISTS assets (
                    team_id TEXT, asset_id TEXT, version INTEGER, content TEXT NOT NULL,
                    retired INTEGER DEFAULT 0, PRIMARY KEY(team_id,asset_id,version)
                );
                CREATE TABLE IF NOT EXISTS candidates (
                    candidate_id TEXT PRIMARY KEY,
                    work_id TEXT NOT NULL REFERENCES works(work_id),
                    digest TEXT NOT NULL UNIQUE,
                    status TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS trials (
                    trial_id TEXT PRIMARY KEY,
                    work_id TEXT NOT NULL REFERENCES works(work_id),
                    candidate_id TEXT NOT NULL REFERENCES candidates(candidate_id),
                    status TEXT NOT NULL,
                    generation INTEGER NOT NULL,
                    attempt INTEGER NOT NULL DEFAULT 1,
                    trusted_receipt_digest TEXT,
                    result_json TEXT,
                    failure_reason TEXT,
                    started_at TEXT,
                    finished_at TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS run_events (
                    event_id TEXT NOT NULL,
                    trial_id TEXT NOT NULL REFERENCES trials(trial_id) ON DELETE CASCADE,
                    work_id TEXT NOT NULL REFERENCES works(work_id) ON DELETE CASCADE,
                    seq INTEGER NOT NULL,
                    event_type TEXT NOT NULL,
                    bot_id TEXT,
                    bot_version TEXT,
                    invocation_id TEXT,
                    parent_invocation_id TEXT,
                    actor TEXT NOT NULL,
                    data_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (event_id, trial_id),
                    UNIQUE(trial_id, seq)
                );
                CREATE TABLE IF NOT EXISTS run_artifacts (
                    artifact_id TEXT PRIMARY KEY,
                    trial_id TEXT NOT NULL REFERENCES trials(trial_id) ON DELETE CASCADE,
                    work_id TEXT NOT NULL REFERENCES works(work_id) ON DELETE CASCADE,
                    name TEXT NOT NULL,
                    uri TEXT NOT NULL,
                    content_type TEXT NOT NULL DEFAULT 'application/octet-stream',
                    byte_size INTEGER,
                    sha256 TEXT,
                    shared INTEGER NOT NULL DEFAULT 0,
                    metadata_json TEXT NOT NULL DEFAULT '{}',
                    content_text TEXT,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS evidence (
                    evidence_id TEXT PRIMARY KEY,
                    work_id TEXT NOT NULL REFERENCES works(work_id),
                    trial_id TEXT,
                    kind TEXT NOT NULL,
                    trusted INTEGER NOT NULL DEFAULT 0,
                    digest TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS approvals (
                    approval_id TEXT PRIMARY KEY,
                    work_id TEXT NOT NULL REFERENCES works(work_id),
                    candidate_id TEXT NOT NULL REFERENCES candidates(candidate_id),
                    status TEXT NOT NULL,
                    approved_by TEXT,
                    expires_at TEXT,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS experiences (
                    experience_id TEXT PRIMARY KEY,
                    team_id TEXT NOT NULL,
                    work_id TEXT NOT NULL REFERENCES works(work_id),
                    status TEXT NOT NULL,
                    scope_json TEXT NOT NULL,
                    outcome_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS migration_claim (
                    id INTEGER PRIMARY KEY CHECK(id=1),
                    member TEXT NOT NULL,
                    team TEXT NOT NULL,
                    target_path TEXT NOT NULL,
                    claimed_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS audit_events (
                    event_id TEXT PRIMARY KEY,
                    aggregate_type TEXT NOT NULL,
                    aggregate_id TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    event_type TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(aggregate_type, aggregate_id, version)
                );
                CREATE UNIQUE INDEX IF NOT EXISTS single_trial ON trials(work_id,candidate_id);
                CREATE UNIQUE INDEX IF NOT EXISTS single_approval ON approvals(work_id);
                CREATE UNIQUE INDEX IF NOT EXISTS single_archive ON experiences(work_id);
                CREATE INDEX IF NOT EXISTS idx_trials_work ON trials(work_id, created_at);
                CREATE INDEX IF NOT EXISTS idx_candidates_work ON candidates(work_id, created_at);
                CREATE INDEX IF NOT EXISTS idx_evidence_work ON evidence(work_id, created_at);
                CREATE INDEX IF NOT EXISTS idx_experience_team ON experiences(team_id, created_at);
                CREATE INDEX IF NOT EXISTS idx_run_events_trial_seq ON run_events(trial_id, seq);
                CREATE INDEX IF NOT EXISTS idx_run_artifacts_trial ON run_artifacts(trial_id, created_at);
                COMMIT;
                """
            )
        existing = {row[1] for row in self._conn.execute("PRAGMA table_info(trials)")}
        for name, definition in {
            "metadata_json": "TEXT NOT NULL DEFAULT '{}'",
            "consumer_json": "TEXT NOT NULL DEFAULT '{}'",
            "bot_id": "TEXT",
            "bot_version": "TEXT",
            "executor": "TEXT",
            "parent_invocation_id": "TEXT",
            "config_snapshot_ref": "TEXT",
            "metrics_json": "TEXT NOT NULL DEFAULT '{}'",
        }.items():
            if name not in existing:
                self._conn.execute(f"ALTER TABLE trials ADD COLUMN {name} {definition}")
        self._conn.commit()
        artifact_columns = {row[1] for row in self._conn.execute("PRAGMA table_info(run_artifacts)")}
        if "content_text" not in artifact_columns:
            self._conn.execute("ALTER TABLE run_artifacts ADD COLUMN content_text TEXT")
            self._conn.commit()
        work_columns = {row[1] for row in self._conn.execute("PRAGMA table_info(works)")}
        if "consumer_contract_json" not in work_columns:
            self._conn.execute("ALTER TABLE works ADD COLUMN consumer_contract_json TEXT")
        persistent_run_columns = {row[1] for row in self._conn.execute("PRAGMA table_info(persistent_runs)")}
        if "gate_state_json" not in persistent_run_columns:
            self._conn.execute("ALTER TABLE persistent_runs ADD COLUMN gate_state_json TEXT NOT NULL DEFAULT '{}'")
            self._conn.commit()
        event_columns = {row[1] for row in self._conn.execute("PRAGMA table_info(persistent_run_events)")}
        if "failure_reason" not in event_columns:
            self._conn.execute("ALTER TABLE persistent_run_events ADD COLUMN failure_reason TEXT")
            self._conn.commit()

    @staticmethod
    def _id(prefix: str) -> str:
        return f"{prefix}_{uuid.uuid4().hex[:12]}"

    def create_project(self, team_id: str, account_id: str, name: str, *, project_id=None, status="active", metadata=None):
        project_id = project_id or self._id("project")
        now = utc_now()
        try:
            with self.write():
                self._conn.execute(
                    "INSERT INTO projects VALUES(?,?,?,?,?,?,?,?)",
                    (project_id, team_id, account_id, name, status, canonical_json(metadata or {}), now, now),
                )
        except sqlite3.IntegrityError as exc:
            raise StoreError("project already exists") from exc
        return self.get_project(project_id, team_id)

    def get_project(self, project_id: str, team_id: str):
        row = self._conn.execute(
            "SELECT * FROM projects WHERE project_id=? AND team_id=?", (project_id, team_id)
        ).fetchone()
        if not row:
            raise StoreError("project not found")
        return {"projectId": row["project_id"], "teamId": row["team_id"], "accountId": row["account_id"],
                "name": row["name"], "status": row["status"], "metadata": json.loads(row["metadata_json"]),
                "createdAt": row["created_at"], "updatedAt": row["updated_at"]}

    def list_projects(self, team_id: str):
        return [self.get_project(row["project_id"], team_id) for row in self._conn.execute(
            "SELECT project_id FROM projects WHERE team_id=? ORDER BY updated_at DESC", (team_id,)
        )]

    def update_project(self, project_id: str, team_id: str, *, name=None, status=None, metadata=None):
        current = self.get_project(project_id, team_id)
        with self.write():
            self._conn.execute(
                "UPDATE projects SET name=?,status=?,metadata_json=?,updated_at=? WHERE project_id=? AND team_id=?",
                (name if name is not None else current["name"], status if status is not None else current["status"],
                 canonical_json(metadata if metadata is not None else current["metadata"]), utc_now(), project_id, team_id),
            )
        return self.get_project(project_id, team_id)

    def create_task(self, project_id: str, team_id: str, account_id: str, title: str, *, task_id=None, status="open", metadata=None):
        self.get_project(project_id, team_id)
        task_id = task_id or self._id("task")
        now = utc_now()
        try:
            with self.write():
                self._conn.execute(
                    "INSERT INTO tasks VALUES(?,?,?,?,?,?,?,?,?)",
                    (task_id, project_id, team_id, account_id, title, status, canonical_json(metadata or {}), now, now),
                )
        except sqlite3.IntegrityError as exc:
            raise StoreError("task already exists") from exc
        return self.get_task(task_id, team_id)

    def get_task(self, task_id: str, team_id: str):
        row = self._conn.execute(
            "SELECT * FROM tasks WHERE task_id=? AND team_id=?", (task_id, team_id)
        ).fetchone()
        if not row:
            raise StoreError("task not found")
        return {"taskId": row["task_id"], "projectId": row["project_id"], "teamId": row["team_id"],
                "accountId": row["account_id"], "title": row["title"], "status": row["status"],
                "metadata": json.loads(row["metadata_json"]), "createdAt": row["created_at"],
                "updatedAt": row["updated_at"]}

    def list_tasks(self, team_id: str, project_id=None):
        query = "SELECT task_id FROM tasks WHERE team_id=?"
        args = [team_id]
        if project_id is not None:
            query += " AND project_id=?"
            args.append(project_id)
        query += " ORDER BY updated_at DESC"
        return [self.get_task(row["task_id"], team_id) for row in self._conn.execute(query, args)]

    def update_task(self, task_id: str, team_id: str, *, title=None, status=None, metadata=None):
        current = self.get_task(task_id, team_id)
        with self.write():
            self._conn.execute(
                "UPDATE tasks SET title=?,status=?,metadata_json=?,updated_at=? WHERE task_id=? AND team_id=?",
                (title if title is not None else current["title"], status if status is not None else current["status"],
                 canonical_json(metadata if metadata is not None else current["metadata"]), utc_now(), task_id, team_id),
            )
        return self.get_task(task_id, team_id)

    def create_persistent_run(
        self,
        *,
        team_id: str,
        title: str,
        tasks: Iterable[Mapping[str, Any]] = (),
        backlog: Iterable[Any] | None = None,
        next_actions: Iterable[Any] | None = None,
        project_id: str | None = None,
        task_id: str | None = None,
        metadata: Mapping[str, Any] | None = None,
        run_id: str | None = None,
    ) -> dict[str, Any]:
        run_id = run_id or self._id("prun")
        now = utc_now()
        task_rows = []
        for position, item in enumerate(tasks):
            item = dict(item)
            child_id = str(item.get("taskId") or item.get("id") or self._id("ptask"))
            task_rows.append(
                (
                    child_id,
                    run_id,
                    str(item.get("title") or child_id),
                    "queued",
                    int(item.get("position", position)),
                    None,
                    item.get("workerId"),
                    None,
                    None,
                    canonical_json(list(item.get("artifactRefs") or [])),
                    0,
                    now,
                    now,
                )
            )
        initial_backlog = list(backlog) if backlog is not None else [row[0] for row in task_rows]
        try:
            with self.write():
                self._conn.execute(
                    "INSERT INTO persistent_runs(run_id,team_id,project_id,task_id,title,status,backlog_json,next_actions_json,metadata_json,version,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        run_id,
                        team_id,
                        project_id,
                        task_id,
                        title,
                        "queued",
                        canonical_json(self._public(initial_backlog)),
                        canonical_json(self._public(list(next_actions or []))),
                        canonical_json(self._public(dict(metadata or {}))),
                        0,
                        now,
                        now,
                    ),
                )
                self._conn.executemany(
                    "INSERT INTO persistent_run_tasks(task_id,run_id,title,status,position,blocked_reason,worker_id,heartbeat_at,result_json,artifact_refs_json,version,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    task_rows,
                )
        except sqlite3.IntegrityError as exc:
            raise StoreError("persistent run already exists") from exc
        return self.get_persistent_run(run_id, team_id)

    @staticmethod
    def _persistent_task_dict(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "taskId": row["task_id"],
            "runId": row["run_id"],
            "title": row["title"],
            "status": row["status"],
            "position": row["position"],
            "blockedReason": row["blocked_reason"],
            "workerId": row["worker_id"],
            "heartbeatAt": row["heartbeat_at"],
            "result": json.loads(row["result_json"]) if row["result_json"] else None,
            "artifactRefs": json.loads(row["artifact_refs_json"] or "[]"),
            "version": row["version"],
            "createdAt": row["created_at"],
            "updatedAt": row["updated_at"],
        }

    @staticmethod
    def _persistent_event_dict(row: sqlite3.Row) -> dict[str, Any]:
        payload = json.loads(row["payload_json"] or "{}")
        return {
            "eventId": row["event_id"],
            "runId": row["run_id"],
            "taskId": row["task_id"],
            "eventType": row["event_type"],
            "actor": row["actor"],
            "payload": payload,
            "data": payload,
            "processedAt": row["processed_at"],
            "failureReason": row["failure_reason"],
            "createdAt": row["created_at"],
        }

    def get_persistent_run(self, run_id: str, team_id: str | None = None) -> dict[str, Any]:
        row = self._conn.execute("SELECT * FROM persistent_runs WHERE run_id=?", (run_id,)).fetchone()
        if not row or (team_id is not None and row["team_id"] != team_id):
            raise StoreError("persistent run not found")
        tasks = [
            self._persistent_task_dict(item)
            for item in self._conn.execute(
                "SELECT * FROM persistent_run_tasks WHERE run_id=? ORDER BY position, created_at",
                (run_id,),
            ).fetchall()
        ]
        checkpoints = [
            {
                "checkpointId": item["checkpoint_id"],
                "runId": item["run_id"],
                "taskId": item["task_id"],
                "kind": item["kind"],
                "status": item["status"],
                "sourceEventId": item["source_event_id"],
                "payload": json.loads(item["payload_json"] or "{}"),
                "createdAt": item["created_at"],
            }
            for item in self._conn.execute(
                "SELECT * FROM persistent_run_checkpoints WHERE run_id=? ORDER BY created_at",
                (run_id,),
            ).fetchall()
        ]
        return {
            "runId": row["run_id"],
            "teamId": row["team_id"],
            "projectId": row["project_id"],
            "taskId": row["task_id"],
            "title": row["title"],
            "status": row["status"],
            "backlog": json.loads(row["backlog_json"] or "[]"),
            "nextActions": json.loads(row["next_actions_json"] or "[]"),
            "blockedReason": row["blocked_reason"],
            "heartbeatAt": row["heartbeat_at"],
            "lastReconciledAt": row["last_reconciled_at"],
            "gate": json.loads(row["gate_state_json"] or "{}"),
            "version": row["version"],
            "metadata": json.loads(row["metadata_json"] or "{}"),
            "tasks": tasks,
            "checkpoints": checkpoints,
            "createdAt": row["created_at"],
            "updatedAt": row["updated_at"],
        }

    def save_persistent_gate(
        self,
        run_id: str,
        gate: Mapping[str, Any],
        team_id: str | None = None,
        *,
        event_type: str = "gate.transition",
    ) -> dict[str, Any]:
        current = self.get_persistent_run(run_id, team_id)
        if str(gate.get("runId")) != run_id:
            raise StoreError("gate run id does not match persistent run")
        with self.write():
            now = utc_now()
            self._conn.execute(
                "UPDATE persistent_runs SET gate_state_json=?,version=version+1,updated_at=? WHERE run_id=?",
                (canonical_json(self._public(dict(gate))), now, run_id),
            )
            self._audit(
                self._conn,
                "persistent_run",
                run_id,
                event_type,
                {"stage": gate.get("stage"), "auditSequence": len(gate.get("audit", ()))},
                int(current["version"]) + 1,
            )
        return self.get_persistent_run(run_id, team_id)

    def list_persistent_runs(self, team_id: str = "default") -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT run_id FROM persistent_runs WHERE team_id=? ORDER BY updated_at DESC", (team_id,)
        ).fetchall()
        return [self.get_persistent_run(row["run_id"], team_id) for row in rows]

    def transition_persistent_run(
        self, run_id: str, action: str, team_id: str | None = None
    ) -> dict[str, Any]:
        transitions = {
            "pause": ({"queued", "running"}, "paused"),
            "resume": ({"paused"}, "running"),
            "cancel": ({"queued", "running", "paused"}, "cancelled"),
        }
        try:
            allowed, target = transitions[action]
        except KeyError:
            raise StoreError("unsupported persistent run action") from None
        with self.write():
            current = self.get_persistent_run(run_id, team_id)
            if current["status"] not in allowed:
                raise StoreError(f"cannot {action} persistent run from {current['status']}")
            placeholders = ",".join("?" for _ in allowed)
            updated = self._conn.execute(
                f"UPDATE persistent_runs SET status=?,blocked_reason=NULL,version=version+1,updated_at=? "
                f"WHERE run_id=? AND team_id=? AND status IN ({placeholders})",
                (target, utc_now(), run_id, current["teamId"], *sorted(allowed)),
            )
            if updated.rowcount != 1:
                current = self.get_persistent_run(run_id, team_id)
                raise StoreError(f"cannot {action} persistent run from {current['status']}")
        return self.get_persistent_run(run_id, team_id)

    def append_persistent_run_event(
        self,
        run_id: str,
        payload: Mapping[str, Any],
        team_id: str | None = None,
    ) -> dict[str, Any]:
        self.get_persistent_run(run_id, team_id)
        event_id = str(payload.get("eventId") or payload.get("id") or "").strip()
        if not event_id:
            raise StoreError("eventId is required")
        event_type = str(payload.get("eventType") or payload.get("type") or "observation")
        data = payload.get("data") if isinstance(payload.get("data"), Mapping) else payload.get("payload", {})
        if not isinstance(data, Mapping):
            raise StoreError("event data must be an object")
        task_id = payload.get("taskId") or data.get("taskId")
        actor = str(payload.get("actor") or "system")
        normalized_data = canonical_json(self._public(dict(data)))
        with self.write():
            existing = self._conn.execute(
                "SELECT * FROM persistent_run_events WHERE run_id=? AND event_id=?", (run_id, event_id)
            ).fetchone()
            if existing:
                if existing["failure_reason"]:
                    return self._persistent_event_dict(existing)
                if (
                    existing["event_type"] != event_type
                    or existing["task_id"] != task_id
                    or existing["actor"] != actor
                    or existing["payload_json"] != normalized_data
                ):
                    raise StoreError("event id is already used by a different event")
                return self._persistent_event_dict(existing)
            if task_id and not self._conn.execute(
                "SELECT 1 FROM persistent_run_tasks WHERE run_id=? AND task_id=?", (run_id, task_id)
            ).fetchone():
                raise StoreError("task does not belong to persistent run")
            self._conn.execute(
                "INSERT INTO persistent_run_events(event_id,run_id,task_id,event_type,actor,payload_json,created_at) VALUES(?,?,?,?,?,?,?)",
                (event_id, run_id, task_id, event_type, actor, normalized_data, utc_now()),
            )
        return self._persistent_event_dict(
            self._conn.execute(
                "SELECT * FROM persistent_run_events WHERE run_id=? AND event_id=?", (run_id, event_id)
            ).fetchone()
        )

    def get_persistent_run_events(
        self, run_id: str, team_id: str | None = None, *, event_type: str | None = None
    ) -> list[dict[str, Any]]:
        self.get_persistent_run(run_id, team_id)
        query = "SELECT * FROM persistent_run_events WHERE run_id=?"
        args: list[Any] = [run_id]
        if event_type:
            query += " AND event_type=?"
            args.append(event_type)
        query += " ORDER BY created_at, event_id"
        return [self._persistent_event_dict(row) for row in self._conn.execute(query, args).fetchall()]

    def fail_persistent_run_event(
        self,
        run_id: str,
        event_id: str,
        reason: str,
        team_id: str | None = None,
    ) -> dict[str, Any]:
        self.get_persistent_run(run_id, team_id)
        with self.write():
            self._conn.execute(
                "UPDATE persistent_run_events SET processed_at=COALESCE(processed_at, ?), failure_reason=COALESCE(failure_reason, ?) WHERE run_id=? AND event_id=?",
                (utc_now(), reason, run_id, event_id),
            )
            row = self._conn.execute(
                "SELECT * FROM persistent_run_events WHERE run_id=? AND event_id=?", (run_id, event_id)
            ).fetchone()
        if not row:
            raise StoreError("persistent run event not found")
        return self._persistent_event_dict(row)

    def record_persistent_checkpoint(
        self,
        run_id: str,
        *,
        kind: str,
        status: str,
        payload: Mapping[str, Any] | None = None,
        task_id: str | None = None,
        source_event_id: str | None = None,
        checkpoint_id: str | None = None,
        team_id: str | None = None,
    ) -> dict[str, Any]:
        self.get_persistent_run(run_id, team_id)
        checkpoint_id = checkpoint_id or self._id("checkpoint")
        with self.write():
            if source_event_id:
                existing = self._conn.execute(
                    "SELECT * FROM persistent_run_checkpoints WHERE run_id=? AND source_event_id=?",
                    (run_id, source_event_id),
                ).fetchone()
                if existing:
                    return next(
                        item
                        for item in self.get_persistent_run(run_id, team_id)["checkpoints"]
                        if item["checkpointId"] == existing["checkpoint_id"]
                    )
            self._conn.execute(
                "INSERT INTO persistent_run_checkpoints(checkpoint_id,run_id,task_id,kind,status,source_event_id,payload_json,created_at) VALUES(?,?,?,?,?,?,?,?)",
                (checkpoint_id, run_id, task_id, kind, status, source_event_id, canonical_json(self._public(dict(payload or {}))), utc_now()),
            )
        return next(item for item in self.get_persistent_run(run_id, team_id)["checkpoints"] if item["checkpointId"] == checkpoint_id)

    def reconcile_persistent_run(self, run_id: str, team_id: str | None = None) -> dict[str, Any]:
        self.get_persistent_run(run_id, team_id)
        processed: list[str] = []
        with self.write():
            run = self._conn.execute("SELECT * FROM persistent_runs WHERE run_id=?", (run_id,)).fetchone()
            events = self._conn.execute(
                "SELECT * FROM persistent_run_events WHERE run_id=? AND processed_at IS NULL ORDER BY created_at, event_id",
                (run_id,),
            ).fetchall()
            backlog = json.loads(run["backlog_json"] or "[]")
            next_actions = json.loads(run["next_actions_json"] or "[]")
            heartbeat_at = run["heartbeat_at"]
            blocked_reason = None
            changed = bool(events)
            for event in events:
                payload = json.loads(event["payload_json"] or "{}")
                event_type = event["event_type"]
                task_id = event["task_id"] or payload.get("taskId")
                if event_type in {"heartbeat", "worker_heartbeat"}:
                    heartbeat_at = event["created_at"]
                    if task_id:
                        self._conn.execute(
                            "UPDATE persistent_run_tasks SET heartbeat_at=?,worker_id=COALESCE(?,worker_id),updated_at=? WHERE run_id=? AND task_id=?",
                            (heartbeat_at, payload.get("workerId"), heartbeat_at, run_id, task_id),
                        )
                elif event_type == "worker_finished":
                    if not task_id:
                        raise StoreError("worker_finished requires taskId")
                    task = self._conn.execute(
                        "SELECT * FROM persistent_run_tasks WHERE run_id=? AND task_id=?", (run_id, task_id)
                    ).fetchone()
                    if not task:
                        raise StoreError("task does not belong to persistent run")
                    status = str(payload.get("status") or "succeeded")
                    if status not in {"succeeded", "failed", "blocked"}:
                        raise StoreError("unsupported worker_finished status")
                    reason = payload.get("reason") if status == "blocked" else None
                    result = payload.get("result") if isinstance(payload.get("result"), Mapping) else payload.get("output")
                    refs = payload.get("artifactRefs") or payload.get("artifacts") or []
                    self._conn.execute(
                        "UPDATE persistent_run_tasks SET status=?,blocked_reason=?,result_json=?,artifact_refs_json=?,heartbeat_at=?,version=version+1,updated_at=? WHERE run_id=? AND task_id=?",
                        (status, reason, canonical_json(self._public(result)) if result is not None else None, canonical_json(self._public(list(refs))), event["created_at"], event["created_at"], run_id, task_id),
                    )
                    backlog = [item for item in backlog if not (item == task_id or (isinstance(item, Mapping) and item.get("taskId") == task_id))]
                    for action in payload.get("nextActions") or []:
                        key = action.get("id") if isinstance(action, Mapping) else str(action)
                        if not any((item.get("id") if isinstance(item, Mapping) else str(item)) == key for item in next_actions):
                            next_actions.append(self._public(action))
                    heartbeat_at = event["created_at"]
                    if isinstance(payload.get("reviewCheckpoint"), Mapping):
                        checkpoint = payload["reviewCheckpoint"]
                        checkpoint_id = str(checkpoint.get("checkpointId") or f"{event['event_id']}:review")
                        self._conn.execute(
                            "INSERT OR IGNORE INTO persistent_run_checkpoints(checkpoint_id,run_id,task_id,kind,status,source_event_id,payload_json,created_at) VALUES(?,?,?,?,?,?,?,?)",
                            (checkpoint_id, run_id, task_id, "review", str(checkpoint.get("status") or "pending"), event["event_id"], canonical_json(self._public(dict(checkpoint))), event["created_at"]),
                        )
                elif event_type in {"review", "review_checkpoint"}:
                    self._conn.execute(
                        "INSERT OR IGNORE INTO persistent_run_checkpoints(checkpoint_id,run_id,task_id,kind,status,source_event_id,payload_json,created_at) VALUES(?,?,?,?,?,?,?,?)",
                        (f"{event['event_id']}:checkpoint", run_id, task_id, "review", str(payload.get("status") or "pending"), event["event_id"], canonical_json(self._public(payload)), event["created_at"]),
                    )
                self._conn.execute(
                    "UPDATE persistent_run_events SET processed_at=? WHERE run_id=? AND event_id=?",
                    (utc_now(), run_id, event["event_id"]),
                )
                processed.append(event["event_id"])

            task_rows = self._conn.execute(
                "SELECT status, blocked_reason FROM persistent_run_tasks WHERE run_id=? ORDER BY position", (run_id,)
            ).fetchall()
            statuses = [item["status"] for item in task_rows]
            if run["status"] in {"paused", "cancelled"}:
                status = run["status"]
            elif not statuses:
                status = "queued"
            elif all(item == "succeeded" for item in statuses):
                status = "completed"
            elif any(item == "failed" for item in statuses):
                status = "failed"
            elif any(item in {"queued", "running"} for item in statuses):
                status = "running" if changed or heartbeat_at or run["status"] == "running" else "queued"
            else:
                status = "blocked"
                blocked_reason = next((item["blocked_reason"] for item in task_rows if item["blocked_reason"]), None)
            now = utc_now()
            self._conn.execute(
                "UPDATE persistent_runs SET status=?,backlog_json=?,next_actions_json=?,blocked_reason=?,heartbeat_at=?,last_reconciled_at=?,version=version+?,updated_at=? WHERE run_id=?",
                (status, canonical_json(self._public(backlog)), canonical_json(self._public(next_actions)), blocked_reason, heartbeat_at, now, int(changed), now, run_id),
            )
        result = self.get_persistent_run(run_id, team_id)
        result["processedEventIds"] = processed
        result["readyTasks"] = [item for item in result["tasks"] if item["status"] in {"queued", "running"}]
        result["blockedTasks"] = [item for item in result["tasks"] if item["status"] == "blocked"]
        return result

    def heartbeat_persistent_run(
        self, run_id: str, *, task_id: str | None = None, worker_id: str | None = None,
        event_id: str | None = None, team_id: str | None = None,
    ) -> dict[str, Any]:
        event_id = event_id or self._id("heartbeat")
        self.append_persistent_run_event(
            run_id,
            {"eventId": event_id, "eventType": "heartbeat", "taskId": task_id, "data": {"taskId": task_id, "workerId": worker_id}},
            team_id,
        )
        return self.reconcile_persistent_run(run_id, team_id)

    def _row_json(self, row: sqlite3.Row | None, key: str) -> Any:
        return json.loads(row[key]) if row and row[key] else None

    @staticmethod
    def _public(value: Any) -> Any:
        if isinstance(value, dict):
            return {
                key: FowStore._public(item)
                for key, item in value.items()
                if not any(secret in str(key).lower().replace("_", "") for secret in ("apikey", "secret", "password", "authorization", "accesstoken"))
            }
        if isinstance(value, list):
            return [FowStore._public(item) for item in value]
        return value

    def _trial_work(self, trial_id: str, team_id: str | None = None):
        row = self._conn.execute(
            "SELECT t.*, w.team_id, w.work_id AS parent_work_id FROM trials t JOIN works w ON w.work_id=t.work_id WHERE t.trial_id=?",
            (trial_id,),
        ).fetchone()
        if not row or (team_id is not None and row["team_id"] != team_id):
            raise StoreError("run not found")
        work = self._conn.execute("SELECT * FROM works WHERE work_id=?", (row["work_id"],)).fetchone()
        return row, work

    @staticmethod
    def _run_bot(row):
        if not row["bot_id"]:
            return None
        return {
            "botId": row["bot_id"],
            "botVersion": row["bot_version"],
            "executor": row["executor"] or "agent",
            "parentInvocationId": row["parent_invocation_id"],
            "configSnapshotRef": row["config_snapshot_ref"],
            "metadata": json.loads(row["metadata_json"] or "{}"),
        }

    @staticmethod
    def _run_event_dict(row):
        data = json.loads(row["data_json"] or "{}")
        return {
            "eventId": row["event_id"], "id": row["event_id"], "runId": row["trial_id"],
            "workId": row["work_id"], "seq": row["seq"], "sequence": row["seq"],
            "eventType": row["event_type"], "type": row["event_type"],
            "botId": row["bot_id"], "botVersion": row["bot_version"],
            "invocationId": row["invocation_id"], "parentInvocationId": row["parent_invocation_id"],
            "actor": row["actor"], "data": data, "payload": data, "createdAt": row["created_at"],
        }

    @staticmethod
    def _run_artifact_dict(row):
        return {
            "artifactId": row["artifact_id"], "id": row["artifact_id"], "runId": row["trial_id"],
            "workId": row["work_id"], "name": row["name"], "uri": row["uri"],
            "contentType": row["content_type"], "byteSize": row["byte_size"], "sha256": row["sha256"],
            "shared": bool(row["shared"]), "metadata": json.loads(row["metadata_json"] or "{}"),
            "content": row["content_text"] if "content_text" in row.keys() else None,
            "downloadable": bool(row["shared"]),
            "createdAt": row["created_at"],
        }

    def _audit(
        self,
        conn: sqlite3.Connection,
        aggregate_type: str,
        aggregate_id: str,
        event_type: str,
        payload: Any,
        version: int,
    ) -> None:
        conn.execute(
            "INSERT INTO audit_events VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                self._id("evt"),
                aggregate_type,
                aggregate_id,
                version,
                event_type,
                canonical_json(payload),
                utc_now(),
            ),
        )

    def register_repository(self, binding: RepositoryBinding) -> dict[str, Any]:
        with self.write():
            if self._conn.execute(
                "SELECT 1 FROM repository_bindings WHERE binding_id=?", (binding.binding_id,)
            ).fetchone():
                if self.get_repository(binding.binding_id) != {
                    "bindingId": binding.binding_id,
                    "teamId": binding.team_id,
                    "name": binding.name,
                    "root": binding.root,
                    "revision": binding.revision,
                    "allowedPaths": list(binding.allowed_paths),
                    "executionProfileId": binding.execution_profile_id,
                }:
                    raise StoreError("repository binding already exists")
                return self.get_repository(binding.binding_id)
            self._conn.execute(
                "INSERT INTO repository_bindings VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    binding.binding_id,
                    binding.team_id,
                    binding.name,
                    binding.root,
                    binding.revision,
                    canonical_json(list(binding.allowed_paths)),
                    binding.execution_profile_id,
                ),
            )
        return self.get_repository(binding.binding_id)

    def get_repository(self, binding_id: str) -> dict[str, Any]:
        row = self._conn.execute(
            "SELECT * FROM repository_bindings WHERE binding_id=?", (binding_id,)
        ).fetchone()
        if not row:
            raise StoreError(f"repository binding not found: {binding_id}")
        return {
            "bindingId": row["binding_id"],
            "teamId": row["team_id"],
            "name": row["name"],
            "root": row["root"],
            "revision": row["revision"],
            "allowedPaths": json.loads(row["allowed_paths_json"]),
            "executionProfileId": row["execution_profile_id"],
        }

    def create_work(
        self,
        *,
        team_id: str,
        title: str,
        objective: str,
        created_by: str,
        max_trials: int = 8,
        work_id=None,
    ) -> dict[str, Any]:
        work_id = work_id or self._id("work")
        now = utc_now()
        with self.write():
            self._conn.execute(
                "INSERT INTO works(work_id, team_id, title, objective, status, max_trials, created_by, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    work_id,
                    team_id,
                    title,
                    objective,
                    WorkStatus.DRAFT.value,
                    max_trials,
                    created_by,
                    now,
                    now,
                ),
            )
            self._audit(
                self._conn,
                "work",
                work_id,
                "work.created",
                {"title": title, "objective": objective},
                0,
            )
        return self.get_work(work_id)

    def get_work(self, work_id: str) -> dict[str, Any]:
        row = self._conn.execute("SELECT * FROM works WHERE work_id=?", (work_id,)).fetchone()
        if not row:
            raise StoreError(f"work not found: {work_id}")
        work = dict(row)
        if work["status"] == "draft":
            draft = self._conn.execute(
                "SELECT * FROM drafts WHERE work_id=?", (work_id,)
            ).fetchone()
            if draft:
                work["draft"] = {
                    "spec": json.loads(draft["spec"]),
                    "preview": json.loads(draft["preview"]),
                    "digest": draft["digest"],
                }
        work["contract"] = (
            json.loads(work.pop("contract_json")) if work.get("contract_json") else None
        )
        work["consumerContract"] = (
            json.loads(work.pop("consumer_contract_json"))
            if work.get("consumer_contract_json")
            else None
        )
        # Earlier 0.5 previews called a simulation archive "completed".
        if (
            work["status"] == "completed"
            and work["contract"]["approval_policy"].get("allowApply") is False
        ):
            work["status"] = WorkStatus.ARCHIVED.value
        work["trials"] = [
            dict(r)
            for r in self._conn.execute(
                "SELECT * FROM trials WHERE work_id=? ORDER BY rowid", (work_id,)
            )
        ]
        for trial in work["trials"]:
            trial["result"] = (
                json.loads(trial.pop("result_json")) if trial.get("result_json") else None
            )
            trial["consumer"] = (
                json.loads(trial.pop("consumer_json")) if trial.get("consumer_json") else None
            )
            if trial["consumer"]:
                consumer = trial["consumer"]
                trial["consumerContract"] = consumer.get("contract")
                trial["blockedReason"] = (consumer.get("receipt") or {}).get("blockedReason")
                trial["logs"] = consumer.get("logs", [])
                trial["artifactLinks"] = consumer.get("artifactIndex", [])
                trial["nextAction"] = consumer.get("nextAction")
            trial["runId"] = trial["trial_id"]
            trial["bot"] = self._run_bot(trial) if "bot_id" in trial.keys() else None
            trial["metrics"] = json.loads(trial.get("metrics_json") or "{}") if "metrics_json" in trial.keys() else {}
            trial["events"] = [self._run_event_dict(row) for row in self._conn.execute("SELECT * FROM run_events WHERE trial_id=? ORDER BY seq", (trial["trial_id"],)).fetchall()]
            trial["artifacts"] = [self._run_artifact_dict(row) for row in self._conn.execute("SELECT * FROM run_artifacts WHERE trial_id=? ORDER BY created_at,artifact_id", (trial["trial_id"],)).fetchall()]
        work["candidates"] = [
            dict(r)
            for r in self._conn.execute(
                "SELECT * FROM candidates WHERE work_id=? ORDER BY rowid", (work_id,)
            )
        ]
        for candidate in work["candidates"]:
            self._decode_candidate(candidate)
        work["evidence"] = [
            dict(r)
            for r in self._conn.execute(
                "SELECT * FROM evidence WHERE work_id=? ORDER BY rowid", (work_id,)
            )
        ]
        for evidence in work["evidence"]:
            evidence["payload"] = json.loads(evidence.pop("payload_json"))
            if evidence["digest"] != digest_json(evidence["payload"]):
                raise StoreError("记录与存档摘要不一致。")
            evidence["trusted"] = bool(evidence["trusted"])
        work["approvals"] = [
            dict(r)
            for r in self._conn.execute(
                "SELECT * FROM approvals WHERE work_id=? ORDER BY rowid", (work_id,)
            )
        ]
        work["steps"] = [
            dict(row)
            for row in self._conn.execute(
                "SELECT version,phase,elapsed_ms FROM step_times WHERE work_id=? ORDER BY version",
                (work_id,),
            )
        ]
        work["verification"] = next(
            (
                e["payload"]
                for e in reversed(work["evidence"])
                if e["kind"] == "verification" and e["payload"]["passed"]
            ),
            None,
        )
        from .workflow import calls

        work["calls"] = calls(work)
        return work

    def list_works(self, team_id: str = "default") -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT work_id FROM works WHERE team_id=? ORDER BY updated_at DESC", (team_id,)
        ).fetchall()
        return [self.get_work(row["work_id"]) for row in rows]

    def edit_draft(self, wid, version, title, objective, budget):
        if not all(isinstance(s, str) and s.strip() for s in (title, objective)):
            raise StoreError("请填写任务名称与目标。")
        if (
            self._conn.execute(
                "UPDATE works SET title=?,objective=?,max_trials=?,version=version+1,updated_at=? WHERE work_id=? AND version=? AND status='draft'",
                (title.strip(), objective.strip(), budget, utc_now(), wid, version),
            ).rowcount
            != 1
        ):
            raise StoreError("合同已变更，请重新审阅。")

    def save_draft(self, wid, spec, preview):
        self._conn.execute(
            "INSERT OR REPLACE INTO drafts VALUES (?,?,?,?)",
            (wid, canonical_json(spec), canonical_json(preview.to_dict()), preview.digest),
        )
        return self.get_work(wid)

    def freeze_contract(self, work_id: str, contract: WorkContract) -> dict[str, Any]:
        if contract.work_id != work_id:
            raise StoreError("contract work id mismatch")
        contract_json = canonical_json(contract.to_dict())
        with self.write():
            row = self._conn.execute(
                "SELECT status, contract_digest, version FROM works WHERE work_id=?", (work_id,)
            ).fetchone()
            if not row:
                raise StoreError(f"work not found: {work_id}")
            if row["status"] != WorkStatus.DRAFT.value:
                if row["contract_digest"] == contract.digest:
                    return self.get_work(work_id)
                raise StoreError("contract is already frozen")
            version = int(row["version"]) + 1
            self._conn.execute(
                "UPDATE works SET status=?, contract_json=?, contract_digest=?, base_revision=?, max_trials=?, version=?, updated_at=? WHERE work_id=?",
                (
                    WorkStatus.CONTRACT_FROZEN.value,
                    contract_json,
                    contract.digest,
                    contract.base_revision,
                    contract.budget["maxTrials"],
                    version,
                    utc_now(),
                    work_id,
                ),
            )
            self._audit(
                self._conn,
                "work",
                work_id,
                "contract.frozen",
                {"contractDigest": contract.digest},
                version,
            )
        return self.get_work(work_id)

    def update_work_status(
        self, work_id: str, status: WorkStatus, *, expected: Iterable[WorkStatus] = ()
    ) -> dict[str, Any]:
        with self.write():
            row = self._conn.execute(
                "SELECT status, version FROM works WHERE work_id=?", (work_id,)
            ).fetchone()
            if not row:
                raise StoreError(f"work not found: {work_id}")
            if expected and row["status"] not in {item.value for item in expected}:
                raise StoreError(
                    f"invalid work state transition from {row['status']} to {status.value}"
                )
            version = int(row["version"]) + 1
            self._conn.execute(
                "UPDATE works SET status=?, version=?, updated_at=? WHERE work_id=?",
                (status.value, version, utc_now(), work_id),
            )
            self._audit(
                self._conn, "work", work_id, "work.status", {"status": status.value}, version
            )
            work = self.get_work(work_id)
            if status.value in ("waiting_approval", "no_winner", "archived", "exported"):
                from . import regression
                from .learning import learn
                from .packed.campaign import PROFILE

                contract = work.get("contract") or {}
                if contract.get("execution_profile_id") in (*regression.PROFILES, PROFILE):
                    learn(self, work["team_id"], work)
            return work

    def set_search_generation(self, work_id: str, generation: int, trials_used: int) -> None:
        with self.write():
            self._conn.execute(
                "UPDATE works SET search_generation=?, trials_used=?, updated_at=? WHERE work_id=?",
                (generation, trials_used, utc_now(), work_id),
            )

    def add_candidate(
        self, candidate: CandidateSpec, status: CandidateStatus = CandidateStatus.ADMITTED
    ) -> dict[str, Any]:
        if candidate.contract_digest != (self.get_work(candidate.work_id).get("contract_digest")):
            raise StoreError("candidate contract digest mismatch")
        now = utc_now()
        with self.write():
            try:
                self._conn.execute(
                    "INSERT INTO candidates(candidate_id, work_id, digest, status, payload_json, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        candidate.candidate_id,
                        candidate.work_id,
                        candidate.digest,
                        status.value,
                        canonical_json(candidate.to_dict()),
                        now,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise StoreError(f"candidate admission conflict: {candidate.candidate_id}") from exc
        return self.get_candidate(candidate.candidate_id)

    def get_candidate(self, candidate_id: str) -> dict[str, Any]:
        row = self._conn.execute(
            "SELECT * FROM candidates WHERE candidate_id=?", (candidate_id,)
        ).fetchone()
        if not row:
            raise StoreError(f"candidate not found: {candidate_id}")
        result = dict(row)
        self._decode_candidate(result)
        return result

    @staticmethod
    def _decode_candidate(candidate):
        spec = json.loads(candidate.pop("payload_json"))
        if (
            candidate["digest"] != digest_json(spec)
            or candidate["work_id"] != spec["work_id"]
            or candidate["candidate_id"] != spec["candidate_id"]
        ):
            raise StoreError("候选与存档摘要不一致。")
        candidate.update(
            payload=spec["payload"], contractDigest=spec["contract_digest"], kind=spec["kind"]
        )

    def create_trial(self, work_id: str, candidate_id: str, generation: int, metadata: Mapping[str, Any] | None = None) -> dict[str, Any]:
        now = utc_now()
        trial_id = self._id("trial")
        candidate = self.get_candidate(candidate_id)
        source = candidate.get("payload") if isinstance(candidate.get("payload"), dict) else {}
        metadata = self._public(dict(metadata or {}))
        bot_id = metadata.get("botId") or source.get("botId")
        bot_version = metadata.get("botVersion") or source.get("botVersion")
        executor = metadata.get("executor") or source.get("executor") or ("agent" if bot_id else "code")
        parent = metadata.get("parentInvocationId") or source.get("parentInvocationId")
        config_ref = metadata.get("configSnapshotRef") or source.get("configSnapshotRef")
        with self.write():
            self._conn.execute(
                "INSERT INTO trials(trial_id, work_id, candidate_id, status, generation, metadata_json, bot_id, bot_version, executor, parent_invocation_id, config_snapshot_ref, started_at, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    trial_id,
                    work_id,
                    candidate_id,
                    TrialStatus.RUNNING.value,
                    generation,
                    canonical_json(metadata), bot_id, bot_version, executor, parent, config_ref,
                    now,
                    now,
                    now,
                ),
            )
            self.append_run_event(trial_id, {"eventId": f"{trial_id}:created", "eventType": "run_created", "actor": "system", "botId": bot_id, "botVersion": bot_version, "data": {"generation": generation}})
        return self.get_trial(trial_id)

    def get_trial(self, trial_id: str) -> dict[str, Any]:
        row, _ = self._trial_work(trial_id)
        result = dict(row)
        result["result"] = (
            json.loads(result.pop("result_json")) if result.get("result_json") else None
        )
        result["consumer"] = (
            json.loads(result.pop("consumer_json")) if result.get("consumer_json") else None
        )
        if result["consumer"]:
            consumer = result["consumer"]
            result["consumerContract"] = consumer.get("contract")
            result["blockedReason"] = (consumer.get("receipt") or {}).get("blockedReason")
            result["logs"] = consumer.get("logs", [])
            result["artifactLinks"] = consumer.get("artifactIndex", [])
            result["nextAction"] = consumer.get("nextAction")
        result["runId"] = trial_id
        result["bot"] = self._run_bot(row)
        result["metrics"] = json.loads(result.get("metrics_json") or "{}")
        result["events"] = [self._run_event_dict(item) for item in self._conn.execute("SELECT * FROM run_events WHERE trial_id=? ORDER BY seq", (trial_id,)).fetchall()]
        result["artifacts"] = [self._run_artifact_dict(item) for item in self._conn.execute("SELECT * FROM run_artifacts WHERE trial_id=? ORDER BY created_at,artifact_id", (trial_id,)).fetchall()]
        return result

    def get_run(self, run_id: str, team_id: str | None = None) -> dict[str, Any]:
        row, work = self._trial_work(run_id, team_id)
        result = self.get_trial(run_id)
        result.update({"workId": work["work_id"], "teamId": work["team_id"], "status": row["status"], "createdAt": row["created_at"], "startedAt": row["started_at"], "finishedAt": row["finished_at"], "updatedAt": row["updated_at"]})
        return result

    def list_runs(self, work_id: str, team_id: str | None = None) -> list[dict[str, Any]]:
        work = self._conn.execute("SELECT * FROM works WHERE work_id=?", (work_id,)).fetchone()
        if not work or (team_id is not None and work["team_id"] != team_id):
            raise StoreError("work not found")
        return [self.get_run(row["trial_id"], team_id) for row in self._conn.execute("SELECT trial_id FROM trials WHERE work_id=? ORDER BY created_at", (work_id,)).fetchall()]

    def save_run_metadata(self, run_id: str, payload: Mapping[str, Any], team_id: str | None = None) -> dict[str, Any]:
        row, _ = self._trial_work(run_id, team_id)
        data = self._public(dict(payload))
        bot = data.get("bot") if isinstance(data.get("bot"), Mapping) else data
        metadata = json.loads(row["metadata_json"] or "{}")
        if isinstance(data.get("metadata"), Mapping):
            metadata.update(data["metadata"])
        bot_id = bot.get("botId", row["bot_id"])
        bot_version = bot.get("botVersion", row["bot_version"])
        executor = bot.get("executor", row["executor"] or ("agent" if bot_id else "code"))
        parent = bot.get("parentInvocationId", row["parent_invocation_id"])
        config_ref = bot.get("configSnapshotRef", row["config_snapshot_ref"])
        if executor == "code":
            bot_id = bot_version = parent = config_ref = None
        with self.write():
            self._conn.execute("UPDATE trials SET metadata_json=?,bot_id=?,bot_version=?,executor=?,parent_invocation_id=?,config_snapshot_ref=?,updated_at=? WHERE trial_id=?", (canonical_json(metadata), bot_id, bot_version, executor, parent, config_ref, utc_now(), run_id))
        return self.get_run(run_id, team_id)

    def append_run_event(self, run_id: str, payload: Mapping[str, Any], team_id: str | None = None) -> dict[str, Any]:
        row, work = self._trial_work(run_id, team_id)
        event_id = str(payload.get("eventId") or payload.get("id") or "").strip()
        if not event_id:
            raise StoreError("eventId is required")
        existing = self._conn.execute("SELECT * FROM run_events WHERE event_id=? AND trial_id=?", (event_id, run_id)).fetchone()
        if existing:
            return self._run_event_dict(existing)
        raw = payload.get("data") if isinstance(payload.get("data"), Mapping) else payload.get("payload", {})
        if not isinstance(raw, Mapping):
            raise StoreError("event data must be an object")
        event_type = str(payload.get("eventType") or payload.get("type") or "bot_event")
        with self.write():
            seq = int(self._conn.execute("SELECT COALESCE(MAX(seq),0)+1 FROM run_events WHERE trial_id=?", (run_id,)).fetchone()[0])
            self._conn.execute("INSERT INTO run_events(event_id,trial_id,work_id,seq,event_type,bot_id,bot_version,invocation_id,parent_invocation_id,actor,data_json,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", (event_id, run_id, work["work_id"], seq, event_type, payload.get("botId") or row["bot_id"], payload.get("botVersion") or row["bot_version"], payload.get("invocationId"), payload.get("parentInvocationId") or row["parent_invocation_id"], str(payload.get("actor") or "system"), canonical_json(self._public(dict(raw))), utc_now()))
            self._audit(self._conn, "run", run_id, event_type, {"eventId": event_id, "seq": seq, "actor": payload.get("actor") or "system"}, seq)
        return self._run_event_dict(self._conn.execute("SELECT * FROM run_events WHERE event_id=? AND trial_id=?", (event_id, run_id)).fetchone())

    def get_run_events(self, run_id: str, after_seq: int = 0, limit: int = 100, team_id: str | None = None) -> dict[str, Any]:
        self._trial_work(run_id, team_id)
        safe_limit = max(1, min(int(limit), 500))
        after = max(0, int(after_seq))
        rows = self._conn.execute("SELECT * FROM run_events WHERE trial_id=? AND seq>? ORDER BY seq LIMIT ?", (run_id, after, safe_limit + 1)).fetchall()
        events = rows[:safe_limit]
        return {"runId": run_id, "events": [self._run_event_dict(row) for row in events], "afterSeq": after, "nextSeq": events[-1]["seq"] if events else after, "hasMore": len(rows) > safe_limit, "limit": safe_limit}

    def update_run_metrics(self, run_id: str, payload: Mapping[str, Any], team_id: str | None = None) -> dict[str, Any]:
        row, _ = self._trial_work(run_id, team_id)
        metrics = payload.get("metrics") if isinstance(payload.get("metrics"), Mapping) else payload
        merged = json.loads(row["metrics_json"] or "{}")
        merged.update(self._public(dict(metrics)))
        if merged.get("baseline_ratio") is None and merged.get("e2e_time_ms") and merged.get("baseline_e2e_time_ms"):
            merged["baseline_ratio"] = merged["baseline_e2e_time_ms"] / merged["e2e_time_ms"]
        with self.write():
            self._conn.execute("UPDATE trials SET metrics_json=?,updated_at=? WHERE trial_id=?", (canonical_json(merged), utc_now(), run_id))
        return {"runId": run_id, "metrics": merged}

    def accept_consumer_receipt(
        self, run_id: str, payload: Mapping[str, Any], team_id: str | None = None
    ) -> dict[str, Any]:
        """Persist a generic consumer receipt and its indexed artifact links."""
        from .consumer import normalize_receipt

        row, work = self._trial_work(run_id, team_id)
        try:
            consumer = normalize_receipt(payload, run_id=run_id, work_id=work["work_id"])
        except ValueError as exc:
            raise StoreError(str(exc)) from exc
        existing = json.loads(row["consumer_json"] or "{}")
        old_receipt = existing.get("receipt", {}) if isinstance(existing, Mapping) else {}
        new_receipt = consumer["receipt"]
        if old_receipt.get("receiptId") and old_receipt.get("receiptId") == new_receipt.get("receiptId"):
            return self.get_run(run_id, team_id)
        contract_digest = digest_json(consumer["contract"])
        stored_contract = work["consumer_contract_json"]
        if stored_contract and digest_json(json.loads(stored_contract)) != contract_digest:
            raise StoreError("consumer contract is already bound to another digest")
        status = str(new_receipt["status"])
        reason = new_receipt.get("blockedReason", new_receipt.get("reason"))
        failure_reason = (
            reason.get("code") if isinstance(reason, Mapping) and reason.get("code") else reason
        )
        now = utc_now()
        with self.write():
            self._conn.execute(
                "UPDATE works SET consumer_contract_json=?, updated_at=? WHERE work_id=?",
                (canonical_json(consumer["contract"]), now, work["work_id"]),
            )
            self._conn.execute(
                "UPDATE trials SET consumer_json=?, status=?, failure_reason=?, finished_at=?, updated_at=? WHERE trial_id=?",
                (
                    canonical_json(consumer),
                    status,
                    str(failure_reason) if failure_reason is not None else None,
                    now if status in {"blocked", "failed", "completed", "succeeded"} else row["finished_at"],
                    now,
                    run_id,
                ),
            )
            event_id = str(new_receipt.get("receiptId") or f"{run_id}:consumer:{digest_json(consumer)[:16]}")
            self.append_run_event(
                run_id,
                {
                    "eventId": event_id,
                    "eventType": "consumer_receipt",
                    "actor": "consumer",
                    "data": {
                        "status": status,
                        "blockedReason": reason,
                        "nextAction": consumer["nextAction"],
                    },
                },
                team_id,
            )
            for item in consumer["artifactIndex"]:
                self.register_run_artifact(
                    run_id,
                    {
                        **item,
                        "artifactId": item.get("artifactId") or item.get("id"),
                        "name": item.get("name") or item.get("path"),
                        "uri": item.get("uri") or item.get("url") or item.get("path"),
                    },
                    team_id,
                )
        return self.get_run(run_id, team_id)

    def bot_activity(self, team_id: str | None = None) -> list[dict[str, Any]]:
        query = "SELECT bot_id, bot_version, COUNT(*) AS runs FROM trials t JOIN works w ON w.work_id=t.work_id WHERE bot_id IS NOT NULL"
        args = []
        if team_id is not None:
            query += " AND w.team_id=?"
            args.append(team_id)
        query += " GROUP BY bot_id, bot_version ORDER BY bot_id, bot_version"
        return [{"botId": row["bot_id"], "botVersion": row["bot_version"], "runs": row["runs"]} for row in self._conn.execute(query, args)]

    def register_run_artifact(self, run_id: str, payload: Mapping[str, Any], team_id: str | None = None) -> dict[str, Any]:
        _, work = self._trial_work(run_id, team_id)
        name = str(payload.get("name") or payload.get("path") or "").strip()
        uri = str(payload.get("uri") or payload.get("url") or payload.get("path") or "").strip()
        if not name or not uri:
            raise StoreError("artifact name and uri are required")
        artifact_id = str(payload.get("artifactId") or payload.get("id") or self._id("artifact"))
        existing = self._conn.execute("SELECT * FROM run_artifacts WHERE artifact_id=?", (artifact_id,)).fetchone()
        if existing:
            if existing["trial_id"] != run_id:
                raise StoreError("artifactId belongs to another run")
            return self._run_artifact_dict(existing)
        content = payload.get("content")
        if isinstance(content, (dict, list)):
            content = canonical_json(self._public(content))
        elif content is not None:
            content = str(content)
        encoded = content.encode("utf-8") if content is not None else None
        with self.write():
            self._conn.execute("INSERT INTO run_artifacts(artifact_id,trial_id,work_id,name,uri,content_type,byte_size,sha256,shared,metadata_json,content_text,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", (artifact_id, run_id, work["work_id"], name, uri, str(payload.get("contentType") or "application/octet-stream"), payload.get("byteSize") if payload.get("byteSize") is not None else (len(encoded) if encoded is not None else None), payload.get("sha256") or (hashlib.sha256(encoded).hexdigest() if encoded is not None else None), int(bool(payload.get("shared", False))), canonical_json(self._public(dict(payload.get("metadata") or {}))), content, utc_now()))
        return self._run_artifact_dict(self._conn.execute("SELECT * FROM run_artifacts WHERE artifact_id=?", (artifact_id,)).fetchone())

    def get_run_artifacts(self, run_id: str, team_id: str | None = None) -> list[dict[str, Any]]:
        self._trial_work(run_id, team_id)
        return [self._run_artifact_dict(row) for row in self._conn.execute("SELECT * FROM run_artifacts WHERE trial_id=? ORDER BY created_at,artifact_id", (run_id,)).fetchall()]

    def get_artifact(self, artifact_id: str, team_id: str | None = None) -> dict[str, Any]:
        row = self._conn.execute("SELECT a.*, w.team_id FROM run_artifacts a JOIN works w ON w.work_id=a.work_id WHERE a.artifact_id=?", (artifact_id,)).fetchone()
        if not row or (team_id is not None and row["team_id"] != team_id):
            raise StoreError("artifact not found")
        return self._run_artifact_dict(row)

    def get_run_artifact(self, run_id: str, artifact_id: str, team_id: str | None = None) -> dict[str, Any]:
        artifact = self.get_artifact(artifact_id, team_id)
        if artifact["runId"] != run_id:
            raise StoreError("artifact not found")
        return artifact

    def put_cognitive_record(
        self,
        record: Mapping[str, Any],
        *,
        actor: str,
        team_id: str = "default",
        account_id: str = "local-account",
        publish: bool = False,
        confirm: bool = False,
    ) -> dict[str, Any]:
        """Persist a private observation; team publication is a separate snapshot operation."""
        if publish or confirm:
            raise StoreError("cognitive records are private; publish an approved snapshot")
        data = dict(record)
        required = ("recordId", "taskId", "botId", "botVersion", "scope", "status", "evidenceDigest", "observation")
        if any(not data.get(key) for key in required):
            raise StoreError("cognitive record is incomplete")
        if data["scope"] != "private":
            raise StoreError("raw cognitive records must be private")
        validate_safe_projection(data["observation"])
        now = data.get("createdAt") or utc_now()
        with self.write():
            existing = self._conn.execute(
                "SELECT * FROM fow_cognitive_records WHERE team_id=? AND account_id=? AND scope=? AND task_id=?",
                (team_id, account_id, data["scope"], data["taskId"]),
            ).fetchone()
            if existing:
                existing_data = dict(existing)
                existing_data["observation"] = json.loads(existing_data["observation"])
                return cognitive_record_dto(existing_data)
            self._conn.execute(
                """INSERT INTO fow_cognitive_records
                (record_id,team_id,account_id,task_id,bot_id,bot_version,scope,status,
                 evidence_digest,observation,created_at,approved_by,snapshot_id,version)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    str(data["recordId"]), team_id, account_id, str(data["taskId"]),
                    str(data["botId"]), int(data["botVersion"]), str(data["scope"]),
                    str(data["status"]), str(data["evidenceDigest"]),
                    canonical_json(redact(data["observation"])), now, None, None, 1,
                ),
            )
        return self.get_cognitive_record(str(data["recordId"]), team_id=team_id, account_id=account_id, include_private=True)

    def get_cognitive_record(
        self, record_id: str, *, team_id: str = "default", account_id: str = "local-account", include_private: bool = False
    ) -> dict[str, Any]:
        row = self._conn.execute(
            "SELECT * FROM fow_cognitive_records WHERE record_id=? AND team_id=? AND account_id=?",
            (record_id, team_id, account_id),
        ).fetchone()
        if not row:
            raise StoreError("cognitive record not found")
        data = dict(row)
        data["observation"] = json.loads(data.pop("observation"))
        return cognitive_record_dto(data)

    def list_cognitive_records(
        self, *, team_id: str = "default", account_id: str = "local-account", task_id: str | None = None,
        bot_id: str | None = None, status: str | None = None,
    ) -> list[dict[str, Any]]:
        query = "SELECT * FROM fow_cognitive_records WHERE team_id=? AND account_id=?"
        args: list[Any] = [team_id, account_id]
        for field, value in (("task_id", task_id), ("bot_id", bot_id), ("status", status)):
            if value is not None:
                query += f" AND {field}=?"
                args.append(value)
        query += " ORDER BY created_at, record_id"
        rows = []
        for row in self._conn.execute(query, args):
            data = dict(row)
            data["observation"] = json.loads(data.pop("observation"))
            rows.append(cognitive_record_dto(data))
        return rows

    def put_cognitive_snapshot(
        self,
        snapshot: Mapping[str, Any],
        *,
        actor: str,
        team_id: str = "default",
        account_id: str = "local-account",
        confirm: bool = False,
    ) -> dict[str, Any]:
        if not confirm:
            raise StoreError("explicit confirmation is required")
        record_id = str(snapshot.get("recordId") or "")
        if not record_id:
            raise StoreError("recordId is required")
        record = self.get_cognitive_record(record_id, team_id=team_id, account_id=account_id, include_private=True)
        observation = redact(snapshot.get("observation", record["observation"]))
        validate_safe_projection(observation)
        snapshot_id = str(snapshot.get("snapshotId") or self._id("snapshot"))
        with self.write():
            previous = self._conn.execute(
                "SELECT * FROM fow_cognitive_snapshots WHERE snapshot_id=?", (snapshot_id,)
            ).fetchone()
            if previous:
                return cognitive_snapshot_dto(dict(previous, observation=json.loads(previous["content"])))
            version = int(record.get("version") or 1)
            self._conn.execute(
                "INSERT INTO fow_cognitive_snapshots(snapshot_id,corp,team,task_id,record_id,bot_id,bot_version,version,content,approved_by,visible,revoked,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (snapshot_id, team_id, team_id, record["taskId"], record_id, record["botId"], record["botVersion"], version,
                 canonical_json(observation), actor, 1, 0, utc_now()),
            )
            self._conn.execute(
                "UPDATE fow_cognitive_records SET approved_by=?,snapshot_id=? WHERE record_id=?",
                (actor, snapshot_id, record_id),
            )
        return self.get_cognitive_snapshot(snapshot_id, team_id=team_id, account_id=account_id)

    def get_latest_cognitive_snapshot(self, bot_id: str, bot_version: int, *, team_id: str = "default", account_id: str = "local-account") -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM fow_cognitive_snapshots WHERE team=? AND bot_id=? AND bot_version=? AND revoked=0 ORDER BY version DESC,created_at DESC LIMIT 1",
            (team_id, bot_id, bot_version),
        ).fetchone()
        return None if not row else cognitive_snapshot_dto(dict(row, observation=json.loads(row["content"])))

    def get_cognitive_snapshot(self, snapshot_id: str, *, team_id: str = "default", account_id: str = "local-account") -> dict[str, Any]:
        row = self._conn.execute(
            "SELECT * FROM fow_cognitive_snapshots WHERE snapshot_id=? AND team=? AND revoked=0",
            (snapshot_id, team_id),
        ).fetchone()
        if not row:
            raise StoreError("cognitive snapshot not found")
        return cognitive_snapshot_dto(dict(row, observation=json.loads(row["content"])))

    def revoke_cognitive_snapshot(self, snapshot_id: str, *, actor: str, team_id: str = "default", account_id: str = "local-account") -> dict[str, Any]:
        with self.write():
            changed = self._conn.execute(
                "UPDATE fow_cognitive_snapshots SET revoked=1 WHERE snapshot_id=? AND team=? AND revoked=0",
                (snapshot_id, team_id),
            ).rowcount
            if not changed:
                raise StoreError("cognitive snapshot not found")
        return {"snapshotId": snapshot_id, "revoked": True}

    def compare_runs(self, run_ids: list[str], team_id: str | None = None) -> dict[str, Any]:
        runs = [self.get_run(run_id, team_id) for run_id in run_ids]
        groups = {}
        for run in runs:
            metrics = run.get("metrics") or {}
            key = tuple(
                metrics.get(k)
                for k in ("kernel", "shape", "dtype", "hardware", "measurement_basis", "baseline_version")
            )
            groups.setdefault(key, []).append({"runId": run["runId"], "metrics": metrics})
        return {"runs": runs, "groups": [{"kernel": k[0], "shape": k[1], "dtype": k[2], "hardware": k[3], "measurementBasis": k[4], "baselineVersion": k[5], "runs": v} for k, v in groups.items()]}

    def set_trial_result(
        self,
        trial_id: str,
        *,
        status: TrialStatus,
        result: Mapping[str, Any] | None = None,
        failure_reason: str | None = None,
        receipt_digest: str | None = None,
    ) -> dict[str, Any]:
        now = utc_now()
        metrics = result.get("metrics", {}) if isinstance(result, Mapping) and isinstance(result.get("metrics", {}), Mapping) else {}
        with self.write():
            row = self._conn.execute(
                "SELECT status, generation FROM trials WHERE trial_id=?", (trial_id,)
            ).fetchone()
            if not row:
                raise StoreError(f"trial not found: {trial_id}")
            if row["status"] != TrialStatus.RUNNING or status not in (
                TrialStatus.MEASURED,
                TrialStatus.FAILED,
            ):
                raise StoreError("试验已经结束或目标状态无效。")
            self._conn.execute(
                "UPDATE trials SET status=?, result_json=?, metrics_json=?, failure_reason=?, trusted_receipt_digest=?, started_at=COALESCE(started_at, ?), finished_at=?, updated_at=? WHERE trial_id=?",
                (
                    status.value,
                    canonical_json(result) if result is not None else None,
                    canonical_json(self._public(dict(metrics))),
                    failure_reason,
                    receipt_digest,
                    now,
                    now,
                    now,
                    trial_id,
                ),
            )
            self.append_run_event(trial_id, {"eventId": f"{trial_id}:finished:{status.value}", "eventType": "run_finished", "actor": "system", "data": {"status": status.value, "metrics": self._public(dict(metrics))}})
        return self.get_trial(trial_id)

    def add_evidence(
        self,
        work_id: str,
        kind: EvidenceKind | str,
        payload: Mapping[str, Any],
        *,
        trusted: bool,
        trial_id: str | None = None,
    ) -> dict[str, Any]:
        evidence_id = self._id("evi")
        digest = digest_json(payload)
        with self.write():
            self._conn.execute(
                "INSERT INTO evidence VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    evidence_id,
                    work_id,
                    trial_id,
                    str(kind),
                    int(trusted),
                    digest,
                    canonical_json(payload),
                    utc_now(),
                ),
            )
            if trial_id and str(kind) in (
                EvidenceKind.MEASUREMENT.value,
                EvidenceKind.VERIFICATION.value,
            ):
                document = {
                    "evidenceId": evidence_id,
                    "workId": work_id,
                    "trialId": trial_id,
                    "kind": str(kind),
                    "trusted": bool(trusted),
                    "digest": digest,
                    "payload": self._public(dict(payload)),
                }
                content = canonical_json(document)
                artifact_id = f"artifact_{evidence_id}"
                self._conn.execute(
                    "INSERT OR REPLACE INTO run_artifacts(artifact_id,trial_id,work_id,name,uri,content_type,byte_size,sha256,shared,metadata_json,content_text,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        artifact_id,
                        trial_id,
                        work_id,
                        f"{kind}-report.json",
                        f"inline://{artifact_id}",
                        "application/json",
                        len(content.encode("utf-8")),
                        hashlib.sha256(content.encode("utf-8")).hexdigest(),
                        1,
                        canonical_json({"evidenceId": evidence_id, "kind": str(kind), "digest": digest}),
                        content,
                        utc_now(),
                    ),
                )
        return {
            "evidenceId": evidence_id,
            "workId": work_id,
            "trialId": trial_id,
            "kind": str(kind),
            "trusted": trusted,
            "digest": digest,
            "payload": dict(payload),
        }

    def _persist_execution_gate(self, work_id, state, expected_version):
        row = self._conn.execute(
            "SELECT version FROM works WHERE work_id=?", (work_id,)
        ).fetchone()
        if not row:
            raise StoreError(f"work not found: {work_id}")
        if int(row["version"]) != expected_version:
            raise StoreError("execution gate conflict: refresh and retry")
        self.add_evidence(work_id, "execution_gate", state, trusted=False)
        version = expected_version + 1
        self._conn.execute(
            "UPDATE works SET version=?, updated_at=? WHERE work_id=? AND version=?",
            (version, utc_now(), work_id, expected_version),
        )
        if self._conn.execute("SELECT changes()").fetchone()[0] != 1:
            raise StoreError("execution gate conflict: refresh and retry")
        return self.get_work(work_id)

    def persist_execution_gate(self, work_id, state, expected_version):
        with self.write():
            return self._persist_execution_gate(work_id, state, expected_version)

    def add_approval(
        self, work_id: str, candidate_id: str, approved_by: str, expires_at: str | None = None
    ) -> dict[str, Any]:
        approval_id = self._id("approval")
        with self.write():
            work = self.get_work(work_id)
            winner = work["verification"]
            if (
                work["status"] != WorkStatus.WAITING_APPROVAL
                or not winner
                or winner["candidateId"] != candidate_id
                or self.get_candidate(candidate_id)["work_id"] != work_id
                or work["approvals"]
            ):
                raise StoreError("只能确认当前 Work 尚未确认的复测结果。")
            version = work["version"] + 1
            self._conn.execute(
                "INSERT INTO approvals VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    approval_id,
                    work_id,
                    candidate_id,
                    "approved",
                    approved_by,
                    expires_at,
                    utc_now(),
                ),
            )
            self._conn.execute(
                "UPDATE works SET version=?, updated_at=? WHERE work_id=?",
                (version, utc_now(), work_id),
            )
            self._audit(
                self._conn,
                "work",
                work_id,
                "work.approved",
                {"candidateId": candidate_id, "approvalId": approval_id},
                version,
            )
        return dict(
            self._conn.execute(
                "SELECT * FROM approvals WHERE approval_id=?", (approval_id,)
            ).fetchone()
        )

    def get_approved_candidate(self, work_id: str, candidate_id: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM approvals WHERE work_id=? AND candidate_id=? AND status='approved' AND (expires_at IS NULL OR julianday(expires_at)>julianday('now'))",
            (work_id, candidate_id),
        ).fetchone()
        return dict(row) if row else None

    def promote_experience(
        self, work_id: str, candidate_id: str, scope: Mapping[str, Any], outcome: Mapping[str, Any]
    ) -> dict[str, Any]:
        exp_id = self._id("exp")
        with self.write():
            work = self.get_work(work_id)
            if work["status"] != WorkStatus.WAITING_APPROVAL or not self.get_approved_candidate(
                work_id, candidate_id
            ):
                raise StoreError("approval required for this candidate")
            candidate = self.get_candidate(candidate_id)
            if (
                candidate["work_id"] != work_id
                or candidate["digest"] != outcome.get("candidateDigest")
                or outcome.get("config") != candidate["payload"]["config"]
                or outcome.get("verification") != work["verification"]
            ):
                raise StoreError("经验必须与原始配置和复测结果一致。")
            status = (
                "local_cpu" if work["contract"]["workload"]["hardware"] == "cpu" else "simulated"
            )
            self._conn.execute(
                "INSERT INTO experiences VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    exp_id,
                    work["team_id"],
                    work_id,
                    status,
                    canonical_json(scope),
                    canonical_json(outcome),
                    utc_now(),
                ),
            )
        return {
            "experienceId": exp_id,
            "teamId": work["team_id"],
            "workId": work_id,
            "status": status,
            "scope": dict(scope),
            "outcome": dict(outcome),
        }

    def list_experiences(self, team_id: str = "default") -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM experiences WHERE team_id=? ORDER BY created_at DESC", (team_id,)
        ).fetchall()
        result = []
        for row in rows:
            result.append(
                {
                    **dict(row),
                    "scope": json.loads(row["scope_json"]),
                    "outcome": json.loads(row["outcome_json"]),
                }
            )
        return result

    def overview(self, team_id: str = "default") -> dict[str, Any]:
        works = self.list_works(team_id)
        return {
            "teamId": team_id,
            "activeWorks": [
                w
                for w in works
                if w["status"]
                not in {
                    WorkStatus.ARCHIVED.value,
                    WorkStatus.EXPORTED.value,
                    WorkStatus.NO_WINNER.value,
                    WorkStatus.CANCELLED.value,
                }
            ],
            "recentWorks": works,
            "experienceCount": len(self.list_experiences(team_id)),
            "runtime": {"authority": "local-sqlite", "mode": "local"},
        }
