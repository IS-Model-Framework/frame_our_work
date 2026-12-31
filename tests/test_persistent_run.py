from fow.api.http import FowApi
from fow.persistent_run import PersistentRunController
from fow.store import FowStore


def test_worker_finished_is_idempotent_and_durable(tmp_path):
    db = tmp_path / "persistent.db"
    store = FowStore(db)
    controller = PersistentRunController(store)
    run = controller.create(
        team_id="team-a",
        title="ownership",
        tasks=[{"taskId": "task-a", "title": "observe"}, {"taskId": "task-b", "title": "review"}],
    )

    first = controller.worker_finished(
        run["runId"],
        task_id="task-a",
        result={"ok": True},
        next_actions=[{"id": "review-local", "title": "Review locally"}],
        event_id="finished-a",
    )
    replay = controller.worker_finished(
        run["runId"],
        task_id="task-a",
        result={"ok": False},
        next_actions=[{"id": "different"}],
        event_id="finished-a",
    )
    assert first["status"] == replay["status"] == "running"
    assert [task["status"] for task in replay["tasks"]] == ["succeeded", "queued"]
    assert replay["nextActions"] == [{"id": "review-local", "title": "Review locally"}]
    assert replay["processedEventIds"] == []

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
    replay = controller.review_checkpoint(
        run["runId"],
        task_id="blocked",
        status="approved",
        payload={"gate": "different"},
        event_id="review-1",
    )
    assert state["checkpoints"] == replay["checkpoints"]
    assert replay["checkpoints"][0]["payload"] == {"status": "pending", "gate": "human-review"}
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
