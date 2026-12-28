import hashlib
import json

from fow.api.http import FowApi
from fow.domain import CandidateSpec
from fow.runtime import FowRuntime
from fow.store import FowStore, StoreError


def make_run(store, suffix="a"):
    runtime = FowRuntime(store)
    runtime.register_repository(binding_id="repo_custom", team_id="default", name="repo", root=".", revision="rev", allowed_paths=["kernels/**"])
    work = runtime.create_work(team_id="default", title="Run", objective="Measure", created_by="alice")
    work = runtime.freeze_contract(work["work_id"], repository_binding_id="repo_custom")
    candidate = CandidateSpec(f"candidate_{suffix * 10}", work["work_id"], work["contract_digest"], "config", {"tile": 1, "botId": "bot-a"})
    store.add_candidate(candidate)
    return store.create_trial(work["work_id"], candidate.candidate_id, 1, {"botId": "bot-a", "botVersion": "7", "executor": "agent", "parentInvocationId": "inv-root"})


def test_run_event_cursor_idempotency_metrics_and_artifact():
    store = FowStore(":memory:")
    try:
        run = make_run(store)
        run_id = run["runId"]
        first = store.append_run_event(run_id, {"eventId": "evt-1", "type": "token", "invocationId": "inv-1", "data": {"text": "hello"}})
        duplicate = store.append_run_event(run_id, {"eventId": "evt-1", "type": "different", "data": {"text": "ignored"}})
        assert first["seq"] == duplicate["seq"]
        assert store.get_run_events(run_id, after_seq=first["seq"] - 1)["events"][0]["eventId"] == "evt-1"
        store.update_run_metrics(run_id, {"e2e_time_ms": 12.5, "roofline_pct": 88, "baseline_ratio": 1.4, "measurement_basis": "kernel", "baseline_version": "base-1", "optimization_summary": "tile"})
        artifact = store.register_run_artifact(run_id, {"artifactId": "artifact-1", "name": "trace.json", "uri": "local://trace.json", "shared": True, "content": "trace"})
        assert store.get_artifact(artifact["artifactId"])["runId"] == run_id
        assert store.get_artifact(artifact["artifactId"])["content"] == "trace"
        assert store.get_run(run_id)["bot"]["botVersion"] == "7"
    finally:
        store.close()


def test_measurement_and_verification_evidence_create_readable_artifacts():
    store = FowStore(":memory:")
    try:
        run = make_run(store)
        measurement = store.add_evidence(
            run["work_id"], "measurement", {"latencyMs": 12.5}, trusted=False, trial_id=run["runId"]
        )
        verification = store.add_evidence(
            run["work_id"], "verification", {"passed": True}, trusted=False, trial_id=run["runId"]
        )
        artifacts = store.get_run_artifacts(run["runId"])
        assert [item["name"] for item in artifacts] == ["measurement-report.json", "verification-report.json"]
        for artifact, evidence in zip(artifacts, (measurement, verification)):
            document = json.loads(artifact["content"])
            assert document["evidenceId"] == evidence["evidenceId"]
            assert document["payload"] == evidence["payload"]
            assert artifact["sha256"] == hashlib.sha256(artifact["content"].encode()).hexdigest()
            assert artifact["downloadable"]
    finally:
        store.close()


def test_v2_run_api_is_team_scoped_and_replayable():
    store = FowStore(":memory:")
    try:
        run = make_run(store)
        api = FowApi(store, team_id="default")
        run_id = run["runId"]
        assert api.dispatch("POST", f"/api/v2/runs/{run_id}/events", {"eventId": "evt-api", "eventType": "bot.token", "data": {"n": 1}})[0] == 201
        status, page = api.dispatch("GET", f"/api/v2/runs/{run_id}/events?afterSeq=0&limit=1", None)
        assert status == 200 and page["events"][0]["seq"] == 1 and page["hasMore"]
        assert api.dispatch("GET", f"/api/v2/runs/{run_id}", None)[1]["runId"] == run_id
        try:
            store.get_run(run_id, "other")
        except StoreError:
            pass
        else:
            raise AssertionError("run crossed team boundary")
    finally:
        store.close()


def test_artifact_run_route_and_compare_null_groups():
    store = FowStore(":memory:")
    try:
        first = make_run(store, "b")
        second = make_run(store, "c")
        store.update_run_metrics(first["runId"], {"kernel": "k", "shape": "1x1", "dtype": "bf16", "hardware": "v6e", "measurement_basis": "kernel", "baseline_version": "base", "e2e_time_ms": 20, "baseline_e2e_time_ms": 40})
        store.update_run_metrics(second["runId"], {"kernel": "k", "shape": "1x1", "dtype": "bf16", "e2e_time_ms": 10})
        api = FowApi(store)
        shared = store.register_run_artifact(first["runId"], {"artifactId": "downloadable", "name": "trace", "uri": "https://example.invalid/trace", "shared": True})
        assert api.dispatch("GET", f"/api/v2/runs/{first['runId']}/artifacts/{shared['artifactId']}", None)[0] == 200
        assert api.dispatch("GET", f"/api/v2/runs/{second['runId']}/artifacts/{shared['artifactId']}", None)[0] == 409
        status, compared = api.dispatch("GET", f"/api/v2/runs/compare?ids={first['runId']},{second['runId']}", None)
        assert status == 200 and compared["groups"][0]["baselineVersion"] == "base"
        assert compared["groups"][1]["baselineVersion"] is None
    finally:
        store.close()
