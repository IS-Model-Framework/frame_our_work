import json

from fow.learning import learn
from fow.store import FowStore


def work(store, *, status="archived", passed=True, team="team-a"):
    w = store.create_work(
        team_id=team, title="Kernel tuning", objective="Reduce latency", created_by="test"
    )
    contract = {
        "work_id": w["work_id"],
        "execution_profile_id": "flex-packed16-v6e",
        "repository_binding_id": "binding",
        "base_revision": "abc123",
        "workload": {"hardware": "TPU", "tests": ["test_alpha"], "knobs": {"heads": [12, 8]}},
        "invariants": {"minRooflinePct": 20},
        "success_metric": "latency",
        "target_ratio": 0.9,
        "budget": {"maxTrials": 1},
        "approval_policy": {"allowApply": False},
    }
    # Freeze a realistic 0.9-shaped record without involving the API's preview machinery.
    store._conn.execute(
        "UPDATE works SET status='{}', contract_json=?, contract_digest=?, base_revision=?, version=1 WHERE work_id=?".format(
            status
        ),
        (json.dumps(contract), "contract-digest", "abc123", w["work_id"]),
    )
    w = store.get_work(w["work_id"])
    candidate = {
        "candidate_id": "candidate-1",
        "work_id": w["work_id"],
        "digest": "candidate-digest",
        "payload": {"config": {"heads": 12}},
    }
    evidence = {
        "evidence_id": "evidence-1",
        "kind": "verification",
        "digest": "proof-digest",
        "payload": {
            "candidateId": "candidate-1",
            "passed": passed,
            "sameCases": True,
            "cases": [{"name": "test_alpha", "state": "pass"}],
            "pair": {
                "base": {"kernelMs": 10},
                "trial": {"kernelMs": 8, "speedup": 1.25, "roofPct": 30},
            },
            "receipt": {"candidate_digest": "candidate-digest", "metrics": {"latencyMs": 8}},
        },
    }
    w.update(candidates=[candidate], evidence=[evidence], verification=evidence["payload"])
    return w


def test_confirmed_learning_creates_reusable_markdown_assets_and_is_idempotent(tmp_path):
    store = FowStore(tmp_path / "state.db")
    w = work(store)
    first = learn(store, "team-a", w)
    assert first["verified"] is True
    assert {asset["kind"] for asset in first["created"]} == {"memory", "skill", "node"}
    assert first["skill"]["text"].startswith("# ")
    assert first["node"]["skill"]["id"] == first["skill"]["id"]
    assert first["node"]["cases"] == ["test_alpha"]
    second = learn(store, "team-a", w)
    assert second["created"] == []
    assert {asset["kind"] for asset in second["reused"]} == {"memory", "skill", "node"}
    assert len(store._conn.execute("SELECT * FROM assets").fetchall()) == 3


def test_unconfirmed_or_failed_work_only_records_safe_observation(tmp_path):
    store = FowStore(tmp_path / "state.db")
    w = work(store, status="no_winner", passed=False)
    result = learn(store, "team-a", w)
    assert result["verified"] is False
    assert result["skill"] is None and result["node"] is None
    memory = result["memory"]
    assert memory["verified"] is False
    assert "不能声称成功" in memory["text"]


def test_learning_joins_existing_transaction_and_respects_retirement(tmp_path):
    store = FowStore(tmp_path / "state.db")
    w = work(store)
    with store.write():
        first = learn(store, "team-a", w)
        assert store._conn.in_transaction
    skill_id = first["skill"]["id"]
    store._conn.execute(
        "UPDATE assets SET retired=1 WHERE team_id=? AND asset_id=?", ("team-a", skill_id)
    )
    again = learn(store, "team-a", w)
    assert any(item["kind"] == "skill" and item["reason"] == "retired" for item in again["skipped"])
    assert (
        len(store._conn.execute("SELECT * FROM assets WHERE asset_id=?", (skill_id,)).fetchall())
        == 1
    )
