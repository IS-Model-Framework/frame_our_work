"""Local CPU experiments and isolated Pallas simulations. Every command commits together with the evidence it generated."""

from __future__ import annotations

import math
from functools import wraps
from pathlib import PurePosixPath

from . import search
from .adapters import cpu
from .adapters.pallas import SimulatedPallasHarness
from .domain import (
    CandidateSpec,
    EvidenceKind,
    RepositoryBinding,
    TrialStatus,
    WorkContract,
    WorkStatus,
    digest_json,
)
from .orchestration import RunGraph, TemplateGraph, event_page, events, is_graph, snapshot
from .persistent_run import PersistentRunController
from .store import FowStore, StoreError


def command(fn):
    @wraps(fn)
    def execute(self, *args, **kwargs):
        with self.store.write():
            return fn(self, *args, **kwargs)

    return execute


def check_budget(limit):
    if type(limit) is not int or not 1 <= limit <= 24:
        raise StoreError("试验预算必须是 1 至 24 的整数。")
    return limit


def passed(receipt, contract, candidate, trial_id, kind):
    latency = receipt.metrics.get("latencyMs")
    measured = contract.execution_profile_id == cpu.PROFILE
    checks = ("correctness",) if measured else ("compile", "correctness")
    if measured:
        metrics = receipt.metrics
        if not cpu.valid_samples(
            metrics, contract.workload, kind == "verification", candidate["payload"]["config"]
        ):
            return False
    return (
        receipt.kind == kind
        and receipt.work_id == contract.work_id
        and receipt.trial_id == trial_id
        and receipt.contract_digest == contract.digest
        and receipt.candidate_digest == candidate["digest"]
        and receipt.profile_id == contract.execution_profile_id
        and receipt.signer
        == (cpu.CpuAttentionHarness.signer if measured else "unsigned-simulation")
        and receipt.trusted is False
        and all(receipt.invariants.get(k) is True for k in (*checks, "contract"))
        and all(receipt.metrics.get(k) == "pass" for k in checks)
        and type(latency) in (float, int)
        and math.isfinite(latency)
        and latency > 0
    )


class FowRuntime:
    def __init__(
        self,
        store: FowStore,
        harness=None,
        *,
        code_handlers=None,
        agent_runner=None,
        event_sink=None,
        cognitive=None,
        cognitive_scope=None,
        trusted_execution=None,
    ):
        self.store = store
        self.harness = harness or SimulatedPallasHarness()
        self.code_handlers = dict(code_handlers or {})
        self.agent_runner = agent_runner
        self.event_sink = event_sink
        self.cognitive = cognitive
        self.cognitive_scope = cognitive_scope
        self.trusted_execution = trusted_execution
        self.persistent_runs = PersistentRunController(store)

    def _graph_run(self, work):
        if (
            not work["contract"]
            or work["contract"]["execution_profile_id"] != self.harness.profile_id
        ):
            raise StoreError("wrong execution profile")
        return RunGraph(
            work,
            self.store,
            self.code_handlers,
            self.agent_runner,
            self.event_sink,
            self.cognitive,
            self.cognitive_scope,
            self.trusted_execution,
        )

    def _advance_graph(self, work, run):
        state = run.advance()
        status = {
            "waiting_approval": WorkStatus.WAITING_APPROVAL,
            "succeeded": WorkStatus.ARCHIVED,
            "failed": WorkStatus.NO_WINNER,
            "rework_required": WorkStatus.NO_WINNER,
        }[state["status"]]
        updated = self.store.update_work_status(
            work["work_id"], status, expected=[WorkStatus(work["status"])]
        )
        return dict(updated, runGraph=state)

    @command
    def resolve_gate(self, work_id, gate_id, *, decision, actor, opinion=""):
        """Server must authorize actor; a gate ID is scoped to a run, call and phase."""
        work = self.store.get_work(work_id)
        run = self._graph_run(work)
        if not run.resolve(gate_id, decision, actor, opinion):
            return dict(work, runGraph=snapshot(work))
        return self._advance_graph(work, run)

    def run_events(self, work_id, *, after_seq=0, limit=100):
        with self.store.read():
            return event_page(events(self.store.get_work(work_id)), after_seq, limit)

    def register_repository(self, *, binding_id, team_id, name, root, revision, allowed_paths=()):
        return self.store.register_repository(
            RepositoryBinding(
                binding_id,
                team_id,
                name,
                root,
                revision,
                tuple(allowed_paths),
                self.harness.profile_id,
            )
        )

    def create_work(self, *, team_id, title, objective, created_by, max_trials=8, work_id=None):
        if (
            not isinstance(title, str)
            or not title.strip()
            or not isinstance(objective, str)
            or not objective.strip()
        ):
            raise StoreError("请填写名称和优化目标。")
        if not isinstance(created_by, str) or not created_by.strip():
            raise StoreError("创建人不能为空。")
        return self.store.create_work(
            team_id=team_id,
            title=title.strip(),
            objective=objective.strip(),
            created_by=created_by,
            work_id=work_id,
            max_trials=check_budget(max_trials),
        )

    def _inherited(self, work_id, team_id):
        source = self.store.get_work(work_id)
        if (
            source["team_id"] != team_id
            or source["status"] != WorkStatus.ARCHIVED
            or not source["verification"]
            or source["contract"]["execution_profile_id"] != cpu.PROFILE
            or digest_json(source["contract"]["workload"]) != digest_json(cpu.workload())
        ):
            raise StoreError("只能继承同一工作区已复测、确认并归档的 CPU Attention 配置。")
        contract = WorkContract(**source["contract"])
        report = source["verification"]
        cid = report["candidateId"]
        candidate = self.store.get_candidate(cid)
        archived = next(
            (x for x in self.store.list_experiences(team_id) if x["work_id"] == work_id), None
        )
        if (
            not archived
            or archived["status"] != "local_cpu"
            or candidate["work_id"] != work_id
            or contract.digest != source["contract_digest"]
            or archived["outcome"]["verification"] != report
            or archived["outcome"]["candidateDigest"] != candidate["digest"]
            or report["receipt"]["contract_digest"] != contract.digest
            or report["receipt"]["candidate_digest"] != candidate["digest"]
            or not self.store.get_approved_candidate(work_id, cid)
        ):
            raise StoreError("无法核对上一阶段的归档与复测记录。")
        return {
            "workId": work_id,
            "candidateId": cid,
            "config": candidate["payload"]["config"],
            "contractDigest": contract.digest,
            "candidateDigest": candidate["digest"],
            "verificationDigest": digest_json(report),
        }

    @command
    def freeze_contract(
        self,
        work_id,
        *,
        repository_binding_id,
        objective=None,
        target_paths=(),
        workload=None,
        target_ratio=0.9,
        max_trials=None,
        parent_work_id=None,
        models=None,
        preview=False,
        template_graph=None,
        bot_catalog=None,
        prompt="",
    ):
        work = self.store.get_work(work_id)
        repository = self.store.get_repository(repository_binding_id)
        if (
            repository["teamId"] != work["team_id"]
            or repository["executionProfileId"] != self.harness.profile_id
        ):
            raise StoreError("工作区与该 Work 不匹配。")
        if type(target_ratio) not in (float, int) or not 0 < target_ratio < 1:
            raise StoreError("目标延迟比需要大于 0 且小于 1。")
        limit = work["max_trials"] if max_trials is None else check_budget(max_trials)
        if objective is not None and objective != work["objective"]:
            if work["status"] != WorkStatus.DRAFT:
                raise StoreError("contract is already frozen")
            raise StoreError("合同目标必须和 Work 一致。")
        fixture = {
            "kernel": "attention",
            "shape": [1024, 1024],
            "dtype": "bf16",
            "hardware": "simulated",
        }
        measured = self.harness.profile_id == cpu.PROFILE
        if parent_work_id is not None and (
            not measured or not isinstance(parent_work_id, str) or not parent_work_id
        ):
            raise StoreError("请选择已归档的 CPU Attention 任务。")
        if measured:
            fixture = cpu.workload(
                self._inherited(parent_work_id, work["team_id"]) if parent_work_id else None
            )
        if workload is not None and (
            not isinstance(workload, dict) or fixture | workload != fixture
        ):
            raise StoreError("负载与内置执行环境不一致。")
        for target in target_paths:
            path = PurePosixPath(target)
            if (
                path.is_absolute()
                or ".." in path.parts
                or "\\" in target
                or ":" in target
                or not any(
                    path == PurePosixPath(rule)
                    or (rule.endswith("/**") and PurePosixPath(rule[:-3]) in path.parents)
                    for rule in repository["allowedPaths"]
                )
            ):
                raise StoreError("目标不在工作区允许的范围内。")
        contract = WorkContract(
            2,
            work_id,
            work["objective"],
            "latencyMs",
            target_ratio,
            repository_binding_id,
            repository["revision"],
            self.harness.profile_id,
            tuple(target_paths),
            (),
            fixture,
            {
                "correctness": "pass",
                "workload": "exact",
                **(
                    {"reference": "float64", "pairedNoiseGate": True}
                    if measured
                    else {"compile": "pass"}
                ),
            },
            {"maxTrials": limit, "maxParallelTrials": 1, **({"models": models} if models else {})},
            {"archiveRequiresConfirmation": True, "allowApply": False},
        )
        if template_graph is not None:
            if bot_catalog is None or models:
                raise StoreError("Bot graphs require a scoped catalog, not legacy model overrides")
            graph = TemplateGraph.from_graph(template_graph, bot_catalog)
            contract.budget["graph"] = graph.freeze(prompt)
        return contract if preview else self.store.freeze_contract(work_id, contract)

    def _state(self, work_id, expected):
        work = self.store.get_work(work_id)
        if is_graph(work):
            raise StoreError("use the Bot graph entry point")
        if work["status"] != expected:
            raise StoreError(f"当前状态 {work['status']}，需要 {expected}。请刷新。")
        contract = WorkContract(**work["contract"])
        if (
            contract.digest != work["contract_digest"]
            or contract.execution_profile_id != self.harness.profile_id
            or contract.budget["maxTrials"] != work["max_trials"]
        ):
            raise StoreError("合同摘要或执行环境已改变。")
        return work, contract

    def _baseline(self, contract):
        repository = self.store.get_repository(contract.repository_binding_id)
        report = self.harness.doctor(contract, repository)
        baseline = report.get("baseline", {})
        latency = baseline.get("latencyMs")
        measured = contract.execution_profile_id == cpu.PROFILE
        if (
            (
                measured
                and not cpu.valid_samples(
                    baseline, contract.workload, False, contract.workload["reference"]
                )
            )
            or report.get("status") != "ready"
            or report.get("profileId") != contract.execution_profile_id
            or report.get("signer") != self.harness.signer
            or report.get("repositoryBindingId") != contract.repository_binding_id
            or report.get("repositoryRevision") != contract.base_revision
            or report.get("hardware") != contract.workload["hardware"]
            or report.get("workload") != contract.workload
            or baseline.get("correctness") != "pass"
            or type(latency) not in (int, float)
            or not math.isfinite(latency)
            or latency <= 0
        ):
            raise StoreError(
                "CPU 基线无效或与合同不一致。" if measured else "模拟基线无效或与合同不一致。"
            )
        return report

    @command
    def doctor(self, work_id):
        _, contract = self._state(work_id, WorkStatus.CONTRACT_FROZEN)
        report = self._baseline(contract)
        self.store.add_evidence(work_id, EvidenceKind.ENVIRONMENT, report, trusted=False)
        self.store.add_evidence(work_id, EvidenceKind.BASELINE, report["baseline"], trusted=False)
        return self.store.update_work_status(
            work_id, WorkStatus.BASELINE_READY, expected=(WorkStatus.CONTRACT_FROZEN,)
        )

    @command
    def propose_candidates(self, work_id, *, extra=()):
        work, contract = self._state(work_id, WorkStatus.BASELINE_READY)
        pool = list(extra)
        expected = "local_cpu" if contract.execution_profile_id == cpu.PROFILE else "simulated"
        for exp in self.store.list_experiences(work["team_id"]):
            if exp["status"] == expected and exp["scope"] == search.scope(contract):
                pool.append(
                    {
                        "kind": "experience_candidate",
                        "config": exp["outcome"]["config"],
                        "sourceExperienceId": exp["experience_id"],
                        "sourceWorkId": exp["work_id"],
                    }
                )
                break
        pool.extend(
            {"kind": "seed", "config": config} for config in search.seeds(contract.workload)
        )
        return self._admit(
            work,
            contract,
            pool,
            "先比较不同参数组合。外部提案和匹配的历史配置优先，重复配置不占预算。",
        )

    def _admit(self, work, contract, pool, reason):
        before = work["max_trials"] - work["trials_used"]
        generation = work["search_generation"] + 1
        seen = {digest_json(c["payload"]["config"]) for c in work["candidates"]}
        if "reference" in contract.workload:
            seen.add(digest_json(contract.workload["reference"]))
        anchor = search.best_trial(work)
        parent = self.store.get_candidate(anchor["candidate_id"]) if anchor else None
        selected = []
        rejected = []
        for item in pool:
            key = digest_json(item["config"])
            if key in seen or len(selected) >= before:
                rejected.append(
                    {"config": item["config"], "reason": "duplicate" if key in seen else "budget"}
                )
                continue
            seen.add(key)
            if parent and item["kind"] == "feedback":
                previous = parent["payload"]["config"]
                item = {
                    **item,
                    "parentCandidateId": parent["candidate_id"],
                    "changes": {
                        k: [previous[k], v] for k, v in item["config"].items() if previous[k] != v
                    },
                }
            candidate = CandidateSpec(
                f"cand_{contract.work_id}_{generation}_{len(selected) + 1}",
                contract.work_id,
                contract.digest,
                item.get("kind", "external"),
                item,
            )
            selected.append(self.store.add_candidate(candidate))
        if not selected:
            raise StoreError("没有可评测的配置。")
        decision = {
            "generation": generation,
            "policy": "local-neighbour-v2",
            "anchorId": anchor["candidate_id"] if anchor else None,
            "failedIds": [t["candidate_id"] for t in work["trials"] if t["status"] == "failed"],
            "rationale": reason,
            "budgetBefore": before,
            "budgetAfter": before - len(selected),
            "selected": [c["candidate_id"] for c in selected],
            "rejected": rejected,
            "inputs": [
                e["digest"]
                for e in work["evidence"]
                if e["kind"] in ("baseline", "measurement", "failure")
            ],
        }
        self.store.add_evidence(contract.work_id, EvidenceKind.SEARCH, decision, trusted=False)
        self.store.set_search_generation(
            contract.work_id, generation, work["trials_used"] + len(selected)
        )
        self.store.update_work_status(
            contract.work_id,
            WorkStatus.SEARCHING,
            expected=(WorkStatus.BASELINE_READY, WorkStatus.SEARCHING),
        )
        return {"generation": generation, "candidates": selected, "decision": decision}

    def _trial(self, work, contract, candidate):
        wid = work["work_id"]
        tid = self.store.create_trial(wid, candidate["candidate_id"], work["search_generation"])[
            "trial_id"
        ]
        receipt = self.harness.run(contract, candidate, trial_id=tid)
        ok = passed(receipt, contract, candidate, tid, "measurement")
        self.store.add_evidence(
            wid,
            EvidenceKind.MEASUREMENT if ok else EvidenceKind.FAILURE,
            receipt.to_dict(),
            trusted=False,
            trial_id=tid,
        )
        self.store.set_trial_result(
            tid,
            status=TrialStatus.MEASURED if ok else TrialStatus.FAILED,
            result=receipt.to_dict(),
            failure_reason=None if ok else receipt.metrics.get("reason", "检查未通过"),
        )
        final = len(work["trials"]) + 1 == work["max_trials"]
        self.store.update_work_status(
            wid,
            WorkStatus.VERIFYING if final else WorkStatus.SEARCHING,
            expected=(WorkStatus.SEARCHING,),
        )

    def _search_step(self, work, contract, extra=()):
        done = {t["candidate_id"] for t in work["trials"]}
        pending = next((c for c in work["candidates"] if c["candidate_id"] not in done), None)
        if pending:
            if extra:
                raise StoreError("本轮仍有待测配置，下一轮开始前才能提交提案。")
            self._trial(work, contract, pending)
        else:
            options, reason = search.feedback(work)
            pool = [*extra, *({"kind": "feedback", "config": c} for c in options[:3])]
            self._admit(work, contract, pool, reason)

    @command
    def run_trials(self, work_id):
        work, contract = self._state(work_id, WorkStatus.SEARCHING)
        while work["status"] == WorkStatus.SEARCHING:
            self._search_step(work, contract)
            work = self.store.get_work(work_id)
        return {"workId": work_id, "trials": work["trials"]}

    def _verify_step(self, work, contract):
        wid = work["work_id"]
        checked = {
            e["payload"]["candidateId"] for e in work["evidence"] if e["kind"] == "verification"
        }
        ranked = sorted(
            (
                t
                for t in work["trials"]
                if t["status"] == TrialStatus.MEASURED and t["candidate_id"] not in checked
            ),
            key=lambda t: t["result"]["metrics"]["latencyMs"],
        )
        status = WorkStatus.NO_WINNER
        if ranked:
            trial = ranked[0]
            candidate = self.store.get_candidate(trial["candidate_id"])
            tid = trial["trial_id"] + "_verify"
            result = self.harness.run(contract, candidate, trial_id=tid, independent=True)
            valid = passed(result, contract, candidate, tid, "verification")
            gate = {}
            if contract.execution_profile_id == cpu.PROFILE:
                baseline = result.metrics.get("pairedBaseline", {})
                valid = valid and cpu.valid_samples(
                    baseline, contract.workload, True, contract.workload["reference"]
                )
                if valid:
                    gate = cpu.paired_gate(
                        baseline["samplesMs"], result.metrics["samplesMs"], contract.target_ratio
                    )
            else:
                baseline = self._baseline(contract)["baseline"]
            limit = baseline["latencyMs"] * contract.target_ratio if valid else None
            ok = valid and result.metrics["latencyMs"] <= limit and gate.get("noiseCleared", True)
            report = {
                "candidateId": candidate["candidate_id"],
                "baseline": baseline,
                "receipt": result.to_dict(),
                "targetMs": limit,
                "passed": ok,
                "checksPassed": valid,
                "gate": gate,
            }
            self.store.add_evidence(
                wid, EvidenceKind.VERIFICATION, report, trusted=False, trial_id=trial["trial_id"]
            )
            if ok:
                status = WorkStatus.WAITING_APPROVAL
            elif len(ranked) > 1:
                status = WorkStatus.VERIFYING
        return self.store.update_work_status(wid, status, expected=(WorkStatus.VERIFYING,))

    @command
    def verify_best(self, work_id):
        work, contract = self._state(work_id, WorkStatus.VERIFYING)
        while work["status"] == WorkStatus.VERIFYING:
            work = self._verify_step(work, contract)
        report = work["verification"]
        return {
            "work": work,
            "bestCandidate": self.store.get_candidate(report["candidateId"]) if report else None,
            "verification": report,
        }

    @command
    def advance(self, work_id, version, proposal=None):
        work = self.store.get_work(work_id)
        if type(version) is not int or work["version"] != version:
            raise StoreError("任务已推进，请刷新后继续。")
        status = work["status"]
        if is_graph(work):
            if proposal is not None or status != WorkStatus.CONTRACT_FROZEN or snapshot(work):
                raise StoreError("Bot graph already started; resolve the pending gate instead")
            return self._advance_graph(work, self._graph_run(work))
        extra = []
        if proposal is not None:
            if status not in (WorkStatus.BASELINE_READY, WorkStatus.SEARCHING):
                raise StoreError("当前不是提案阶段。")
            configs = search.validate_proposal(
                proposal,
                work["contract_digest"],
                work["contract"]["workload"].get("knobs", search.KNOBS),
            )
            extra = [{"kind": "external", "config": c} for c in configs]
        if status == WorkStatus.CONTRACT_FROZEN:
            return self.doctor(work_id)
        if status == WorkStatus.BASELINE_READY:
            self.propose_candidates(work_id, extra=extra)
        elif status == WorkStatus.SEARCHING:
            self._search_step(*self._state(work_id, status), extra)
        elif status == WorkStatus.VERIFYING:
            return self._verify_step(*self._state(work_id, status))
        else:
            raise StoreError("当前任务不需要自动执行。")
        return self.store.get_work(work_id)

    @command
    def simulate(self, work_id, proposal=None):
        work = self.store.get_work(work_id)
        extra = []
        if proposal is not None:
            configs = search.validate_proposal(
                proposal,
                work["contract_digest"],
                work["contract"]["workload"].get("knobs", search.KNOBS),
            )
            extra = [{"kind": "external", "config": config} for config in configs]
        if work["status"] == WorkStatus.CONTRACT_FROZEN:
            self.doctor(work_id)
        self.propose_candidates(work_id, extra=extra)
        self.run_trials(work_id)
        return self.verify_best(work_id)["work"]

    def _winner(self, work_id, candidate_id):
        work, contract = self._state(work_id, WorkStatus.WAITING_APPROVAL)
        report = work["verification"]
        if not report or report["candidateId"] != candidate_id:
            raise StoreError("只能确认本次复测达标的配置。")
        candidate = self.store.get_candidate(candidate_id)
        if (
            candidate["work_id"] != work_id
            or candidate["contractDigest"] != contract.digest
            or candidate["digest"] != report["receipt"]["candidate_digest"]
            or report["receipt"]["contract_digest"] != contract.digest
        ):
            raise StoreError("候选与复测记录不一致。")
        return work, contract, candidate

    @command
    def approve(self, work_id, candidate_id, approved_by):
        work, _, _ = self._winner(work_id, candidate_id)
        if work["approvals"]:
            raise StoreError("此配置已经确认。")
        if not isinstance(approved_by, str) or not approved_by.strip():
            raise StoreError("确认人不能为空。")
        return self.store.add_approval(work_id, candidate_id, approved_by)

    @command
    def archive(self, work_id, candidate_id, actor):
        work, contract, candidate = self._winner(work_id, candidate_id)
        approval = self.store.get_approved_candidate(work_id, candidate_id)
        if not approval or approval["approved_by"] != actor:
            raise StoreError("approval required before archiving")
        outcome = {
            "config": candidate["payload"]["config"],
            "candidateDigest": candidate["digest"],
            "confirmedBy": actor,
            "verification": work["verification"],
        }
        result = self.store.promote_experience(
            work_id, candidate_id, search.scope(contract), outcome
        )
        self.store.add_evidence(
            work_id,
            EvidenceKind.APPROVAL,
            {"candidateId": candidate_id, "mode": result["status"] + "-archive"},
            trusted=False,
        )
        updated = self.store.update_work_status(
            work_id, WorkStatus.ARCHIVED, expected=(WorkStatus.WAITING_APPROVAL,)
        )
        return {"work": updated, "experience": result}
