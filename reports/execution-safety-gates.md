# Execution Safety Gates

## Change surface

- `fow/execution_gates.py` adds the bounded policy object and immutable state records.
- `fow/api/http.py` persists gate snapshots as work evidence and exposes `GET /api/v2/works/{id}/execution-gate` plus scoped transition POSTs under `/execution-gate/{observe,suggest,approve,dispatch-local,dispatch-remote,release,block}`.
- `tests/test_execution_gates.py` covers transitions, authority, evidence binding, audit entries, rollback, and blocked-work recovery.
- `tests/test_execution_gate_api.py` covers persistence across API restart and the no-side-effect remote/release authorization path.

## Implementation

The allowed path is `observe -> suggest -> dispatch-local -> dispatch-remote -> release`.
Observation and suggestion only compute digests and append audit records. Each mutating step requires an explicit scoped approval, matching evidence and environment digests, and a rollback plan. Gate snapshots are written as untrusted `execution_gate` evidence in the existing work ledger, so restart/reconcile reads the latest state from SQLite. Remote dispatch and release are authorization-only transitions with `started: false`; no remote job or release adapter is invoked by this change.

Local execution receives an explicit callback. A failed callback invokes the rollback callback, records the failure, and moves the work to `blocked`. A blocked work item cannot be silently retried: it must produce new observation evidence from a different environment digest before entering the gate again.

## Verification

Focused tests: `python -m pytest tests/test_execution_gates.py tests/test_execution_gate_api.py -q`.

Relevant existing orchestration tests remain the next regression surface: `python -m pytest tests/test_orchestration.py tests/test_runtime_orchestration.py -q`.

## Artifact and delivery status

The report is this file. No remote jobs, remote dispatches, releases, or external artifacts were started. Branch and commit are reported by the coordinator after local verification; PR creation remains pending coordinator direction.

## Remaining risks and next action

The policy is wired into `PersistentRunController.observe`, `suggest`, `approve`, and `dispatch_local`; gate state is persisted in `persistent_runs.gate_state_json` and gate commands are recorded in the persistent run event ledger. Remote and release attempts remain disabled by default and are recorded as auditable events. Next action is coordinator review of the local adapter boundary and, if accepted, a follow-up integration for lease/fencing without enabling remote execution.
