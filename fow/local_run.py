"""Local repository reference Run workflow: contract -> preflight -> real agent -> verify -> result."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from time import monotonic
from typing import Any
from uuid import uuid4

from .domain import (
    RepositoryBinding,
    WorkContract,
    WorkStatus,
    canonical_json,
    digest_json,
    utc_now,
)
from .store import StoreError

PROFILE = "local-agent-run-v1"
FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)

WORKFLOW_SPECS: dict[str, dict[str, Any]] = {
    "local-agent-verify": {
        "id": "local-agent-verify",
        "name": "本地仓库执行与验收",
        "description": "检查本地仓库与分支、调用真实 Agent 生成方案与检查结论，核对验收标准后人工确认归档。",
        "stages": [
            ("contract", "合同确认", "冻结本地仓库、分支、真实 Agent、工作流与验收标准", [], "code_only", "before_start"),
            ("preflight", "仓库与 Agent 预检", "核对本地 Git 仓库、分支提交及真实 Agent 连通/凭据", ["contract"], "code_only", "none"),
            ("agent_exec", "真实 Agent 执行", "向已选真实 Agent 提交冻结上下文并记录真实响应与用量", ["preflight"], "agent", "none"),
            ("verify", "验收标准核对", "校验预检证据、真实 Agent 产出及验收标准清单", ["agent_exec"], "code_only", "none"),
            ("result", "结果确认与归档", "人工审阅日志与产物并确认结果归档", ["verify"], "code_only", "after_finish"),
        ],
    },
    "local-repo-audit": {
        "id": "local-repo-audit",
        "name": "本地仓库只读诊断",
        "description": "核对仓库与分支快照后调用真实 Agent 输出诊断报告，并生成结构化日志与产物。",
        "stages": [
            ("contract", "合同确认", "冻结本地仓库、分支、真实 Agent 与验收标准", [], "code_only", "before_start"),
            ("preflight", "仓库与 Agent 预检", "核对本地 Git 仓库、分支提交及真实 Agent 可用性", ["contract"], "code_only", "none"),
            ("agent_exec", "真实 Agent 诊断", "调用真实 Agent 对目标分支与问题生成诊断报告", ["preflight"], "agent", "none"),
            ("result", "诊断报告归档", "人工确认诊断报告并归档产物", ["agent_exec"], "code_only", "after_finish"),
        ],
    },
}

DEFAULT_WORKFLOW = "local-agent-verify"


def is_work(work: dict[str, Any] | None) -> bool:
    if not work:
        return False
    spec = work.get("contract") or (work.get("draft") or {}).get("preview") or {}
    return spec.get("execution_profile_id") == PROFILE


def _run_git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
        creationflags=FLAGS,
    )


def inspect_repo(raw_path: str | Path) -> dict[str, Any]:
    """Read-only inspection of a local Git repository and its local branches."""
    text = str(raw_path or "").strip()
    if not text:
        return {"path": "", "valid": False, "error": "请选择或输入本地 Git 仓库路径。", "branches": {}}
    candidate = Path(text).expanduser()
    try:
        resolved = candidate.resolve()
    except OSError as exc:
        return {"path": text, "valid": False, "error": f"无效路径：{exc}", "branches": {}}
    if not resolved.exists() or not resolved.is_dir():
        return {"path": str(resolved), "valid": False, "error": f"仓库目录不存在：{resolved}", "branches": {}}

    try:
        top = _run_git(resolved, "rev-parse", "--show-toplevel")
    except (OSError, subprocess.SubprocessError) as exc:
        return {"path": str(resolved), "valid": False, "error": f"无法执行 Git 检查：{exc}", "branches": {}}
    if top.returncode != 0 or not top.stdout.strip():
        return {
            "path": str(resolved),
            "valid": False,
            "error": "所选目录不是有效的 Git 仓库（缺少 .git 元数据）。",
            "branches": {},
        }
    repo_root = Path(top.stdout.strip()).resolve()

    head_proc = _run_git(repo_root, "rev-parse", "--verify", "HEAD^{commit}")
    if head_proc.returncode != 0 or not head_proc.stdout.strip():
        return {
            "path": str(repo_root),
            "name": repo_root.name,
            "valid": False,
            "error": "该 Git 仓库尚未产生有效提交（HEAD 无 commit）。",
            "branches": {},
        }
    head = head_proc.stdout.strip()

    refs_proc = _run_git(
        repo_root, "for-each-ref", "--format=%(refname:short) %(objectname)", "refs/heads/"
    )
    branches: dict[str, str] = {}
    if refs_proc.returncode == 0:
        for line in refs_proc.stdout.splitlines():
            if " " in line:
                name, sha = line.split(" ", 1)
                if name.strip() and sha.strip():
                    branches[name.strip()] = sha.strip()
    if not branches:
        return {
            "path": str(repo_root),
            "name": repo_root.name,
            "valid": False,
            "head": head,
            "error": "未检测到本地分支（refs/heads/ 为空）。",
            "branches": {},
        }

    cur_proc = _run_git(repo_root, "branch", "--show-current")
    current_branch = cur_proc.stdout.strip() if cur_proc.returncode == 0 else ""
    if current_branch not in branches:
        current_branch = next(iter(branches))

    status_proc = _run_git(repo_root, "status", "--porcelain")
    changed_lines = [line for line in status_proc.stdout.splitlines() if line.strip()] if status_proc.returncode == 0 else []

    return {
        "path": str(repo_root),
        "name": repo_root.name,
        "valid": True,
        "head": head,
        "currentBranch": current_branch,
        "branches": branches,
        "dirty": bool(changed_lines),
        "changedFiles": len(changed_lines),
    }


def discover_repositories(store, team_id: str, extra_path: str | None = None) -> dict[str, Any]:
    """Discover valid local Git repositories and optionally inspect an explicit path."""
    candidates: list[Path] = []
    if extra_path and extra_path.strip():
        candidates.append(Path(extra_path.strip()))
    env_repo = os.getenv("FOW_LOCAL_REPO", "").strip()
    if env_repo:
        candidates.append(Path(env_repo))
    try:
        candidates.append(Path.cwd())
    except OSError:
        pass
    try:
        with store.read():
            rows = store._conn.execute(
                "SELECT DISTINCT root FROM repository_bindings WHERE team_id=? AND execution_profile_id=?",
                (team_id, PROFILE),
            ).fetchall()
            for row in rows:
                if row["root"]:
                    candidates.append(Path(row["root"]))
    except Exception:
        pass

    seen: set[str] = set()
    repos: list[dict[str, Any]] = []
    for cand in candidates:
        info = inspect_repo(cand)
        if info.get("valid"):
            key = os.path.normcase(info["path"])
            if key not in seen:
                seen.add(key)
                repos.append(info)

    inspected = inspect_repo(extra_path) if extra_path is not None and extra_path.strip() else None
    return {
        "repositories": repos,
        "inspected": inspected,
        "workflows": list_workflows(store, team_id),
    }


def graph(workflow_id: str = DEFAULT_WORKFLOW, custom_entry: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return a UI/DAG-compatible graph object for a local run workflow."""
    if custom_entry and isinstance(custom_entry.get("graph"), dict):
        return dict(custom_entry["graph"])
    wf = WORKFLOW_SPECS.get(workflow_id) or WORKFLOW_SPECS[DEFAULT_WORKFLOW]
    from .workflow import attach_bot_contracts, node

    stages = []
    raw_stages = wf["stages"]
    ids = [item[0] for item in raw_stages]
    for key, name, rule, parents, exec_mode, gate_mode in raw_stages:
        child = node(
            key,
            name,
            rule,
            f"fow.local_run:{key}",
            1,
            execution_mode=exec_mode,
            agent="real-agent" if exec_mode == "agent" else None,
            code_entrypoint=None if exec_mode == "agent" else f"fow.local_run:{key}",
        )
        child["ref"] = f"{key}@1"
        child["skills"] = [dict(filename=child["filename"], version=1, text=rule)]
        stages.append(
            dict(
                id=key,
                name=name,
                gate=rule,
                requires=list(parents),
                version=1,
                versions=[1],
                execution_mode=exec_mode,
                gateMode=gate_mode,
                code_entrypoint=None if exec_mode == "agent" else f"fow.local_run:{key}",
                children=[child],
                selected=None,
                attachedNode=None,
            )
        )
    return attach_bot_contracts(
        dict(
            version=1,
            workflowId=wf["id"],
            name=wf["name"],
            stages=stages,
            nodes=[(k, n, r) for k, n, r, _, _, _ in raw_stages],
            edges=[[ids.index(a), i] for i, s in enumerate(stages) for a in s["requires"]],
            artifact="local.run.v1",
        )
    )


def list_workflows(store=None, team_id: str = "default") -> list[dict[str, Any]]:
    items = [
        {
            "id": wf["id"],
            "name": wf["name"],
            "description": wf["description"],
            "stageCount": len(wf["stages"]),
            "source": "builtin",
        }
        for wf in WORKFLOW_SPECS.values()
    ]
    if store is not None:
        try:
            with store.read():
                rows = store._conn.execute(
                    "SELECT profile, version, content FROM compositions WHERE team_id=? ORDER BY version DESC",
                    (team_id,),
                ).fetchall()
            for row in rows:
                import json

                entry = json.loads(row["content"])
                if not entry.get("structured"):
                    continue
                wf_id = f"custom:{row['profile']}:v{row['version']}"
                items.append(
                    {
                        "id": wf_id,
                        "name": entry.get("label") or entry.get("graph", {}).get("name") or wf_id,
                        "description": entry.get("note") or "团队自定义结构化 Bot 工作流",
                        "stageCount": len(entry.get("graph", {}).get("stages") or []),
                        "source": "custom",
                    }
                )
        except Exception:
            pass
    return items


def _resolve_custom_workflow(store, team_id: str, workflow_id: str) -> dict[str, Any] | None:
    if not workflow_id.startswith("custom:"):
        return None
    parts = workflow_id.split(":")
    if len(parts) != 3 or not parts[2].startswith("v"):
        return None
    profile_name = parts[1]
    try:
        ver = int(parts[2][1:])
    except ValueError:
        return None
    import json

    with store.read():
        row = store._conn.execute(
            "SELECT content FROM compositions WHERE team_id=? AND profile=? AND version=?",
            (team_id, profile_name, ver),
        ).fetchone()
    return json.loads(row["content"]) if row else None


def blocked_info(work: dict[str, Any]) -> dict[str, Any] | None:
    """Return concrete blocked reason if the work is blocked or failed with a blocker."""
    if not work:
        return None
    status = work.get("status")
    evidence = work.get("evidence") or []
    if status == WorkStatus.BLOCKED.value:
        latest = next((e["payload"] for e in reversed(evidence) if e["kind"] == "blocked"), None)
        if isinstance(latest, dict):
            return dict(latest)
        return {
            "code": "blocked_unknown",
            "phase": "unknown",
            "reason": "运行已阻塞，请查看执行日志。",
            "detail": "",
            "remediation": "请检查仓库、分支或本机 Agent 配置后恢复运行。",
        }
    latest_interrupted = next(
        (e["payload"] for e in reversed(evidence) if e["kind"] == "interrupted"), None
    )
    if latest_interrupted and status not in {
        WorkStatus.ARCHIVED.value,
        WorkStatus.EXPORTED.value,
        WorkStatus.CANCELLED.value,
    }:
        return {
            "code": "step_interrupted",
            "phase": status,
            "reason": str(latest_interrupted.get("reason") or "执行中断"),
            "detail": f"version={latest_interrupted.get('version')}",
            "remediation": "排查中断原因后可从上一个检查点恢复运行。",
        }
    return None


def phase_label(work: dict[str, Any], running_id: str | None = None) -> str:
    status = work.get("status")
    if status == WorkStatus.DRAFT.value:
        return "待审合同"
    if status == WorkStatus.PAUSED.value:
        return "已暂停"
    if status == WorkStatus.BLOCKED.value:
        return "已阻塞"
    if status == WorkStatus.CANCELLED.value:
        return "已取消"
    if status == WorkStatus.WAITING_APPROVAL.value:
        return "待人工验收"
    if status == WorkStatus.ARCHIVED.value:
        return "已完成 · 已归档"
    if status == WorkStatus.NO_WINNER.value:
        return "未通过验收"
    if running_id == work.get("work_id"):
        if status == WorkStatus.CONTRACT_FROZEN.value:
            return "环境与仓库预检中"
        if status == WorkStatus.BASELINE_READY.value:
            return "真实 Agent 执行中"
        if status == WorkStatus.VERIFYING.value:
            return "验收标准核对中"
        return "运行中"
    if status == WorkStatus.CONTRACT_FROZEN.value:
        return "待启动"
    if status == WorkStatus.BASELINE_READY.value:
        return "预检通过 · 待 Agent 执行"
    if status == WorkStatus.VERIFYING.value:
        return "待验收核对"
    return str(status)


def calls(work: dict[str, Any]) -> list[dict[str, Any]]:
    """Project local run evidence into stage call records for the DAG viewer."""
    c = work.get("contract")
    if not c or c.get("execution_profile_id") != PROFILE:
        return []
    rows: list[dict[str, Any]] = []
    rows.append(
        dict(
            stage="contract",
            version=1,
            node="contract@1",
            name="合同确认",
            actor=work.get("created_by") or "local-user",
            ok=True,
            proof=work.get("contract_digest") or "",
            info={"branch": c["workload"].get("branch"), "revision": c.get("base_revision")},
        )
    )
    for ev_item in work.get("evidence") or []:
        kind = ev_item["kind"]
        payload = ev_item["payload"]
        digest = ev_item["digest"]
        if kind == "environment":
            rows.append(
                dict(
                    stage="preflight",
                    version=1,
                    node="preflight@1",
                    name="仓库与 Agent 预检",
                    actor="preflight",
                    ok=bool(payload.get("ok", True)),
                    proof=digest,
                    info=payload,
                )
            )
        elif kind == "model_call":
            rows.append(
                dict(
                    stage="agent_exec",
                    version=1,
                    node="agent_exec@1",
                    name="真实 Agent 执行",
                    actor=payload.get("model") or payload.get("provider") or "agent",
                    ok=payload.get("status") == "ok",
                    proof=digest,
                    info={
                        "provider": payload.get("provider"),
                        "model": payload.get("model"),
                        "elapsedMs": payload.get("elapsedMs"),
                        "usage": payload.get("usage"),
                        "status": payload.get("status"),
                    },
                )
            )
        elif kind == "verification":
            rows.append(
                dict(
                    stage="verify",
                    version=1,
                    node="verify@1",
                    name="验收标准核对",
                    actor="verifier",
                    ok=bool(payload.get("passed")),
                    proof=digest,
                    info=payload,
                )
            )
        elif kind == "approval":
            rows.append(
                dict(
                    stage="result",
                    version=1,
                    node="result@1",
                    name="结果确认与归档",
                    actor=payload.get("actor") or work.get("created_by") or "local-user",
                    ok=True,
                    proof=digest,
                    info=payload,
                )
            )
        elif kind == "blocked":
            phase = payload.get("phase") or "preflight"
            rows.append(
                dict(
                    stage=phase,
                    version=1,
                    node=f"{phase}@1",
                    name=phase,
                    actor="blocked",
                    ok=False,
                    proof=digest,
                    info=payload,
                )
            )
    return rows


def summary_artifact(work: dict[str, Any], running_id: str | None = None) -> dict[str, Any]:
    spec = work.get("contract") or (work.get("draft") or {}).get("preview") or {}
    wl = spec.get("workload") or {}
    agent_info = wl.get("agent") or {}
    latest_agent = next(
        (e["payload"] for e in reversed(work.get("evidence") or []) if e["kind"] == "agent_output"),
        None,
    )
    latest_verify = next(
        (e["payload"] for e in reversed(work.get("evidence") or []) if e["kind"] == "verification"),
        None,
    )
    return {
        "schema": "fow.local-run.result.v1",
        "runId": work["work_id"],
        "title": work["title"],
        "objective": work["objective"],
        "status": work["status"],
        "phase": phase_label(work, running_id),
        "owner": work.get("created_by") or "local-user",
        "repository": wl.get("repo"),
        "branch": wl.get("branch"),
        "revision": spec.get("base_revision"),
        "workflow": wl.get("workflow"),
        "agent": agent_info,
        "acceptanceCriteria": wl.get("acceptanceCriteria"),
        "contractDigest": work.get("contract_digest"),
        "blocked": blocked_info(work),
        "agentOutputSummary": (latest_agent or {}).get("summary"),
        "verification": latest_verify,
        "updatedAt": work["updated_at"],
    }


def agent_output_text(work: dict[str, Any]) -> str | None:
    latest = next(
        (e["payload"] for e in reversed(work.get("evidence") or []) if e["kind"] == "agent_output"),
        None,
    )
    if not latest:
        return None
    lines = [
        f"# Local Run Agent Output · {work['work_id']}",
        f"- Provider: {latest.get('provider', '—')}",
        f"- Model: {latest.get('model', '—')}",
        f"- Elapsed: {latest.get('elapsedMs', '—')} ms",
        f"- Usage: {canonical_json(latest.get('usage') or {})}",
        "",
        "## Output",
        str(latest.get("output") or ""),
        "",
    ]
    return "\n".join(lines)


class LocalRunRuntime:
    """Contract-driven local repository Run controller."""

    def __init__(self, store, providers_or_getter):
        self.store = store
        self._providers_or_getter = providers_or_getter

    @property
    def providers(self):
        return (
            self._providers_or_getter()
            if callable(self._providers_or_getter)
            else self._providers_or_getter
        )

    @providers.setter
    def providers(self, value):
        self._providers_or_getter = value

    def preview(self, work: dict[str, Any], data: dict[str, Any]) -> WorkContract:
        repo_path = str(data.get("repo") or "").strip()
        repo_info = inspect_repo(repo_path)
        if not repo_info.get("valid"):
            raise StoreError(repo_info.get("error") or "请选择有效的本地 Git 仓库。")

        branch = str(data.get("branch") or "").strip()
        if not branch or branch not in repo_info["branches"]:
            raise StoreError("请选择该本地仓库中真实存在的分支。")
        revision = repo_info["branches"][branch]

        workflow_id = str(data.get("workflow") or DEFAULT_WORKFLOW).strip() or DEFAULT_WORKFLOW
        custom_entry = None
        if workflow_id not in WORKFLOW_SPECS:
            custom_entry = _resolve_custom_workflow(self.store, work["team_id"], workflow_id)
            if custom_entry is None:
                raise StoreError(f"未找到所选工作流：{workflow_id}")
            raise StoreError("本地运行暂不支持自定义工作流，请选择内置工作流。")

        criteria = str(data.get("acceptanceCriteria") or "").strip()
        if not criteria:
            raise StoreError("请填写明确的验收标准（acceptanceCriteria）。")
        if len(criteria) > 2000:
            raise StoreError("验收标准须在 2000 字以内。")

        # Resolve real agent selection from `agent` or `models.defaultRoute`
        raw_agent = data.get("agent")
        if raw_agent is None and isinstance(data.get("models"), dict):
            raw_agent = data["models"].get("defaultRoute") or data["models"].get("initial")
        if not isinstance(raw_agent, dict) or not str(raw_agent.get("id") or "").strip():
            raise StoreError("请选择一个真实 Agent（本机 CLI 或模型来源）。")

        agent_id = str(raw_agent.get("id") or "").strip()
        agent_model = str(raw_agent.get("model") or "").strip()
        agent_effort = raw_agent.get("effort")
        if agent_effort is not None:
            agent_effort = str(agent_effort).strip() or None

        sources = self.providers.sources()
        source = sources.get(agent_id)
        if source is not None and agent_model and agent_model in source.get("models", ()):
            route_in = {"id": agent_id, "model": agent_model}
            if agent_effort:
                route_in["effort"] = agent_effort
            resolved_route = self.providers.routes({"initial": route_in})["initial"]
            agent_spec = {
                "id": resolved_route["id"],
                "label": resolved_route["label"],
                "model": resolved_route["model"],
                "wire": source.get("wire"),
                "agent": source.get("agent") or source.get("wire"),
                "binding": resolved_route["binding"],
                "readyAtPreview": True,
                **({"effort": resolved_route["effort"]} if "effort" in resolved_route else {}),
            }
            frozen_models = {"initial": resolved_route}
        else:
            # Allow freezing a declared but currently unready/unverified real agent so
            # start() runs real preflight and exposes a concrete blocked reason instead of faking success.
            agent_label = (
                source["label"]
                if source is not None
                else str(raw_agent.get("label") or agent_id)
            )
            reason = (
                source.get("reason")
                if source is not None and source.get("reason")
                else ("所选来源未提供可用模型目录" if source is not None else "本机未找到该 Agent 来源")
            )
            agent_spec = {
                "id": agent_id,
                "label": agent_label,
                "model": agent_model or None,
                "wire": source.get("wire") if source is not None else "unavailable",
                "agent": (source.get("agent") or source.get("wire")) if source is not None else agent_id,
                "binding": source.get("binding") if source is not None else None,
                "readyAtPreview": False,
                "previewIssue": reason,
                **({"effort": agent_effort} if agent_effort else {}),
            }
            frozen_models = {}

        binding_id = "local-" + digest_json([work["team_id"], repo_info["path"], revision])[:16]
        self.store.register_repository(
            RepositoryBinding(
                binding_id,
                work["team_id"],
                repo_info["name"],
                repo_info["path"],
                revision,
                (),
                PROFILE,
            )
        )

        wf_graph = graph(workflow_id, custom_entry=custom_entry)
        wf_name = wf_graph.get("name") or workflow_id
        workload = {
            "repo": repo_info["path"],
            "repoName": repo_info["name"],
            "branch": branch,
            "baseBranch": branch,
            "workflow": {"id": workflow_id, "name": wf_name},
            "agent": agent_spec,
            "acceptanceCriteria": criteria,
            "dirtyAtPreview": repo_info.get("dirty", False),
        }
        invariants = {
            "acceptanceCriteria": criteria,
            "requireRealAgent": True,
            "requireCleanPreflight": True,
            "humanSignoffRequired": True,
        }
        budget = {
            "maxTrials": 1,
            "workflow": workflow_id,
            "graph": wf_graph,
            "models": frozen_models,
        }
        return WorkContract(
            contract_version=1,
            work_id=work["work_id"],
            objective=work["objective"],
            success_metric="acceptanceCriteriaMet",
            target_ratio=1.0,
            repository_binding_id=binding_id,
            base_revision=revision,
            execution_profile_id=PROFILE,
            target_paths=(),
            immutable_paths=(),
            workload=workload,
            invariants=invariants,
            budget=budget,
            approval_policy={"allowApply": False, "archiveRequiresConfirmation": True},
        )

    def _block(
        self,
        wid: str,
        *,
        expected_status: WorkStatus,
        code: str,
        phase: str,
        reason: str,
        detail: str = "",
        remediation: str = "",
    ) -> dict[str, Any]:
        payload = {
            "code": code,
            "phase": phase,
            "reason": reason,
            "detail": detail,
            "remediation": remediation,
            "at": utc_now(),
        }
        self.store.add_evidence(wid, "blocked", payload, trusted=False)
        return self.store.update_work_status(wid, WorkStatus.BLOCKED, expected=(expected_status,))

    def _preflight(self, work: dict[str, Any]) -> dict[str, Any]:
        wid = work["work_id"]
        contract = work["contract"]
        wl = contract["workload"]
        repo_path = wl["repo"]
        branch = wl["branch"]
        agent = wl["agent"]

        repo_info = inspect_repo(repo_path)
        if not repo_info.get("valid"):
            return self._block(
                wid,
                expected_status=WorkStatus.CONTRACT_FROZEN,
                code="repo_unavailable",
                phase="preflight",
                reason=f"本地仓库不可用：{repo_info.get('error')}",
                detail=f"repo={repo_path}",
                remediation="请确认本地 Git 仓库路径存在且可读后点击「恢复运行」。",
            )

        if branch not in repo_info["branches"]:
            return self._block(
                wid,
                expected_status=WorkStatus.CONTRACT_FROZEN,
                code="branch_missing",
                phase="preflight",
                reason=f"目标分支不存在：{branch}",
                detail=f"repo={repo_path}, available={', '.join(sorted(repo_info['branches'])[:8])}",
                remediation="请恢复该本地分支或新建任务选择现有分支。",
            )

        if contract.get("invariants", {}).get("requireCleanPreflight"):
            if repo_info.get("dirty"):
                return self._block(
                    wid,
                    expected_status=WorkStatus.CONTRACT_FROZEN,
                    code="repo_dirty",
                    phase="preflight",
                    reason="Preflight rejected: repository has uncommitted changes.",
                    detail=f"changedFiles={repo_info.get('changedFiles', 0)}, repo={repo_path}",
                    remediation="Commit or discard the working-tree changes, then resume the run.",
                )
            current_revision = repo_info["branches"].get(branch)
            frozen_revision = contract.get("base_revision")
            if current_revision != frozen_revision:
                return self._block(
                    wid,
                    expected_status=WorkStatus.CONTRACT_FROZEN,
                    code="revision_changed",
                    phase="preflight",
                    reason="Preflight rejected: target branch revision changed after contract freeze.",
                    detail=f"frozen={frozen_revision}, current={current_revision}, branch={branch}",
                    remediation="Create a new run for the current branch revision, then resume.",
                )

        sources = self.providers.sources()
        agent_id = agent.get("id")
        agent_model = agent.get("model")
        source = sources.get(agent_id) if agent_id else None
        if source is None:
            return self._block(
                wid,
                expected_status=WorkStatus.CONTRACT_FROZEN,
                code="agent_unavailable",
                phase="preflight",
                reason=f"所选真实 Agent 来源不可用：{agent.get('label') or agent_id}",
                detail=f"agentId={agent_id}, issue={agent.get('previewIssue') or 'provider not found'}",
                remediation="请在「设置」中添加或恢复本机模型来源/CLI 后，点击「恢复运行」。",
            )
        if not agent_model or agent_model not in source.get("models", ()):
            return self._block(
                wid,
                expected_status=WorkStatus.CONTRACT_FROZEN,
                code="agent_model_unavailable",
                phase="preflight",
                reason=f"所选真实 Agent 缺少可用模型：{agent.get('label') or agent_id}",
                detail=f"agentId={agent_id}, model={agent_model or '未配置'}, reason={source.get('reason') or 'model not in catalog'}",
                remediation="请在「设置」中配置该来源的模型目录与凭据，或新建任务选择可用模型。",
            )
        if source.get("wire") == "cli":
            try:
                acct = self.providers.account(launch=False)
            except StoreError as exc:
                return self._block(
                    wid,
                    expected_status=WorkStatus.CONTRACT_FROZEN,
                    code="agent_cli_unavailable",
                    phase="preflight",
                    reason=str(exc),
                    detail=f"agentId={agent_id}, model={agent_model}",
                    remediation="请安装并登录本机 Codex CLI（codex login）后点击「恢复运行」。",
                )
            if acct.get("state") == "offline":
                return self._block(
                    wid,
                    expected_status=WorkStatus.CONTRACT_FROZEN,
                    code="agent_auth_required",
                    phase="preflight",
                    reason="Codex CLI 尚未登录，无法调用真实 Agent。",
                    detail=f"agentId={agent_id}, model={agent_model}, cliState=offline",
                    remediation="请在终端执行 codex login 完成登录后点击「恢复运行」。",
                )

        env_payload = {
            "ok": True,
            "phase": "preflight",
            "repo": repo_info["path"],
            "branch": branch,
            "frozenRevision": contract["base_revision"],
            "currentBranchRevision": repo_info["branches"][branch],
            "dirty": repo_info.get("dirty", False),
            "changedFiles": repo_info.get("changedFiles", 0),
            "agent": {
                "id": agent_id,
                "label": source["label"],
                "model": agent_model,
                "wire": source.get("wire"),
            },
        }
        self.store.add_evidence(wid, "environment", env_payload, trusted=False)
        return self.store.update_work_status(
            wid, WorkStatus.BASELINE_READY, expected=(WorkStatus.CONTRACT_FROZEN,)
        )

    def _active_agent_work(
        self, wid: str, version: int, execution_id: str
    ) -> dict[str, Any] | None:
        with self.store.read():
            work = self.store.get_work(wid)
            if work["status"] != WorkStatus.BASELINE_READY.value or work["version"] != version:
                return None
            for evidence in reversed(work["evidence"]):
                if evidence["kind"] != "agent_intent":
                    continue
                payload = evidence["payload"]
                if (
                    payload.get("version") == version
                    and payload.get("executionId") == execution_id
                ):
                    return work
                return None
        return None

    def _block_agent_if_active(
        self, wid: str, version: int, execution_id: str, **details: Any
    ) -> dict[str, Any]:
        with self.store.write():
            if self._active_agent_work(wid, version, execution_id) is None:
                return self.store.get_work(wid)
            return self._block(wid, **details)

    def _agent_exec(
        self, work: dict[str, Any], execution_id: str, version: int
    ) -> dict[str, Any]:
        wid = work["work_id"]
        active = self._active_agent_work(wid, version, execution_id)
        if active is None:
            return self.store.get_work(wid)
        contract = work["contract"]
        wl = contract["workload"]
        agent = wl["agent"]
        sources = self.providers.sources()
        source = sources.get(agent.get("id"))
        if not source or not agent.get("model") or agent["model"] not in source.get("models", ()):
            return self._block_agent_if_active(
                wid,
                version,
                execution_id,
                expected_status=WorkStatus.BASELINE_READY,
                code="agent_unavailable",
                phase="agent_exec",
                reason=f"执行前检测不到已选真实 Agent：{agent.get('label') or agent.get('id')}",
                detail=f"agentId={agent.get('id')}, model={agent.get('model')}",
                remediation="请在「设置」中检查本机模型来源与凭据后点击「恢复运行」。",
            )

        route = {
            "id": agent["id"],
            "model": agent["model"],
            "label": source["label"],
            "binding": source["binding"],
            **({"effort": agent["effort"]} if agent.get("effort") else {}),
        }
        prompt = (
            "你正在 Frame Our Work 本地工作台中执行受合同约束的本地仓库任务。"
            "请基于以下冻结上下文，给出简洁、可验证的中文执行分析与验收对照清单（不编造未运行的测试结果）：\n"
            + canonical_json(
                {
                    "runId": wid,
                    "title": work["title"],
                    "objective": work["objective"],
                    "repository": wl.get("repoName"),
                    "branch": wl.get("branch"),
                    "revision": contract["base_revision"],
                    "workflow": wl.get("workflow"),
                    "acceptanceCriteria": wl.get("acceptanceCriteria"),
                }
            )
        )
        started = monotonic()
        record: dict[str, Any] = {
            "executionId": execution_id,
            "round": 1,
            "stage": "agent_exec",
            "provider": source["label"],
            "model": agent["model"],
            "input": prompt,
            "usage": {},
            "status": "failed",
        }
        try:
            answer, usage = self.providers.invoke(route, prompt)
            if not isinstance(answer, str) or not answer.strip():
                raise StoreError("真实 Agent 返回了空内容。")
            record["usage"] = usage or {}
            record["output"] = answer[:8000]
            record["status"] = "ok"
            record["elapsedMs"] = round((monotonic() - started) * 1000)
        except Exception as exc:
            record["elapsedMs"] = round((monotonic() - started) * 1000)
            record["error"] = str(exc)
            with self.store.write():
                if self._active_agent_work(wid, version, execution_id) is None:
                    return self.store.get_work(wid)
                self.store.add_evidence(wid, "model_call", record, trusted=False)
            return self._block_agent_if_active(
                wid,
                version,
                execution_id,
                expected_status=WorkStatus.BASELINE_READY,
                code="agent_invocation_failed",
                phase="agent_exec",
                reason=f"真实 Agent 调用失败：{exc}",
                detail=f"provider={source['label']}, model={agent['model']}",
                remediation="请核对 API Key、模型权限、本机网络或 CLI 登录状态后点击「恢复运行」。",
            )

        with self.store.write():
            if self._active_agent_work(wid, version, execution_id) is None:
                return self.store.get_work(wid)
            self.store.add_evidence(wid, "model_call", record, trusted=False)
        return self._persist_agent_success(
            wid, version, execution_id, contract, source, agent, record
        )

    def _persist_agent_success(
        self,
        wid: str,
        version: int,
        execution_id: str,
        contract: dict[str, Any],
        source: dict[str, Any],
        agent: dict[str, Any],
        record: dict[str, Any],
    ) -> dict[str, Any]:
        with self.store.write():
            if self._active_agent_work(wid, version, execution_id) is None:
                return self.store.get_work(wid)
            first_line = next(
                (line.strip() for line in record["output"].splitlines() if line.strip()), ""
            )
            self.store.add_evidence(
                wid,
                "agent_output",
                {
                    "executionId": execution_id,
                    "provider": source["label"],
                    "model": agent["model"],
                    "elapsedMs": record["elapsedMs"],
                    "usage": record["usage"],
                    "summary": first_line[:200],
                    "output": record["output"],
                },
                trusted=False,
            )
            stages = [s["id"] for s in (contract["budget"].get("graph") or {}).get("stages", [])]
            next_status = WorkStatus.VERIFYING if "verify" in stages else WorkStatus.WAITING_APPROVAL
            return self.store.update_work_status(
                wid, next_status, expected=(WorkStatus.BASELINE_READY,)
            )

    def _verify(self, work: dict[str, Any]) -> dict[str, Any]:
        wid = work["work_id"]
        contract = work["contract"]
        wl = contract["workload"]
        env_ev = next(
            (e["payload"] for e in reversed(work["evidence"]) if e["kind"] == "environment"), None
        )
        agent_ev = next(
            (e["payload"] for e in reversed(work["evidence"]) if e["kind"] == "agent_output"), None
        )
        checks = [
            {
                "name": "local_repository_and_branch",
                "passed": bool(env_ev and env_ev.get("ok")),
                "detail": f"{wl.get('repoName')} @ {wl.get('branch')} ({contract['base_revision'][:8]})",
            },
            {
                "name": "real_agent_output_recorded",
                "passed": bool(agent_ev and str(agent_ev.get("output") or "").strip()),
                "detail": f"{(agent_ev or {}).get('provider', '—')} / {(agent_ev or {}).get('model', '—')}",
            },
            {
                "name": "acceptance_criteria_frozen",
                "passed": bool(str(wl.get("acceptanceCriteria") or "").strip()),
                "detail": str(wl.get("acceptanceCriteria") or "")[:160],
            },
        ]
        all_ok = all(item["passed"] for item in checks)
        if not all_ok:
            return self._block(
                wid,
                expected_status=WorkStatus.VERIFYING,
                code="verification_incomplete",
                phase="verify",
                reason="验收核对未通过：缺少有效的预检或真实 Agent 执行证据。",
                detail=canonical_json(checks),
                remediation="请重新执行缺失阶段后再进行人工确认。",
            )
        self.store.add_evidence(
            wid,
            "verification",
            {
                "passed": True,
                "checks": checks,
                "acceptanceCriteria": wl.get("acceptanceCriteria"),
                "requiresHumanConfirmation": True,
            },
            trusted=False,
        )
        return self.store.update_work_status(
            wid, WorkStatus.WAITING_APPROVAL, expected=(WorkStatus.VERIFYING,)
        )

    def advance(self, work_id: str, version: int, proposal=None) -> dict[str, Any]:
        del proposal
        with self.store.read():
            initial = self.store.get_work(work_id)
        if initial["status"] == WorkStatus.BASELINE_READY.value:
            with self.store.write():
                work = self.store.get_work(work_id)
                if work["version"] != version or work["status"] != WorkStatus.BASELINE_READY.value:
                    raise StoreError("local run advanced; refresh and retry")
                contract = work.get("contract")
                if not contract or contract.get("execution_profile_id") != PROFILE:
                    raise StoreError("not a local repository run contract")
                if digest_json(contract) != work["contract_digest"]:
                    raise StoreError("local run contract digest changed")
                if any(
                    evidence["kind"] == "agent_intent"
                    and evidence["payload"].get("version") == version
                    for evidence in work["evidence"]
                ):
                    raise StoreError("agent execution already scheduled")
                execution_id = f"agent_{uuid4().hex}"
                self.store.add_evidence(
                    work_id,
                    "agent_intent",
                    {
                        "executionId": execution_id,
                        "version": version,
                        "phase": "agent_exec",
                        "at": utc_now(),
                    },
                    trusted=False,
                )
            return self._agent_exec(work, execution_id, version)
        with self.store.write():
            work = self.store.get_work(work_id)
            if type(version) is not int or work["version"] != version:
                raise StoreError("任务已推进，请刷新后继续。")
            contract = work.get("contract")
            if not contract or contract.get("execution_profile_id") != PROFILE:
                raise StoreError("非本地仓库运行合同。")
            if digest_json(contract) != work["contract_digest"]:
                raise StoreError("合同摘要已变更。")
            status = work["status"]
            if status == WorkStatus.CONTRACT_FROZEN.value:
                return self._preflight(work)
            if status == WorkStatus.BASELINE_READY.value:
                raise StoreError("agent execution must be scheduled outside the transaction")
            if status == WorkStatus.VERIFYING.value:
                return self._verify(work)
            raise StoreError(f"当前状态 {status} 不可继续推进。")

    def pause(self, wid: str, executor, actor: str, reason: str = "") -> dict[str, Any]:
        with self.store.read():
            active = executor.active == wid
            worker = executor.worker if active else None
            if active:
                executor.stop.set()
        if worker:
            worker.join(timeout=1.5)
        with self.store.write():
            work = self.store.get_work(wid)
            status = work["status"]
            if status == WorkStatus.PAUSED.value:
                return work
            if status not in {
                WorkStatus.CONTRACT_FROZEN.value,
                WorkStatus.BASELINE_READY.value,
                WorkStatus.SEARCHING.value,
                WorkStatus.VERIFYING.value,
            }:
                raise StoreError("当前状态无法暂停运行。")
            self.store.add_evidence(
                wid,
                "paused",
                {
                    "resumeStatus": status,
                    "phase": phase_label(work),
                    "reason": str(reason or "用户手动暂停").strip()[:300],
                    "actor": actor,
                    "at": utc_now(),
                },
                trusted=False,
            )
            return self.store.update_work_status(wid, WorkStatus.PAUSED, expected=(WorkStatus(status),))

    def resume(self, wid: str, executor, version: int, actor: str) -> dict[str, Any]:
        with self.store.write():
            work = self.store.get_work(wid)
            if type(version) is not int or work["version"] != version:
                raise StoreError("任务已推进，请刷新后继续。")
            status = work["status"]
            if status == WorkStatus.CANCELLED.value:
                raise StoreError("任务已取消，无法恢复运行。")
            if status == WorkStatus.PAUSED.value:
                paused_ev = next(
                    (e["payload"] for e in reversed(work["evidence"]) if e["kind"] == "paused"),
                    {},
                )
                target_str = paused_ev.get("resumeStatus") or WorkStatus.CONTRACT_FROZEN.value
                target = WorkStatus(target_str)
            elif status == WorkStatus.BLOCKED.value:
                blk = blocked_info(work) or {}
                phase_to_status = {
                    "preflight": WorkStatus.CONTRACT_FROZEN,
                    "agent_exec": WorkStatus.BASELINE_READY,
                    "verify": WorkStatus.VERIFYING,
                }
                target = phase_to_status.get(blk.get("phase"), WorkStatus.CONTRACT_FROZEN)
            elif status in {
                WorkStatus.CONTRACT_FROZEN.value,
                WorkStatus.BASELINE_READY.value,
                WorkStatus.VERIFYING.value,
            }:
                target = WorkStatus(status)
            else:
                raise StoreError("当前状态不需要恢复运行。")
            self.store.add_evidence(
                wid,
                "resumed",
                {
                    "fromStatus": status,
                    "resumeStatus": target.value,
                    "actor": actor,
                    "at": utc_now(),
                },
                trusted=False,
            )
            updated = self.store.update_work_status(wid, target, expected=(WorkStatus(status),))
        return executor.start(self, wid, updated["version"], None)

    def cancel(self, wid: str, executor, actor: str, reason: str = "") -> dict[str, Any]:
        with self.store.read():
            active = executor.active == wid
            worker = executor.worker if active else None
            if active:
                executor.stop.set()
        if worker:
            worker.join(timeout=1.5)
        with self.store.write():
            work = self.store.get_work(wid)
            status = work["status"]
            if status in {WorkStatus.ARCHIVED.value, WorkStatus.EXPORTED.value}:
                raise StoreError("已完成归档的任务不能取消。")
            if status == WorkStatus.CANCELLED.value:
                return work
            self.store.add_evidence(
                wid,
                "cancelled",
                {
                    "fromStatus": status,
                    "reason": str(reason or "用户手动取消").strip()[:300],
                    "actor": actor,
                    "at": utc_now(),
                },
                trusted=False,
            )
            return self.store.update_work_status(wid, WorkStatus.CANCELLED, expected=(WorkStatus(status),))

    def approve(self, wid: str, actor: str, comment: str = "") -> dict[str, Any]:
        with self.store.write():
            work = self.store.get_work(wid)
            if work["status"] != WorkStatus.WAITING_APPROVAL.value:
                raise StoreError("只有处于待人工验收状态的任务才能确认归档。")
            self.store.add_evidence(
                wid,
                "approval",
                {
                    "actor": actor,
                    "comment": str(comment or "").strip()[:500],
                    "digest": work["contract_digest"],
                    "at": utc_now(),
                },
                trusted=False,
            )
            return self.store.update_work_status(
                wid, WorkStatus.ARCHIVED, expected=(WorkStatus.WAITING_APPROVAL,)
            )
