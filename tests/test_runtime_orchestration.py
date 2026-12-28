from __future__ import annotations

import pytest

from fow import workflow
from fow.adapters import cpu
from fow.domain import WorkStatus, digest_json
from fow.executor import LocalExecutor
from fow.orchestration import append_event, event_page, events, snapshot
from fow.runtime import FowRuntime
from fow.store import FowStore, StoreError


def graph():
    return {
        "bots": [
            {"id": "measure", "botId": "measure", "version": 1, "gateMode": "after_finish"},
            {"id": "summary", "botId": "summary", "version": 1, "dependsOn": ["measure"]},
        ]
    }


def catalog():
    return [
        {"botId": "measure", "version": 1, "name": "Measure", "executionMode": "code_only", "codeEntrypoint": "measure"},
        {"botId": "summary", "version": 1, "name": "Summary", "executionMode": "code_only", "codeEntrypoint": "summary"},
    ]


def setup_work(tmp_path, **runtime_kwargs):
    store = FowStore(tmp_path / "run.db")
    rt = FowRuntime(store, **runtime_kwargs)
    rt.register_repository(binding_id="repo", team_id="team", name="Local", root="builtin", revision="v1")
    w = rt.create_work(team_id="team", title="Local measurement", objective="Measure and summarize", created_by="test")
    w = rt.freeze_contract(w["work_id"], repository_binding_id="repo", template_graph=graph(), bot_catalog=catalog())
    return store, rt, w


def test_real_cpu_workflow_produces_measured_output_before_gate(tmp_path):
    from fow.domain import canonical_json

    store = FowStore(tmp_path / "cpu.db")
    path = tmp_path / "measurement.json"

    def measure(ctx, report):
        spec = ctx["workload"]
        report("code.log", {"kernel":spec["kernel"],"hardware":spec["hardware"]})
        result = cpu.measure(spec, spec["reference"])[0]
        path.write_text(canonical_json(result), encoding="utf-8")
        report("code.progress", {"samples":len(result["samplesMs"])})
        return dict(ok=result["correctness"]=="pass",output=result,
                    metrics={"e2e_time_ms":result["latencyMs"]},
                    artifacts=[dict(artifactId=digest_json(result),relativePath=path.name)])

    rt = FowRuntime(store, cpu.CpuAttentionHarness(), code_handlers={"measure":measure})
    rt.register_repository(binding_id=cpu.BINDING,team_id="team",name="CPU",root="builtin",revision="numpy-v1",allowed_paths=["attention"])
    work = rt.create_work(team_id="team", title="CPU measurement", objective="Measure attention", created_by="test", max_trials=1)
    executor = LocalExecutor(store)
    try:
        frozen = rt.freeze_contract(work["work_id"],repository_binding_id=cpu.BINDING,target_paths=["attention"],template_graph=graph(),bot_catalog=catalog())
        blocked = executor.start(rt,work["work_id"],frozen["version"],None)
        assert blocked["status"] == WorkStatus.WAITING_APPROVAL
        assert blocked["runGraph"]["calls"][1]["status"] == "pending"
        result = blocked["runGraph"]["calls"][0]["result"]
        assert len(result["output"]["samplesMs"])==5
        assert result["metrics"]["e2e_time_ms"] > 0
        assert path.read_text(encoding="utf-8") == canonical_json(result["output"])
        assert result["artifacts"][0]["artifactId"]==digest_json(result["output"])
        assert [e["type"] for e in events(blocked)][-3:]==["metrics","artifact","gate.waiting"]
        assert not any(e["seq"] is not None for e in events(blocked))
        print(blocked["work_id"], blocked["status"],result["metrics"],result["artifacts"])
    finally:
        executor.close()
        store.close()


def test_packed_metric_names_are_explicit():
    pair = {"base": {"kernelMs": 10}, "trial": {"hostMs": 8, "kernelMs": 5, "roofPct": 91, "speedup": 2}}
    metrics = workflow.packed_metrics(pair)
    assert set(metrics) == {"e2e_time_ms", "roofline_pct", "baseline_ratio", "optimization_summary"}



def test_executor_advances_frozen_code_graph_stops_then_resumes(tmp_path):
    calls = []
    def measure(ctx, emit):
        calls.append(ctx["instanceId"])
        emit("code.progress", {"completed": 1})
        return {"output": {"accuracy": True, "value": 3}, "metrics": {"e2e_time_ms": 12.5, "roofline_pct": 80, "baseline_ratio": 0.9, "optimization_summary": "aligned"}, "artifacts": [{"artifactId": "artifact-1", "relativePath": "result.json"}]}
    def summary(ctx, emit):
        calls.append(ctx["instanceId"])
        assert ctx["upstream"]["measure"]["output"]["accuracy"] is True
        return {"output": {"summary": "done"}}
    store, rt, w = setup_work(tmp_path, code_handlers={"measure": measure, "summary": summary})
    executor = LocalExecutor(store)
    try:
        blocked = executor.step(rt, w["work_id"], w["version"], None)
        assert blocked["status"] == WorkStatus.WAITING_APPROVAL and calls == ["measure"]
        assert blocked["runGraph"]["calls"][1]["status"] == "pending"
        gate_id = blocked["runGraph"]["gates"][0]["gateId"]
        before = len(events(blocked))
        assert any(e["type"] == "metrics" for e in events(blocked))
        assert any(e["type"] == "artifact" for e in events(blocked))
        with pytest.raises(StoreError):
            executor.step(rt, w["work_id"], blocked["version"], None)
        completed = rt.resolve_gate(w["work_id"], gate_id, decision="approve", actor="test-human", opinion="verified")
        assert completed["status"] == WorkStatus.ARCHIVED and calls == ["measure", "summary"]
        replay = rt.resolve_gate(w["work_id"], gate_id, decision="approve", actor="test-human", opinion="verified")
        assert replay["version"] == completed["version"]
        assert len(events(replay)) > before
        assert all(set(item) == {"runId", "eventId", "seq", "ts", "type", "instanceId", "botId", "callId", "parentCallId", "attempt", "payload"} for item in events(replay))
    finally:
        executor.close()
        store.close()


def test_reject_retry_preserves_attempt_and_opinion_and_frozen_edges(tmp_path):
    calls = []
    def measure(ctx, emit):
        calls.append((ctx["attempt"], ctx["opinion"]))
        return {"output": {"ok": True}}
    store, rt, w = setup_work(tmp_path, code_handlers={"measure": measure, "summary": lambda ctx, emit: {"output": {}}})
    try:
        blocked = rt.advance(w["work_id"], w["version"])
        gate = blocked["runGraph"]["gates"][0]["gateId"]
        rejected = rt.resolve_gate(w["work_id"], gate, decision="reject", actor="test-human", opinion="need evidence")
        assert rejected["runGraph"]["status"] == "rework_required"
        retried = rt.resolve_gate(w["work_id"], gate, decision="retry", actor="test-human", opinion="need evidence")
        assert retried["runGraph"]["calls"][-1]["attempt"] == 2
        assert calls == [(1, ""), (2, "need evidence")]
        assert retried["contract_digest"] == w["contract_digest"]
        assert retried["runGraph"]["calls"][1]["status"] == "pending"
        assert snapshot(store.get_work(w["work_id"]))["status"] == "waiting_approval"
    finally:
        store.close()


def test_dynamic_call_executes_and_blocks_parent_until_child_gate(tmp_path):
    calls = []
    def agent(ctx, emit):
        calls.append((ctx["instanceId"],ctx["parentCallId"]))
        if ctx["instanceId"] == "root":
            return {"output": {"request": "check"}, "callableBots": ["child"]}
        return {"output": {"checked": True}}
    g = {"bots": [{"id":"root", "botId":"root", "version":1}]}
    bots = [{"botId":"root", "version":1,"name":"Root","agent":"root-agent","callableBots":["child"]}, {"botId":"child", "version":1,"name":"Child","agent":"child-agent","acceptanceGate":{"mode":"after_finish"}}]
    store = FowStore(tmp_path / "dynamic.db")
    rt = FowRuntime(store, agent_runner=agent)
    rt.register_repository(binding_id="repo", team_id="team", name="Local", root="builtin", revision="v1")
    work = rt.create_work(team_id="team", title="Dynamic", objective="Check", created_by="test")
    try:
        frozen = rt.freeze_contract(work["work_id"], repository_binding_id="repo", template_graph=g, bot_catalog=bots)
        blocked = rt.advance(work["work_id"], frozen["version"])
        run = blocked["runGraph"]
        assert len(calls) == 2 and calls[1][1] == run["calls"][0]["callId"]
        assert run["calls"][0]["status"] == "joining"
        assert run["members"][-1]["source"] == "dynamic"
        assert run["gates"][0]["status"] == "waiting"
        finished = rt.resolve_gate(work["work_id"], run["gates"][0]["gateId"], decision="approve", actor="test-human")
        assert finished["runGraph"]["status"] == "succeeded"
    finally:
        store.close()


def test_event_page_is_server_seq_only_and_append_is_idempotent(tmp_path):
    store, rt, w = setup_work(tmp_path)
    assigned = iter([1, 2, 3])
    def sink(event):
        return {"seq": next(assigned)}
    try:
        with store.write():
            first = append_event(store, w["work_id"], "code.log", {}, {"line": "one"}, event_id="same", sink=sink)
            again = append_event(store, w["work_id"], "code.log", {}, {"line": "one"}, event_id="same", sink=sink)
            second = append_event(store, w["work_id"], "code.log", {}, {"line": "two"}, event_id="new", sink=sink)
        assert first == again and second["seq"] == 2
        assert rt.run_events(w["work_id"], after_seq=1) == [second]
        assert event_page(events(store.get_work(w["work_id"])), after_seq=0, limit=100) == [first, second]
    finally:
        store.close()
