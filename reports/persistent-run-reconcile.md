# Persistent Run Reconcile

## Repo change surface

- `fow/store.py`: adds `persistent_runs`, `persistent_run_tasks`, `persistent_run_events`, and `persistent_run_checkpoints`; exposes create/read/list, event append, heartbeat, checkpoint, and reconcile APIs.
- `fow/persistent_run.py`: adds `PersistentRunController` for create, worker-finished, heartbeat, review-checkpoint, and reconcile commands.
- `fow/runtime.py` and `fow/__init__.py`: expose the controller through the runtime and package surface.
- `fow/api/http.py`: adds `/api/v2/persistent-runs` plus `/api/v2/runs/prun_...` aliases for read, events, heartbeat, review checkpoint, reconcile, and gate observe/suggest/approve.
- `tests/test_persistent_run.py`: covers durable replay, blocked-task isolation, review checkpoint idempotency, heartbeat visibility, and API routing.

## Design

The persistent run is a local control-plane projection. Its backlog, next actions, task status, worker heartbeat, worker result, artifact references, event processing marker, and review checkpoints are durable SQLite state. `worker_finished`, heartbeat, and review events are keyed by `(run_id, event_id)`; duplicate events return the original record and are not re-applied. Reconcile processes unhandled events once, derives the run status, and reports `readyTasks` and `blockedTasks` without starting a worker or changing the task graph.

Blocked tasks remain visible and isolated. If another task is queued or running, the run remains runnable; the run becomes `blocked` only when no task can proceed. A failed task is terminal for this bounded model. Artifact references are retained on the task and can point to the existing Run/Artifact records; artifact creation or release is outside this change.

Gate commands validate and transition in memory before their event is recorded. A failed local dispatch persists the `blocked` gate state before recording the failed transition, so replaying its event ID cannot execute the local adapter again. A `worker_finished` event that fails reconciliation is marked processed with its failure reason; retrying the same event ID returns the recorded failure without reapplying the task update.

Reusing a gate event ID with different command type, actor, authority, or command data is rejected rather than treated as a successful replay.

## Later gates

| Gate | Current scope | Later requirement |
| --- | --- | --- |
| observe | Implemented through event/heartbeat persistence and `ExecutionGate.observe` | Connect authenticated event producers and projection cursors |
| suggest | Implemented as durable `nextActions` plus `ExecutionGate.suggest` | Add policy-backed ranking and approval semantics |
| dispatch-local | Implemented only through an explicit caller-provided local adapter and rollback callback | Add lease/fencing and worker lifecycle integration |
| dispatch-remote | Not implemented | Add server authority, remote lease, credentials, and worker quarantine |
| release | Not implemented | Add approval, apply journal, crash reconciliation, and release gate |

No remote dispatch, release, or self-modifying loop is introduced by this change.

## Execution-gate integration

`PersistentRunController.observe()` persists an `observe` gate transition with evidence and environment digests. `suggest()` requires the current observation and persists the suggestion digest; `approve(scope="local")` records the scoped rollback plan and matching evidence. `dispatch_local()` invokes the caller-provided local adapter only after the matching approval, environment, actor, authority, and rollback checks pass; a failed adapter invokes rollback and leaves the gate blocked. Repeating a gate command with the same event ID returns the persisted state without executing the transition again.

`authorize_remote()` and `authorize_release()` are disabled by default at this boundary. Each attempt appends an auditable disabled event and raises `GateError`; no remote job or release adapter is called. The underlying `ExecutionGate` contract remains available for a later explicitly configured adapter, but this Persistent Run product path does not enable either transition.

## Artifact and delivery status

No remote jobs, remote dispatches, releases, or external artifacts were started. Branch `qihang/persistent-run-reconcile` is pushed at the latest local head; the stacked PR is open against the standalone execution-gates PR. Focused checks are reported by the coordinator; GitHub checks remain separate from this local regression.
