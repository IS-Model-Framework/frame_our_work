from __future__ import annotations

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier
from unittest.mock import patch

import pytest

from fow.adapters.pallas import SimulatedPallasHarness
from fow.api.http import FowApi
from fow.domain import WorkStatus
from fow.store import FowStore, StoreError


@pytest.fixture
def api():
    store = FowStore()
    try:
        yield FowApi(store)
    finally:
        store.close()


def draft(api):
    return api.runtime.create_work(
        team_id="default", title="Attention", objective="降低延迟", created_by="alice"
    )["work_id"]


def freeze(api, **kwargs):
    wid = draft(api)
    api.runtime.freeze_contract(
        wid, repository_binding_id="repo_default", target_paths=["attention"], **kwargs
    )
    return wid


def proposal(work, *configs):
    return {"contractDigest": work["contract_digest"], "candidates": list(configs)}


CONFIG = {"tile": 256, "pipeline": 2, "prefetch": 1}


def test_target_gate_blocks_approval_when_no_candidate_meets_target(api):
    wid = freeze(api, target_ratio=0.5)
    result = api.runtime.simulate(wid)
    assert result["status"] == WorkStatus.NO_WINNER
    assert result["verification"] is None
    checks = [e["payload"] for e in result["evidence"] if e["kind"] == "verification"]
    assert checks and all(not c["passed"] and c["targetMs"] == 5.0 for c in checks)
    with pytest.raises(StoreError):
        api.runtime.approve(wid, checks[0]["candidateId"], "alice")
    assert not api.store.list_experiences()


def test_only_verified_winner_from_this_work_can_be_confirmed_once(api):
    first, second = (api.runtime.simulate(freeze(api)) for _ in range(2))
    assert first["status"] == second["status"] == "waiting_approval"
    wid = first["work_id"]
    winner = first["verification"]["candidateId"]
    other = next(
        t["candidate_id"]
        for t in first["trials"]
        if t["candidate_id"] != winner and t["status"] == "measured"
    )
    for wrong in (other, second["verification"]["candidateId"]):
        with pytest.raises(StoreError, match="只能确认"):
            api.runtime.approve(wid, wrong, "alice")
    with pytest.raises(StoreError):
        api.runtime.approve(wid, winner, "")
    api.runtime.approve(wid, winner, "alice")
    assert api.store.get_work(wid)["status"] == WorkStatus.WAITING_APPROVAL
    with pytest.raises(StoreError):
        api.runtime.approve(wid, winner, "alice")
    with pytest.raises(StoreError):
        api.runtime.archive(wid, winner, "bob")
    archived = api.runtime.archive(wid, winner, "alice")
    assert archived["work"]["status"] == "archived"
    assert archived["experience"]["status"] == "simulated"
    assert archived["work"]["contract"]["approval_policy"]["allowApply"] is False
    assert all(not e["trusted"] for e in archived["work"]["evidence"])
    with pytest.raises(StoreError):
        api.runtime.archive(wid, winner, "alice")
    assert len(api.store.list_experiences()) == 1
    assert api.dispatch("POST", f"/api/v2/works/{wid}/apply", {})[0] == 404


def test_expired_confirmation_cannot_archive(api):
    result = api.runtime.simulate(freeze(api))
    wid = result["work_id"]
    winner = result["verification"]["candidateId"]
    api.store.add_approval(wid, winner, "alice", expires_at="2000-01-01T00:00:00Z")
    with pytest.raises(StoreError):
        api.runtime.archive(wid, winner, "alice")
    assert not api.store.list_experiences()


@pytest.mark.parametrize("limit", [1, 8, 24])
def test_contract_budget_and_generation_decisions(api, limit):
    wid = freeze(api, max_trials=limit)
    frozen = api.store.get_work(wid)
    request = proposal(frozen, CONFIG, CONFIG)
    result = api.runtime.simulate(wid, request)
    assert result["contract_digest"] == frozen["contract_digest"]
    assert result["max_trials"] == result["trials_used"] == len(result["trials"]) == limit
    assert len({tuple(c["payload"]["config"].items()) for c in result["candidates"]}) == limit
    decisions = [e["payload"] for e in result["evidence"] if e["kind"] == "search_decision"]
    assert decisions[0]["rejected"][0]["reason"] == "duplicate"
    assert decisions[-1]["budgetAfter"] == 0
    if limit > 1:
        assert len(decisions) > 1
        assert len(decisions[1]["inputs"]) == 1 + len(decisions[0]["selected"])
        assert any(c["kind"] == "feedback" for c in result["candidates"])


@pytest.mark.parametrize(
    "changes",
    [
        {"contract_digest": "wrong"},
        {"candidate_digest": "wrong"},
        {"profile_id": "other"},
        {"signer": "other"},
        {"trusted": True},
        {"trial_id": "stale"},
        {"work_id": "wrong"},
        {"kind": "measurement"},
        {"metrics": {"compile": "pass", "correctness": "pass", "latencyMs": -1}},
    ],
)
def test_mismatched_retest_receipts_cannot_win(api, changes):
    class BadRetest(SimulatedPallasHarness):
        def run(self, *args, independent=False, **kwargs):
            result = super().run(*args, independent=independent, **kwargs)
            return replace(result, **changes) if independent else result

    api.runtime.harness = BadRetest()
    result = api.runtime.simulate(freeze(api))
    assert any(t["status"] == "measured" for t in result["trials"])
    assert result["status"] == "no_winner"


def test_invalid_baseline_stays_frozen(api):
    wid = freeze(api)
    with patch.object(SimulatedPallasHarness, "doctor", return_value={"status": "ready"}):
        with pytest.raises(StoreError, match="模拟基线"):
            api.runtime.doctor(wid)
    assert api.store.get_work(wid)["status"] == "contract_frozen"
    assert not api.store.get_work(wid)["evidence"]


@pytest.mark.parametrize(
    "change",
    [
        {"contractDigest": "previous"},
        {"command": "not accepted"},
        {"candidates": []},
        {"candidates": [CONFIG] * 4},
        {"candidates": [{**CONFIG, "command": "not accepted"}]},
        {"candidates": [{**CONFIG, "tile": 256.0}]},
        {"candidates": [{**CONFIG, "pipeline": True}]},
        {"candidates": [{**CONFIG, "prefetch": 3}]},
    ],
)
def test_malformed_proposal_does_not_change_state(api, change):
    wid = freeze(api)
    before = api.runtime.doctor(wid)
    status, _ = api.dispatch(
        "POST", f"/api/v2/works/{wid}/simulate", {"proposal": proposal(before, CONFIG) | change}
    )
    assert status == 409
    assert api.store.get_work(wid) == before


def test_matching_simulation_can_warm_start_but_other_binding_cannot(api):
    wid = freeze(api)
    first = api.runtime.simulate(wid)
    winner = first["verification"]["candidateId"]
    api.runtime.approve(wid, winner, "alice")
    api.runtime.archive(wid, winner, "alice")
    second = api.runtime.simulate(freeze(api))
    assert second["candidates"][0]["payload"]["sourceWorkId"] == wid
    other = draft(api)
    api.runtime.register_repository(
        binding_id="other",
        team_id="default",
        name="other",
        root="simulation",
        revision="different",
        allowed_paths=["attention"],
    )
    api.runtime.freeze_contract(other, repository_binding_id="other", target_paths=["attention"])
    third = api.runtime.simulate(other)
    assert all(c["kind"] != "experience_candidate" for c in third["candidates"])


def test_failed_command_rolls_back_and_concurrent_retry_only_runs_once(api):
    wid = freeze(api)
    before = api.runtime.doctor(wid)
    with patch.object(SimulatedPallasHarness, "run", side_effect=RuntimeError("worker lost")):
        with pytest.raises(RuntimeError):
            api.runtime.simulate(wid)
    assert api.store.get_work(wid) == before
    barrier = Barrier(2)

    def start():
        barrier.wait(timeout=5)
        return api.dispatch("POST", f"/api/v2/works/{wid}/simulate", {})[0]

    with ThreadPoolExecutor(2) as pool:
        statuses = [pool.submit(start) for _ in range(2)]
        assert sorted(s.result() for s in statuses) == [200, 409]
    assert len(api.store.get_work(wid)["trials"]) == 8


def test_ollama_protocol_mock_generates_proposal_not_measurements(api):
    api.model = "local-test-model"
    wid = freeze(api)
    work = api.runtime.doctor(wid)
    data = proposal(work, CONFIG)
    with patch("fow.search.HTTPConnection") as client:
        connection = client.return_value
        response = connection.getresponse.return_value
        response.status = 200
        response.read.return_value = json.dumps({"message": {"content": json.dumps(data)}}).encode()
        assert api.dispatch("POST", f"/api/v2/works/{wid}/propose", {}) == (200, data)
        client.assert_called_once_with("127.0.0.1", 11434, timeout=90)
        method, route, raw, _ = connection.request.call_args.args
        payload = json.loads(raw)
        assert (method, route) == ("POST", "/api/chat")
        assert payload["model"] == api.model and payload["format"] == "json"
        assert work["contract_digest"] in payload["messages"][0]["content"]
        response.status = 503
        assert api.dispatch("POST", f"/api/v2/works/{wid}/propose", {})[0] == 409
    assert api.store.get_work(wid) == work


@pytest.mark.parametrize(
    "params",
    [
        {"workload": {"hardware": "tpu-v6e-1"}},
        {"workload": {"shape": [1]}},
        {"objective": "different"},
        {"target_paths": ["outside"]},
        {"target_ratio": 1.1},
        {"target_ratio": True},
        {"max_trials": 25},
        {"max_trials": 0},
    ],
)
def test_out_of_scope_contract_rejected(api, params):
    wid = draft(api)
    with pytest.raises(StoreError):
        api.runtime.freeze_contract(wid, repository_binding_id="repo_default", **params)
    assert api.store.get_work(wid)["status"] == "draft"


def test_http_body_cannot_choose_actor_or_hardware(api):
    for extra in ({"hardware": "tpu-v6e-1"}, {"createdBy": "bob"}, {"root": "other"}):
        status, _ = api.dispatch(
            "POST",
            "/api/v2/works",
            {"title": "test", "objective": "test", "targetRatio": 0.9, **extra},
        )
        assert status == 400
    assert not api.store.list_works()
    work = api.runtime.simulate(freeze(api))
    url = f"/api/v2/works/{work['work_id']}/approve"
    payload = {"candidateId": work["verification"]["candidateId"]}
    assert api.dispatch("POST", url, {**payload, "approvedBy": "bob"})[0] == 400
    assert api.dispatch("POST", url, payload)[1]["approved_by"] == "local-user"


def test_reject_foreign_sqlite_before_wal_or_schema_write(tmp_path):
    db = tmp_path / "unrelated.db"
    conn = sqlite3.connect(db)
    conn.executescript("PRAGMA user_version=2; CREATE TABLE unrelated(test TEXT);")
    conn.close()
    before = db.read_bytes()
    with pytest.raises(StoreError):
        FowStore(db)
    assert db.read_bytes() == before
    assert not list(tmp_path.glob("*.db-*"))
