"""Contract checkpoints, measured CPU profile and stage transition tests."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from statistics import median
from unittest.mock import patch

import numpy as np
import pytest

from fow.adapters import cpu
from fow.api.http import FowApi
from fow.domain import digest_json
from fow.store import FowStore


@pytest.fixture
def api():
    store = FowStore()
    api = FowApi(store)
    yield api
    api.executor.close()
    store.close()


def create(api, **params):
    code, work = api.dispatch(
        "POST",
        "/api/v2/works",
        {
            "title": "Attention",
            "objective": "降低延迟",
            "maxTrials": 8,
            "targetRatio": 0.9,
            **params,
        },
    )
    assert code == 201, work
    code, work = api.dispatch(
        "POST",
        "/api/v2/works/" + work["work_id"] + "/contract/freeze",
        dict(confirmed=True, digest=work["draft"]["digest"], version=work["version"]),
    )
    assert code == 200, work
    return work


def post(api, work, action="step", **args):
    if action in ("step", "start"):
        args.setdefault("version", work["version"])
    return api.dispatch("POST", "/api/v2/works/" + work["work_id"] + "/" + action, args)


def step(api, work, **args):
    code, result = post(api, work, **args)
    assert code == 200, result
    assert result["version"] == work["version"] + 1
    return result


def test_pause_checkpoint_and_reopen(tmp_path):
    db = tmp_path / "local.db"
    store = FowStore(db)
    api = FowApi(store)
    api.executor.interval = 60
    w = create(api)
    baseline = step(api, w)
    code, admitted = post(api, baseline, "start")
    assert code == 202 and not admitted["trials"] and len(admitted["candidates"]) == 3
    assert post(api, admitted, "start")[0] == 409
    assert post(api, admitted, "step")[0] == 409
    assert post(api, admitted, "pause") == (200, admitted)
    first = step(api, admitted)
    assert len(first["trials"]) == 1
    api.executor.close()
    store.close()
    store = FowStore(db)
    api = FowApi(store)
    api.executor.interval = 0
    assert store.get_work(w["work_id"]) == first
    assert post(api, admitted)[0] == 409
    assert post(api, first, "start")[0] == 202
    api.executor.worker.join(5)
    done = store.get_work(w["work_id"])
    assert done["status"] == "waiting_approval"
    assert done["trials"][0] == first["trials"][0] and len(done["trials"]) == 8
    assert post(api, done)[0] == 409
    code, manifest = api.dispatch("GET", f"/api/v2/works/{w['work_id']}/manifest", None)
    assert code == 200 and manifest["digest"] == digest_json(done) and not manifest["trusted"]
    store.close()


def test_concurrent_steppers_do_not_skip_a_candidate(api):
    w = step(api, step(api, create(api)))
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: post(api, w)[0], range(2)))
    assert sorted(results) == [200, 409]
    assert len(api.store.get_work(w["work_id"])["trials"]) == 1


def test_worker_lost_resumes_before_pending_trial(api):
    w = step(api, create(api))
    api.executor.interval = 0
    with patch.object(type(api.runtime.harness), "run", side_effect=RuntimeError("worker lost")):
        code, admitted = post(api, w, "start")
        assert code == 202
        api.executor.worker.join(4)
    interrupted = api.store.get_work(w["work_id"])
    assert interrupted["evidence"][-1]["kind"] == "interrupted"
    assert not interrupted["trials"] and admitted["candidates"] == interrupted["candidates"]
    resumed = step(api, interrupted)
    assert resumed["trials"][0]["candidate_id"] == admitted["candidates"][0]["candidate_id"]


def test_late_external_proposal_and_feedback_lineage(api):
    w = step(api, step(api, create(api)))
    proposal = {
        "contractDigest": w["contract_digest"],
        "candidates": [{"tile": 256, "pipeline": 4, "prefetch": 1}],
    }
    assert post(api, w, proposal=proposal)[0] == 409
    for _ in range(3):
        w = step(api, w)
    prompt = api.dispatch("GET", f"/api/v2/works/{w['work_id']}/brief", None)[1]["prompt"]
    assert "7.8" in prompt and w["contract_digest"] in prompt
    w = step(api, w, proposal=proposal)
    assert w["candidates"][3]["kind"] == "external"
    changed = w["candidates"][4]["payload"]
    assert changed["parentCandidateId"] == w["candidates"][2]["candidate_id"]
    assert changed["changes"] == {"tile": [192, 256]}
    for _ in range(5):
        w = step(api, w)
    assert w["trials"][3]["status"] == "failed"
    assert w["evidence"][-1]["payload"]["failedIds"] == [w["candidates"][3]["candidate_id"]]
    assert w["trials_used"] == w["max_trials"] == 8 and len(w["trials"]) == 7


def test_one_verification_per_step_and_exhaustion(api):
    w = create(api, targetRatio=0.1, maxTrials=2)
    for _ in range(4):
        w = step(api, w)
    assert w["status"] == "verifying"
    w = step(api, w)
    assert w["status"] == "verifying" and not w["verification"]
    first = w["evidence"][-1]["payload"]["candidateId"]
    w = step(api, w)
    assert w["status"] == "no_winner" and first != w["evidence"][-1]["payload"]["candidateId"]
    assert post(api, w, "approve", candidateId=first)[0] == 409


def test_measured_attention_matches_reference_and_has_independent_samples(api):
    w = create(api, profile=cpu.PROFILE, maxTrials=1)
    assert post(api, w, "simulate")[0] == 404
    w = step(api, w)
    assert w["evidence"][1]["payload"]["seed"] == 1701
    assert len(w["evidence"][1]["payload"]["samplesMs"]) == 5
    assert (
        post(
            api,
            w,
            proposal={
                "contractDigest": w["contract_digest"],
                "candidates": [{"tile": 64, "pipeline": 2, "prefetch": 0}],
            },
        )[0]
        == 409
    )
    for _ in range(3):
        w = step(api, w)
    v = w["evidence"][-1]["payload"]
    assert v["gate"]["pairs"] == 7
    for result in (v["receipt"]["metrics"], v["baseline"]):
        assert result["seed"] == 2402 and result["maxAbsError"] < 2e-5
        assert len(result["samplesMs"]) == 7
        assert result["latencyMs"] == median(result["samplesMs"]) > 0
    assert v["passed"] == (v["gate"]["targetMet"] and v["gate"]["noiseCleared"])
    assert not v["receipt"]["trusted"] and v["receipt"]["signer"] == "unsigned-local-cpu"


@pytest.mark.parametrize("fused,packed", [(0, 0), (1, 1), (1, 0), (0, 1)])
def test_projection_numeric_equivalence(fused, packed):
    q, k, v, _ = cpu.inputs(735, False)
    w = np.random.default_rng(321).normal(size=(64, 512)).astype(np.float32) / 8
    data = (q[:48], k[:64], v[:64], w)
    got = cpu.execute(
        data, {"columns": 64, "fuse": fused, "pack": packed}, {"tile": 16, "inplace": 1, "pack": 1}
    )
    np.testing.assert_allclose(got, cpu.reference(*data), **cpu.TOLERANCE)


def test_noisy_gain_does_not_promote():
    gate = cpu.paired_gate([10] * 7, [4, 6, 7, 8, 9, 10, 11], 0.9)
    assert gate["targetMet"] and not gate["noiseCleared"]
    assert cpu.paired_gate([10] * 7, [8] * 7, 0.9)["noiseCleared"]


def test_inheritance_requires_verified_archived_source_and_remeasures(api, monkeypatch):
    real = cpu.measure

    def stable(spec, config, verify=False):
        data = real(spec, config, verify)
        for row in data:
            value = 10 if row["config"] == spec["reference"] else 7
            row.update(latencyMs=value, samplesMs=[value] * len(row["samplesMs"]))
        return data

    monkeypatch.setattr(cpu, "measure", stable)
    w = create(api, profile=cpu.PROFILE, maxTrials=1)

    def attempt():
        return api.dispatch(
            "POST",
            "/api/v2/works",
            {
                "title": "project",
                "objective": "project",
                "profile": cpu.PROFILE,
                "targetRatio": 0.9,
                "parentWorkId": w["work_id"],
            },
        )

    assert attempt()[0] == 409
    for _ in range(4):
        w = step(api, w)
    winner = w["verification"]["candidateId"]
    assert attempt()[0] == 409
    assert post(api, w, "approve", candidateId=winner)[0] == 200
    assert attempt()[0] == 409
    assert post(api, w, "archive", candidateId=winner)[1]["experience"]["status"] == "local_cpu"
    status, child = attempt()
    assert status == 201
    code, child = api.dispatch(
        "POST",
        "/api/v2/works/" + child["work_id"] + "/contract/freeze",
        dict(confirmed=True, digest=child["draft"]["digest"], version=child["version"]),
    )
    assert code == 200, child
    source = child["contract"]["workload"]["parent"]
    assert source["candidateId"] == winner and source["verificationDigest"] == digest_json(
        w["verification"]
    )
    assert not child["trials"] and not child["evidence"]
    with patch.object(cpu, "execute", wraps=cpu.execute) as called:
        child = step(api, child)
        assert all(call.args[2] == source["config"] for call in called.call_args_list)
    assert child["evidence"][1]["payload"]["config"] == cpu.BASE_PROJECT
    assert step(api, child)["candidates"][0]["kind"] == "seed"
    other = step(api, step(api, create(api)))
    assert all(c["kind"] != "experience_candidate" for c in other["candidates"])
    assert len(api.store.list_works()) == 3
