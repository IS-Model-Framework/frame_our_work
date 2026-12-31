from __future__ import annotations

from fow.api.http import FowApi
from fow.domain import WorkStatus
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

