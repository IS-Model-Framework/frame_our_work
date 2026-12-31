"""Flex-specific trial controller. A paid dispatch is always an explicit action."""

from __future__ import annotations

from threading import Lock
from time import monotonic
from uuid import uuid4

from ..domain import (
    CandidateSpec,
    RepositoryBinding,
    TrialStatus,
    WorkContract,
    WorkStatus,
    digest_json,
)
from ..execution_gates import ExecutionGate, GateError, GateState
from ..store import StoreError
from ..workflow import packed_events, selected
from .bridge import job_prefix
from .metrics import PACKED, ROOT, SHAPE, compare, ensure, roof, sha
from .workspace import CONFIG, HISTORY, REVISION, Workspace, git, lower, sky

PROFILE = "flex-packed16-v6e"
HEADS = (12, 8, 4, 6, 3, 2, 1)


def job_name():
    return job_prefix() + "fow-flex-" + uuid4().hex[:12]


def runner_digest():
    return digest_json(
        {
            name: sha((ROOT / name).read_bytes().replace(b"\r\n", b"\n"))
            for name in ("runner.py", "trace.py", "run.sh")
        }
    )


def last(w, kind):
    return next((e["payload"] for e in reversed(w["evidence"]) if e["kind"] == kind), {})


def passes(contract, pair):
    trial = pair["trial"]
    return trial["kernelMs"] <= pair["base"]["kernelMs"] * contract["target_ratio"] and trial[
        "roofPct"
    ] >= contract["invariants"].get("minRooflinePct", 0)


class Flex:
    def __init__(self, store, providers, *, event_sink=None, actor="local-user", authority="operator"):
        self.store = store
        self.event_sink = event_sink
        self.providers = providers
        self.actor = actor
        self.authority = authority
        self.workspace = Workspace()
        self.guard = Lock()

    def history(self):
        return compare(self.workspace.docs / HISTORY, ("control", "predicated"))

    def freeze(self, w, data, models, *, preview=False):
        desc = self.workspace.describe()
        ensure(desc["supported"], "需要本地 perf/flex@9779d7de")
        # Flex has one fixed base revision; only the experiment branch is user-selected.
        base = "perf/flex"
        branch = data.get("branch") or "fow/" + w["work_id"]
        ensure(data.get("repo", desc["repo"]) == desc["repo"], "请选择已注册的 PallasKernels 仓库")
        ensure(
            desc["revision"] == REVISION,
            "该分支没有 Packed16 的 16 头基线，请选择 perf/flex @ 9779d7de。",
        )
        ensure(
            isinstance(branch, str)
            and not branch.startswith("-")
            and branch not in desc["branches"]
            and not branch.startswith("refs/"),
            "请选择未使用的实验分支名",
        )
        ensure(
            git(self.workspace.repo, "check-ref-format", "--branch", branch) == branch,
            "实验分支名无效",
        )
        roof_pct = data.get("minRooflinePct", 0)
        ensure(
            type(roof_pct) in (int, float) and 0 <= roof_pct <= 100,
            "Roofline 目标应在 0 至 100% 之间",
        )
        limit = data.get("maxTrials", w["max_trials"])
        ratio = data["targetRatio"]
        if (
            type(limit) is not int
            or not 1 <= limit <= len(HEADS)
            or type(ratio) not in (float, int)
            or not 0 < ratio < 1
            or data.get("parentWorkId")
        ):
            raise StoreError("Flex 仅支持 1 至 7 次独立分组试验和有效降幅。")
        binding = "flex-" + digest_json([w["team_id"], desc["repo"]])[:16]
        self.store.register_repository(
            RepositoryBinding(
                binding, w["team_id"], "PallasKernels", desc["repo"], REVISION, (CONFIG,), PROFILE
            )
        )
        spec = {
            "kernel": "Flex Attention · Packed16",
            "shape": SHAPE,
            "hardware": "TPU v6e-1",
            "pool": "shared-v6e",
            "dtype": "BF16",
            "returnLse": False,
            "causal": True,
            "contiguousSegments": True,
            "knobs": {"heads": list(HEADS)},
            "reference": {"heads": 16},
            "grouping": "dma_heads = q_compute_heads = kv_compute_heads",
            "segmentDigest": digest_json(PACKED),
            "staticRooflineMs": sum(roof(lengths)["idealMs"] for lengths in PACKED.values()),
            "runnerDigest": runner_digest(),
            "branch": branch,
            "baseBranch": base,
            "repo": desc["repo"],
        }
        contract = WorkContract(
            3,
            w["work_id"],
            w["objective"],
            "sumKernelP50Ms",
            ratio,
            binding,
            REVISION,
            PROFILE,
            (CONFIG,),
            (),
            spec,
            {
                "minRooflinePct": roof_pct,
                "minSpeedup": 1 / ratio,
                "device": "TPU v6 lite",
                "jax": "0.11.2",
                "check": "O + LSE",
                "xprofEvents": 180,
            },
            {"maxTrials": limit, "models": models},
            {"allowApply": False, "exportToBranch": True},
        )
        return contract if preview else self.store.freeze_contract(w["work_id"], contract)

    def action(self, w, action, data):
        wid = w["work_id"]
        if not self.guard.acquire(False):
            raise StoreError("另一个 TPU 操作尚未完成。")
        try:
            with self.store.read():
                w = self.store.get_work(wid)
                ensure(w["version"] == data.get("version"), "任务已更新，请刷新")
                ensure(
                    digest_json(w["contract"]) == w["contract_digest"]
                    and self.store.get_repository(w["contract"]["repository_binding_id"])["root"]
                    == str(self.workspace.repo),
                    "仓库或合同已改变",
                )
            a = last(w, "dispatch")
            state = a.get("state")
            if action in ("prepare", "repack", "submit"):
                spec = w["contract"]["workload"]
                ensure(
                    spec["runnerDigest"] == runner_digest()
                    and spec["segmentDigest"] == digest_json(PACKED),
                    "执行器版本已更新，请新建任务",
                )
            if action == "prepare":
                ensure(
                    state in (None, "done", "failed")
                    and w["status"] in ("contract_frozen", "searching", "verifying"),
                    "当前不能准备新作业",
                )
                self.prepare(w, data.get("heads"))
            elif action == "repack":
                ensure(
                    state == "prepared"
                    and not a.get("job")
                    and not a["name"].startswith(job_prefix() + "fow-flex-")
                    and not any(
                        e["kind"] == "dispatch"
                        and e["payload"]["name"] == a["name"]
                        and e["payload"]["state"] != "prepared"
                        for e in w["evidence"]
                    ),
                    "仅能重打包尚未提交的旧名称作业",
                )
                self.workspace.check(w, a)
                name = job_name()
                request = dict(a["request"], name=name)
                files = self.workspace.prepare(w, request, name)
                self.log(
                    w,
                    dict(
                        files,
                        request=request,
                        name=name,
                        state="prepared",
                        proposalSource=a["proposalSource"],
                        repackedFrom=a["name"],
                        previousManifest=a["manifest"],
                    ),
                )
            elif action == "lower":
                ensure(
                    state == "prepared"
                    and not a["request"]["verify"]
                    and w["base_revision"] == REVISION,
                    "请先准备初测包",
                )
                heads = data.get("heads") or [a["request"]["heads"]["candidate"]]
                ensure(
                    isinstance(heads, list)
                    and all(type(n) is int and n in HEADS for n in heads)
                    and len(set(heads)) == len(heads) <= w["max_trials"],
                    "离线筛选超出预算或分组无效",
                )
                folder = self.workspace.check(w, a)
                report = lower(folder, [16, *heads])
                with self.store.write():
                    self.require_current(w)
                    self.store.add_evidence(
                        wid,
                        "lowering",
                        dict(
                            rows=report, contractDigest=w["contract_digest"], manifest=a["manifest"]
                        ),
                        trusted=False,
                    )
                    self.store.update_work_status(wid, WorkStatus(w["status"]))
            elif action == "submit":
                ensure(
                    state == "prepared" and data.get("confirmed") is True,
                    "请明确确认提交到共享 TPU",
                )
                ensure(
                    a["name"].startswith(job_prefix() + "fow-flex-"),
                    "请先按新名称重打包，再确认提交。",
                )
                folder = self.workspace.check(w, a)
                screen = last(w, "lowering")
                if a.get("previousManifest") and screen.get("manifest") == a["previousManifest"]:
                    raise StoreError("作业包已更新，请重新离线筛选。")
                if screen.get("manifest") == a["manifest"]:
                    checked = [
                        r for r in screen["rows"] if r["heads"] in a["request"]["heads"].values()
                    ]
                    ensure(
                        all(r["ok"] for r in checked), "当前分组离线 lowering 失败，请核对作业包"
                    )
                try:
                    diagnosis = sky("probe")
                    ensure(
                        diagnosis.get("reachable") is True,
                        "SkyPilot API 不健康，请先检查连接诊断后再提交",
                    )
                except StoreError:
                    with self.store.write():
                        self.require_current(w)
                        self.store.add_evidence(
                            wid,
                            "pool_unavailable",
                            {"name": a["name"], "phase": "preflight"},
                            trusted=False,
                        )
                        self.store.update_work_status(wid, WorkStatus(w["status"]))
                    raise
                w = self.log(w, dict(a, state="unknown"))
                launched = {}

                def launch():
                    launched["result"] = sky("launch", folder, a["name"])
                    return launched["result"]

                w = self.dispatch_local(w, launch)
                result = launched["result"]
                self.log(w, dict(a, state="queued", job=result["job"]))
            elif action == "sync":
                job = a.get("job") or data.get("job")
                ensure(
                    state in ("queued", "unknown") and type(job) is int and job > 0,
                    "请核对 SkyPilot Job 编号",
                )
                folder = self.workspace.check(w, a)
                info = sky("observe", folder, a["name"], job)
                current = dict(a, job=job, remote=info, state="queued")
                if info["status"] == "SUCCEEDED":
                    pair = compare(folder, request=a["request"])
                    self.finish(w, current, pair)
                elif info["status"] in (
                    "CANCELLED",
                    "FAILED",
                    "FAILED_SETUP",
                    "FAILED_CONTROLLER",
                    "FAILED_PRECHECKS",
                ):
                    self.finish(w, current, None)
                elif current != a:
                    self.log(w, current)
            elif action == "export":
                ensure(
                    w["status"] == "waiting_approval"
                    and w["verification"]
                    and data.get("confirmed") is True
                    and data.get("candidateId") == w["verification"]["candidateId"],
                    "仅能导出通过复测的配置",
                )
                pick = w["verification"]["candidateId"]
                candidate = self.store.get_candidate(pick)
                ensure(
                    candidate["work_id"] == wid
                    and candidate["contractDigest"] == w["contract_digest"]
                    and w["verification"]["receipt"]["candidate_digest"] == candidate["digest"]
                    and w["verification"]["receipt"]["contract_digest"] == w["contract_digest"]
                    and state == "done"
                    and a["request"]["verify"]
                    and a["job"] == w["verification"]["job"],
                    "候选与复测不一致",
                )
                exported = {}

                def export():
                    exported["path"] = self.workspace.export(
                        w, candidate["payload"]["config"]["heads"]
                    )
                    return exported["path"]

                w = self.dispatch_local(w, export)
                path = exported["path"]
                with self.store.write():
                    self.require_current(w)
                    self.store.add_evidence(
                        wid,
                        "branch_export",
                        {"path": path, "candidateId": pick, "actor": w["created_by"]},
                        trusted=False,
                    )
                    packed_events(self.store, w, a, None, exported=True, sink=self.event_sink)
                    self.store.update_work_status(wid, WorkStatus.EXPORTED)
            else:
                raise StoreError("此操作不适用于 Flex 任务。")
            with self.store.read():
                return self.store.get_work(wid)
        except OSError as exc:
            raise StoreError("无法访问实验目录，请检查文件和权限。") from exc
        finally:
            self.guard.release()

    def require_current(self, w):
        ensure(self.store.get_work(w["work_id"])["version"] == w["version"], "任务已更新，请刷新")

    def dispatch_local(self, w, execute):
        with self.store.write():
            current = self.store.get_work(w["work_id"])
            if current["version"] != w["version"]:
                raise StoreError("execution gate conflict: refresh and retry")
            records = [
                item for item in current["evidence"] if item["kind"] == "execution_gate"
            ]
            gate = ExecutionGate(
                current["work_id"],
                state=GateState.from_dict(records[-1]["payload"]) if records else None,
            )
            before = len(gate.state.audit)
            try:
                gate.dispatch_local(
                    environment_digest=gate.state.environment_digest or "",
                    actor=self.actor,
                    authority=self.authority,
                    execute=execute,
                    rollback=lambda _: None,
                )
            except GateError:
                if len(gate.state.audit) != before:
                    self.store.persist_execution_gate(
                        current["work_id"], gate.state.to_dict(), current["version"]
                    )
                raise
            return self.store.persist_execution_gate(
                current["work_id"], gate.state.to_dict(), current["version"]
            )

    def log(self, w, a):
        with self.store.write():
            self.require_current(w)
            self.store.add_evidence(w["work_id"], "dispatch", a, trusted=False)
            return self.store.update_work_status(w["work_id"], WorkStatus(w["status"]))

    def prepare(self, w, heads):
        wid = w["work_id"]
        verify = w["status"] == "verifying"
        seq = len(w["trials"]) + 1
        origin = "复测" if verify else "手动指定"
        if verify:
            cid = last(w, "shortlist")["candidateId"]
            heads = self.store.get_candidate(cid)["payload"]["config"]["heads"]
        else:
            seen = {c["payload"]["config"]["heads"] for c in w["candidates"]}
            strategy = selected(w["contract"], "initial" if seq == 1 else "feedback")
            order = strategy["order"] if strategy else HEADS
            available = [n for n in order if n not in seen]
            ensure(seq <= w["max_trials"] and available, "预算已用完")
            node = w["contract"]["budget"].get("node")
            placement = w["contract"]["budget"].get("nodeStage", "initial")
            if node and (
                (placement == "initial" and seq == 1)
                or (placement == "feedback" and seq > 1 and node["heads"] not in seen)
            ):
                ensure(heads is None or heads == node["heads"], "该阶段必须复验绑定节点的分组。")
                heads = node["heads"]
                origin = "节点复验 · " + node["title"]
            if heads is None:
                proposal = self.providers.propose(self.store, w)
                origin = "模型提案" if proposal else "内置策略"
                heads = (
                    next(
                        (c["heads"] for c in proposal["candidates"] if c["heads"] in available),
                        None,
                    )
                    if proposal
                    else available[0]
                )
            ensure(type(heads) is int and heads in available, "分组已测或不合法，请指定新的分组")
            cid = f"flex_{wid}_{seq}"
        name = job_name()
        request = {
            "revision": REVISION,
            "work": wid,
            "contract": w["contract_digest"],
            "heads": {"base": 16, "candidate": heads},
            "candidateId": cid,
            "name": name,
            "seed": 2402 if verify else 0,
            "verify": verify,
        }
        started = monotonic()
        files = self.workspace.prepare(w, request, name)
        files.update(proposalSource=origin, preparationMs=round((monotonic() - started) * 1000, 2))
        with self.store.write():
            if not verify:
                self.store.add_candidate(
                    CandidateSpec(
                        cid, wid, w["contract_digest"], "flex", {"config": {"heads": heads}}
                    )
                )
                self.store.set_search_generation(wid, seq, seq)
            self.log(w, dict(files, request=request, name=name, state="prepared"))

    def finish(self, w, a, pair):
        wid = w["work_id"]
        req = a["request"]
        cid = req["candidateId"]
        status = WorkStatus.SEARCHING
        with self.store.write():
            self.require_current(w)
            self.store.add_evidence(
                wid, "dispatch", dict(a, state="done" if pair else "failed"), trusted=False
            )
            if req["verify"]:
                if not pair:
                    self.store.update_work_status(wid, WorkStatus.VERIFYING)
                    return
                first = next(t["result"]["pair"] for t in w["trials"] if t["candidate_id"] == cid)
                ensure(
                    all(
                        x != y
                        for x, y in zip(
                            first["base"]["inputHashes"], pair["base"]["inputHashes"], strict=True
                        )
                    ),
                    "复测应更换 Q/K/V 输入",
                )
                ensure(first["base"]["runtime"] == pair["base"]["runtime"], "复测环境已变化")
                ok = passes(w["contract"], pair)
                proof = {
                    "candidateId": cid,
                    "passed": ok,
                    "pair": pair,
                    "receipt": {
                        "metrics": {"latencyMs": pair["trial"]["kernelMs"]},
                        "candidate_digest": self.store.get_candidate(cid)["digest"],
                        "contract_digest": w["contract_digest"],
                        "trusted": False,
                    },
                    "job": a["job"],
                }
                self.store.add_evidence(wid, "verification", proof, trusted=False)
                packed_events(self.store, w, a, pair, waiting=ok, sink=self.event_sink)
                status = WorkStatus.WAITING_APPROVAL if ok else WorkStatus.NO_WINNER
            else:
                if pair:
                    prior = next(
                        (
                            t["result"]["pair"]["base"]
                            for t in w["trials"]
                            if t["status"] == "measured"
                        ),
                        None,
                    )
                    if prior:
                        ensure(
                            all(prior[k] == pair["base"][k] for k in ("inputHashes", "runtime")),
                            "初测输入或环境已变化",
                        )
                trial = self.store.create_trial(wid, cid, w["search_generation"])
                result = {
                    "job": a["job"],
                    "pair": pair,
                    "metrics": {"latencyMs": pair["trial"]["kernelMs"] if pair else None},
                }
                self.store.set_trial_result(
                    trial["trial_id"],
                    status=TrialStatus.MEASURED if pair else TrialStatus.FAILED,
                    result=result,
                    failure_reason=None
                    if pair
                    else a["remote"].get("failure", a["remote"]["status"]),
                )
                if pair:
                    packed_events(self.store, w, a, pair, sink=self.event_sink)
                if w["trials_used"] >= w["max_trials"]:
                    valid = [
                        t
                        for t in self.store.get_work(wid)["trials"]
                        if t["status"] == "measured" and passes(w["contract"], t["result"]["pair"])
                    ]
                    status = WorkStatus.NO_WINNER
                    if valid:
                        best = max(valid, key=lambda t: t["result"]["pair"]["trial"]["speedup"])
                        self.store.add_evidence(
                            wid, "shortlist", {"candidateId": best["candidate_id"]}, trusted=False
                        )
                        status = WorkStatus.VERIFYING
            self.store.update_work_status(wid, status)
