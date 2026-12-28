from __future__ import annotations

from fow.domain import WorkStatus
from fow.runtime import FowRuntime
from fow.store import FowStore, StoreError


def build_runtime():
    store = FowStore(":memory:")
    runtime = FowRuntime(store)
    runtime.register_repository(
        binding_id="repo_default",
        team_id="default",
        name="PallasKernels",
        root=".",
        revision="abc123",
        allowed_paths=["kernels/**"],
    )
    return store, runtime


def test_contract_doctor_search_trial_verify_approve_archive_and_experience():
    store, runtime = build_runtime()
    work = runtime.create_work(
        team_id="default",
        title="Optimize attention",
        objective="Lower Pallas latency",
        created_by="alice",
    )
    frozen = runtime.freeze_contract(
        work["work_id"], repository_binding_id="repo_default", target_paths=["kernels/attention.py"]
    )
    assert frozen["status"] == WorkStatus.CONTRACT_FROZEN.value
    doctored = runtime.doctor(work["work_id"])
    assert doctored["status"] == WorkStatus.BASELINE_READY.value
    proposed = runtime.propose_candidates(work["work_id"])
    assert len(proposed["candidates"]) >= 3
    trials = runtime.run_trials(work["work_id"])
    assert len(trials["trials"]) == 8 > len(proposed["candidates"])
    verified = runtime.verify_best(work["work_id"])
    candidate_id = verified["bestCandidate"]["candidate_id"]
    runtime.approve(work["work_id"], candidate_id, "bob")
    result = runtime.archive(work["work_id"], candidate_id, "bob")
    assert result["work"]["status"] == WorkStatus.ARCHIVED.value
    assert len(store.list_experiences()) == 1


def test_contract_cannot_be_replaced_after_freeze():
    store, runtime = build_runtime()
    work = runtime.create_work(team_id="default", title="A", objective="A", created_by="alice")
    runtime.freeze_contract(work["work_id"], repository_binding_id="repo_default")
    try:
        runtime.freeze_contract(
            work["work_id"], repository_binding_id="repo_default", objective="changed"
        )
    except StoreError as error:
        assert "already frozen" in str(error)
    else:
        raise AssertionError("frozen contract was replaced")


def test_failed_trial_is_recorded_without_failing_the_whole_search():
    store, runtime = build_runtime()
    work = runtime.create_work(team_id="default", title="A", objective="A", created_by="alice")
    runtime.freeze_contract(work["work_id"], repository_binding_id="repo_default")
    runtime.doctor(work["work_id"])
    runtime.propose_candidates(
        work["work_id"], extra=[{"kind": "config_candidate", "config": {"tile": -1}, "risk": "low"}]
    )
    output = runtime.run_trials(work["work_id"])
    assert any(trial["status"] == "failed" for trial in output["trials"])
    assert any(trial["status"] == "measured" for trial in output["trials"])


def test_archive_requires_approval():
    store, runtime = build_runtime()
    work = runtime.create_work(team_id="default", title="A", objective="A", created_by="alice")
    runtime.freeze_contract(work["work_id"], repository_binding_id="repo_default")
    runtime.doctor(work["work_id"])
    runtime.propose_candidates(work["work_id"])
    runtime.run_trials(work["work_id"])
    verified = runtime.verify_best(work["work_id"])
    try:
        runtime.archive(work["work_id"], verified["bestCandidate"]["candidate_id"], "alice")
    except StoreError as error:
        assert "approval" in str(error)
    else:
        raise AssertionError("archive without approval succeeded")
