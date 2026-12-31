import threading

import pytest

from fow.api.http import FowApi
from fow.domain import digest_json
from fow.execution_gates import GateError, GateStage, RollbackPlan
from fow.persistent_run import PersistentRunController
from fow.store import FowStore, StoreError


def test_worker_finished_is_idempotent_and_durable(tmp_path):
    db = tmp_path / "persistent.db"
    store = FowStore(db)
    controller = PersistentRunController(store)
    run = controller.create(
        team_id="team-a",
        title="ownership",
        tasks=[{"taskId": "task-a", "title": "observe"}, {"taskId": "task-b", "title": "review"}],
    )

    controller.worker_finished(
        run["runId"],
        task_id="task-a",
        result={"ok": True},
        next_actions=[{"id": "review-local", "title": "Review locally"}],
        event_id="finished-a",
    )
    with pytest.raises(StoreError, match="event id is already used by a different event"):
        controller.worker_finished(
            run["runId"],
            task_id="task-a",
            result={"ok": False},
            next_actions=[{"id": "different"}],
            event_id="finished-a",
        )

    store.close()
    reopened = FowStore(db)
    persisted = reopened.get_persistent_run(run["runId"], "team-a")
    assert persisted["status"] == "running"
    assert persisted["tasks"][0]["result"] == {"ok": True}
    reopened.close()


def test_blocked_task_is_isolated_from_ready_task_and_review_checkpoint(tmp_path):
    store = FowStore(tmp_path / "blocked.db")
    controller = PersistentRunController(store)
    run = controller.create(
        team_id="team-a",
        title="blocked isolation",
        tasks=[{"taskId": "blocked", "title": "needs input"}, {"taskId": "ready", "title": "independent"}],
    )
    state = controller.worker_finished(
        run["runId"],
        task_id="blocked",
        status="blocked",
        reason="missing review input",
        event_id="finished-blocked",
    )
    assert state["status"] == "running"
    assert [task["taskId"] for task in state["readyTasks"]] == ["ready"]
    assert state["blockedTasks"][0]["blockedReason"] == "missing review input"

    state = controller.review_checkpoint(
        run["runId"],
        task_id="blocked",
        status="pending",
        payload={"gate": "human-review"},
        event_id="review-1",
    )
    with pytest.raises(StoreError, match="event id is already used by a different event"):
        controller.review_checkpoint(
            run["runId"],
            task_id="blocked",
            status="approved",
            payload={"gate": "different"},
            event_id="review-1",
        )
    assert state["checkpoints"][0]["payload"] == {"status": "pending", "gate": "human-review"}
    store.close()


def test_heartbeat_and_worker_finished_api_are_observable(tmp_path):
    store = FowStore(tmp_path / "api.db")
    api = FowApi(store, team_id="team-a")
    status, run = api.dispatch(
        "POST",
        "/api/v2/persistent-runs",
        {"title": "api run", "tasks": [{"taskId": "task-1"}]},
    )
    assert status == 201
    run_id = run["runId"]

    status, heartbeat = api.dispatch(
        "POST",
        f"/api/v2/runs/{run_id}/heartbeat",
        {"taskId": "task-1", "workerId": "worker-1", "eventId": "heartbeat-1"},
    )
    assert status == 200
    assert heartbeat["heartbeatAt"]
    assert heartbeat["tasks"][0]["workerId"] == "worker-1"

    status, event = api.dispatch(
        "POST",
        f"/api/v2/runs/{run_id}/events",
        {
            "eventId": "finished-1",
            "eventType": "worker_finished",
            "taskId": "task-1",
            "data": {"taskId": "task-1", "status": "succeeded", "artifactRefs": ["artifact-1"]},
        },
    )
    assert status == 201 and event["eventId"] == "finished-1"
    status, state = api.dispatch("POST", f"/api/v2/runs/{run_id}/reconcile", {})
    assert status == 200
    assert state["status"] == "completed"
    assert state["tasks"][0]["artifactRefs"] == ["artifact-1"]
    store.close()


def test_persistent_run_pause_resume_cancel_routes_follow_run_alias_contract(tmp_path):
    store = FowStore(tmp_path / "lifecycle.db")
    api = FowApi(store, team_id="team-a")
    status, run = api.dispatch(
        "POST",
        "/api/v2/persistent-runs",
        {"title": "lifecycle", "tasks": [{"taskId": "task-1"}]},
    )
    assert status == 201
    run_id = run["runId"]

    status, paused = api.dispatch("POST", f"/api/v2/runs/{run_id}/pause", {})
    assert status == 200 and paused["status"] == "paused"
    assert api.dispatch("POST", f"/api/v2/runs/{run_id}/reconcile", {})[1]["status"] == "paused"
    status, resumed = api.dispatch("POST", f"/api/v2/runs/{run_id}/resume", {})
    assert status == 200 and resumed["status"] == "running"
    assert api.dispatch("POST", f"/api/v2/runs/{run_id}/reconcile", {})[1]["status"] == "running"
    status, cancelled = api.dispatch("POST", f"/api/v2/runs/{run_id}/cancel", {})
    assert status == 200 and cancelled["status"] == "cancelled"
    assert api.dispatch("POST", f"/api/v2/runs/{run_id}/reconcile", {})[1]["status"] == "cancelled"
    store.close()


def test_persistent_run_lifecycle_rejects_invalid_and_blocked_transitions(tmp_path):
    store = FowStore(tmp_path / "lifecycle-invalid.db")
    api = FowApi(store, team_id="team-a")
    _, run = api.dispatch(
        "POST",
        "/api/v2/persistent-runs",
        {"title": "lifecycle", "tasks": [{"taskId": "task-1"}]},
    )
    run_id = run["runId"]

    status, body = api.dispatch("POST", f"/api/v2/runs/{run_id}/resume", {})
    assert status == 409 and "cannot resume" in body["error"]
    api.dispatch("POST", f"/api/v2/runs/{run_id}/pause", {})
    api.dispatch("POST", f"/api/v2/runs/{run_id}/cancel", {})
    status, body = api.dispatch("POST", f"/api/v2/runs/{run_id}/pause", {})
    assert status == 409 and "cancelled" in body["error"]

    blocked = api.runtime.persistent_runs.create(
        team_id="team-a", title="blocked", tasks=[{"taskId": "blocked-task"}]
    )
    api.runtime.persistent_runs.worker_finished(
        blocked["runId"], task_id="blocked-task", status="blocked", reason="needs input"
    )
    status, body = api.dispatch("POST", f"/api/v2/runs/{blocked['runId']}/resume", {})
    assert status == 409 and "blocked" in body["error"]
    store.close()


def test_persistent_run_concurrent_resume_cancel_keeps_cancelled_terminal(tmp_path):
    class ControlledStore(FowStore):
        def __init__(self, path, *, role, initial_reads, cancel_committed):
            super().__init__(path)
            self.role = role
            self.initial_reads = initial_reads
            self.cancel_committed = cancel_committed
            self._thread_state = threading.local()
            self._thread_state.initial_read = True

        def get_persistent_run(self, run_id, team_id=None):
            in_transaction = self._conn.in_transaction
            result = super().get_persistent_run(run_id, team_id)
            if not getattr(self._thread_state, "initial_read", False):
                self._thread_state.initial_read = True
                self._thread_state.read_outside_transaction = not in_transaction
                if self._thread_state.read_outside_transaction:
                    self.initial_reads.wait(timeout=2)
            return result

        def write(self):
            context = super().write()

            class ControlledWrite:
                def __enter__(inner_self):
                    if (
                        self.role == "resume"
                        and getattr(self._thread_state, "read_outside_transaction", False)
                    ):
                        self.cancel_committed.wait(timeout=2)
                    return context.__enter__()

                def __exit__(inner_self, *args):
                    result = context.__exit__(*args)
                    if self.role == "cancel":
                        self.cancel_committed.set()
                    return result

            return ControlledWrite()

    db = tmp_path / "lifecycle-concurrent.db"
    setup = FowStore(db)
    controller = PersistentRunController(setup)
    run = controller.create(team_id="team-a", title="concurrent", tasks=[{"taskId": "task-1"}])
    controller.pause(run["runId"], "team-a")
    setup.close()
    initial_reads = threading.Barrier(2)
    cancel_committed = threading.Event()
    resume_store = ControlledStore(
        db, role="resume", initial_reads=initial_reads, cancel_committed=cancel_committed
    )
    cancel_store = ControlledStore(
        db, role="cancel", initial_reads=initial_reads, cancel_committed=cancel_committed
    )
    resume_controller = PersistentRunController(resume_store)
    cancel_controller = PersistentRunController(cancel_store)
    results = {}

    def transition(name, worker_controller):
        try:
            results[name] = getattr(worker_controller, name)(run["runId"], "team-a")
        except StoreError as exc:
            results[name] = exc

    resume = threading.Thread(
        target=transition, args=("resume", resume_controller), name="resume", daemon=True
    )
    cancel = threading.Thread(
        target=transition, args=("cancel", cancel_controller), name="cancel", daemon=True
    )
    resume.start()
    cancel.start()
    resume.join(timeout=2)
    cancel.join(timeout=2)

    assert not resume.is_alive() and not cancel.is_alive()
    assert results["cancel"]["status"] == "cancelled"
    assert resume_store.get_persistent_run(run["runId"], "team-a")["status"] == "cancelled"
    resume_store.close()
    cancel_store.close()


def test_execution_gate_transitions_are_persisted_at_run_boundary(tmp_path):
    store = FowStore(tmp_path / "gated.db")
    controller = PersistentRunController(store)
    run = controller.create(team_id="team-a", title="gated", tasks=[{"taskId": "task-1"}])
    run_id = run["runId"]

    observed = controller.observe(
        run_id,
        {"revision": "r1", "status": "ready"},
        evidence_id="obs-1",
        environment_digest="env-1",
        actor="observer-1",
    )
    suggested = controller.suggest(
        run_id,
        {"action": "run-local", "taskId": "task-1"},
        actor="reviewer-1",
    )
    approved = controller.approve(
        run_id,
        scope="local",
        actor="operator-1",
        authority="operator",
        rollback=RollbackPlan("restore", "checkpoint-1"),
    )
    dispatched = controller.dispatch_local(
        run_id,
        environment_digest="env-1",
        actor="operator-1",
        authority="operator",
        execute=lambda: {"taskId": "task-1", "ok": True},
        rollback=lambda _: None,
    )
    assert observed["gate"]["stage"] == GateStage.OBSERVE.value
    assert suggested["gate"]["stage"] == GateStage.SUGGEST.value
    assert approved["gate"]["approval"]["scope"] == "local"
    assert dispatched["gate"]["stage"] == GateStage.DISPATCH_LOCAL.value
    assert dispatched["gate"]["resultDigest"]
    assert [entry["eventType"] for entry in store.get_persistent_run_events(run_id)] == [
        "gate.observe",
        "gate.suggest",
        "gate.approve:local",
        "gate.dispatch-local",
    ]
    replay = controller.suggest(
        run_id,
        {"action": "run-local", "taskId": "task-1"},
        actor="reviewer-1",
        event_id=f"{run_id}:gate:suggest:{digest_json({'action': 'run-local', 'taskId': 'task-1'})}",
    )
    assert replay["gate"] == dispatched["gate"]
    store.close()


def test_remote_and_release_are_disabled_but_attempts_are_audited(tmp_path):
    store = FowStore(tmp_path / "disabled-gates.db")
    controller = PersistentRunController(store)
    run = controller.create(team_id="team-a", title="disabled", tasks=[])
    with pytest.raises(GateError, match="dispatch-remote is disabled"):
        controller.authorize_remote(run["runId"], actor="operator-1", authority="remote-operator")
    with pytest.raises(GateError, match="release is disabled"):
        controller.authorize_release(run["runId"], actor="release-1", authority="release-manager")
    events = store.get_persistent_run_events(run["runId"])
    assert [item["eventType"] for item in events] == [
        "gate.dispatch-remote.disabled",
        "gate.release.disabled",
    ]
    assert store.get_persistent_run(run["runId"])["gate"] == {}
    store.close()


def test_gate_observe_suggest_and_approve_api_routes_persist_state(tmp_path):
    store = FowStore(tmp_path / "gate-api.db")
    api = FowApi(store, team_id="team-a", actor="api-user")
    status, run = api.dispatch(
        "POST",
        "/api/v2/persistent-runs",
        {"title": "gate api", "tasks": [{"taskId": "task-1"}]},
    )
    assert status == 201
    run_id = run["runId"]
    status, observed = api.dispatch(
        "POST",
        f"/api/v2/persistent-runs/{run_id}/gate/observe",
        {"evidence": {"revision": "r1"}, "evidenceId": "obs-1", "environmentDigest": "env-1"},
    )
    assert status == 200 and observed["gate"]["stage"] == "observe"
    status, suggested = api.dispatch(
        "POST",
        f"/api/v2/persistent-runs/{run_id}/gate/suggest",
        {"suggestion": {"action": "run-local"}},
    )
    assert status == 200 and suggested["gate"]["stage"] == "suggest"
    status, approved = api.dispatch(
        "POST",
        f"/api/v2/persistent-runs/{run_id}/gate/approve",
        {
            "scope": "local",
            "authority": "operator",
            "rollback": {"action": "restore", "checkpoint": "checkpoint-1"},
        },
    )
    assert status == 200 and approved["gate"]["approval"]["scope"] == "local"
    store.close()


def test_failed_suggest_event_id_can_retry_after_observation(tmp_path):
    store = FowStore(tmp_path / "gate-retry.db")
    controller = PersistentRunController(store)
    run = controller.create(team_id="team-a", title="gate retry", tasks=[])

    with pytest.raises(GateError, match="suggest requires current observation"):
        controller.suggest(run["runId"], {"action": "run-local"}, actor="reviewer-1", event_id="suggest-1")
    assert store.get_persistent_run_events(run["runId"]) == []

    controller.observe(
        run["runId"],
        {"revision": "r1"},
        evidence_id="obs-1",
        environment_digest="env-1",
        actor="observer-1",
    )
    retried = controller.suggest(
        run["runId"], {"action": "run-local"}, actor="reviewer-1", event_id="suggest-1"
    )
    assert retried["gate"]["stage"] == GateStage.SUGGEST.value
    assert [item["eventId"] for item in store.get_persistent_run_events(run["runId"])] == [
        f"{run['runId']}:gate:observe:obs-1",
        "suggest-1",
    ]
    store.close()


def test_gate_event_id_conflict_is_rejected(tmp_path):
    store = FowStore(tmp_path / "gate-event-conflict.db")
    controller = PersistentRunController(store)
    run = controller.create(team_id="team-a", title="gate conflict", tasks=[])
    controller.observe(
        run["runId"],
        {"revision": "r1"},
        evidence_id="obs-1",
        environment_digest="env-1",
        actor="observer-1",
    )
    controller.suggest(
        run["runId"], {"action": "run-local"}, actor="reviewer-1", event_id="suggest-1"
    )

    with pytest.raises(StoreError, match="already used by a different command"):
        controller.suggest(
            run["runId"], {"action": "run-remote"}, actor="reviewer-1", event_id="suggest-1"
        )
    assert store.get_persistent_run(run["runId"])["gate"]["suggestionDigest"] == digest_json(
        {"action": "run-local"}
    )
    store.close()


def test_persistent_event_id_conflict_is_rejected_for_worker_replays(tmp_path):
    store = FowStore(tmp_path / "event-conflict.db")
    controller = PersistentRunController(store)
    run = controller.create(team_id="team-a", title="event conflict", tasks=[{"taskId": "task-1"}])
    controller.worker_finished(
        run["runId"], task_id="task-1", result={"ok": True}, event_id="worker-1"
    )

    with pytest.raises(StoreError, match="event id is already used by a different event"):
        controller.worker_finished(
            run["runId"], task_id="task-1", status="failed", reason="changed", event_id="worker-1"
        )
    assert len(store.get_persistent_run_events(run["runId"])) == 1
    store.close()


def test_gate_state_and_event_commit_together(tmp_path, monkeypatch):
    store = FowStore(tmp_path / "gate-transaction.db")
    controller = PersistentRunController(store)
    run = controller.create(team_id="team-a", title="gate transaction", tasks=[])
    append = store.append_persistent_run_event

    def fail_gate_event(run_id, payload, team_id=None):
        if payload.get("eventType") == "gate.observe":
            raise StoreError("event write failed")
        return append(run_id, payload, team_id)

    monkeypatch.setattr(store, "append_persistent_run_event", fail_gate_event)
    with pytest.raises(StoreError, match="event write failed"):
        controller.observe(
            run["runId"],
            {"revision": "r1"},
            evidence_id="obs-1",
            environment_digest="env-1",
            actor="observer-1",
        )
    assert store.get_persistent_run(run["runId"])["gate"] == {}
    assert store.get_persistent_run_events(run["runId"]) == []
    store.close()


def test_failed_local_dispatch_persists_blocked_and_duplicate_event_is_safe(tmp_path):
    db = tmp_path / "dispatch-failure.db"
    store = FowStore(db)
    controller = PersistentRunController(store)
    run = controller.create(team_id="team-a", title="dispatch failure", tasks=[])
    controller.observe(
        run["runId"],
        {"revision": "r1"},
        evidence_id="obs-1",
        environment_digest="env-1",
        actor="observer-1",
    )
    controller.suggest(run["runId"], {"action": "run-local"}, actor="reviewer-1")
    controller.approve(
        run["runId"],
        scope="local",
        actor="operator-1",
        authority="operator",
        rollback=RollbackPlan("restore", "checkpoint-1"),
    )
    calls = []

    def execute():
        calls.append("execute")
        raise RuntimeError("boom")

    with pytest.raises(GateError, match="local dispatch failed"):
        controller.dispatch_local(
            run["runId"],
            environment_digest="env-1",
            actor="operator-1",
            authority="operator",
            execute=execute,
            rollback=lambda _: None,
            event_id="dispatch-fail-1",
        )
    blocked = store.get_persistent_run(run["runId"])
    assert blocked["gate"]["stage"] == GateStage.BLOCKED.value
    assert blocked["gate"]["blockedReason"] == "local dispatch failed: RuntimeError"
    store.close()

    reopened = FowStore(db)
    controller = PersistentRunController(reopened)
    replay = controller.dispatch_local(
        run["runId"],
        environment_digest="env-1",
        actor="operator-1",
        authority="operator",
        execute=execute,
        rollback=lambda _: None,
        event_id="dispatch-fail-1",
    )
    assert replay["gate"]["stage"] == GateStage.BLOCKED.value
    assert calls == ["execute"]
    reopened.close()


def test_failed_worker_finished_event_is_persisted_and_not_replayed_after_restart(tmp_path):
    db = tmp_path / "worker-failure.db"
    store = FowStore(db)
    controller = PersistentRunController(store)
    run = controller.create(team_id="team-a", title="worker failure", tasks=[{"taskId": "task-1"}])

    with pytest.raises(StoreError, match="unsupported worker_finished status"):
        controller.worker_finished(run["runId"], task_id="task-1", status="invalid", event_id="worker-fail-1")
    failed_event = store.get_persistent_run_events(run["runId"])[0]
    assert failed_event["processedAt"]
    assert failed_event["failureReason"] == "unsupported worker_finished status"
    store.close()

    reopened = FowStore(db)
    controller = PersistentRunController(reopened)
    with pytest.raises(StoreError, match="unsupported worker_finished status"):
        controller.worker_finished(
            run["runId"], task_id="task-1", status="succeeded", event_id="worker-fail-1"
        )
    state = reopened.get_persistent_run(run["runId"])
    assert state["tasks"][0]["status"] == "queued"
    assert len(reopened.get_persistent_run_events(run["runId"])) == 1
    reopened.close()
