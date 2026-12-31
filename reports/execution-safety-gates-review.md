# Execution Safety Gates Review Evidence

PR: #10 (`qihang/execution-safety-gates` -> `main`)

## Findings

### P1: Gate transitions are not compare-and-swap protected

`FowApi._execution_gate_action` reads the latest snapshot before `_save_execution_gate` writes a new evidence row. Two independent API clients can therefore accept the same transition from the same snapshot; in a reproduction, two concurrent `suggest` calls both returned `200` and produced three `execution_gate` evidence rows (observe plus two suggestions). The persisted latest snapshot contains only one of the accepted audit branches, so this is both a duplicate-transition and audit-loss risk.

Reproduction: two `FowApi(FowStore(the_same_db), ...)` instances synchronized with a barrier, then POST the same `execution-gate/suggest` request concurrently.

### P1: Reconcile projection drops gate state

`TeamSession.publish` sends `sharing.work_record(...)`, while `work_record` projects only the work summary fields. `execution_gate` evidence remains in the local SQLite ledger and is not included in the work record or the run-event sync stream, so a second device or a recovered team session cannot reconstruct the gate state from reconcile data.

Reproduction: persist an `execution-gate/observe` transition, call `work_record(store.get_work(work_id))`, and observe that the record has no gate field while local evidence contains `execution_gate`.

### P1: Existing remote/release transition points remain ungated

The new API route records gate transitions, but the existing Flex execution path still launches SkyPilot from `fow/packed/campaign.py:235` and exports from `fow/packed/campaign.py:297` without reading the persisted gate. The API `dispatch-local` route also calls an authorization-only lambda at `fow/api/http.py:171`, so it does not wrap a real local operation. This means the policy surface is testable but does not yet enforce the actual remote/release/local mutation points.

## Verification

- `python -m pytest tests/test_execution_gates.py tests/test_execution_gate_api.py tests/test_orchestration.py tests/test_runtime_orchestration.py tests/test_http.py tests/test_team_server.py -q` -> `38 passed`.
- Concurrent-transition reproduction -> `[200, 200]`, with `3` gate evidence rows.
- Reconcile projection reproduction -> local `execution_gate` evidence present, `work_record` contains no gate state.

## Recommended next action

Add a work-version/CAS check to gate snapshot persistence, include a redacted gate projection in the persistent sync contract, and invoke the gate check immediately before the real local/remote/release callbacks. Keep remote and release adapters disabled by default while those transition checks are introduced.
