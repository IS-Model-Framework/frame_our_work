from __future__ import annotations

import threading

from fow.api.http import FowApi
from fow.domain import WorkStatus
from fow.sharing import work_record
from fow.store import FowStore


def call(api, wid, action, body=None):
    return api.dispatch("POST", f"/api/v2/works/{wid}/execution-gate/{action}", body or {})


def test_execution_gate_is_persisted_at_work_transition_boundary(tmp_path):
    db_path = tmp_path / "gate.db"
    store = FowStore(db_path)
    api = FowApi(store, actor="operator-1", authority="operator")
    work = api.runtime.create_work(
        team_id="default", title="Gated work", objective="Observe safely", created_by="operator-1"
    )
    wid = work["work_id"]
    try:
        assert call(
            api,
            wid,
            "observe",
            {"evidence": {"revision": "r1"}, "evidenceId": "obs-1", "environmentDigest": "env-1"},
        )[0] == 200
        assert call(api, wid, "suggest", {"suggestion": {"operation": "local"}})[0] == 200
        assert call(
            api,
            wid,
            "approve",
            {"scope": "local", "rollback": {"action": "restore", "checkpoint": "cp-1"}},
        )[0] == 200
        status, result = call(api, wid, "dispatch-local", {"environmentDigest": "env-1"})
        assert status == 200
        assert result["gate"]["stage"] == "dispatch-local"
        assert result["gate"]["audit"][-1]["action"] == "dispatch-local"
        api.executor.close()
        store.close()
        store = FowStore(db_path)
        api = FowApi(store, actor="operator-1", authority="operator")
        status, current = api.dispatch("GET", f"/api/v2/works/{wid}/execution-gate", None)
        assert status == 200 and current["gate"]["stage"] == "dispatch-local"
    finally:
        api.executor.close()
        store.close()


def test_remote_and_release_api_transitions_only_record_authorization(tmp_path):
    store = FowStore(tmp_path / "remote-gate.db")
    local = FowApi(store, actor="operator-1", authority="operator")
    work = local.runtime.create_work(
        team_id="default", title="Remote gated work", objective="Keep remote explicit", created_by="operator-1"
    )
    wid = work["work_id"]
    remote = release = None
    try:
        assert call(local, wid, "observe", {"evidence": {"revision": "r1"}, "evidenceId": "obs-1", "environmentDigest": "env-1"})[0] == 200
        assert call(local, wid, "suggest", {"suggestion": {"operation": "remote"}})[0] == 200
        remote = FowApi(store, actor="remote-1", authority="remote-operator")
        assert call(remote, wid, "approve", {"scope": "remote", "rollback": {"action": "restore", "checkpoint": "cp-1"}})[0] == 200
        status, result = call(remote, wid, "dispatch-remote", {"environmentDigest": "env-1"})
        assert status == 200 and result["gate"]["stage"] == "dispatch-remote"
        assert result["gate"]["audit"][-1]["detailDigest"]
        release = FowApi(store, actor="release-1", authority="release-manager")
        assert call(release, wid, "approve", {"scope": "release", "rollback": {"action": "restore", "checkpoint": "cp-1"}})[0] == 200
        status, result = call(release, wid, "release", {"environmentDigest": "env-1"})
        assert status == 200 and result["gate"]["stage"] == "release"
        assert result["gate"]["audit"][-1]["action"] == "authorize-release"
        assert result["gate"]["audit"][-1]["detailDigest"]
        assert store.get_work(wid)["status"] == WorkStatus.DRAFT
    finally:
        for api in (release, remote, local):
            if api:
                api.executor.close()
        store.close()


def test_execution_gate_transitions_use_compare_and_set(tmp_path):
    db_path = tmp_path / "gate-cas.db"
    first_store = FowStore(db_path)
    first = FowApi(first_store, actor="operator-1", authority="operator")
    work = first.runtime.create_work(
        team_id="default", title="CAS work", objective="Reject stale gates", created_by="operator-1"
    )
    wid = work["work_id"]
    assert call(
        first,
        wid,
        "observe",
        {"evidence": {"revision": "r1"}, "evidenceId": "obs-1", "environmentDigest": "env-1"},
    )[0] == 200
    second_store = FowStore(db_path)
    second = FowApi(second_store, actor="operator-1", authority="operator")
    barrier = threading.Barrier(2)
    for api in (first, second):
        original = api._save_execution_gate

        def synchronized(gate, expected_version, original=original):
            barrier.wait(timeout=5)
            return original(gate, expected_version)

        api._save_execution_gate = synchronized

    results = []

    def suggest(api):
        results.append(call(api, wid, "suggest", {"suggestion": {"operation": "local"}}))

    threads = [threading.Thread(target=suggest, args=(api,)) for api in (first, second)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)
    try:
        assert sorted(status for status, _ in results) == [200, 409]
        conflict = next(body for status, body in results if status == 409)
        assert conflict == {"error": "execution gate conflict: refresh and retry"}
        current = first_store.get_work(wid)
        assert current["version"] == 2
        assert len([e for e in current["evidence"] if e["kind"] == "execution_gate"]) == 2
    finally:
        first.executor.close()
        second.executor.close()
        first_store.close()
        second_store.close()


def test_execution_gate_projection_survives_restart(tmp_path):
    db_path = tmp_path / "gate-projection.db"
    store = FowStore(db_path)
    api = FowApi(store, actor="operator-1", authority="operator")
    work = api.runtime.create_work(
        team_id="default", title="Projected gate", objective="Reconcile gate state", created_by="operator-1"
    )
    wid = work["work_id"]
    assert call(
        api,
        wid,
        "observe",
        {"evidence": {"revision": "r1"}, "evidenceId": "obs-1", "environmentDigest": "env-1"},
    )[0] == 200
    assert call(api, wid, "suggest", {"suggestion": {"operation": "local"}})[0] == 200
    projected = work_record(store.get_work(wid))
    assert projected["executionGate"]["stage"] == "suggest"
    assert projected["executionGate"]["evidenceDigest"]
    assert projected["executionGate"]["audit"][-1]["action"] == "suggest"
    api.executor.close()
    store.close()
    store = FowStore(db_path)
    try:
        projected = work_record(store.get_work(wid))
        assert projected["executionGate"]["stage"] == "suggest"
        assert projected["executionGate"]["audit"][-1]["toStage"] == "suggest"
    finally:
        store.close()

