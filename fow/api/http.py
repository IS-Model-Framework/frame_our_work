from __future__ import annotations

import base64
import json
import re
import sqlite3
import uuid
from collections.abc import Callable
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .. import bots, local_run, proton, regression, search, templates, workflow
from ..adapters import cpu
from ..client_config import DEFAULT_SERVER_URL
from ..domain import ACCEPTANCE_MODES, WorkStatus, canonical_json, digest_json, utc_now
from ..execution_gates import ExecutionGate, GateState, RollbackPlan
from ..executor import LocalExecutor
from ..hot_loading import HotLoadRegistry
from ..memory_refresh import (
    DEFAULT_TICK_INTERVAL_SECONDS,
    LocalMemoryRefreshRuntime,
    create_local_memory_refresh_runtime,
    is_local_refresh_bot,
    normalize_memory_ref_key,
)
from ..packed.campaign import PROFILE, Flex
from ..packed.workspace import sky
from ..runtime import FowRuntime, check_budget
from ..runtime_adapter import ConsumerRuntimeAdapter, discover_capabilities
from ..store import FowStore, StoreError
from ..update import APP_VERSION, update_status

_BOT_AVATAR_ID = re.compile(r"avatar-(?:0[1-9]|1[0-9]|20)\Z")
_BOT_CLOCK_TIME = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]\Z")
_BOT_SERVER_MANAGED_FIELDS = frozenset(
    {
        "owner",
        "owner_id",
        "ownerId",
        "created_by",
        "createdBy",
        "created_at",
        "createdAt",
        "author",
        "can_edit",
        "canEdit",
        "editable",
    }
)


def workflow_routes(registry, selected):
    """Validate workflow routes, including the selected provider thinking effort."""
    if selected is None:
        return {}
    return registry.routes(selected)


class FowApi:
    def __init__(
        self,
        store: FowStore,
        runtime=None,
        team_id="default",
        model=None,
        actor="local-user",
        *,
        memory_refresh_runtime: LocalMemoryRefreshRuntime | None = None,
        authority: str = "operator",
    ):
        self.store = store
        self.runtime = runtime or FowRuntime(store)
        if getattr(self.runtime, "trusted_execution", None) is not None:
            raise ValueError("trusted execution must run outside the desktop API")
        self.team_id = team_id
        self.model = model
        self.actor = actor
        self.authority = authority
        self.runtime_adapter = ConsumerRuntimeAdapter(store)
        self._hot_load = HotLoadRegistry(store, team_id=team_id, actor=actor)
        self._memory_refresh_runtime: LocalMemoryRefreshRuntime | None = memory_refresh_runtime
        self.executor = LocalExecutor(store)
        self.local_run = local_run.LocalRunRuntime(store, lambda: self.executor.providers)
        self.regression = regression.Regression(store)
        self.flex = Flex(
            store,
            self.executor.providers,
            actor=self.actor,
            authority=self.authority,
        )
        self.cpu = FowRuntime(store, cpu.CpuAttentionHarness())
        self.cpu.register_repository(
            binding_id=cpu.BINDING,
            team_id=team_id,
            name="Local CPU Attention",
            root="builtin",
            revision="numpy-v1",
            allowed_paths=["attention", "projection"],
        )
        self.runtime.register_repository(
            binding_id="repo_default",
            team_id=team_id,
            name="Pallas simulation",
            root="simulation",
            revision="fixture-v2",
            allowed_paths=["attention"],
        )

    @property
    def memory_refresh_runtime(self) -> LocalMemoryRefreshRuntime | None:
        return self._memory_refresh_runtime

    @property
    def hot_load(self) -> HotLoadRegistry | None:
        """Keep lightweight test adapters compatible with ``FowApi.__new__``."""
        return getattr(self, "_hot_load", None)

    @memory_refresh_runtime.setter
    def memory_refresh_runtime(self, runtime: LocalMemoryRefreshRuntime | None) -> None:
        self._memory_refresh_runtime = runtime

    def _get_memory_refresh_runtime(self) -> LocalMemoryRefreshRuntime:
        if self._memory_refresh_runtime is None:
            self._memory_refresh_runtime = create_local_memory_refresh_runtime(
                self.store.path,
                scope=self.team_id,
                connection=self.store._conn if self.store.path == ":memory:" else None,
                lock=self.store._lock if self.store.path == ":memory:" else None,
            )
        return self._memory_refresh_runtime

    def _execution_gate(self, work):
        records = [item for item in work.get("evidence", ()) if item["kind"] == "execution_gate"]
        if not records:
            return ExecutionGate(work["work_id"])
        return ExecutionGate(work["work_id"], state=GateState.from_dict(records[-1]["payload"]))

    def _save_execution_gate(self, gate, expected_version):
        return self.store.persist_execution_gate(
            gate.run_id, gate.state.to_dict(), expected_version
        )

    def _execution_gate_action(self, work, action, data):
        gate = self._execution_gate(work)
        fields = {
            "observe": {"evidence", "evidenceId", "environmentDigest"},
            "suggest": {"suggestion"},
            "approve": {"scope", "rollback"},
            "dispatch-local": {"environmentDigest"},
            "dispatch-remote": {"environmentDigest"},
            "release": {"environmentDigest"},
            "block": {"reason"},
        }
        if action not in fields:
            raise StoreError("unknown execution gate action")
        if set(data) - fields[action]:
            raise ValueError("execution gate request contains unsupported fields")
        if action == "observe":
            gate.observe(
                data["evidence"],
                evidence_id=data["evidenceId"],
                environment_digest=data["environmentDigest"],
                actor=self.actor,
                authority=self.authority,
            )
        elif action == "suggest":
            gate.suggest(data["suggestion"], actor=self.actor, authority=self.authority)
        elif action == "approve":
            rollback = data.get("rollback")
            if not isinstance(rollback, dict) or set(rollback) != {"action", "checkpoint"}:
                raise ValueError("rollback must contain action and checkpoint")
            gate.approve(
                data["scope"],
                actor=self.actor,
                authority=self.authority,
                rollback=RollbackPlan.from_dict(rollback),
            )
        elif action == "dispatch-local":
            gate.dispatch_local(
                environment_digest=data["environmentDigest"],
                actor=self.actor,
                authority=self.authority,
                execute=lambda: {"authorized": True},
                rollback=lambda _: None,
            )
        elif action == "dispatch-remote":
            gate.authorize_remote(
                environment_digest=data["environmentDigest"],
                actor=self.actor,
                authority=self.authority,
            )
        elif action == "release":
            gate.authorize_release(
                environment_digest=data["environmentDigest"],
                actor=self.actor,
                authority=self.authority,
            )
        else:
            gate.block(data["reason"], actor=self.actor, authority=self.authority)
        updated = self._save_execution_gate(gate, work["version"])
        return 200, {"work": updated, "gate": gate.state.to_dict()}

    def dispatch(self, method, path, body, *, token=None):
        parsed = urlparse(path)
        route = parsed.path.strip("/").split("/")
        query = parse_qs(parsed.query)
        if route[:2] != ["api", "v2"]:
            return 404, {"error": "not found"}
        if body is not None and not isinstance(body, dict):
            return 400, {"error": "request body must be a JSON object"}
        try:
            return self._route(method, route[2:], body or {}, query)
        except PermissionError as exc:
            return 403, {"error": str(exc)}
        except StoreError as exc:
            return 409, {"error": str(exc)}
        except (KeyError, TypeError, ValueError) as exc:
            return 400, {"error": str(exc)}

    def _ensure_v2_tables(self):
        if getattr(self, "_v2_tables_ready", False):
            return
        with self.store.write():
            self.store._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS v2_bots (
                    team_id TEXT NOT NULL,
                    bot_id TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    content TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    owner TEXT,
                    editors TEXT NOT NULL DEFAULT '[]',
                    PRIMARY KEY(team_id, bot_id, version)
                );
                CREATE TABLE IF NOT EXISTS v2_run_events (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    team_id TEXT NOT NULL,
                    work_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    bot_id TEXT,
                    invocation_id TEXT,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS v2_roundtable_members (
                    team_id TEXT NOT NULL,
                    work_id TEXT NOT NULL,
                    member_id TEXT NOT NULL,
                    bot_id TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    source TEXT NOT NULL,
                    invited_by TEXT,
                    added_at TEXT NOT NULL,
                    PRIMARY KEY(team_id, work_id, member_id)
                );
                CREATE TABLE IF NOT EXISTS v2_gate_decisions (
                    decision_id TEXT PRIMARY KEY,
                    team_id TEXT NOT NULL,
                    work_id TEXT NOT NULL,
                    gate_id TEXT NOT NULL,
                    attempt INTEGER NOT NULL,
                    action TEXT NOT NULL,
                    comment TEXT NOT NULL,
                    request_id TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(team_id, work_id, gate_id, request_id)
                );
                """
            )
            cols = {
                row[1]
                for row in self.store._conn.execute("PRAGMA table_info(v2_bots)")
            }
            if "owner" not in cols:
                self.store._conn.execute("ALTER TABLE v2_bots ADD COLUMN owner TEXT")
            if "editors" not in cols:
                self.store._conn.execute(
                    "ALTER TABLE v2_bots ADD COLUMN editors TEXT NOT NULL DEFAULT '[]'"
                )
        self._v2_tables_ready = True

    def _operations(self, works, running_id=None):
        """Shape local-only attention items without mutating or acting on a Work."""
        now = datetime.now(timezone.utc)
        items = []
        for work in works:
            evidence = work["evidence"]
            dispatch = next(
                (e["payload"] for e in reversed(evidence) if e["kind"] == "dispatch"), None
            )
            state = dispatch.get("state") if dispatch else None
            dispatch_index = next(
                (i for i in range(len(evidence) - 1, -1, -1) if evidence[i]["kind"] == "dispatch"),
                -1,
            )
            pool_down = bool(dispatch) and any(
                i > dispatch_index
                and evidence[i]["kind"] == "pool_unavailable"
                and evidence[i]["payload"].get("name") == dispatch.get("name")
                for i in range(len(evidence))
            )
            reason = None
            action = "打开工作"
            severity = "info"
            if work["status"] == "blocked":
                blk = local_run.blocked_info(work) or {}
                reason = blk.get("reason") or "运行已阻塞"
                action = "查看阻塞原因并恢复或取消"
                severity = "critical"
            elif work["status"] == "paused":
                reason, action, severity = "任务已暂停", "恢复或取消运行", "info"
            elif work["status"] == "waiting_approval":
                reason, action, severity = "等待人工确认", "查看复测证据", "warning"
            elif work["status"] == "no_winner" and proton.is_work(work):
                reason, action, severity = "CPU 验证未通过", "查看逐例结果", "critical"
            elif work["status"] == "no_winner":
                reason, action, severity = "没有候选通过验收", "查看未达标原因", "critical"
            elif state == "unknown":
                reason, action, severity = "远端作业身份待核对", "核对 Job ID 后同步", "warning"
            elif state == "prepared":
                reason, action, severity = "作业包已准备，尚未提交", "核对作业包并提交", "warning"
            elif state == "queued":
                reason, action, severity = "远端作业等待同步", "同步已有作业", "warning"
            elif pool_down:
                reason, action, severity = "共享池或 API 不可用", "检查连接诊断", "critical"
            elif running_id == work["work_id"]:
                reason, action, severity = "本机执行器正在运行", "查看运行进度", "info"
            elif any(e["kind"] == "failure" for e in work["evidence"][-2:]):
                reason, action, severity = "最近一次执行失败", "查看执行记录", "critical"
            if reason:
                updated = work["updated_at"]
                try:
                    stale = (now - datetime.fromisoformat(updated)).total_seconds() > 1800
                except (TypeError, ValueError):
                    stale = False
                if state == "queued" and stale:
                    reason, action, severity = "作业同步已过期", "同步已有作业", "critical"
                items.append(
                    {
                        "workId": work["work_id"],
                        "title": work["title"],
                        "status": work["status"],
                        "reason": reason,
                        "severity": severity,
                        "updatedAt": updated,
                        "remoteJob": dispatch.get("job") if dispatch else None,
                        "remoteName": dispatch.get("name") if dispatch else None,
                        "nextAction": action,
                    }
                )
        return items

    def _route(self, method, route, data, query=None):
        query = query or {}
        if route == ["runtime", "capabilities"] and method == "GET":
            return 200, {"schema": "fow.runtime.discovery.v1", "capabilities": discover_capabilities()}
        if route == ["persistent-runs"]:
            if method == "GET":
                return 200, {"runs": self.store.list_persistent_runs(self.team_id)}
            if method == "POST":
                tasks = data.get("tasks") or []
                return 201, self.runtime.persistent_runs.create(
                    team_id=self.team_id,
                    title=str(data["title"]),
                    tasks=tasks,
                    backlog=data.get("backlog"),
                    next_actions=data.get("nextActions"),
                    project_id=data.get("projectId"),
                    task_id=data.get("taskId"),
                    metadata=data.get("metadata"),
                    run_id=data.get("runId"),
                )
        if route and route[0] == "persistent-runs" and len(route) >= 2:
            run_id = route[1]
            if len(route) == 2 and method == "GET":
                return 200, self.store.get_persistent_run(run_id, self.team_id)
            if len(route) == 3 and route[2] == "events":
                if method == "GET":
                    return 200, {"events": self.store.get_persistent_run_events(run_id, self.team_id)}
                if method == "POST":
                    return 201, self.store.append_persistent_run_event(run_id, data, self.team_id)
            if len(route) == 3 and route[2] == "reconcile" and method == "POST":
                return 200, self.runtime.persistent_runs.reconcile(run_id, self.team_id)
            if len(route) == 3 and route[2] in {"pause", "resume", "cancel"} and method == "POST":
                return 200, getattr(self.runtime.persistent_runs, route[2])(run_id, self.team_id)
            if len(route) == 3 and route[2] == "worker-finished" and method == "POST":
                return 200, self.runtime.persistent_runs.worker_finished(
                    run_id,
                    task_id=str(data["taskId"]),
                    status=str(data.get("status") or "succeeded"),
                    result=data.get("result") or data.get("output"),
                    next_actions=data.get("nextActions") or [],
                    artifact_refs=data.get("artifactRefs") or [],
                    reason=data.get("reason"),
                    review_checkpoint=data.get("reviewCheckpoint"),
                    event_id=data.get("eventId"),
                    actor=self.actor,
                    team_id=self.team_id,
                )
            if len(route) == 3 and route[2] == "heartbeat" and method == "POST":
                return 200, self.runtime.persistent_runs.heartbeat(
                    run_id,
                    task_id=data.get("taskId"),
                    worker_id=data.get("workerId"),
                    event_id=data.get("eventId"),
                    team_id=self.team_id,
                )
            if len(route) == 3 and route[2] == "review-checkpoint" and method == "POST":
                return 200, self.runtime.persistent_runs.review_checkpoint(
                    run_id,
                    status=str(data.get("status") or "pending"),
                    payload=data.get("payload"),
                    task_id=data.get("taskId"),
                    event_id=data.get("eventId"),
                    actor=self.actor,
                    team_id=self.team_id,
                )
            if len(route) == 4 and route[2:4] == ["gate", "observe"] and method == "POST":
                return 200, self.runtime.persistent_runs.observe(
                    run_id,
                    data.get("evidence") or {},
                    evidence_id=str(data["evidenceId"]),
                    environment_digest=str(data["environmentDigest"]),
                    actor=self.actor,
                    authority=str(data.get("authority") or "observer"),
                    event_id=data.get("eventId"),
                    team_id=self.team_id,
                )
            if len(route) == 4 and route[2:4] == ["gate", "suggest"] and method == "POST":
                return 200, self.runtime.persistent_runs.suggest(
                    run_id,
                    data.get("suggestion") or {},
                    actor=self.actor,
                    authority=str(data.get("authority") or "reviewer"),
                    event_id=data.get("eventId"),
                    team_id=self.team_id,
                )
            if len(route) == 4 and route[2:4] == ["gate", "approve"] and method == "POST":
                rollback = data.get("rollback") or {}
                from ..execution_gates import RollbackPlan

                return 200, self.runtime.persistent_runs.approve(
                    run_id,
                    scope=str(data["scope"]),
                    actor=self.actor,
                    authority=str(data["authority"]),
                    rollback=RollbackPlan(str(rollback["action"]), str(rollback["checkpoint"])),
                    event_id=data.get("eventId"),
                    team_id=self.team_id,
                )
        if route and route[0] == "runs" and len(route) >= 2 and route[1].startswith("prun_"):
            return self._route(method, ["persistent-runs", *route[1:]], data, query)
        if route == ["hot-load", "proposals"] and method == "GET":
            return 200, {"proposals": self.hot_load.proposals()}
        if route == ["hot-load"]:
            if method == "GET":
                return 200, {"active": self.hot_load.active(), "proposals": self.hot_load.proposals()}
            if method == "POST":
                result = self.hot_load.register(
                    data.get("resourceId", data.get("resource_id")),
                    data.get("kind"),
                    data.get("version", data.get("versionId")),
                    data.get("payload", data.get("content")),
                    checksum=data.get("checksum"),
                    schema_version=data.get("schemaVersion", data.get("schema_version", "1")),
                    compatibility=data.get("compatibility"),
                    activate=bool(data.get("activate", False)),
                    propose=bool(data.get("propose", False)),
                    reason=data.get("reason", ""),
                )
                return (202 if result.get("proposal") else 201), result
        if len(route) >= 2 and route[0] == "hot-load":
            resource_id = route[1]
            if len(route) == 2 and method == "GET":
                return 200, {
                    "resourceId": resource_id,
                    "active": self.hot_load.active(resource_id),
                    "versions": self.hot_load.versions(resource_id),
                    "proposals": self.hot_load.proposals(resource_id),
                    "audit": self.hot_load.audit(resource_id),
                }
            if len(route) == 3 and route[2] == "activate" and method == "POST":
                return 200, self.hot_load.activate(resource_id, data.get("version", data.get("versionId")))
            if len(route) == 3 and route[2] == "rollback" and method == "POST":
                return 200, self.hot_load.rollback(resource_id, data.get("version", data.get("versionId")))
            if len(route) == 3 and route[2] == "approve" and method == "POST":
                return 200, self.hot_load.approve(resource_id, data.get("proposalId", data.get("proposal_id")))
            if len(route) == 3 and route[2] == "audit" and method == "GET":
                return 200, {"resourceId": resource_id, "events": self.hot_load.audit(resource_id)}
        if route == ["bots"]:
            if method == "GET":
                return 200, self._get_bots(query)
            if method == "POST":
                return 201, self._create_bot(data)
        if route == ["bots", "activity"] and method == "GET":
            return 200, self._bots_activity()
        if len(route) == 2 and route[0] == "bots" and method == "GET":
            return self._get_bot(route[1])
        if len(route) == 3 and route[0] == "bots" and route[2] == "versions":
            if method == "GET":
                return self._get_bot_versions(route[1])
            if method == "POST":
                return self._publish_bot_version(route[1], data)
        if (
            len(route) == 4
            and route[0] == "bots"
            and route[2] == "memory"
            and route[3] == "refresh"
            and method == "POST"
        ):
            return self._manual_refresh_bot_memory(route[1], data)
        if route == ["templates", "draft"] and method == "POST":
            return 200, self._draft_template(data)
        if route == ["providers"] and method == "POST":
            if data.get("action") == "delete":
                self.executor.providers.remove(data.get("id"))
                return 200, {"providers": self.executor.providers.catalog()}
            ref = self.executor.providers.add(data)
            return 201, {"id": ref, "providers": self.executor.providers.catalog()}
        if method == "GET" and route == ["skypilot", "dashboard"]:
            # The deployment server is the source of truth. Local/offline mode
            # deliberately exposes no dashboard target and never proxies one.
            return 200, {
                "configured": False,
                "reason": "server_only",
                "blockedReason": "sky_pilot_unconfigured",
            }
        if route == ["runs", "compare"] and method == "GET":
            ids = [item for raw in query.get("ids", []) for item in raw.split(",") if item]
            return 200, self.store.compare_runs(ids, self.team_id) if ids else self._compare_runs()
        if len(route) >= 3 and route[0] == "runs":
            run_id = route[1]
            sub = route[2:]
            if run_id.startswith("work_") and proton.local_home(self.store):
                with self.store.read():
                    work = self.store.get_work(run_id)
                    if work["team_id"] == self.team_id and proton.is_work(work):
                        if method == "POST":
                            raise StoreError("CPU 验证不允许手工改判、邀请或补录。")
                        if method == "GET" and sub == ["metrics"]:
                            return 200, {"runId": run_id, "metrics": (proton.output(work) or {}).get("summary", {})}
            if method == "GET" and sub in (["events"], ["roundtable"]):
                result = self._run_events(run_id, query)
                if result[0] != 404:
                    return result
            if method == "POST" and len(sub) == 3 and sub[0] == "gates" and sub[2] == "decision":
                return self._gate_decision(run_id, sub[1], data)
            if method == "POST" and sub == ["roundtable", "invite"]:
                return self._roundtable_invite(run_id, data)
            if method == "GET" and sub == ["artifacts"]:
                result = self._run_artifacts(run_id)
                if result[0] != 404:
                    return result
            if method == "GET" and len(sub) == 2 and sub[0] == "artifacts":
                result = self._run_artifact_detail(run_id, sub[1])
                if result[0] != 404 or (run_id.startswith("work_") and proton.local_home(self.store)):
                    return result
        if route == ["bots", "activity"] and method == "GET":
            return 200, {"bots": self.store.bot_activity(self.team_id)}
        if route == ["runs", "compare"] and method == "GET":
            ids = [item for raw in query.get("ids", []) for item in raw.split(",") if item]
            return 200, self.store.compare_runs(ids, self.team_id) if ids else self._compare_runs()
        if route and route[0] == "runs":
            if len(route) < 2:
                return 400, {"error": "run id is required"}
            run_id = route[1]
            if method == "GET" and len(route) == 2:
                if run_id.startswith("work_") and proton.local_home(self.store):
                    with self.store.read():
                        work = self.store.get_work(run_id)
                        if work["team_id"] == self.team_id and proton.is_work(work):
                            return 200, proton.run_record(work)
                return 200, self.store.get_run(run_id, self.team_id)
            if len(route) == 3 and route[2] == "events":
                if method == "GET":
                    after = int((query.get("afterSeq") or query.get("after") or ["0"])[0])
                    limit = int((query.get("limit") or ["100"])[0])
                    return 200, self.store.get_run_events(run_id, after, limit, self.team_id)
                if method == "POST":
                    return 201, self.store.append_run_event(run_id, data, self.team_id)
            if len(route) == 3 and route[2] == "metrics":
                if method == "GET":
                    return 200, {"runId": run_id, "metrics": self.store.get_run(run_id, self.team_id)["metrics"]}
                if method == "POST":
                    return 200, self.store.update_run_metrics(run_id, data, self.team_id)
            if len(route) == 3 and route[2] in {"metadata", "bot"} and method == "POST":
                return 200, self.store.save_run_metadata(run_id, data, self.team_id)
            if len(route) == 3 and route[2] == "runtime-handshake" and method == "POST":
                return 200, self.runtime_adapter.handshake(run_id, data, team_id=self.team_id)
            if len(route) == 3 and route[2] == "runtime-call" and method == "POST":
                return 200, self.runtime_adapter.call(run_id, data, team_id=self.team_id)
            if len(route) == 3 and route[2] == "consumer-receipt" and method == "POST":
                return 200, self.store.accept_consumer_receipt(run_id, data, self.team_id)
            if len(route) == 3 and route[2] == "artifacts":
                if method == "GET":
                    return 200, {"runId": run_id, "artifacts": self.store.get_run_artifacts(run_id, self.team_id)}
                if method == "POST":
                    return 201, self.store.register_run_artifact(run_id, data, self.team_id)
            if len(route) == 5 and route[2] == "artifacts" and route[4] == "content" and method == "GET":
                result = self._run_artifact_detail(run_id, route[3])
                if result[0] != 200:
                    return result
                artifact = result[1]["artifact"]
                if not artifact.get("downloadable"):
                    return 403, {"error": "artifact is local-only"}
                content = result[1].get("content")
                if content is None:
                    return 404, {"error": "artifact content not found"}
                raw = content.encode("utf-8") if isinstance(content, str) else bytes(content)
                return 200, {
                    "artifactId": artifact["artifact_id"],
                    "runId": run_id,
                    "size": len(raw),
                    "contentType": result[1].get("contentType", "application/octet-stream"),
                    "contentBase64": base64.b64encode(raw).decode("ascii"),
                }
            if len(route) == 4 and route[2] == "artifacts" and method == "GET":
                artifact = self.store.get_run_artifact(run_id, route[3], self.team_id)
                if not artifact["downloadable"]:
                    return 403, {"error": "artifact is local-only"}
                return 200, artifact
        if route and route[0] == "artifacts" and len(route) == 2 and method == "GET":
            artifact = self.store.get_artifact(route[1], self.team_id)
            if not artifact["downloadable"]:
                return 403, {"error": "artifact is local-only"}
            return 200, artifact
        if len(route) >= 3 and route[0] == "works" and route[2] == "runs":
            if method == "GET" and proton.local_home(self.store):
                with self.store.read():
                    work = self.store.get_work(route[1])
                    if work["team_id"] == self.team_id and proton.is_work(work):
                        if len(route) == 3:
                            return 200, {"runs": [proton.run_record(work)] if work["calls"] else []}
                        if len(route) == 4 and route[3] == route[1] and work["calls"]:
                            return 200, proton.run_record(work)
                        return 404, {"error": "run not found"}
            if len(route) == 3 and method == "GET":
                return 200, {"runs": self.store.list_runs(route[1], self.team_id)}
            if len(route) == 4:
                run = self.store.get_run(route[3], self.team_id)
                if run["workId"] != route[1]:
                    return 404, {"error": "run not found"}
                return self._route(method, ["runs", route[3]], data, query)
        if route == ["local", "repositories"] and method == "GET":
            raw_path = (query.get("path") or [None])[0]
            return 200, local_run.discover_repositories(self.store, self.team_id, raw_path)
        if route == ["templates"]:
            if method == "POST":
                if "bots" in data:
                    return 201, self._save_structured_template(data)
                return 201, self._save_template_version(data)
            if method == "GET":
                with self.store.read():
                    catalog = templates.catalog(self.hot_load) + [
                        json.loads(row[0])
                        for row in self.store._conn.execute(
                            "SELECT content FROM compositions WHERE team_id=? ORDER BY version DESC",
                            (self.team_id,),
                        )
                    ]
                if proton.local_home(self.store):
                    catalog.append({"profile": proton.PROFILE, "graph": proton.graph()})
                return 200, {
                    "catalog": catalog,
                    **bots.http_payload(),
                    "regression": self.regression.describe(),
                    "graphs": {
                        p: templates.template(p, hot_load=self.hot_load)
                        for p in [
                            local_run.PROFILE,
                            PROFILE,
                            *regression.PROFILES,
                            cpu.PROFILE,
                            self.runtime.harness.profile_id,
                        ]
                    },
                }
        if route == ["library"]:
            with self.store.write() if method == "POST" else self.store.read():
                if method == "POST":
                    templates.maintain(self.store, self.team_id, data)
                return 200, {"assets": templates.library(self.store, self.team_id, self.hot_load)}
        if method == "GET" and route == ["flex"]:
            from ..packed.bridge import desktop_prefix

            return 200, self.flex.workspace.describe() | {"jobPrefix": desktop_prefix()}
        if method == "GET" and route == ["flex", "history"]:
            return 200, self.flex.history()
        if method == "POST" and route == ["flex", "probe"]:
            return 200, sky("probe")
        if method == "GET" and route == ["models"]:
            return 200, {"providers": self.executor.providers.catalog()}
        if method == "POST" and route == ["models", "test"]:
            registry = self.executor.providers
            route = registry.routes({"initial": data})["initial"]
            answer, usage = registry.invoke(
                route, 'Return exactly the JSON object {"ok":true}. No tools.'
            )
            try:
                valid = json.loads(answer) == {"ok": True}
            except (ValueError, TypeError):
                valid = False
            if not valid:
                raise StoreError("模型没有返回预期的 JSON。")
            return 200, {"ok": True, "usage": usage}
        if method == "GET":
            with self.store.read():
                if route == ["server", "session"]:
                    return 200, {"configured": False}
                if route == ["server", "config"]:
                    return 200, {
                        "configured": False,
                        "login_mode": "local",
                        "server_url": DEFAULT_SERVER_URL,
                        "ca_file": None,
                    }
                if route == ["health"]:
                    return 200, {
                        "ok": True,
                        "product": "frame-our-work",
                        "version": APP_VERSION,
                        "mode": "local",
                        "profiles": [
                            local_run.PROFILE,
                            cpu.PROFILE,
                            self.runtime.harness.profile_id,
                            PROFILE,
                            *regression.PROFILES,
                        ],
                        "model": self.model,
                    }
                if route == ["app", "update"]:
                    return 200, update_status()
                if route == ["overview"]:
                    local = self.store.overview(self.team_id) | {
                        "runningId": self.executor.active,
                        "assets": templates.library(self.store, self.team_id, self.hot_load),
                        "operations": self._operations(
                            self.store.list_works(self.team_id), self.executor.active
                        ),
                    }
                    return 200, local
                if route == ["works"]:
                    return 200, {"works": self.store.list_works(self.team_id)}
                if route == ["experiences"]:
                    return 200, {"experiences": self.store.list_experiences(self.team_id)}
        if method == "POST" and route == ["preview"]:
            # Run the actual creation/edit transaction, retaining only its canonical preview.
            with self.store.write():
                db = self.store._conn
                db.execute("SAVEPOINT preview")
                try:
                    body = dict(data)
                    edit = body.pop("editId", None)
                    target = ["works", edit, "contract", "edit"] if edit else ["works"]
                    status, work = self._route("POST", target, body)
                    if status >= 400:
                        return status, work
                    return 200, work["draft"]
                finally:
                    db.execute("ROLLBACK TO preview")
                    db.execute("RELEASE preview")
        if method == "POST" and route == ["works"]:
            data = dict(data)
            wid = data.pop("workId", None)
            expected = data.pop("previewDigest", None)
            if wid is not None and not re.fullmatch("work_[0-9a-f]{12}", wid):
                raise ValueError("任务编号无效。")
            if set(data) - {
                "baseBranch",
                "repo",
                "branch",
                "workflow",
                "acceptanceCriteria",
                "agent",
                "minRooflinePct",
                "choices",
                "stageVersions",
                "nodeStage",
                "advisors",
                "suite",
                "nodeId",
                "title",
                "objective",
                "targetRatio",
                "maxTrials",
                "profile",
                "templateVersion",
                "parentWorkId",
                "models",
            }:
                raise ValueError("创建任务包含未知字段。")
            if data.get("profile") == proton.PROFILE:
                if set(data) - {"profile", "title", "objective"}:
                    raise StoreError("CPU 验证不接受运行参数。")
                data["maxTrials"] = 1
            elif data.get("profile") == local_run.PROFILE:
                data["maxTrials"] = 1
            elif (
                data.get("profile") not in regression.PROFILES
                and ("profile" in data or "parentWorkId" in data)
                and "targetRatio" not in data
            ):
                raise ValueError("请设置目标降幅。")
            with self.store.write():
                if (
                    wid
                    and self.store._conn.execute(
                        "SELECT 1 FROM works WHERE work_id=?", (wid,)
                    ).fetchone()
                ):
                    raise StoreError("该草稿已创建，请刷新。")
                work = self.runtime.create_work(
                    work_id=wid,
                    team_id=self.team_id,
                    title=data.get("title"),
                    objective=data.get("objective"),
                    created_by=self.actor,
                    max_trials=data.get(
                        "maxTrials", 1 if data.get("profile") in regression.PROFILES else 8
                    ),
                )
                work = self._draft(work, data)
                if expected and expected != work["draft"]["digest"]:
                    raise StoreError("预览已变化，请重新核对。")
                return 201, work
        if len(route) < 2 or route[0] != "works":
            return 404, {"error": "not found"}
        wid = route[1]
        with self.store.read():
            work = self.store.get_work(wid)
            if work["team_id"] != self.team_id:
                return 404, {"error": "not found"}
            if method == "GET" and route[2:] == ["progress"]:
                return 200, {"work": work, "runningId": self.executor.active}
        action = "/".join(route[2:])
        if method == "GET" and action == "execution-gate":
            return 200, {"gate": self._execution_gate(work).state.to_dict()}
        if method == "POST" and action.startswith("execution-gate/"):
            return self._execution_gate_action(work, action.removeprefix("execution-gate/"), data)
        if method == "GET" and not action:
            return 200, work
        if proton.is_work(work) and action not in {"manifest", "contract/freeze"}:
            if method == "POST" and action == "start":
                return 202, proton.start(self.store, self.executor, work, data)
            if method == "GET" and action == "result":
                return 200, proton.output(work) or {}
            raise StoreError("仅支持固定 CPU 验证入口。")
        if (
            method == "GET"
            and action == "brief"
            and work["contract"]
            and work["contract"]["execution_profile_id"] not in regression.PROFILES
        ):
            return 200, {"prompt": search.brief(work)}
        if method == "GET" and action == "result" and work["contract"]:
            if local_run.is_work(work) and work["status"] not in {
                WorkStatus.WAITING_APPROVAL.value,
                WorkStatus.ARCHIVED.value,
            }:
                raise StoreError(
                    "本地运行仅在执行完成并等待人工验收或已归档后提供结果。"
                )
            return 200, workflow.artifact(work)
        if method == "POST" and action == "save-template":
            with self.store.write():
                work = self.store.get_work(wid)
                draft = work.get("draft")
                if not draft or data != {"digest": draft["digest"], "version": work["version"]}:
                    raise StoreError("请重新核对草稿。")
                spec = draft["spec"]
                profile = spec["profile"]
                if profile not in (*regression.PROFILES, PROFILE):
                    raise StoreError("仅支持业务模板。")
                contract = self._preview(work, spec)
                if contract.digest != draft["digest"]:
                    raise StoreError("草稿已失效，请重新编辑。")
                graph = contract.budget["graph"]
                preset = {
                    k: spec[k]
                    for k in (
                        "stageVersions",
                        "choices",
                        "nodeStage",
                        "nodeId",
                        "suite",
                        "baseBranch",
                        "targetRatio",
                        "minRooflinePct",
                        "maxTrials",
                    )
                    if k in spec
                }
                db = self.store._conn
                latest = db.execute(
                    "SELECT MAX(version) FROM compositions WHERE team_id=? AND profile=?",
                    (self.team_id, profile),
                ).fetchone()[0]
                version = max(templates.template(profile, hot_load=self.hot_load)["version"], latest or 0) + 1
                entry = dict(
                    profile=profile,
                    graph=dict(graph, version=version),
                    preset=preset,
                    derivedFrom=spec.get("derivedFrom", graph["version"]),
                    sourceWork=wid,
                )
                db.execute(
                    "INSERT INTO compositions VALUES(?,?,?,?)",
                    (self.team_id, profile, version, json.dumps(entry, ensure_ascii=False)),
                )
                return 201, entry
        if method == "POST" and action == "suggest":
            with self.store.read():
                draft = self.store.get_work(wid).get("draft")
                if not draft or draft["digest"] != data.get("digest"):
                    raise StoreError("请打开最新草稿后再添加节点。")
                return 200, templates.suggest(
                    self.store, self.team_id, draft["preview"], data["nodeId"], self.hot_load
                )
        if method == "GET" and action.startswith("handoff/") and work["contract"]:
            key = route[-1]
            if not workflow.stage_of(work["contract"], key):
                raise StoreError("没有这个阶段的交接记录。")
            return 200, workflow.handoff(
                work, key, policy=self.hot_load.active_payload("global-policy", kind="policy")
            )
        if method == "GET" and action == "manifest":
            return 200, {
                "format": "fow-local-run-v1",
                "trusted": False,
                "work": work,
                "digest": digest_json(work),
            }
        if method != "POST":
            return 404, {"error": "not found"}
        if action in ("contract/edit", "contract/freeze"):
            with self.store.write():
                work = self.store.get_work(wid)
                draft = work.get("draft")
                if (
                    work["status"] != "draft"
                    or not draft
                    or data.get("digest") != draft["digest"]
                    or data.get("version") != work["version"]
                ):
                    raise StoreError("草稿已更新，请重新审阅合同。")
                if action == "contract/edit":
                    data = dict(data)
                    expected = data.pop("previewDigest", None)
                    if set(data) - {
                        "digest",
                        "version",
                        "title",
                        "objective",
                        "models",
                        "maxTrials",
                        "targetRatio",
                        "baseBranch",
                        "repo",
                        "branch",
                        "workflow",
                        "acceptanceCriteria",
                        "agent",
                        "minRooflinePct",
                        "choices",
                        "stageVersions",
                        "nodeStage",
                        "advisors",
                        "suite",
                        "nodeId",
                    }:
                        raise ValueError("未知草稿参数。")
                    spec = draft["spec"] | {
                        k: v for k, v in data.items() if k not in ("digest", "version")
                    }
                    if any(
                        field in data and data[field] != draft["spec"].get(field)
                        for field in ("stageVersions", "choices", "nodeId", "nodeStage", "suite")
                    ):
                        if spec.pop("templateVersion", None):
                            spec["derivedFrom"] = draft["preview"]["budget"]["graph"]["version"]
                    self.store.edit_draft(
                        wid,
                        work["version"],
                        spec["title"],
                        spec["objective"],
                        check_budget(spec["maxTrials"]),
                    )
                    updated = self._draft(self.store.get_work(wid), spec)
                    if expected and expected != updated["draft"]["digest"]:
                        raise StoreError("合同预览已变化。")
                    return 200, updated
                if data.get("confirmed") is not True or set(data) != {
                    "confirmed",
                    "digest",
                    "version",
                }:
                    raise StoreError("请明确确认当前合同。")
                contract = self._preview(work, draft["spec"])
                if contract.digest != draft["digest"]:
                    raise StoreError("模型、节点或源码已变更，请编辑草稿后重新确认。")
                return 200, self.store.freeze_contract(wid, contract)
        if action == "cancel":
            if set(data) - {"reason", "version"}:
                raise ValueError("此操作包含不支持的参数。")
            if "version" in data and data["version"] != work["version"]:
                raise StoreError("任务已推进，请刷新后继续。")
            return 200, self.local_run.cancel(
                wid, self.executor, self.actor, str(data.get("reason") or "")
            )
        if not work["contract"]:
            raise StoreError("请先审阅并确认合同。")
        if local_run.is_work(work):
            if action == "start":
                if set(data) - {"version"}:
                    raise ValueError("此操作包含不支持的参数。")
                return 202, self.executor.start(self.local_run, wid, data["version"], None)
            if action == "step":
                if set(data) - {"version"}:
                    raise ValueError("此操作包含不支持的参数。")
                return 200, self.executor.step(self.local_run, wid, data["version"], None)
            if action == "pause":
                if set(data) - {"reason"}:
                    raise ValueError("此操作包含不支持的参数。")
                return 200, self.local_run.pause(
                    wid, self.executor, self.actor, str(data.get("reason") or "")
                )
            if action == "resume":
                if set(data) - {"version"}:
                    raise ValueError("此操作包含不支持的参数。")
                return 202, self.local_run.resume(wid, self.executor, data["version"], self.actor)
            if action in ("approve", "archive"):
                if set(data) - {"comment", "confirmed"}:
                    raise ValueError("此操作包含不支持的参数。")
                if data.get("confirmed") is not True:
                    raise StoreError("人工确认必须明确为 true 后才能归档。")
                return 200, self.local_run.approve(
                    wid, self.actor, str(data.get("comment") or "")
                )
            return 404, {"error": "not found"}
        if action == "review":
            if data.get("version") != work["version"]:
                raise StoreError("请刷新任务。")
            return 200, workflow.review(self.store, work, data["stage"], self.executor.providers)
        if work["contract"]["execution_profile_id"] in regression.PROFILES:
            return 200, self.regression.action(work, action, data, self.executor.providers)
        fields = {
            "step": {"version", "proposal"},
            "start": {"version", "proposal"},
            "resume": {"version", "proposal"},
            "pause": set(),
            "simulate": {"proposal"},
            "approve": {"candidateId"},
            "archive": {"candidateId"},
            "doctor": set(),
            "propose": set(),
            "search": set(),
            "run": set(),
            "verify": set(),
        }
        if action in fields and set(data) - fields[action]:
            raise ValueError("此操作包含不支持的参数。")
        runtime = (
            self.cpu
            if (work["contract"] or {}).get("execution_profile_id") == cpu.PROFILE
            else self.runtime
        )
        profile = (work["contract"] or {}).get("execution_profile_id")
        if profile not in (
            cpu.PROFILE,
            self.runtime.harness.profile_id,
            PROFILE,
            *regression.PROFILES,
        ):
            raise StoreError("此任务使用了当前版本不支持的执行环境，请重新选择模板。")
        if profile in regression.PROFILES:
            return 200, self.regression.action(work, action, data, self.executor.providers)
        if profile == PROFILE:
            return 200, self.flex.action(work, action, data)
        if action == "propose":
            if not self.model or not (
                work["status"] == "baseline_ready"
                or work["status"] == "searching"
                and len(work["trials"]) == len(work["candidates"])
            ):
                raise StoreError("请配置本机模型并在两轮之间请求提案。")
            return 200, search.ask_ollama(self.model, work)
        if action == "pause":
            return 200, self.executor.pause(wid)
        if action == "step":
            return 200, self.executor.step(runtime, wid, data["version"], data.get("proposal"))
        if action in ("start", "resume"):
            return 202, self.executor.start(runtime, wid, data["version"], data.get("proposal"))
        with self.store.read():
            if (
                action in {"step", "simulate", "doctor", "search", "run", "verify"}
                and self.executor.active
            ):
                raise StoreError("请先暂停正在运行的任务。")
            if action == "simulate" and runtime is self.runtime:
                return 200, runtime.simulate(wid, data.get("proposal"))
            if action == "approve":
                return 200, runtime.approve(wid, data["candidateId"], self.actor)
            if action == "archive":
                return 200, runtime.archive(wid, data["candidateId"], self.actor)
            steps = {
                "doctor": runtime.doctor,
                "search": runtime.propose_candidates,
                "run": runtime.run_trials,
                "verify": runtime.verify_best,
            }
            if action in steps and runtime is self.runtime:
                return 200, steps[action](wid)
        return 404, {"error": "not found"}

    def _save_template_version(self, data):
        allowed = {
            "profile",
            "derivedFrom",
            "label",
            "note",
            "stageVersions",
            "choices",
            "nodeId",
            "nodeStage",
            "suite",
            "baseBranch",
            "targetRatio",
            "minRooflinePct",
            "maxTrials",
        }
        if set(data) - allowed:
            raise ValueError("模板配置包含未知字段。")
        profile = data.get("profile")
        if profile not in (*regression.PROFILES, PROFILE):
            raise StoreError("仅支持保存业务工作流模板。")
        label = data.get("label")
        if label is not None and (not isinstance(label, str) or len(label.strip()) > 60):
            raise StoreError("模板名称应在 60 字以内。")
        note = data.get("note")
        if note is not None and (not isinstance(note, str) or len(note.strip()) > 300):
            raise StoreError("模板说明应在 300 字以内。")
        preset = {}
        tests = ()
        if profile in regression.PROFILES:
            compat = profile == regression.FRAMEWORK
            suite = data.get("suite") or ("compat" if compat else "acceptance")
            if suite not in regression.SUITES or compat != (suite == "compat"):
                raise StoreError("模板与验收范围不匹配。")
            preset["suite"] = suite
            tests = regression.SUITES[suite]
            if data.get("baseBranch"):
                if not isinstance(data["baseBranch"], str):
                    raise StoreError("基准分支格式无效。")
                preset["baseBranch"] = data["baseBranch"]
        else:
            if "maxTrials" in data and data["maxTrials"] is not None:
                trials = data["maxTrials"]
                if type(trials) is not int or not 1 <= trials <= 7:
                    raise StoreError("Flex 模板仅支持 1 至 7 次尝试预算。")
                preset["maxTrials"] = trials
            if "targetRatio" in data and data["targetRatio"] is not None:
                ratio = data["targetRatio"]
                if type(ratio) not in (int, float) or not 0 < ratio < 1:
                    raise StoreError("基线提升倍数必须大于 1。")
                preset["targetRatio"] = float(ratio)
            if "minRooflinePct" in data and data["minRooflinePct"] is not None:
                roof_pct = data["minRooflinePct"]
                if type(roof_pct) not in (int, float) or not 0 <= roof_pct <= 100:
                    raise StoreError("Roofline 目标应在 0 至 100% 之间。")
                preset["minRooflinePct"] = float(roof_pct)
            if data.get("baseBranch"):
                if not isinstance(data["baseBranch"], str):
                    raise StoreError("基准分支格式无效。")
                preset["baseBranch"] = data["baseBranch"]
        stage_versions = data.get("stageVersions") or None
        choices = data.get("choices") or None
        graph = templates.template(
            profile, tests, choices, stage_versions=stage_versions, hot_load=self.hot_load
        )
        if stage_versions:
            preset["stageVersions"] = stage_versions
        if choices:
            preset["choices"] = choices
        with self.store.write():
            node_id = data.get("nodeId") or None
            if node_id:
                assets = templates.library(self.store, self.team_id, self.hot_load)
                node = next(
                    (
                        a
                        for a in assets
                        if a["id"] == node_id
                        and a["kind"] == "node"
                        and not a["retired"]
                        and a.get("verified")
                        and a.get("profile") == profile
                        and any(
                            s["id"] == a.get("skill", {}).get("id") and not s["retired"]
                            for s in assets
                        )
                    ),
                    None,
                )
                if not node:
                    raise StoreError("所选经验节点不存在、已停用或与模板不匹配。")
                selected_stage = templates._asset_stage(profile, data.get("nodeStage"))
                if (
                    profile == PROFILE
                    and selected_stage == "feedback"
                    and preset.get("maxTrials", 3) < 2
                ):
                    raise StoreError("调整阶段绑定节点至少需要 2 次尝试预算。")
                next(s for s in graph["stages"] if s["id"] == selected_stage)["attachedNode"] = node
                preset["nodeId"] = node_id
                preset["nodeStage"] = selected_stage
            db = self.store._conn
            latest = db.execute(
                "SELECT MAX(version) FROM compositions WHERE team_id=? AND profile=?",
                (self.team_id, profile),
            ).fetchone()[0]
            version = max(templates.template(profile, hot_load=self.hot_load)["version"], latest or 0) + 1
            entry = dict(
                profile=profile,
                graph=dict(graph, version=version),
                preset=preset,
                derivedFrom=data.get("derivedFrom", graph["version"]),
            )
            if label and label.strip():
                entry["label"] = label.strip()
            if note and note.strip():
                entry["note"] = note.strip()
            db.execute(
                "INSERT INTO compositions VALUES(?,?,?,?)",
                (self.team_id, profile, version, json.dumps(entry, ensure_ascii=False)),
            )
            return entry

    def _draft(self, work, data):
        spec = {
            "title": work["title"],
            "objective": work["objective"],
            "maxTrials": work["max_trials"],
            "profile": self.runtime.harness.profile_id,
            **data,
        }
        contract = self._preview(work, spec)
        return self.store.save_draft(work["work_id"], spec, contract)

    def _preview(self, work, data):
        active_config = self.hot_load.active_payload("config:workflow", kind="config")
        if isinstance(active_config, dict):
            data = {**active_config, **data}
        profile = data["profile"]
        if profile == proton.PROFILE:
            return proton.preview(self.store, work, data)
        if profile == local_run.PROFILE:
            return self.local_run.preview(work, data)
        selected = data.get("models")
        # Preserve inheritance in drafts, freeze only explicit effective routes.
        if isinstance(selected, dict) and "defaultRoute" in selected:
            if profile in regression.PROFILES or set(selected) - {
                "defaultRoute",
                "initial",
                "feedback",
            }:
                raise StoreError("此模板不支持该模型设置。")
            default = selected["defaultRoute"]
            selected = {
                key: route
                for key in ("initial", "feedback")
                if (route := selected.get(key, default)) is not None
            }
        models = workflow_routes(self.executor.providers, selected)
        if profile not in regression.PROFILES and ("diagnose" in models or "suite" in data):
            raise StoreError("此节点只适用于回归任务。")
        if profile in regression.PROFILES:
            if (
                set(models) - {"diagnose"}
                or data.get("parentWorkId")
                or data.get("maxTrials") != 1
                or "targetRatio" in data
            ):
                raise StoreError("回归固定为一轮和一次复跑，不接受性能参数或生成配置的模型。")
            contract = self.regression.preview(work, data, models)
        elif profile == PROFILE:
            contract = self.flex.freeze(work, data, models, preview=True)
        else:
            contract = self._local_preview(work["work_id"], data, profile, models)
        if profile != PROFILE and "minRooflinePct" in data:
            raise StoreError("仅 Flex 支持 Roofline 目标。")
        if not isinstance(data.get("advisors", {}), dict):
            raise StoreError("阶段顾问格式错误。")
        advisors = {
            k: self.executor.providers.routes({"initial": route})["initial"]
            for k, route in data.get("advisors", {}).items()
        }
        saved = None
        if "templateVersion" in data:
            version = data["templateVersion"]
            if type(version) is not int:
                raise StoreError("模板版本无效。")
            row = self.store._conn.execute(
                "SELECT content FROM compositions WHERE team_id=? AND profile=? AND version=?",
                (self.team_id, profile, version),
            ).fetchone()
            if not row:
                raise StoreError("找不到所选模板。")
            saved = json.loads(row[0])["graph"]
        bound = templates.bind(
            self.store,
            work,
            contract,
            data.get("nodeId"),
            data.get("choices"),
            advisors,
            stage_versions=data.get("stageVersions"),
            node_stage=data.get("nodeStage"),
            pinned=next((s["attachedNode"] for s in saved["stages"] if s.get("attachedNode")), None)
            if saved
            else None,
            hot_load=self.hot_load,
        )
        if saved:
            actual = bound.budget["graph"]
            if digest_json(dict(actual, version=version)) != digest_json(saved):
                raise StoreError("所选版本的阶段、验收范围或节点已变化。请从内置模板重新派生。")
            bound.budget["graph"] = saved
        return bound

    def _local_preview(self, wid, data, profile, models):
        if profile not in (cpu.PROFILE, self.runtime.harness.profile_id):
            raise StoreError("未知执行环境。")
        measured = profile == cpu.PROFILE
        binding = cpu.BINDING if measured else "repo_default"
        if data.get("repositoryBindingId", binding) != binding:
            raise StoreError("工作区与所选执行环境不符。")
        return (self.cpu if measured else self.runtime).freeze_contract(
            wid,
            repository_binding_id=binding,
            target_paths=["projection"] if data.get("parentWorkId") else ["attention"],
            target_ratio=data.get("targetRatio", 0.9),
            max_trials=data.get("maxTrials"),
            parent_work_id=data.get("parentWorkId"),
            models=models,
            preview=True,
        )

    # ------------------------------------------------------------------
    # FOW v2 UI Adapter Layer (backward-compatible projections & writes)
    # ------------------------------------------------------------------

    @staticmethod
    def _domain_for_profile(profile: str) -> str:
        if profile == PROFILE:
            return "PallasKernels"
        if profile == regression.PROFILE:
            return "LLOScope"
        if profile == regression.FRAMEWORK:
            return "开源框架适配"
        return "通用"

    @staticmethod
    def _profile_for_domain(domain: str) -> str:
        mapping = {
            "PallasKernels": PROFILE,
            "LLOScope": regression.PROFILE,
            "开源框架适配": regression.FRAMEWORK,
        }
        return mapping.get(domain, "custom-bot-dag")

    def _safe_query_rows(self, sql: str, params: tuple[Any, ...]) -> list[sqlite3.Row]:
        with self.store.read():
            try:
                return list(self.store._conn.execute(sql, params).fetchall())
            except sqlite3.OperationalError:
                return []

    def _bot_runtime_metrics(self, works: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
        running_id = getattr(getattr(self, "executor", None), "active", None)
        now = datetime.now(timezone.utc)
        stats: dict[str, dict[str, Any]] = {}

        def ensure(key: str) -> dict[str, Any]:
            if key not in stats:
                stats[key] = {
                    "invocation_count": 0,
                    "active_runs": {},
                    "waiting_runs": set(),
                    "last_active_at": None,
                }
            return stats[key]

        def bump_time(entry: dict[str, Any], ts: str | None) -> None:
            if ts and (entry["last_active_at"] is None or ts > entry["last_active_at"]):
                entry["last_active_at"] = ts

        for work in works:
            wid = work["work_id"]
            profile = (work.get("contract") or (work.get("draft") or {}).get("preview") or {}).get(
                "execution_profile_id", ""
            )
            prefix = (
                "flex"
                if profile == PROFILE
                else "jax"
                if profile == regression.FRAMEWORK
                else "llo"
                if profile == regression.PROFILE
                else "local"
            )
            latest_ev_ts = work["evidence"][-1]["created_at"] if work["evidence"] else work["updated_at"]
            for call in work.get("calls") or []:
                stage = call.get("stage")
                if not stage:
                    continue
                for key in (f"{prefix}-{stage}", stage):
                    entry = ensure(key)
                    entry["invocation_count"] += 1
                    bump_time(entry, latest_ev_ts)

            # Determine active / waiting stage for this work
            dispatch = next(
                (e["payload"] for e in reversed(work["evidence"]) if e["kind"] == "dispatch"), None
            )
            status = work["status"]
            active_stage = None
            is_waiting = status == "waiting_approval"
            is_busy = running_id == wid or (dispatch and dispatch.get("state") == "queued")
            if status == "waiting_approval":
                active_stage = "archive"
            elif status == "draft":
                active_stage = "contract"
            elif dispatch and dispatch.get("state") == "queued":
                active_stage = "verify" if (dispatch.get("request") or {}).get("verify") else "candidate"
            elif running_id == wid:
                active_stage = "verify" if status == "verifying" else "feedback" if work["trials"] else "initial"
            if active_stage and (is_waiting or is_busy):
                for key in (f"{prefix}-{active_stage}", active_stage):
                    entry = ensure(key)
                    if is_waiting:
                        entry["waiting_runs"].add(wid)
                    if is_busy:
                        entry["active_runs"][wid] = work["title"]
                    bump_time(entry, latest_ev_ts)

            # Also count dynamic roundtable invites and live events
            for row in self._safe_query_rows(
                "SELECT bot_id, added_at FROM v2_roundtable_members WHERE team_id=? AND work_id=?",
                (self.team_id, wid),
            ):
                entry = ensure(row["bot_id"])
                entry["invocation_count"] += 1
                bump_time(entry, row["added_at"])
                if is_busy:
                    entry["active_runs"][wid] = work["title"]
                elif is_waiting:
                    entry["waiting_runs"].add(wid)

        finalized: dict[str, dict[str, Any]] = {}
        for key, item in stats.items():
            if item["waiting_runs"]:
                st = "waiting_acceptance"
            elif item["active_runs"]:
                st = "busy"
            else:
                st = "idle"
            idle_since = None if st == "busy" else item["last_active_at"]
            idle_seconds = None
            if idle_since:
                try:
                    idle_seconds = max(
                        0, int((now - datetime.fromisoformat(idle_since)).total_seconds())
                    )
                except (TypeError, ValueError):
                    idle_seconds = None
            finalized[key] = {
                "status": st,
                "active_run_count": len(item["active_runs"]) + len(item["waiting_runs"]),
                "active_runs": [
                    {"workId": k, "title": v} for k, v in item["active_runs"].items()
                ],
                "invocation_count": item["invocation_count"],
                "last_active_at": item["last_active_at"],
                "idle_since": idle_since,
                "idle_seconds": idle_seconds,
            }
        return finalized

    @staticmethod
    def _parse_v2_bot_editors(raw_editors: Any) -> list[str]:
        if isinstance(raw_editors, list):
            return [str(ed) for ed in raw_editors if isinstance(ed, str) and ed.strip()]
        try:
            parsed = json.loads(raw_editors or "[]")
        except (TypeError, ValueError):
            return []
        if not isinstance(parsed, list):
            return []
        return [str(ed) for ed in parsed if isinstance(ed, str) and ed.strip()]

    def _query_v2_bot_rows(
        self, bot_id: str | None = None, *, ascending: bool = False
    ) -> list[dict[str, Any]]:
        order = "ASC" if ascending else "DESC"
        with self.store.read():
            try:
                cols = {
                    row[1]
                    for row in self.store._conn.execute("PRAGMA table_info(v2_bots)")
                }
            except sqlite3.OperationalError:
                return []
            if not cols:
                return []
            has_acl = "owner" in cols and "editors" in cols
            select_cols = (
                "bot_id, version, content, created_at, owner, editors"
                if has_acl
                else "bot_id, version, content, created_at"
            )
            if bot_id is not None:
                sql = f"SELECT {select_cols} FROM v2_bots WHERE team_id=? AND bot_id=? ORDER BY version {order}"
                params: tuple[Any, ...] = (self.team_id, bot_id)
            else:
                sql = f"SELECT {select_cols} FROM v2_bots WHERE team_id=? ORDER BY bot_id, version {order}"
                params = (self.team_id,)
            try:
                rows = self.store._conn.execute(sql, params).fetchall()
            except sqlite3.OperationalError:
                return []
            out: list[dict[str, Any]] = []
            for row in rows:
                out.append(
                    {
                        "bot_id": row["bot_id"],
                        "version": int(row["version"]),
                        "content": row["content"],
                        "created_at": row["created_at"],
                        "owner": row["owner"] if has_acl else None,
                        "editors": row["editors"] if has_acl else "[]",
                    }
                )
            return out

    def _decorate_v2_bot_row(
        self,
        row: dict[str, Any],
        *,
        runtime_stats: dict[str, Any] | None = None,
        refresh_runtime: LocalMemoryRefreshRuntime | None = None,
    ) -> dict[str, Any]:
        bot = json.loads(row["content"])
        bot.pop("versions", None)
        owner = row.get("owner")
        editors = self._parse_v2_bot_editors(row.get("editors"))
        author = bot.get("author") or owner
        editable = bool(
            self.actor and owner and (self.actor == owner or self.actor in editors)
        )
        bot.setdefault("bot_id", row["bot_id"])
        bot["version"] = int(bot.get("version") or row["version"])
        bot.setdefault("source", "custom")
        bot.setdefault("created_at", row.get("created_at"))
        bot.setdefault("memory_refresh_time", None)
        bot.setdefault("memory_refresh_timezone", None)
        bot.update(
            owner=owner,
            created_by=owner,
            author=author,
            editors=list(editors),
            editorIds=list(editors),
            can_edit=editable,
            editable=editable,
        )
        if runtime_stats is not None:
            bot["runtime_stats"] = runtime_stats
        if refresh_runtime is not None:
            bot.update(refresh_runtime.status_for_bot(bot).to_dict())
        return bot

    def _list_bots(self) -> list[dict[str, Any]]:
        with self.store.read():
            works = self.store.list_works(self.team_id)
            assets = templates.library(self.store, self.team_id, self.hot_load)
            metrics_map = self._bot_runtime_metrics(works)
        custom_rows = self._query_v2_bot_rows(ascending=True)
        default_stats = {
            "status": "idle",
            "active_run_count": 0,
            "active_runs": [],
            "invocation_count": 0,
            "last_active_at": None,
            "idle_since": None,
            "idle_seconds": None,
        }

        agent_stages = {"initial", "feedback", "diagnose"}
        gate_by_stage = {
            "contract": {"mode": "before_start", "auto_checks": ["digest_match", "immutable_workload"]},
            "verify": {"mode": "after_finish", "auto_checks": ["independent_rerun", "double_threshold"]},
            "archive": {"mode": "after_finish", "auto_checks": ["human_signoff", "isolated_branch"]},
        }
        entrypoints = {
            "contract": "fow.runtime:freeze_contract",
            "static": "fow.packed.lower:screen_bundle",
            "reference": "fow.packed.runner:measure_baseline",
            "candidate": "fow.packed.runner:measure_candidate",
            "compare": "fow.packed.metrics:evaluate_roofline",
            "verify": "fow.packed.campaign:verify_independent",
            "archive": "fow.packed.campaign:export_branch",
        }
        llo_entrypoints = {
            "contract": "fow.regression:freeze_snapshot",
            "reference": "fow.regression:checkout_snapshot",
            "candidate": "fow.regression:run_suite",
            "compare": "fow.regression:evaluate_junit",
            "verify": "fow.regression:independent_rerun",
            "archive": "fow.regression:archive_evidence",
        }

        bots: list[dict[str, Any]] = []
        seen_ids: set[tuple[str, int]] = set()

        # 1. Built-in Bots synthesized from workflow catalog
        for entry in templates.catalog(self.hot_load):
            prof = entry["profile"]
            domain = self._domain_for_profile(prof)
            prefix = (
                "flex"
                if prof == PROFILE
                else "jax"
                if prof == regression.FRAMEWORK
                else "llo"
            )
            ep_map = entrypoints if prof == PROFILE else llo_entrypoints
            memory_match = next(
                (a["id"] for a in assets if not a["retired"] and a["kind"] == "memory" and a.get("profile") == prof),
                f"memory://{prefix}/team-ledger",
            )
            for stage in entry["graph"].get("stages", []):
                sid = stage["id"]
                bot_id = f"{prefix}-{sid}"
                ver = int(stage.get("version", 1))
                if (bot_id, ver) in seen_ids:
                    continue
                seen_ids.add((bot_id, ver))
                is_agent = sid in agent_stages
                children = stage.get("children", [])
                skills = []
                for ch in children:
                    for sk in ch.get("skills") or [
                        {"filename": ch.get("filename", f"{sid}.md"), "version": ch.get("version", 1), "text": ch.get("skill", "")}
                    ]:
                        skills.append(sk)
                callable_bots = (
                    [f"{prefix}-static", f"{prefix}-compare"]
                    if is_agent and prof == PROFILE
                    else ([f"{prefix}-compare"] if is_agent else [])
                )
                stat = metrics_map.get(bot_id) or metrics_map.get(sid) or dict(default_stats)
                bots.append(
                    {
                        "bot_id": bot_id,
                        "version": ver,
                        "versions": stage.get("versions", [ver]),
                        "name": f"{stage['name']} Bot",
                        "stage_id": sid,
                        "profile": prof,
                        "description": stage.get("gate", ""),
                        "domain": domain,
                        "tags": [domain, "Agent" if is_agent else "确定性代码", sid],
                        "visibility": "team",
                        "soul": (
                            f"专注 {domain} 场景下的「{stage['name']}」环节。{stage.get('gate', '')}"
                            + (" 仅提出可证伪假设与参数方案，不直接改写验收门禁。" if is_agent else " 严格按确定性代码与合同契约执行，不依赖非确定性模型判定。")
                        ),
                        "memory_ref": memory_match,
                        "skills": skills,
                        "constraints": {
                            "stage": sid,
                            "requires": stage.get("requires", []),
                            "deterministic": not is_agent,
                            "gateRule": stage.get("gate", ""),
                        },
                        "execution_mode": "agent" if is_agent else "code_only",
                        "runtime": (
                            {"agent": "codex", "agentSource": None, "model": None, "reasoningEffort": None}
                            if is_agent
                            else None
                        ),
                        "code_entrypoint": None if is_agent else ep_map.get(sid, f"fow.workflow:{sid}"),
                        "callable_bots": callable_bots,
                        "acceptance_gate": gate_by_stage.get(
                            sid, {"mode": "none", "auto_checks": ["contract_digest"]}
                        ),
                        "metrics_schema": (
                            {"primary": "kernelMs", "secondary": ["hostMs", "roofPct", "speedup"]}
                            if prof == PROFILE
                            else {"primary": "passRate", "secondary": ["elapsedMs", "sameCases"]}
                        ),
                        "artifacts_schema": (
                            {"outputs": ["summary.json", "flex_attention.yaml.diff", "xplane-roofline.json"]}
                            if prof == PROFILE
                            else {"outputs": ["summary.json", "regression-junit.txt", "run.log"]}
                        ),
                        "runtime_stats": stat,
                        "source": "builtin",
                    }
                )

        # 2. Reusable verified assets promoted into Bot directory
        seen_asset_ids: set[str] = set()
        for asset in assets:
            if asset.get("retired") or asset.get("kind") != "node" or asset["id"] in seen_asset_ids:
                continue
            seen_asset_ids.add(asset["id"])
            bot_id = f"asset-{asset['id'][:10]}"
            ver = int(asset.get("version", 1))
            domain = self._domain_for_profile(asset.get("profile", ""))
            sk = asset.get("skill") or {}
            bots.append(
                {
                    "bot_id": bot_id,
                    "version": ver,
                    "versions": [ver],
                    "name": asset["title"],
                    "stage_id": "initial" if asset.get("profile") == PROFILE else "candidate",
                    "profile": asset.get("profile", ""),
                    "description": asset.get("text", ""),
                    "domain": domain,
                    "tags": [domain, "经验固化", asset.get("module", "资产")],
                    "visibility": "team",
                    "soul": f"由归档验收任务自动沉淀的可复用验证 Bot：{asset.get('text', '')}",
                    "memory_ref": f"work://{asset.get('workId', '')}",
                    "skills": [
                        {
                            "filename": sk.get("filename", asset.get("filename", "SKILL.md")),
                            "version": sk.get("version", ver),
                            "text": sk.get("text", asset.get("text", "")),
                        }
                    ],
                    "constraints": {
                        "scope": asset.get("scope", ""),
                        "revision": asset.get("revision", ""),
                        "requiresRerun": True,
                    },
                    "execution_mode": "code_only",
                    "runtime": None,
                    "code_entrypoint": f"fow.templates:replay_asset({asset['id'][:10]})",
                    "callable_bots": [],
                    "acceptance_gate": {"mode": "after_finish", "auto_checks": ["scope_match", "fresh_evidence"]},
                    "metrics_schema": {"primary": asset.get("output", "latencyMs")},
                    "artifacts_schema": {"outputs": ["summary.json", "run.log"]},
                    "runtime_stats": metrics_map.get(bot_id, dict(default_stats)),
                    "source": "asset",
                }
            )

        # 3. User-created custom Bots from v2_bots (latest entry per bot_id with full snapshots)
        grouped_custom: dict[str, list[dict[str, Any]]] = {}
        for row in custom_rows:
            grouped_custom.setdefault(row["bot_id"], []).append(row)

        runtime = self._get_memory_refresh_runtime()
        for bid, rows in grouped_custom.items():
            snapshots = [
                self._decorate_v2_bot_row(
                    row,
                    runtime_stats=metrics_map.get(bid, dict(default_stats)),
                    refresh_runtime=runtime,
                )
                for row in rows
            ]
            latest = dict(snapshots[-1])
            if latest.get("visibility") == "private" and not latest.get("can_edit"):
                continue
            ver = int(latest["version"])
            if (bid, ver) in seen_ids:
                continue
            seen_ids.add((bid, ver))
            latest["latest_version"] = ver
            latest["versions"] = snapshots
            bots.append(latest)

        for bot in bots:
            if bot.get("source") == "custom":
                continue
            bot.setdefault("memory_refresh_time", None)
            bot.setdefault("memory_refresh_timezone", None)
            receipt = runtime.status_for_bot(bot)
            bot.update(receipt.to_dict())

        return bots

    def _get_bot(self, bot_id: str) -> tuple[int, dict[str, Any]]:
        rows = self._query_v2_bot_rows(bot_id=bot_id, ascending=True)
        if rows:
            with self.store.read():
                works = self.store.list_works(self.team_id)
                metrics_map = self._bot_runtime_metrics(works)
            default_stats = {
                "status": "idle",
                "active_run_count": 0,
                "active_runs": [],
                "invocation_count": 0,
                "last_active_at": None,
                "idle_since": None,
                "idle_seconds": None,
            }
            runtime = self._get_memory_refresh_runtime()
            snapshots = [
                self._decorate_v2_bot_row(
                    row,
                    runtime_stats=metrics_map.get(bot_id, dict(default_stats)),
                    refresh_runtime=runtime,
                )
                for row in rows
            ]
            latest = dict(snapshots[-1])
            if latest.get("visibility") == "private" and not latest.get("can_edit"):
                return 404, {"error": f"bot not found: {bot_id}"}
            latest["latest_version"] = int(latest["version"])
            latest["versions"] = snapshots
            return 200, {"bot": latest}
        found = next((b for b in self._list_bots() if b["bot_id"] == bot_id), None)
        if found is None:
            return 404, {"error": f"bot not found: {bot_id}"}
        return 200, {"bot": found}

    def _get_bot_versions(self, bot_id: str) -> tuple[int, dict[str, Any]]:
        rows = self._query_v2_bot_rows(bot_id=bot_id, ascending=True)
        if rows:
            with self.store.read():
                works = self.store.list_works(self.team_id)
                metrics_map = self._bot_runtime_metrics(works)
            default_stats = {
                "status": "idle",
                "active_run_count": 0,
                "active_runs": [],
                "invocation_count": 0,
                "last_active_at": None,
                "idle_since": None,
                "idle_seconds": None,
            }
            runtime = self._get_memory_refresh_runtime()
            versions = [
                self._decorate_v2_bot_row(
                    row,
                    runtime_stats=metrics_map.get(bot_id, dict(default_stats)),
                    refresh_runtime=runtime,
                )
                for row in rows
            ]
            if any(v.get("visibility") == "private" and not v.get("can_edit") for v in versions):
                return 404, {"error": f"bot not found: {bot_id}"}
            return 200, {"botId": bot_id, "versions": versions}
        matches = [b for b in self._list_bots() if b["bot_id"] == bot_id]
        if not matches:
            return 404, {"error": f"bot not found: {bot_id}"}
        matches.sort(key=lambda item: int(item.get("version", 1)))
        return 200, {"botId": bot_id, "versions": matches}

    def _get_bots(self, query: dict[str, list[str]]) -> dict[str, Any]:
        bots = self._list_bots()
        domain = (query.get("domain") or [""])[0].strip()
        mode = (query.get("mode") or [""])[0].strip()
        q = (query.get("q") or [""])[0].strip().lower()
        if domain and domain != "全部":
            bots = [b for b in bots if b.get("domain") == domain]
        if mode in ("agent", "code_only"):
            bots = [b for b in bots if b.get("execution_mode") == mode]
        if q:
            bots = [
                b
                for b in bots
                if q
                in " ".join(
                    [
                        b.get("bot_id", ""),
                        b.get("name", ""),
                        b.get("description", ""),
                        b.get("domain", ""),
                        b.get("soul", ""),
                        " ".join(b.get("tags", [])),
                    ]
                ).lower()
            ]
        return {
            "bots": bots,
            "domains": ["PallasKernels", "LLOScope", "开源框架适配", "通用"],
        }

    @staticmethod
    def _validate_editors_field(data: dict[str, Any]) -> list[str] | None:
        if "editors" not in data and "editorIds" not in data:
            return None
        requested_editors = data["editors"] if "editors" in data else data["editorIds"]
        if not isinstance(requested_editors, list) or any(
            not isinstance(ed, str) or not ed.strip() for ed in requested_editors
        ):
            raise ValueError("editors must be a list of non-empty member ids")
        normalized = [ed.strip() for ed in requested_editors]
        if len(set(normalized)) != len(normalized):
            raise ValueError("editors must not contain duplicates")
        return normalized

    def _build_v2_bot_doc(
        self,
        bot_id: str,
        version: int,
        data: dict[str, Any],
        *,
        current: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        base = current or {}
        if "name" in data or current is None:
            raw_name = data.get("name")
            name = raw_name.strip() if isinstance(raw_name, str) else ""
        else:
            name = str(base.get("name") or "").strip()
        if not name or len(name) > 80:
            raise ValueError("Bot 名称不能为空且须在 80 字以内。")

        if "execution_mode" in data or "executionMode" in data or current is None:
            mode = data.get("execution_mode") or data.get("executionMode") or "agent"
        else:
            mode = base.get("execution_mode") or "agent"
        if mode not in ("agent", "code_only"):
            raise ValueError("execution_mode 仅支持 agent 或 code_only。")

        if "acceptance_gate" in data or "acceptanceGate" in data or current is None:
            gate = (
                data.get("acceptance_gate")
                or data.get("acceptanceGate")
                or {"mode": "none", "auto_checks": []}
            )
        else:
            gate = base.get("acceptance_gate") or {"mode": "none", "auto_checks": []}
        if isinstance(gate, str):
            gate = {"mode": gate, "auto_checks": []}
        if not isinstance(gate, dict):
            raise ValueError("acceptance_gate 须为对象。")
        gate_mode = gate.get("mode", "none")
        if gate_mode not in ACCEPTANCE_MODES:
            raise ValueError(f"不支持的门禁模式：{gate_mode}")

        if "callable_bots" in data or "callableBots" in data:
            raw_callable = (
                data.get("callable_bots")
                if "callable_bots" in data
                else data.get("callableBots", [])
            )
            if not isinstance(raw_callable, list):
                raise ValueError("callable_bots 须为数组。")
            callable_bots = [str(x).strip() for x in raw_callable if str(x).strip()]
        elif current is not None and mode == "code_only" and base.get("execution_mode") != "code_only":
            callable_bots = []
        else:
            callable_bots = [str(x).strip() for x in (base.get("callable_bots") or []) if str(x).strip()]

        if "code_entrypoint" in data or "codeEntrypoint" in data:
            raw_ep = (
                data.get("code_entrypoint")
                if "code_entrypoint" in data
                else data.get("codeEntrypoint")
            )
            code_ep = raw_ep.strip() if isinstance(raw_ep, str) and raw_ep.strip() else None
        else:
            code_ep = base.get("code_entrypoint") or None

        if mode == "code_only":
            if not code_ep:
                raise ValueError("强代码约束（code_only）Bot 必须声明 code_entrypoint。")
            explicit_runtime = data.get("runtime") if isinstance(data.get("runtime"), dict) else None
            if explicit_runtime and any(
                explicit_runtime.get(k)
                for k in ("agent", "agentSource", "model", "reasoningEffort")
            ):
                raise ValueError("code_only Bot 不允许携带 Agent / 模型 / 思考强度配置。")
            if callable_bots:
                raise ValueError("code_only Bot 不允许配置动态唤起其他 Bot（callable_bots）。")
            runtime = None
        else:
            if "runtime" in data:
                raw_rt = data.get("runtime")
                if raw_rt is not None and not isinstance(raw_rt, dict):
                    raise ValueError("runtime 须为 JSON 对象或 null。")
                rt = raw_rt or {}
                runtime = {
                    "agent": rt.get("agent") or data.get("agent") or "codex",
                    "agentSource": (
                        rt["agentSource"]
                        if "agentSource" in rt
                        else (
                            rt["agent_source"]
                            if "agent_source" in rt
                            else data.get("agentSource", data.get("agent_source"))
                        )
                    ),
                    "model": rt["model"] if "model" in rt else data.get("model"),
                    "reasoningEffort": (
                        rt["reasoningEffort"]
                        if "reasoningEffort" in rt
                        else (
                            rt["reasoning_effort"]
                            if "reasoning_effort" in rt
                            else data.get("reasoningEffort", data.get("reasoning_effort"))
                        )
                    ),
                }
            else:
                prev_rt = base.get("runtime") if isinstance(base.get("runtime"), dict) else {}
                runtime = {
                    "agent": (
                        data.get("agent")
                        if "agent" in data
                        else (prev_rt.get("agent") or "codex")
                    ),
                    "agentSource": (
                        data.get("agentSource", data.get("agent_source"))
                        if ("agentSource" in data or "agent_source" in data)
                        else prev_rt.get("agentSource")
                    ),
                    "model": data.get("model") if "model" in data else prev_rt.get("model"),
                    "reasoningEffort": (
                        data.get("reasoningEffort", data.get("reasoning_effort"))
                        if ("reasoningEffort" in data or "reasoning_effort" in data)
                        else prev_rt.get("reasoningEffort")
                    ),
                }
            code_ep = None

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
                avatar = base.get("avatar") or "avatar-01"
            else:
                if not isinstance(raw_avatar, str) or not _BOT_AVATAR_ID.fullmatch(raw_avatar.strip()):
                    raise ValueError("avatar must be avatar-01 through avatar-20")
                avatar = raw_avatar.strip()
        else:
            avatar = base.get("avatar") or "avatar-01"

        if "memory_ref" in data or "memoryRef" in data:
            raw_memory_ref = (
                data.get("memory_ref") if "memory_ref" in data else data.get("memoryRef")
            )
            if raw_memory_ref is None or str(raw_memory_ref).strip() == "":
                memory_ref: str | None = None
            else:
                _, memory_ref = normalize_memory_ref_key(
                    self.team_id, bot_id, str(raw_memory_ref).strip()
                )
        else:
            memory_ref = base.get("memory_ref")

        if "memory_refresh_time" in data or "memoryRefreshTime" in data:
            refresh_time = (
                data.get("memory_refresh_time")
                if "memory_refresh_time" in data
                else data.get("memoryRefreshTime")
            )
        else:
            refresh_time = base.get("memory_refresh_time")

        if "memory_refresh_timezone" in data or "memoryRefreshTimezone" in data:
            refresh_tz = (
                data.get("memory_refresh_timezone")
                if "memory_refresh_timezone" in data
                else data.get("memoryRefreshTimezone")
            )
        else:
            refresh_tz = base.get("memory_refresh_timezone")

        if refresh_time is not None:
            if not isinstance(refresh_time, str) or not _BOT_CLOCK_TIME.fullmatch(refresh_time):
                raise ValueError("memory_refresh_time must be HH:MM or null")
        if refresh_tz is not None:
            if not isinstance(refresh_tz, str) or not refresh_tz.strip():
                raise ValueError("memory_refresh_timezone must be an IANA timezone")
            try:
                ZoneInfo(refresh_tz)
            except ZoneInfoNotFoundError as exc:
                raise ValueError("memory_refresh_timezone must be an IANA timezone") from exc
        if refresh_time is not None and refresh_tz is None:
            raise ValueError("memory_refresh_timezone is required when memory refresh is enabled")

        if "domain" in data or current is None:
            domain = (data.get("domain") or "通用").strip() or "通用"
        else:
            domain = base.get("domain") or "通用"

        if "visibility" in data or current is None:
            visibility = (data.get("visibility") or "team").strip()
        else:
            visibility = base.get("visibility") or "team"
        if visibility not in ("private", "team", "public"):
            raise ValueError("visibility 仅支持 private、team 或 public。")

        if "skills" in data or current is None:
            raw_skills = data.get("skills") or []
            skills = []
            if isinstance(raw_skills, list):
                for idx, item in enumerate(raw_skills):
                    if isinstance(item, dict):
                        skills.append(
                            {
                                "filename": str(item.get("filename") or f"skill-{idx + 1}.md"),
                                "version": int(item.get("version") or 1),
                                "text": str(item.get("text") or ""),
                            }
                        )
                    elif isinstance(item, str) and item.strip():
                        skills.append(
                            {"filename": f"skill-{idx + 1}.md", "version": 1, "text": item.strip()}
                        )
        else:
            skills = list(base.get("skills") or [])

        if "tags" in data or current is None:
            tags = data.get("tags") or [domain, "Agent" if mode == "agent" else "强代码约束"]
            if isinstance(tags, str):
                tags = [t.strip() for t in tags.split(",") if t.strip()]
            tags = list(tags)
        else:
            tags = list(base.get("tags") or [domain, "Agent" if mode == "agent" else "强代码约束"])

        if "description" in data or current is None:
            description = str(data.get("description") or "").strip()
        else:
            description = str(base.get("description") or "").strip()

        if "soul" in data or current is None:
            soul = (
                str(data.get("soul") or "").strip()
                or f"负责 {domain} 领域中的 {name} 任务，遵循团队工程契约。"
            )
        else:
            soul = str(base.get("soul") or "").strip()

        if "constraints" in data:
            raw_constraints = data.get("constraints")
            if raw_constraints is None:
                constraints = {}
            elif isinstance(raw_constraints, dict):
                constraints = dict(raw_constraints)
            else:
                raise ValueError("constraints 须为 JSON 对象。")
        else:
            constraints = dict(base.get("constraints") or {})

        if "metrics_schema" in data:
            metrics_schema = (
                dict(data["metrics_schema"]) if isinstance(data.get("metrics_schema"), dict) else {}
            )
        else:
            metrics_schema = dict(base.get("metrics_schema") or {})

        if "artifacts_schema" in data:
            artifacts_schema = (
                dict(data["artifacts_schema"])
                if isinstance(data.get("artifacts_schema"), dict)
                else {}
            )
        else:
            artifacts_schema = dict(base.get("artifacts_schema") or {})

        now = utc_now()
        return {
            "bot_id": bot_id,
            "version": version,
            "name": name,
            "description": description,
            "domain": domain,
            "tags": tags,
            "visibility": visibility,
            "avatar": avatar,
            "soul": soul,
            "memory_ref": memory_ref,
            "memory_refresh_time": refresh_time,
            "memory_refresh_timezone": refresh_tz,
            "skills": skills,
            "constraints": constraints,
            "execution_mode": mode,
            "runtime": runtime,
            "code_entrypoint": code_ep,
            "callable_bots": callable_bots,
            "acceptance_gate": {
                "mode": gate_mode,
                "auto_checks": list(gate.get("auto_checks") or []),
            },
            "metrics_schema": metrics_schema,
            "artifacts_schema": artifacts_schema,
            "source": "custom",
            "author": self.actor,
            "created_at": now,
        }

    def _create_bot(self, data: dict[str, Any]) -> dict[str, Any]:
        self._ensure_v2_tables()
        if _BOT_SERVER_MANAGED_FIELDS.intersection(data):
            raise ValueError("ownership and edit metadata are server-managed")
        raw_name = data.get("name")
        name_for_slug = raw_name.strip() if isinstance(raw_name, str) else ""
        raw_id_val = data.get("bot_id") if data.get("bot_id") is not None else data.get("botId")
        if raw_id_val is None or (isinstance(raw_id_val, str) and not raw_id_val.strip()):
            slug = re.sub(r"[^a-z0-9]+", "-", name_for_slug.lower()).strip("-")[:24]
            bot_id = f"bot-{slug or 'custom'}-{uuid.uuid4().hex[:6]}"
        elif isinstance(raw_id_val, str):
            bot_id = raw_id_val.strip()
            if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{1,48}", bot_id):
                raise ValueError("bot_id 仅允许字母、数字、点、横线和下划线。")
        else:
            raise ValueError("bot_id 仅允许字母、数字、点、横线和下划线。")

        requested_editors = self._validate_editors_field(data)

        with self.store.write():
            latest_row = self.store._conn.execute(
                "SELECT version, content, owner, editors FROM v2_bots WHERE team_id=? AND bot_id=? ORDER BY version DESC LIMIT 1",
                (self.team_id, bot_id),
            ).fetchone()
            if latest_row:
                owner = latest_row["owner"] or self.actor
                existing_editors = self._parse_v2_bot_editors(latest_row["editors"])
                if self.actor != owner and self.actor not in existing_editors:
                    raise PermissionError("bot is not editable by this account")
                if requested_editors is not None and self.actor != owner:
                    raise PermissionError("only the bot owner can change editors")
                editors = requested_editors if requested_editors is not None else existing_editors
                version = int(latest_row["version"]) + 1
                current = json.loads(latest_row["content"])
            else:
                owner = self.actor
                editors = requested_editors if requested_editors is not None else []
                version = 1
                current = None
            bot_doc = self._build_v2_bot_doc(bot_id, version, data, current=current)
            self.store._conn.execute(
                "INSERT INTO v2_bots(team_id, bot_id, version, content, created_at, owner, editors) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    self.team_id,
                    bot_id,
                    version,
                    canonical_json(bot_doc),
                    bot_doc["created_at"],
                    owner,
                    canonical_json(editors),
                ),
            )
        _, result = self._get_bot(bot_id)
        return result

    def _publish_bot_version(
        self, bot_id: str, data: dict[str, Any]
    ) -> tuple[int, dict[str, Any]]:
        self._ensure_v2_tables()
        if _BOT_SERVER_MANAGED_FIELDS.intersection(data):
            raise ValueError("ownership and edit metadata are server-managed")
        requested_editors = self._validate_editors_field(data)

        missing_custom = False
        with self.store.write():
            latest_row = self.store._conn.execute(
                "SELECT version, content, owner, editors FROM v2_bots WHERE team_id=? AND bot_id=? ORDER BY version DESC LIMIT 1",
                (self.team_id, bot_id),
            ).fetchone()
            if latest_row is None:
                missing_custom = True
            else:
                owner = latest_row["owner"]
                existing_editors = self._parse_v2_bot_editors(latest_row["editors"])
                if not self.actor or not owner or (self.actor != owner and self.actor not in existing_editors):
                    raise PermissionError("bot is not editable by this account")
                raw_base = data.get("base_version", data.get("baseVersion"))
                if raw_base is None or isinstance(raw_base, bool):
                    raise ValueError("base_version is required")
                try:
                    requested_base = int(raw_base)
                except (TypeError, ValueError):
                    raise ValueError("base_version is required") from None
                if requested_base != int(latest_row["version"]):
                    raise StoreError("bot base version is stale")
                if requested_editors is not None and self.actor != owner:
                    raise PermissionError("only the bot owner can change editors")
                editors = requested_editors if requested_editors is not None else existing_editors
                current = json.loads(latest_row["content"])
                version = int(latest_row["version"]) + 1
                bot_doc = self._build_v2_bot_doc(bot_id, version, data, current=current)
                self.store._conn.execute(
                    "INSERT INTO v2_bots(team_id, bot_id, version, content, created_at, owner, editors) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        self.team_id,
                        bot_id,
                        version,
                        canonical_json(bot_doc),
                        bot_doc["created_at"],
                        owner,
                        canonical_json(editors),
                    ),
                )
        if missing_custom:
            existing = next((b for b in self._list_bots() if b["bot_id"] == bot_id), None)
            if existing is not None and existing.get("source") in ("builtin", "asset"):
                raise PermissionError("builtin or asset bots are read-only")
            return 404, {"error": f"bot not found: {bot_id}"}
        _, result = self._get_bot(bot_id)
        return 201, result

    def _manual_refresh_bot_memory(
        self, bot_id: str, data: dict[str, Any]
    ) -> tuple[int, dict[str, Any]]:
        self._ensure_v2_tables()
        allowed_keys = {"refresh_key", "refreshKey"}
        if set(data) - allowed_keys:
            raise ValueError("unexpected fields in memory refresh request")

        with self.store.read():
            custom_row = self.store._conn.execute(
                "SELECT version, content, owner, editors FROM v2_bots WHERE team_id=? AND bot_id=? ORDER BY version DESC LIMIT 1",
                (self.team_id, bot_id),
            ).fetchone()

        if custom_row is None:
            all_bots = self._list_bots()
            existing = next((b for b in all_bots if b["bot_id"] == bot_id), None)
            if existing is None:
                return 404, {"error": f"bot not found: {bot_id}"}
            if existing.get("source") in ("builtin", "asset"):
                return 403, {"error": "builtin or asset bots are read-only and cannot be refreshed manually"}
            if not is_local_refresh_bot(existing, local_team_id=self.team_id):
                return 403, {"error": "team/hub bots must be refreshed via Hub"}
            return 403, {"error": "only the bot owner or an authorized editor can trigger memory refresh"}

        bot_doc = json.loads(custom_row["content"])
        bot_doc.setdefault("bot_id", bot_id)
        bot_doc.setdefault("version", int(custom_row["version"]))
        bot_doc.setdefault("source", "custom")
        bot_doc.setdefault("team_id", self.team_id)

        if not is_local_refresh_bot(bot_doc, local_team_id=self.team_id):
            return 403, {"error": "team/hub bots must be refreshed via Hub"}

        owner = custom_row["owner"]
        try:
            editors = json.loads(custom_row["editors"] or "[]")
        except (TypeError, ValueError):
            editors = []
        if not isinstance(editors, list):
            editors = []

        if not self.actor or owner is None or (self.actor != owner and self.actor not in editors):
            return 403, {"error": "only the bot owner or an authorized editor can trigger memory refresh"}

        # Validate memory_ref safety before executing
        normalize_memory_ref_key(self.team_id, bot_id, bot_doc.get("memory_ref"))

        refresh_key = data.get("refresh_key") or data.get("refreshKey")
        if refresh_key is not None and (not isinstance(refresh_key, str) or not refresh_key.strip()):
            raise ValueError("refresh_key must be a non-empty string")

        runtime = self._get_memory_refresh_runtime()
        result = runtime.run_manual(
            bot_doc,
            actor=self.actor,
            refresh_key=refresh_key,
        )
        receipt_dict = (
            result.receipt.to_dict()
            if result.receipt is not None
            else runtime.status_for_bot(bot_doc).to_dict()
        )
        payload: dict[str, Any] = {
            "ok": result.status in ("refreshed", "skipped_duplicate"),
            "bot_id": bot_id,
            "version": int(bot_doc["version"]),
            "trigger": "manual",
            "refresh_key": result.refresh_key,
            "status": "succeeded" if result.status == "refreshed" else result.status,
            "receipt": receipt_dict,
            **receipt_dict,
        }
        if result.status == "refreshed":
            return 200, payload
        if result.status == "skipped_duplicate":
            payload["idempotent"] = True
            return 200, payload
        payload["error"] = result.reason or receipt_dict.get("last_refresh_error") or "memory refresh failed"
        if result.status in ("unavailable", "cancelled"):
            return 503, payload
        if result.status == "rejected_unapproved":
            return 422, payload
        if result.reason and "not authorized" in result.reason.lower():
            return 403, payload
        if result.execution and result.execution.details.get("reason") == "no_approved_entries":
            return 422, payload
        return 500, payload

    def _bots_activity(self) -> dict[str, Any]:
        bots = self._list_bots()
        items = []
        busy = waiting = idle = 0
        for b in bots:
            rs = b.get("runtime_stats") or {}
            st = rs.get("status", "idle")
            if st == "busy":
                busy += 1
            elif st == "waiting_acceptance":
                waiting += 1
            else:
                idle += 1
            items.append(
                {
                    "bot_id": b["bot_id"],
                    "version": b["version"],
                    "name": b["name"],
                    "domain": b["domain"],
                    "execution_mode": b["execution_mode"],
                    "memory_ref": b.get("memory_ref"),
                    "memory_refresh_time": b.get("memory_refresh_time"),
                    "memory_refresh_timezone": b.get("memory_refresh_timezone"),
                    "memory_refresh_enabled_runtime": b.get("memory_refresh_enabled_runtime", False),
                    "memory_refresh_status": b.get("memory_refresh_status", "disabled"),
                    "last_refreshed_at": b.get("last_refreshed_at"),
                    "next_refresh_at": b.get("next_refresh_at"),
                    "last_refresh_error": b.get("last_refresh_error"),
                    "last_refresh_entry_count": b.get("last_refresh_entry_count"),
                    "status": st,
                    "active_run_count": rs.get("active_run_count", 0),
                    "active_runs": rs.get("active_runs", []),
                    "invocation_count": rs.get("invocation_count", 0),
                    "last_active_at": rs.get("last_active_at"),
                    "idle_since": rs.get("idle_since"),
                    "idle_seconds": rs.get("idle_seconds"),
                }
            )
        return {
            "generated_at": utc_now(),
            "summary": {
                "total": len(items),
                "busy": busy,
                "waiting_acceptance": waiting,
                "idle": idle,
            },
            "bots": items,
        }

    def _draft_template(self, data: dict[str, Any]) -> dict[str, Any]:
        prompt = str(data.get("prompt") or "").strip()
        if not prompt:
            raise ValueError("请输入模板生成提示词（prompt）。")
        allowed_raw = data.get("allowedBotIds")
        allowed_set = (
            {str(x) for x in allowed_raw if str(x).strip()}
            if isinstance(allowed_raw, list) and len(allowed_raw) > 0
            else None
        )
        all_bots = self._list_bots()
        by_id = {b["bot_id"]: b for b in all_bots}
        lower = prompt.lower()
        warnings: list[str] = []

        if len(prompt) < 8:
            warnings.append("提示词较短，已按默认核心链路补全必要验收 Bot。")

        # Detect domain from prompt keywords
        if any(k in lower for k in ("jax", "兼容", "printer", "plugin", "开源框架", "compat")):
            domain = "开源框架适配"
            chain = [
                ("contract", "jax-contract", [], "before_start"),
                ("reference", "jax-reference", ["contract"], "none"),
                ("candidate", "jax-candidate", ["reference"], "none"),
                ("compare", "jax-compare", ["candidate"], "none"),
                ("verify", "jax-verify", ["compare"], "after_finish"),
                ("archive", "jax-archive", ["verify"], "after_finish"),
            ]
            if any(k in lower for k in ("诊断", "分析", "diagnose", "报告")):
                chain.append(("diagnose", "jax-diagnose", ["compare"], "none"))
            name = "JAX 框架兼容编排模板"
        elif any(k in lower for k in ("lloscope", "回归", "regression", "junit", "trace", "hlo")):
            domain = "LLOScope"
            chain = [
                ("contract", "llo-contract", [], "before_start"),
                ("reference", "llo-reference", ["contract"], "none"),
                ("candidate", "llo-candidate", ["reference"], "none"),
                ("compare", "llo-compare", ["candidate"], "none"),
                ("verify", "llo-verify", ["compare"], "after_finish"),
                ("archive", "llo-archive", ["verify"], "after_finish"),
            ]
            if any(k in lower for k in ("诊断", "分析", "diagnose", "agent")):
                chain.append(("diagnose", "llo-diagnose", ["compare"], "none"))
            name = "LLOScope 回归验收编排模板"
        else:
            domain = data.get("domain") or "PallasKernels"
            quick = any(k in lower for k in ("快速", "轻量", "quick", "smoke"))
            chain = [
                ("contract", "flex-contract", [], "before_start"),
                ("initial", "flex-initial", ["contract"], "none"),
                ("static", "flex-static", ["initial"], "none"),
                ("reference", "flex-reference", ["static"], "none"),
                ("candidate", "flex-candidate", ["static"], "none"),
                ("compare", "flex-compare", ["reference", "candidate"], "none"),
            ]
            if not quick:
                chain.append(("feedback", "flex-feedback", ["compare"], "none"))
            chain.extend(
                [
                    ("verify", "flex-verify", ["compare"], "after_finish"),
                    ("archive", "flex-archive", ["verify"], "after_finish"),
                ]
            )
            name = "PallasKernels 轻量优化模板" if quick else "PallasKernels 算子优化编排模板"

        # Match any custom Bot explicitly mentioned in prompt
        extra_custom = []
        for b in all_bots:
            if b.get("source") == "custom" and (
                b["bot_id"].lower() in lower or b["name"].lower() in lower
            ):
                extra_custom.append(b)

        draft_bots = []
        included_instance_ids: set[str] = set()
        for inst_id, bid, deps, gate_mode in chain:
            bot = by_id.get(bid)
            if not bot:
                continue
            if allowed_set is not None and bid not in allowed_set:
                warnings.append(f"受 allowedBotIds 限制，已跳过推荐 Bot「{bot['name']}」({bid})。")
                continue
            clean_deps = [d for d in deps if d in included_instance_ids]
            draft_bots.append(
                {
                    "id": inst_id,
                    "botId": bot["bot_id"],
                    "version": bot["version"],
                    "name": bot["name"],
                    "execution_mode": bot["execution_mode"],
                    "dependsOn": clean_deps,
                    "gateMode": gate_mode,
                }
            )
            included_instance_ids.add(inst_id)

        for b in extra_custom:
            if allowed_set is not None and b["bot_id"] not in allowed_set:
                continue
            inst_id = b["bot_id"]
            if inst_id in included_instance_ids:
                continue
            parent_dep = [draft_bots[-1]["id"]] if draft_bots else []
            draft_bots.append(
                {
                    "id": inst_id,
                    "botId": b["bot_id"],
                    "version": b["version"],
                    "name": b["name"],
                    "execution_mode": b["execution_mode"],
                    "dependsOn": parent_dep,
                    "gateMode": (b.get("acceptance_gate") or {}).get("mode", "none"),
                }
            )
            included_instance_ids.add(inst_id)

        if not draft_bots and allowed_set:
            # Fallback to available allowed bots sequentially
            for idx, bid in enumerate(sorted(allowed_set)):
                bot = by_id.get(bid)
                if not bot:
                    warnings.append(f"未在 Bot 库中找到 {bid}，已忽略。")
                    continue
                draft_bots.append(
                    {
                        "id": f"step_{idx + 1}",
                        "botId": bot["bot_id"],
                        "version": bot["version"],
                        "name": bot["name"],
                        "execution_mode": bot["execution_mode"],
                        "dependsOn": [f"step_{idx}"] if idx else [],
                        "gateMode": (bot.get("acceptance_gate") or {}).get("mode", "none"),
                    }
                )
        if not draft_bots:
            raise ValueError("当前可用 Bot 集合为空，无法生成模板草稿。")

        if not any(b["execution_mode"] == "code_only" for b in draft_bots):
            warnings.append("草稿中暂未包含强代码约束（code_only）验收 Bot，建议补充确定性校验环节。")

        return {
            "draft": {
                "name": name,
                "domain": domain,
                "description": f"由 Prompt 自动生成：{prompt[:160]}",
                "bots": draft_bots,
            },
            "warnings": warnings,
        }

    def _save_structured_template(self, data: dict[str, Any]) -> dict[str, Any]:
        name = str(data.get("name") or "").strip()
        if not name or len(name) > 80:
            raise ValueError("模板名称不能为空且须在 80 字以内。")
        raw_bots = data.get("bots")
        if not isinstance(raw_bots, list) or not raw_bots:
            raise ValueError("模板至少需要包含一个 Bot 实例。")
        domain = str(data.get("domain") or "通用").strip() or "通用"
        note = str(data.get("note") or data.get("description") or "").strip()[:300]

        catalog_bots = self._list_bots()
        bot_lookup: dict[tuple[str, int], dict[str, Any]] = {}
        latest_lookup: dict[str, dict[str, Any]] = {}
        for b in catalog_bots:
            bot_lookup[(b["bot_id"], int(b["version"]))] = b
            for snap in b.get("versions") or []:
                if isinstance(snap, dict) and "version" in snap:
                    bot_lookup.setdefault((b["bot_id"], int(snap["version"])), snap)
            if b["bot_id"] not in latest_lookup or int(b["version"]) > int(latest_lookup[b["bot_id"]]["version"]):
                latest_lookup[b["bot_id"]] = b

        instances: list[dict[str, Any]] = []
        seen_inst_ids: set[str] = set()
        for item in raw_bots:
            if not isinstance(item, dict):
                raise ValueError("每个 Bot 实例必须是 JSON 对象。")
            inst_id = str(item.get("id") or "").strip()
            bot_id = str(item.get("botId") or item.get("bot_id") or "").strip()
            if not inst_id or not bot_id:
                raise ValueError("每个 Bot 实例必须提供 id 和 botId。")
            if inst_id in seen_inst_ids:
                raise ValueError(f"模板中存在重复的实例 id：{inst_id}")
            seen_inst_ids.add(inst_id)
            ver = item.get("version")
            bot = (
                bot_lookup.get((bot_id, int(ver)))
                if ver is not None
                else latest_lookup.get(bot_id)
            )
            if not bot:
                raise ValueError(f"未在 Bot 库中找到 {bot_id}" + (f"@{ver}" if ver is not None else ""))
            gate_mode = str(item.get("gateMode") or item.get("gate_mode") or "none")
            if gate_mode not in ACCEPTANCE_MODES:
                raise ValueError(f"实例 {inst_id} 的门禁模式无效：{gate_mode}")
            if bot["execution_mode"] == "code_only":
                if item.get("runtime") or item.get("model") or item.get("agent") or item.get("callableBots"):
                    raise ValueError(f"实例 {inst_id} 引用的 {bot_id} 为强代码约束（code_only）Bot，禁止挂载 Agent/模型配置或动态唤起。")
            deps = item.get("dependsOn") if "dependsOn" in item else item.get("depends_on", [])
            if not isinstance(deps, list):
                raise ValueError(f"实例 {inst_id} 的 dependsOn 须为数组。")
            deps = [str(d).strip() for d in deps if str(d).strip()]
            instances.append(
                {
                    "id": inst_id,
                    "botId": bot["bot_id"],
                    "version": int(bot["version"]),
                    "dependsOn": deps,
                    "gateMode": gate_mode,
                    "bot": bot,
                }
            )

        # Validate dependsOn references & cycle detection (Kahn topological sort)
        in_degree: dict[str, int] = {x["id"]: 0 for x in instances}
        adj: dict[str, list[str]] = {x["id"]: [] for x in instances}
        for inst in instances:
            for dep in inst["dependsOn"]:
                if dep not in in_degree:
                    raise ValueError(f"实例 {inst['id']} 依赖了不存在的节点：{dep}")
                if dep == inst["id"]:
                    raise ValueError(f"实例 {inst['id']} 不能依赖自身（检测到环）。")
                adj[dep].append(inst["id"])
                in_degree[inst["id"]] += 1

        queue = [nid for nid, deg in in_degree.items() if deg == 0]
        visited = 0
        while queue:
            curr = queue.pop(0)
            visited += 1
            for nxt in adj[curr]:
                in_degree[nxt] -= 1
                if in_degree[nxt] == 0:
                    queue.append(nxt)
        if visited != len(instances):
            raise ValueError("模板拓扑存在循环依赖（环），请移除环形 dependsOn 边后再保存。")

        # Build backward-compatible graph + structured bots list
        inst_ids = [x["id"] for x in instances]
        stages = []
        for inst in instances:
            b = inst["bot"]
            stages.append(
                {
                    "id": inst["id"],
                    "name": b["name"],
                    "gate": b.get("description") or b.get("soul") or "",
                    "requires": inst["dependsOn"],
                    "version": inst["version"],
                    "versions": b.get("versions", [inst["version"]]),
                    "execution_mode": b["execution_mode"],
                    "code_entrypoint": b.get("code_entrypoint"),
                    "gateMode": inst["gateMode"],
                    "botId": b["bot_id"],
                    "callable_bots": b.get("callable_bots", []),
                    "children": [
                        {
                            "id": b["bot_id"],
                            "name": b["name"],
                            "version": inst["version"],
                            "ref": f"{b['bot_id']}@{inst['version']}",
                            "skill": b.get("soul") or b.get("description") or "",
                            "source": b.get("code_entrypoint") or f"bot://{b['bot_id']}",
                            "filename": f"{b['bot_id']}-v{inst['version']}.md",
                            "skills": b.get("skills") or [],
                            "execution_mode": b["execution_mode"],
                        }
                    ],
                    "selected": None,
                    "attachedNode": None,
                }
            )
        edges = [
            [inst_ids.index(dep), idx]
            for idx, inst in enumerate(instances)
            for dep in inst["dependsOn"]
        ]
        profile = self._profile_for_domain(domain)
        clean_bots = [
            {
                "id": x["id"],
                "botId": x["botId"],
                "version": x["version"],
                "name": x["bot"]["name"],
                "execution_mode": x["bot"]["execution_mode"],
                "dependsOn": x["dependsOn"],
                "gateMode": x["gateMode"],
            }
            for x in instances
        ]

        with self.store.write():
            db = self.store._conn
            latest = db.execute(
                "SELECT MAX(version) FROM compositions WHERE team_id=? AND profile=?",
                (self.team_id, profile),
            ).fetchone()[0]
            base_ver = (
                    templates.template(profile, hot_load=self.hot_load)["version"]
                if profile in (*regression.PROFILES, PROFILE)
                else 0
            )
            version = max(base_ver, latest or 0) + 1
            graph = {
                "version": version,
                "name": name,
                "domain": domain,
                "stages": stages,
                "nodes": [(s["id"], s["name"], s["gate"]) for s in stages],
                "edges": edges,
                "bots": clean_bots,
                "structured": True,
            }
            entry = {
                "profile": profile,
                "domain": domain,
                "label": name,
                "note": note,
                "structured": True,
                "bots": clean_bots,
                "graph": graph,
                "preset": {"bots": clean_bots, "domain": domain},
                "derivedFrom": 0,
            }
            db.execute(
                "INSERT INTO compositions VALUES(?,?,?,?)",
                (self.team_id, profile, version, json.dumps(entry, ensure_ascii=False)),
            )
            return entry

    def _roundtable_members(self, work: dict[str, Any]) -> list[dict[str, Any]]:
        wid = work["work_id"]
        spec = work.get("contract") or (work.get("draft") or {}).get("preview") or {}
        profile = spec.get("execution_profile_id", "")
        prefix = (
            "flex"
            if profile == PROFILE
            else "jax"
            if profile == regression.FRAMEWORK
            else "llo"
            if profile == regression.PROFILE
            else "local"
        )
        graph = (spec.get("budget") or {}).get("graph") or templates.template(
            profile, hot_load=self.hot_load
        )
        members: list[dict[str, Any]] = []
        seen: set[str] = set()
        for stage in graph.get("stages", []):
            sid = stage["id"]
            bid = stage.get("botId") or f"{prefix}-{sid}"
            is_agent = stage.get("execution_mode") == "agent" or sid in ("initial", "feedback", "diagnose")
            members.append(
                {
                    "member_id": f"tpl:{sid}",
                    "bot_id": bid,
                    "stage_id": sid,
                    "version": int(stage.get("version", 1)),
                    "name": stage["name"],
                    "execution_mode": "agent" if is_agent else "code_only",
                    "source": "template",
                    "dependsOn": stage.get("requires", []),
                    "gateMode": stage.get("gateMode")
                    or (
                        "before_start"
                        if sid == "contract"
                        else "after_finish"
                        if sid in ("verify", "archive")
                        else "none"
                    ),
                }
            )
            seen.add(bid)

        all_bots = {b["bot_id"]: b for b in self._list_bots()}
        for row in self._safe_query_rows(
            "SELECT * FROM v2_roundtable_members WHERE team_id=? AND work_id=? ORDER BY added_at ASC",
            (self.team_id, wid),
        ):
            bot = all_bots.get(row["bot_id"])
            members.append(
                {
                    "member_id": row["member_id"],
                    "bot_id": row["bot_id"],
                    "stage_id": None,
                    "version": int(row["version"]),
                    "name": bot["name"] if bot else row["bot_id"],
                    "execution_mode": bot["execution_mode"] if bot else "agent",
                    "source": row["source"],
                    "invited_by": row["invited_by"],
                    "added_at": row["added_at"],
                    "dependsOn": [],
                    "gateMode": (bot.get("acceptance_gate") or {}).get("mode", "none") if bot else "none",
                }
            )
        return members

    def _gate_states(self, work: dict[str, Any]) -> list[dict[str, Any]]:
        wid = work["work_id"]
        decisions = [
            dict(r)
            for r in self._safe_query_rows(
                "SELECT * FROM v2_gate_decisions WHERE team_id=? AND work_id=? ORDER BY created_at ASC",
                (self.team_id, wid),
            )
        ]
        by_gate: dict[str, list[dict[str, Any]]] = {}
        for d in decisions:
            by_gate.setdefault(d["gate_id"], []).append(d)

        gates = []
        # Contract gate (before_start)
        contract_decs = by_gate.get("contract", [])
        gates.append(
            {
                "gateId": "contract",
                "botName": "合同确认 Bot",
                "gateMode": "before_start",
                "status": "approved"
                if work.get("contract")
                else ("rejected" if contract_decs and contract_decs[-1]["action"] == "reject" else "waiting_before"),
                "attempt": max([1] + [int(d["attempt"]) for d in contract_decs]),
                "downstreamFrozen": bool(contract_decs and contract_decs[-1]["action"] == "reject" and not work.get("contract")),
                "decisions": contract_decs,
            }
        )
        # Final acceptance / archive gate (after_finish)
        acc_decs = by_gate.get("archive", []) + by_gate.get("acceptance", [])
        latest_acc = acc_decs[-1] if acc_decs else None
        if latest_acc and latest_acc["action"] == "reject":
            acc_status = "rejected"
        elif work["status"] in ("archived", "exported") or (latest_acc and latest_acc["action"] == "approve"):
            acc_status = "approved"
        elif work["status"] == "waiting_approval":
            acc_status = "waiting_after"
        else:
            acc_status = "pending"
        gates.append(
            {
                "gateId": "archive",
                "botName": "验收归档 Bot",
                "gateMode": "after_finish",
                "status": acc_status,
                "attempt": max([1] + [int(d["attempt"]) for d in acc_decs]),
                "downstreamFrozen": acc_status == "rejected",
                "decisions": acc_decs,
            }
        )
        # Include any custom gate IDs recorded explicitly
        for gid, decs in by_gate.items():
            if gid in ("contract", "archive", "acceptance"):
                continue
            last = decs[-1]
            gates.append(
                {
                    "gateId": gid,
                    "botName": gid,
                    "gateMode": "after_finish",
                    "status": "approved" if last["action"] == "approve" else "rejected",
                    "attempt": int(last["attempt"]),
                    "downstreamFrozen": last["action"] == "reject",
                    "decisions": decs,
                }
            )
        return gates

    def _run_events(self, wid: str, query: dict[str, list[str]]) -> tuple[int, dict[str, Any]]:
        with self.store.read():
            try:
                work = self.store.get_work(wid)
            except StoreError:
                return 404, {"error": "not found"}
            if work["team_id"] != self.team_id:
                return 404, {"error": "not found"}
            live_rows = self._safe_query_rows(
                "SELECT * FROM v2_run_events WHERE team_id=? AND work_id=? ORDER BY seq ASC",
                (self.team_id, wid),
            )

        events: list[dict[str, Any]] = []
        events.append(
            {
                "event_id": f"ev-create-{wid}",
                "type": "run_created",
                "category": "lifecycle",
                "title": "创建任务草稿",
                "summary": f"{work['title']} · 目标：{work['objective'][:120]}",
                "bot_id": "contract",
                "bot_name": "合同确认 Bot",
                "execution_mode": "code_only",
                "status": "ok",
                "timestamp": work["created_at"],
                "payload": {"workId": wid, "status": work["status"]},
            }
        )
        if work.get("contract"):
            events.append(
                {
                    "event_id": f"ev-freeze-{work['contract_digest'][:10]}",
                    "type": "contract_frozen",
                    "category": "gate",
                    "title": "合同已冻结",
                    "summary": f"执行环境 {work['contract']['execution_profile_id']} · 预算 {work['max_trials']} 次",
                    "bot_id": "contract",
                    "bot_name": "合同确认 Bot",
                    "execution_mode": "code_only",
                    "status": "ok",
                    "timestamp": work["created_at"],
                    "payload": {"digest": work["contract_digest"]},
                }
            )

        for idx, ev_item in enumerate(work.get("evidence") or []):
            kind = ev_item["kind"]
            p = ev_item.get("payload") if isinstance(ev_item.get("payload"), dict) else {}
            ts = ev_item.get("created_at") or work["updated_at"]
            if kind == "run_event" and proton.is_work(work):
                ev_type = p["type"]
                category = "code"
                title = f"CPU 验证 · {ev_type}"
                summary = canonical_json(p["payload"])[:250]
                bot_id = p["botId"] or "protonCPU"
                exec_mode = "code_only"
                st = "error" if p["payload"].get("status") == "failed" else "ok"
            elif kind == "model_call":
                ev_type = "bot_call" if p.get("review") else "agent_progress"
                category = "agent"
                title = f"Agent 模型调用 · {p.get('model', '模型')}"
                summary = f"Bot {p.get('stage', 'initial')} · R{p.get('round', 1)} · {p.get('status', 'ok')}"
                bot_id = p.get("stage", "initial")
                exec_mode = "agent"
                st = "ok" if p.get("status") == "ok" else "error"
            elif kind == "search_decision":
                ev_type = "subagent_step"
                category = "agent"
                title = f"第 {p.get('generation', 1)} 轮策略搜索"
                summary = f"选出 {len(p.get('selected') or [])} 组候选 · {p.get('rationale', '')[:120]}"
                bot_id = "feedback" if (p.get("generation") or 1) > 1 else "initial"
                exec_mode = "agent"
                st = "ok"
            elif kind == "measurement":
                lat = (p.get("metrics") or {}).get("latencyMs")
                ev_type = "measurement"
                category = "code"
                title = "候选实测完成"
                summary = f"延迟 {lat:.3f} ms" if isinstance(lat, (int, float)) else "记录候选实测结果"
                bot_id = "candidate"
                exec_mode = "code_only"
                st = "ok"
            elif kind == "verification":
                passed = p.get("passed")
                ev_type = "verification"
                category = "gate"
                title = "独立复测达标" if passed else "独立复测未通过"
                summary = f"复测状态：{'通过' if passed else '未达标'}"
                bot_id = "verify"
                exec_mode = "code_only"
                st = "ok" if passed else "error"
            elif kind == "dispatch":
                ev_type = "code_only_exec"
                category = "code"
                title = f"TPU 作业 · {p.get('state', 'dispatch')}"
                summary = f"{p.get('name', '')} {('#' + str(p['job'])) if p.get('job') else ''}".strip()
                bot_id = "candidate"
                exec_mode = "code_only"
                st = "error" if p.get("state") == "failed" else "ok"
            elif kind in ("regression", "regression_check"):
                ev_type = "code_only_exec"
                category = "code"
                title = "独立复跑回归" if kind == "regression_check" else "离线回归执行"
                summary = f"{p.get('success', 0)}/{p.get('total', 0)} 通过"
                bot_id = "verify" if kind == "regression_check" else "candidate"
                exec_mode = "code_only"
                st = "ok" if p.get("passed") else "error"
            elif kind == "lowering":
                rows = p.get("rows") or []
                ok_cnt = sum(1 for r in rows if r.get("ok"))
                ev_type = "code_only_exec"
                category = "code"
                title = "离线 TPU Lowering 筛选"
                summary = f"{ok_cnt}/{len(rows)} 组通过静态筛选"
                bot_id = "static"
                exec_mode = "code_only"
                st = "ok" if ok_cnt else "warn"
            elif kind == "approval":
                ev_type = "gate_decision"
                category = "gate"
                title = "人工确认验收通过"
                summary = "已记录本地人工验收确认"
                bot_id = "archive"
                exec_mode = "code_only"
                st = "ok"
            elif kind == "branch_export":
                ev_type = "artifact_ready"
                category = "code"
                title = "验收产物写入实验分支"
                summary = str(p.get("path") or "flex_attention.yaml")
                bot_id = "archive"
                exec_mode = "code_only"
                st = "ok"
            elif kind == "blocked":
                ev_type = "run_blocked"
                category = "gate"
                title = f"运行已阻塞 · {p.get('code', 'blocked')}"
                summary = str(p.get("reason") or "运行已阻塞")
                bot_id = p.get("phase") or "preflight"
                exec_mode = "code_only"
                st = "error"
            elif kind == "paused":
                ev_type = "run_paused"
                category = "lifecycle"
                title = "运行已暂停"
                summary = str(p.get("reason") or "用户手动暂停")
                bot_id = "executor"
                exec_mode = "code_only"
                st = "warn"
            elif kind == "resumed":
                ev_type = "run_resumed"
                category = "lifecycle"
                title = "运行已恢复"
                summary = f"从 {p.get('fromStatus', 'paused')} 恢复至 {p.get('resumeStatus', 'running')}"
                bot_id = "executor"
                exec_mode = "code_only"
                st = "ok"
            elif kind == "cancelled":
                ev_type = "run_cancelled"
                category = "lifecycle"
                title = "运行已取消"
                summary = str(p.get("reason") or "用户手动取消")
                bot_id = "executor"
                exec_mode = "code_only"
                st = "warn"
            elif kind == "agent_output":
                ev_type = "agent_output"
                category = "agent"
                title = f"真实 Agent 输出 · {p.get('model', '模型')}"
                summary = str(p.get("summary") or "已记录真实 Agent 输出")
                bot_id = "agent_exec"
                exec_mode = "agent"
                st = "ok"
            elif kind in ("failure", "interrupted", "pool_unavailable"):
                ev_type = "failure"
                category = "code"
                title = "执行异常或中断"
                summary = str(p.get("reason") or p.get("name") or kind)
                bot_id = "candidate"
                exec_mode = "code_only"
                st = "error"
            else:
                ev_type = "code_only_exec"
                category = "code"
                title = f"执行证据 · {kind}"
                summary = str(p.get("latencyMs") or kind)
                bot_id = "reference"
                exec_mode = "code_only"
                st = "ok"
            events.append(
                {
                    "event_id": ev_item.get("evidence_id") or f"ev-{idx}",
                    "type": ev_type,
                    "category": category,
                    "title": title,
                    "summary": summary,
                    "bot_id": bot_id,
                    "bot_name": bot_id,
                    "execution_mode": exec_mode,
                    "status": st,
                    "timestamp": ts,
                    "payload": p,
                }
            )

        # Append live recorded v2 events (gate decisions, roundtable invites, skill reads)
        for row in live_rows:
            p = json.loads(row["payload_json"])
            etype = row["event_type"]
            events.append(
                {
                    "event_id": f"live-{row['seq']}",
                    "type": etype,
                    "category": "gate" if etype.startswith("gate") else "collaboration",
                    "title": p.get("title") or etype,
                    "summary": p.get("summary") or "",
                    "bot_id": row["bot_id"] or p.get("botId"),
                    "bot_name": p.get("botName") or row["bot_id"] or "Bot",
                    "execution_mode": p.get("execution_mode") or "agent",
                    "status": p.get("status") or "ok",
                    "timestamp": row["created_at"],
                    "payload": p,
                }
            )

        # Assign 1-based monotonic sequence numbers
        for seq_num, item in enumerate(events, start=1):
            item["seq"] = seq_num

        try:
            after_seq = max(0, int((query.get("afterSeq") or ["0"])[0]))
        except ValueError:
            after_seq = 0
        try:
            limit = max(1, min(500, int((query.get("limit") or ["100"])[0])))
        except ValueError:
            limit = 100

        filtered = [e for e in events if e["seq"] > after_seq]
        page = filtered[:limit]
        next_cursor = page[-1]["seq"] if page else after_seq
        has_more = len(filtered) > limit

        return 200, {
            "runId": wid,
            "events": page,
            "nextCursor": next_cursor,
            "hasMore": has_more,
            "total": len(events),
            "roundtable": self._roundtable_members(work),
            "gates": self._gate_states(work),
        }

    def _gate_decision(self, wid: str, gate_id: str, data: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        self._ensure_v2_tables()
        with self.store.read():
            try:
                work = self.store.get_work(wid)
            except StoreError:
                return 404, {"error": "not found"}
            if work["team_id"] != self.team_id:
                return 404, {"error": "not found"}

        action = str(data.get("action") or "").strip().lower()
        if action not in ("approve", "reject"):
            raise ValueError("action 仅支持 approve 或 reject。")
        comment = str(data.get("comment") or "").strip()
        if action == "reject" and not comment:
            raise ValueError("驳回门禁时必须填写驳回原因（comment）。")
        attempt = int(data.get("attempt") or 1)
        if attempt < 1:
            raise ValueError("attempt 必须为正整数。")
        request_id = str(data.get("requestId") or f"req_{uuid.uuid4().hex[:12]}").strip()

        with self.store.write():
            existing = self.store._conn.execute(
                "SELECT * FROM v2_gate_decisions WHERE team_id=? AND work_id=? AND gate_id=? AND request_id=?",
                (self.team_id, wid, gate_id, request_id),
            ).fetchone()
            if existing:
                dec = dict(existing)
                return 200, {
                    "ok": True,
                    "idempotent": True,
                    "runId": wid,
                    "gateId": gate_id,
                    "decision": dec,
                    "downstreamFrozen": dec["action"] == "reject",
                    "canRetry": dec["action"] == "reject",
                    "nextAttempt": dec["attempt"] + 1 if dec["action"] == "reject" else dec["attempt"],
                }
            now = utc_now()
            dec_id = f"gate_{uuid.uuid4().hex[:12]}"
            self.store._conn.execute(
                "INSERT INTO v2_gate_decisions VALUES (?,?,?,?,?,?,?,?,?,?)",
                (dec_id, self.team_id, wid, gate_id, attempt, action, comment, request_id, self.actor, now),
            )
            ev_payload = {
                "title": f"人工门禁「{'通过并继续' if action == 'approve' else '驳回并冻结下游'}」",
                "summary": f"门禁 {gate_id} (第 {attempt} 次)" + (f" · 意见：{comment}" if comment else ""),
                "gateId": gate_id,
                "attempt": attempt,
                "action": action,
                "comment": comment,
                "requestId": request_id,
                "actor": self.actor,
                "status": "ok" if action == "approve" else "warn",
                "execution_mode": "code_only",
            }
            self.store._conn.execute(
                "INSERT INTO v2_run_events(team_id, work_id, event_type, bot_id, invocation_id, payload_json, created_at) VALUES (?,?,?,?,?,?,?)",
                (self.team_id, wid, "gate_decision", gate_id, dec_id, canonical_json(ev_payload), now),
            )
            dec = {
                "decision_id": dec_id,
                "work_id": wid,
                "gate_id": gate_id,
                "attempt": attempt,
                "action": action,
                "comment": comment,
                "request_id": request_id,
                "actor": self.actor,
                "created_at": now,
            }
        return 200, {
            "ok": True,
            "runId": wid,
            "gateId": gate_id,
            "decision": dec,
            "downstreamFrozen": action == "reject",
            "canRetry": action == "reject",
            "nextAttempt": attempt + 1 if action == "reject" else attempt,
        }

    def _roundtable_invite(self, wid: str, data: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        self._ensure_v2_tables()
        with self.store.read():
            try:
                work = self.store.get_work(wid)
            except StoreError:
                return 404, {"error": "not found"}
            if work["team_id"] != self.team_id:
                return 404, {"error": "not found"}

        bot_id = str(data.get("botId") or data.get("bot_id") or "").strip()
        if not bot_id:
            raise ValueError("请指定要邀请的 botId。")
        bots = self._list_bots()
        ver = data.get("version")
        bot = next(
            (b for b in bots if b["bot_id"] == bot_id and (ver is None or int(b["version"]) == int(ver))),
            None,
        )
        if not bot and ver is not None:
            for item in bots:
                if item["bot_id"] != bot_id:
                    continue
                for snap in item.get("versions") or []:
                    if isinstance(snap, dict) and int(snap.get("version", 0)) == int(ver):
                        bot = snap
                        break
                if bot:
                    break
        if not bot:
            return 404, {"error": f"Bot 库中不存在 {bot_id}。"}
        reason = str(data.get("reason") or "手动邀请进入任务大圆桌协作").strip()[:200]
        now = utc_now()
        member_id = f"dyn:{bot['bot_id']}:{uuid.uuid4().hex[:6]}"
        with self.store.write():
            existing = self.store._conn.execute(
                "SELECT * FROM v2_roundtable_members WHERE team_id=? AND work_id=? AND bot_id=?",
                (self.team_id, wid, bot["bot_id"]),
            ).fetchone()
            if existing:
                members = self._roundtable_members(work)
                member = next(m for m in members if m["member_id"] == existing["member_id"])
                receipt = f"receipt_{digest_json([self.team_id, wid, bot['bot_id'], existing['version']])[:16]}"
                return 200, {"ok": True, "duplicate": True, "receiptId": receipt, "requestId": data.get("requestId"), "runId": wid, "member": member}
            self.store._conn.execute(
                "INSERT INTO v2_roundtable_members VALUES (?,?,?,?,?,?,?,?)",
                (self.team_id, wid, member_id, bot["bot_id"], int(bot["version"]), "dynamic", self.actor, now),
            )
            ev_payload = {
                "title": f"动态邀请 {bot['name']} 加入大圆桌",
                "summary": f"{bot['bot_id']} v{bot['version']} · {reason}（不修改冻结模板依赖边）",
                "botId": bot["bot_id"], "botName": bot["name"], "version": bot["version"],
                "source": "dynamic", "reason": reason, "execution_mode": bot["execution_mode"], "status": "ok",
            }
            self.store._conn.execute(
                "INSERT INTO v2_run_events(team_id, work_id, event_type, bot_id, invocation_id, payload_json, created_at) VALUES (?,?,?,?,?,?,?)",
                (self.team_id, wid, "roundtable_invite", bot["bot_id"], member_id, canonical_json(ev_payload), now),
            )
        members = self._roundtable_members(work)
        member = next((m for m in members if m["member_id"] == member_id), members[-1])
        receipt = f"receipt_{digest_json([self.team_id, wid, bot['bot_id'], bot['version'], member_id])[:16]}"
        return 201, {"ok": True, "duplicate": False, "receiptId": receipt, "requestId": data.get("requestId"), "runId": wid, "member": member, "members": members}

    def _build_artifacts(self, work: dict[str, Any]) -> list[tuple[dict[str, Any], str, str]]:
        wid = work["work_id"]
        spec = work.get("contract") or (work.get("draft") or {}).get("preview") or {}
        profile = spec.get("execution_profile_id", "")
        items: list[tuple[dict[str, Any], str, str]] = []

        # 1. summary.json
        summary_obj = (
            local_run.summary_artifact(work, self.executor.active)
            if local_run.is_work(work)
            else workflow.artifact(work)
            if work.get("contract")
            else {"schema": "fow.draft.v1", "work": wid, "status": work["status"], "preview": spec}
        )
        summary_text = json.dumps(summary_obj, ensure_ascii=False, indent=2)
        items.append(
            (
                {
                    "artifact_id": "summary-json",
                    "name": "summary.json",
                    "type": "json",
                    "bot_id": "compare",
                    "bot_version": 1,
                    "size_bytes": len(summary_text.encode("utf-8")),
                    "created_at": work["updated_at"],
                    "summary": "结构化运行结果与门禁验收摘要",
                    "previewable": True,
                },
                summary_text,
                "application/json",
            )
        )

        # 2. contract.json
        contract_text = json.dumps(spec, ensure_ascii=False, indent=2)
        items.append(
            (
                {
                    "artifact_id": "contract-json",
                    "name": "contract.json",
                    "type": "json",
                    "bot_id": "contract",
                    "bot_version": 1,
                    "size_bytes": len(contract_text.encode("utf-8")),
                    "created_at": work["created_at"],
                    "summary": "任务冻结/草稿合同快照",
                    "previewable": True,
                },
                contract_text,
                "application/json",
            )
        )

        # 3. run.log
        log_lines = [
            f"[{work['created_at']}] RUN {wid} · {work['title']} ({work['status']})",
            f"Owner: {work.get('created_by') or 'local-user'}",
            f"Objective: {work['objective']}",
        ]
        if local_run.is_work(work):
            wl = spec.get("workload") or {}
            ag = wl.get("agent") or {}
            log_lines.append(
                f"Repository: {wl.get('repo', '—')} | Branch: {wl.get('branch', '—')} @ {(spec.get('base_revision') or '')[:12]}"
            )
            log_lines.append(
                f"Workflow: {(wl.get('workflow') or {}).get('id', '—')} | Agent: {ag.get('label', ag.get('id', '—'))} ({ag.get('model') or 'unconfigured'})"
            )
            log_lines.append(f"Acceptance Criteria: {wl.get('acceptanceCriteria', '—')}")
            blk = local_run.blocked_info(work)
            if blk:
                log_lines.append(
                    f"[BLOCKED] code={blk.get('code')} phase={blk.get('phase')} reason={blk.get('reason')} detail={blk.get('detail')}"
                )
        for ev_item in work.get("evidence") or []:
            log_lines.append(
                f"[{ev_item.get('created_at', '')}] {ev_item['kind'].upper()} {json.dumps(ev_item.get('payload'), ensure_ascii=False)[:320]}"
            )
        for call in work.get("calls") or []:
            log_lines.append(
                f"[CALL] bot={call.get('stage')} node={call.get('node')} actor={call.get('actor')} ok={call.get('ok')}"
            )
        log_text = "\n".join(log_lines) + "\n"
        items.append(
            (
                {
                    "artifact_id": "run-log",
                    "name": "run.log",
                    "type": "log",
                    "bot_id": "candidate",
                    "bot_version": 1,
                    "size_bytes": len(log_text.encode("utf-8")),
                    "created_at": work["updated_at"],
                    "summary": f"全链路执行日志（{len(log_lines)} 行）",
                    "previewable": True,
                },
                log_text,
                "text/plain",
            )
        )

        # 3b. Local run real agent output artifact
        if local_run.is_work(work):
            agent_md = local_run.agent_output_text(work)
            if agent_md:
                items.append(
                    (
                        {
                            "artifact_id": "agent-output-md",
                            "name": "agent-output.md",
                            "type": "report",
                            "bot_id": "agent_exec",
                            "bot_version": 1,
                            "size_bytes": len(agent_md.encode("utf-8")),
                            "created_at": work["updated_at"],
                            "summary": "真实 Agent 执行输出与验收对照摘要",
                            "previewable": True,
                        },
                        agent_md,
                        "text/markdown",
                    )
                )

        # 4. Flex-specific YAML diff & XPlane roofline bundle
        if profile == PROFILE:
            best_heads = None
            pairs = []
            for t in work.get("trials") or []:
                pair = (t.get("result") or {}).get("pair")
                if pair:
                    pairs.append(pair)
            if work.get("candidates"):
                best_heads = (work["candidates"][-1].get("payload") or {}).get("config", {}).get("heads")
            branch_exp = next(
                (e["payload"] for e in reversed(work.get("evidence") or []) if e["kind"] == "branch_export"),
                None,
            )
            diff_text = (
                f"--- a/flex_attention.yaml ({spec.get('workload', {}).get('baseBranch', 'perf/flex')})\n"
                f"+++ b/flex_attention.yaml ({spec.get('workload', {}).get('branch', 'fow/exp')})\n"
                f"@@ -1,4 +1,4 @@\n"
                f" workload: packed16_b1_h96_s8192_d128_bf16\n"
                f"-heads_group: 16\n"
                f"+heads_group: {best_heads if best_heads is not None else 16}\n"
                f" block_size: 512x512\n"
            )
            if branch_exp and branch_exp.get("path"):
                diff_text += f"# Exported path: {branch_exp['path']}\n"
            items.append(
                (
                    {
                        "artifact_id": "flex-yaml-diff",
                        "name": "flex_attention.yaml.diff",
                        "type": "diff",
                        "bot_id": "archive" if branch_exp else "initial",
                        "bot_version": 2,
                        "size_bytes": len(diff_text.encode("utf-8")),
                        "created_at": work["updated_at"],
                        "summary": f"Flex Attention 头分组配置差异（16 → {best_heads if best_heads is not None else '待定'} 头）",
                        "previewable": True,
                    },
                    diff_text,
                    "text/x-diff",
                )
            )
            if pairs:
                xp_text = json.dumps(pairs[-1], ensure_ascii=False, indent=2)
                items.append(
                    (
                        {
                            "artifact_id": "xplane-roofline",
                            "name": "xplane-roofline.json",
                            "type": "xplane",
                            "bot_id": "compare",
                            "bot_version": 2,
                            "size_bytes": len(xp_text.encode("utf-8")),
                            "created_at": work["updated_at"],
                            "summary": "16 组分段 TPU XPlane 主核耗时与 HBM/MXU Roofline 剖析",
                            "previewable": True,
                        },
                        xp_text,
                        "application/json",
                    )
                )

        # 5. Regression JUnit summary for LLOScope / JAX
        reg_ev = next(
            (e["payload"] for e in reversed(work.get("evidence") or []) if e["kind"] in ("regression_check", "regression")),
            None,
        )
        if reg_ev:
            cases = reg_ev.get("cases") or []
            reg_lines = [
                f"Suite: {(spec.get('workload') or {}).get('suite', 'regression')}",
                f"Passed: {reg_ev.get('success', 0)} / {reg_ev.get('total', len(cases))}",
                "---",
                *[f"[{c.get('state', 'unknown')}] {c.get('name', '')} {c.get('reason', '')}".strip() for c in cases[:200]],
            ]
            reg_text = "\n".join(reg_lines) + "\n"
            items.append(
                (
                    {
                        "artifact_id": "regression-junit",
                        "name": "regression-junit.txt",
                        "type": "report",
                        "bot_id": "compare",
                        "bot_version": 1,
                        "size_bytes": len(reg_text.encode("utf-8")),
                        "created_at": work["updated_at"],
                        "summary": f"回归用例明细（{reg_ev.get('success', 0)}/{reg_ev.get('total', len(cases))} 通过）",
                        "previewable": True,
                    },
                    reg_text,
                    "text/plain",
                )
            )

        return items

    def _run_artifacts(self, wid: str) -> tuple[int, dict[str, Any]]:
        with self.store.read():
            try:
                work = self.store.get_work(wid)
            except StoreError:
                return 404, {"error": "not found"}
            if work["team_id"] != self.team_id:
                return 404, {"error": "not found"}
        if proton.is_work(work):
            return 200, {"runId": wid, "artifacts": proton.artifacts(work)}
        built = self._build_artifacts(work)
        return 200, {"runId": wid, "artifacts": [meta for meta, _, _ in built]}

    def _run_artifact_detail(self, wid: str, artifact_id: str) -> tuple[int, dict[str, Any]]:
        with self.store.read():
            try:
                work = self.store.get_work(wid)
            except StoreError:
                return 404, {"error": "not found"}
            if work["team_id"] != self.team_id:
                return 404, {"error": "not found"}
        if proton.is_work(work):
            return proton.artifact_detail(self.store, work, artifact_id)
        for meta, content, ctype in self._build_artifacts(work):
            if meta["artifact_id"] == artifact_id:
                return 200, {"runId": wid, "artifact": meta, "content": content, "contentType": ctype}
        return 404, {"error": "artifact not found"}

    def _compare_runs(self) -> dict[str, Any]:
        with self.store.read():
            works = self.store.list_works(self.team_id)

        groups_map: dict[tuple[str, str, str, str], dict[str, Any]] = {}
        flat_runs: list[dict[str, Any]] = []

        for work in works:
            spec = work.get("contract") or (work.get("draft") or {}).get("preview") or {}
            profile = spec.get("execution_profile_id") or "unknown"
            wl = spec.get("workload") or {}

            if profile == proton.PROFILE:
                kernel, shape, dtype, hardware = "ProtonSamples", f"{wl['total']} 例", "N/A", "CPU"
            elif profile == local_run.PROFILE:
                kernel = f"本地仓库 · {wl.get('repoName') or 'Local Repo'}"
                shape = str(wl.get("branch") or "—")
                dtype = str((wl.get("workflow") or {}).get("name") or "本地工作流")
                hardware = "本机"
            elif profile == PROFILE:
                kernel = "Flex Attention (Packed16)"
                shape = "B1 · H96 · S8192 · D128"
                dtype = "BF16"
                hardware = "TPU v6e-1"
            elif profile == cpu.PROFILE:
                kernel = "Attention + Projection" if wl.get("parent") else "Attention (CPU)"
                shape = " × ".join(str(x) for x in (wl.get("shape") or [])) or "default"
                dtype = str(wl.get("dtype") or "float32")
                hardware = "CPU (NumPy)"
            elif profile == self.runtime.harness.profile_id:
                kernel = "Pallas Attention (Sim)"
                shape = " × ".join(str(x) for x in (wl.get("shape") or [])) or "default"
                dtype = str(wl.get("dtype") or "BF16")
                hardware = "Pallas 模拟器"
            elif profile == regression.FRAMEWORK:
                kernel = "JAX 接口兼容"
                shape = f"{len(wl.get('tests') or [])} 模块"
                dtype = "N/A"
                hardware = "CPU (离线)"
            elif profile == regression.PROFILE:
                kernel = "LLOScope 回归"
                shape = f"{len(wl.get('tests') or [])} 模块"
                dtype = "N/A"
                hardware = "CPU (离线)"
            else:
                kernel = profile
                shape = "未声明"
                dtype = "未声明"
                hardware = "本机"

            e2e_time_ms: float | None = None
            kernel_time_ms: float | None = None
            roofline_pct: float | None = None
            baseline_ratio: float | None = None
            opt_summary = ""

            if profile == local_run.PROFILE:
                blk = local_run.blocked_info(work)
                agent_ev = next(
                    (e["payload"] for e in reversed(work.get("evidence") or []) if e["kind"] == "agent_output"),
                    None,
                )
                if agent_ev and isinstance(agent_ev.get("elapsedMs"), (int, float)):
                    e2e_time_ms = float(agent_ev["elapsedMs"])
                opt_summary = (
                    f"已阻塞：{blk['reason']}"
                    if blk and work["status"] == "blocked"
                    else f"{local_run.phase_label(work, self.executor.active)} · {(agent_ev or {}).get('summary') or (wl.get('agent') or {}).get('label', '本机')}"
                )
            elif profile == proton.PROFILE:
                result = proton.output(work)
                opt_summary = "等待 CPU 验证"
                if result:
                    summary = result["summary"]
                    e2e_time_ms = summary["elapsedMs"]
                    opt_summary = f"CPU 验证：{summary['counts']['passed']}/{summary['total']} 通过"
            elif profile == PROFILE:
                checks = [e["payload"] for e in work.get("evidence") or [] if e["kind"] == "verification" and e["payload"].get("pair")]
                pairs = [
                    (t.get("result") or {}).get("pair")
                    for t in work.get("trials") or []
                    if (t.get("result") or {}).get("pair")
                ]
                best_pair = checks[-1]["pair"] if checks else (
                    min(pairs, key=lambda p: p["trial"]["kernelMs"]) if pairs else None
                )
                if best_pair:
                    t_m = best_pair["trial"]
                    e2e_time_ms = t_m.get("hostMs")
                    kernel_time_ms = t_m.get("kernelMs")
                    roofline_pct = t_m.get("roofPct")
                    baseline_ratio = t_m.get("speedup")
                    heads_list = [
                        (c.get("payload") or {}).get("config", {}).get("heads")
                        for c in work.get("candidates") or []
                        if (c.get("payload") or {}).get("config", {}).get("heads") is not None
                    ]
                    opt_summary = (
                        f"固定 512×512 分块探索头分组 {heads_list or ['16']}；"
                        f"主核加速 {baseline_ratio:.3f}×，Roofline 达成 {roofline_pct:.2f}%。"
                    )
                else:
                    opt_summary = "等待 TPU XPlane 实测数据（未零填充缺失指标）。"
            elif profile in (cpu.PROFILE, self.runtime.harness.profile_id):
                base_ev = next((e["payload"] for e in work.get("evidence") or [] if e["kind"] == "baseline"), None)
                base_ms = base_ev.get("latencyMs") if isinstance(base_ev, dict) else None
                measured = [
                    t
                    for t in work.get("trials") or []
                    if t.get("status") == "measured"
                    and isinstance(((t.get("result") or {}).get("metrics") or {}).get("latencyMs"), (int, float))
                ]
                if measured:
                    best_t = min(measured, key=lambda t: t["result"]["metrics"]["latencyMs"])
                    best_ms = best_t["result"]["metrics"]["latencyMs"]
                    e2e_time_ms = best_ms
                    kernel_time_ms = best_ms
                    if isinstance(base_ms, (int, float)) and best_ms > 0:
                        baseline_ratio = round(base_ms / best_ms, 5)
                    cand = next(
                        (c for c in work.get("candidates") or [] if c["candidate_id"] == best_t["candidate_id"]),
                        None,
                    )
                    cfg = (cand.get("payload") or {}).get("config", {}) if cand else {}
                    cfg_str = ", ".join(f"{k}={v}" for k, v in cfg.items())
                    opt_summary = (
                        f"历经 {len(work.get('trials') or [])} 次试验，最优配置 {cfg_str or '默认'}，"
                        + (f"相较基线加速 {baseline_ratio:.3f}×。" if baseline_ratio else "已完成初测。")
                    )
                else:
                    opt_summary = "尚未产生有效候选实测记录。"
            else:
                reg_ev = next(
                    (e["payload"] for e in reversed(work.get("evidence") or []) if e["kind"] in ("regression_check", "regression")),
                    None,
                )
                if reg_ev:
                    e2e_time_ms = reg_ev.get("elapsedMs")
                    opt_summary = f"回归断言 {reg_ev.get('success', 0)}/{reg_ev.get('total', 0)} 通过" + (
                        "，复跑清单一致。" if reg_ev.get("sameCases") else "。"
                    )
                else:
                    opt_summary = "等待执行离线回归验证。"

            run_entry = {
                "work_id": work["work_id"],
                "title": work["title"],
                "profile": profile,
                "status": work["status"],
                "kernel": kernel,
                "shape": shape,
                "dtype": dtype,
                "hardware": hardware,
                "e2e_time_ms": e2e_time_ms,
                "kernel_time_ms": kernel_time_ms,
                "roofline_pct": roofline_pct,
                "baseline_ratio": baseline_ratio,
                "optimization_summary": opt_summary,
                "trials_used": len(work.get("trials") or []),
                "max_trials": work.get("max_trials"),
                "updated_at": work["updated_at"],
            }
            flat_runs.append(run_entry)
            gkey = (kernel, shape, dtype, hardware)
            if gkey not in groups_map:
                groups_map[gkey] = {
                    "group_key": f"{kernel} | {shape} | {dtype} | {hardware}",
                    "kernel": kernel,
                    "shape": shape,
                    "dtype": dtype,
                    "hardware": hardware,
                    "runs": [],
                }
            groups_map[gkey]["runs"].append(run_entry)

        return {
            "groups": list(groups_map.values()),
            "runs": flat_runs,
            "total": len(flat_runs),
        }


def make_handler(
    api: FowApi, static_root: str | Path | None = None, *, dev_api: FowApi | None = None
) -> type[BaseHTTPRequestHandler]:
    root = Path(static_root) if static_root else None

    class Handler(BaseHTTPRequestHandler):
        server_version = f"FOW/{APP_VERSION}"

        def log_message(self, format: str, *args: Any) -> None:
            return

        def _json(self, status: int, payload: dict[str, Any]) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _read_body(self) -> dict[str, Any] | None:
            length = int(self.headers.get("Content-Length", "0"))
            if length < 0 or length > 65536:
                raise ValueError("invalid request length")
            if not length:
                return None
            data = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(data, dict):
                raise ValueError("request body must be a JSON object")
            return data

        def _dispatch(self, method, body):
            auth = self.headers.get("Authorization", "")
            token = auth[7:] if auth.startswith("Bearer ") else None
            if dev_api and self.path.startswith("/api/dev/"):
                path = "/api/v2/" + self.path.removeprefix("/api/dev/")
                return dev_api.dispatch(method, path, body, token=token)
            if hasattr(api, "dev_sessions"):
                status, payload = api.dispatch(method, self.path, body, token=token)
            else:
                status, payload = api.dispatch(method, self.path, body)
            if dev_api and method == "GET" and self.path == "/api/v2/server/session":
                payload = dict(payload, devAvailable=True)
            return status, payload

        def do_GET(self) -> None:  # noqa: N802
            if self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}":
                self._json(403, {"error": "local requests only"})
                return
            parsed = urlparse(self.path)
            if parsed.path.startswith("/api/"):
                status, payload = self._dispatch("GET", None)
                self._json(status, payload)
                return
            if root:
                requested = "index.html" if parsed.path in {"", "/"} else parsed.path.lstrip("/")
                target = (root / requested).resolve()
                mark = Path(__file__).resolve().parents[1] / "web" / "icon.svg"
                if requested == "icon.svg" and mark.is_file():
                    target = mark
                if root.resolve() in target.parents or target == mark:
                    if target.is_file():
                        content_type = (
                            "text/html; charset=utf-8"
                            if target.suffix == ".html"
                            else "text/css; charset=utf-8"
                            if target.suffix == ".css"
                            else "image/svg+xml"
                            if target.suffix == ".svg"
                            else "application/javascript; charset=utf-8"
                        )
                        raw = target.read_bytes()
                        self.send_response(200)
                        self.send_header("Content-Type", content_type)
                        self.send_header("Content-Length", str(len(raw)))
                        self.end_headers()
                        self.wfile.write(raw)
                        return
            self._json(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            host = f"127.0.0.1:{self.server.server_port}"
            if self.headers.get("Host") != host or self.headers.get("Origin") not in (
                None,
                f"http://{host}",
            ):
                self._json(403, {"error": "local requests only"})
                return
            if self.headers.get_content_type() != "application/json":
                self._json(415, {"error": "expected application/json"})
                return
            try:
                status, payload = self._dispatch("POST", self._read_body())
            except ValueError as exc:
                status, payload = 400, {"error": str(exc)}
            self._json(status, payload)

    return Handler


def _attach_memory_refresh_lifecycle(
    server: ThreadingHTTPServer,
    api: Any,
    dev_api: FowApi | None,
    *,
    remote: Any,
    interval_seconds: float,
    clock: Callable[[], datetime] | None,
    runtime: LocalMemoryRefreshRuntime | None,
) -> None:
    """Wire local memory-refresh background tick start/stop into ``serve()`` lifecycle.

    Strictly attaches only to local ``FowApi`` instances (never to ``DesktopTeam``
    when connected to a Hub) so team bots are never double-scheduled locally.
    """
    managed_runtimes: list[LocalMemoryRefreshRuntime] = []
    is_desktop_runtime = False

    if not remote:
        from ..runtime_config import DesktopRuntime

        if isinstance(api, DesktopRuntime):
            is_desktop_runtime = True

            def make_local_refresh(local_api):
                local_rt = (
                    runtime
                    if runtime is not None and not managed_runtimes
                    else create_local_memory_refresh_runtime(
                        local_api.store.path,
                        scope=local_api.team_id,
                        clock=clock,
                        interval_seconds=interval_seconds,
                        connection=local_api.store._conn if local_api.store.path == ":memory:" else None,
                        lock=local_api.store._lock if local_api.store.path == ":memory:" else None,
                    )
                )
                local_api.memory_refresh_runtime = local_rt
                local_rt.start()
                managed_runtimes.append(local_rt)
                return local_rt

            api.set_refresh_factory(make_local_refresh)
            server.memory_refresh_runtime = api.local_refresh
        else:
            server.memory_refresh_runtime = None

    local_api = api
    if not remote and isinstance(api, DesktopRuntime):
        local_api = None
    if not remote and isinstance(local_api, FowApi):
        local_rt = runtime or create_local_memory_refresh_runtime(
            local_api.store.path,
            scope=local_api.team_id,
            clock=clock,
            interval_seconds=interval_seconds,
            connection=local_api.store._conn if local_api.store.path == ":memory:" else None,
            lock=local_api.store._lock if local_api.store.path == ":memory:" else None,
        )
        local_api.memory_refresh_runtime = local_rt
        local_rt.start()
        managed_runtimes.append(local_rt)
        server.memory_refresh_runtime = local_rt
    elif not is_desktop_runtime:
        server.memory_refresh_runtime = None

    if dev_api is not None:
        dev_rt = create_local_memory_refresh_runtime(
            dev_api.store.path,
            scope=dev_api.team_id,
            clock=clock,
            interval_seconds=interval_seconds,
            connection=dev_api.store._conn if dev_api.store.path == ":memory:" else None,
            lock=dev_api.store._lock if dev_api.store.path == ":memory:" else None,
        )
        dev_api.memory_refresh_runtime = dev_rt
        dev_rt.start()
        managed_runtimes.append(dev_rt)
        server.dev_memory_refresh_runtime = dev_rt
    else:
        server.dev_memory_refresh_runtime = None

    def stop_memory_refresh(timeout: float | None = None) -> bool:
        for rt in managed_runtimes:
            rt.request_stop()
        all_stopped = True
        for rt in managed_runtimes:
            if not rt.stop(timeout=timeout):
                all_stopped = False
        return all_stopped

    server.stop_memory_refresh = stop_memory_refresh

    orig_shutdown = server.shutdown
    orig_server_close = server.server_close

    def _shutdown_with_refresh() -> None:
        for rt in managed_runtimes:
            rt.request_stop()
        try:
            orig_shutdown()
        finally:
            stop_memory_refresh(timeout=None)

    def _close_with_refresh() -> None:
        try:
            stop_memory_refresh(timeout=None)
        finally:
            orig_server_close()

    server.shutdown = _shutdown_with_refresh  # type: ignore[method-assign]
    server.server_close = _close_with_refresh  # type: ignore[method-assign]


class _LocalHTTPServer(ThreadingHTTPServer):
    request_queue_size = 64


def serve(
    store: FowStore,
    host: str = "127.0.0.1",
    port: int = 4174,
    static_root: str | Path | None = None,
    *,
    model=None,
    remote=None,
    dev_store=None,
    memory_refresh_interval_seconds: float = DEFAULT_TICK_INTERVAL_SECONDS,
    memory_refresh_clock: Callable[[], datetime] | None = None,
    memory_refresh_runtime: LocalMemoryRefreshRuntime | None = None,
    client_config=None,
    config_path=None,
    dev_sessions=None,
) -> ThreadingHTTPServer:
    if host != "127.0.0.1":
        raise ValueError("local experiments require 127.0.0.1")
    if client_config is not None:
        from ..runtime_config import DesktopRuntime

        api = DesktopRuntime(
            store,
            client_config,
            lambda db, actor: FowApi(db, model=model, actor=actor),
            config_file=config_path,
            dev_sessions=dev_sessions,
        )
    elif remote:
        from ..remote import DesktopTeam

        api = DesktopTeam(store, remote, lambda db, actor: FowApi(db, model=model, actor=actor))
    else:
        api = FowApi(store, model=model)
    dev_api = FowApi(dev_store, model=model) if dev_store else None
    server = _LocalHTTPServer((host, port), make_handler(api, static_root, dev_api=dev_api))
    server.dev_api = dev_api
    server.executor = api if client_config is not None or remote else api.executor
    server.api = api
    _attach_memory_refresh_lifecycle(
        server,
        api,
        dev_api,
        remote=remote,
        interval_seconds=memory_refresh_interval_seconds,
        clock=memory_refresh_clock,
        runtime=memory_refresh_runtime,
    )
    return server
