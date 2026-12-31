# Persistent Run Reconcile

## Repo change surface

- `fow/store.py`: adds `persistent_runs`, `persistent_run_tasks`, `persistent_run_events`, and `persistent_run_checkpoints`; exposes create/read/list, event append, heartbeat, checkpoint, and reconcile APIs.
- `fow/persistent_run.py`: adds `PersistentRunController` for create, worker-finished, heartbeat, review-checkpoint, and reconcile commands.
- `fow/runtime.py` and `fow/__init__.py`: expose the controller through the runtime and package surface.
- `fow/api/http.py`: adds `/api/v2/persistent-runs` plus `/api/v2/runs/prun_...` aliases for read, events, heartbeat, review checkpoint, and reconcile.
- `tests/test_persistent_run.py`: covers durable replay, blocked-task isolation, review checkpoint idempotency, heartbeat visibility, and API routing.

## Design

The persistent run is a local control-plane projection. Its backlog, next actions, task status, worker heartbeat, worker result, artifact references, event processing marker, and review checkpoints are durable SQLite state. `worker_finished`, heartbeat, and review events are keyed by `(run_id, event_id)`; duplicate events return the original record and are not re-applied. Reconcile processes unhandled events once, derives the run status, and reports `readyTasks` and `blockedTasks` without starting a worker or changing the task graph.

Blocked tasks remain visible and isolated. If another task is queued or running, the run remains runnable; the run becomes `blocked` only when no task can proceed. A failed task is terminal for this bounded model. Artifact references are retained on the task and can point to the existing Run/Artifact records; artifact creation or release is outside this change.

## Later gates

| Gate | Current scope | Later requirement |
| --- | --- | --- |
| observe | Implemented locally through event and heartbeat persistence | Connect authenticated event producers and projection cursors |
| suggest | Implemented as durable `nextActions` returned by reconcile | Add policy-backed ranking and approval semantics |
| dispatch-local | Not implemented | Add an explicit local dispatcher and lease/fencing contract |
| dispatch-remote | Not implemented | Add server authority, remote lease, credentials, and worker quarantine |
| release | Not implemented | Add approval, apply journal, crash reconciliation, and release gate |

No remote dispatch, release, or self-modifying loop is introduced by this change.
