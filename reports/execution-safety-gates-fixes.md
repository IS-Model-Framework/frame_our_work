# Execution safety gates: PR #10 review fixes

## Scope

This patch stays on `qihang/execution-safety-gates` and does not start remote work, release anything, or merge PR #10.

## Implemented

- Gate evidence writes now use SQLite compare-and-set on `works.version`. A stale transition returns HTTP 409 with the deterministic error `execution gate conflict: refresh and retry`; accepted transitions append evidence and advance the work version in the same transaction.
- `sharing.work_record()` now includes a redacted `executionGate` projection containing the current stage, evidence digest/id, and compact audit entries. The projection is derived from persisted evidence, so it survives a store restart and is available to `TeamSession` sync.
- Flex `submit` and `export` now invoke `ExecutionGate.dispatch_local` around their real SkyPilot launch/filesystem export mutations. Missing approval, actor/authority mismatch, stale state, or failed execution blocks the mutation; a blocked operation is not silently retried. Remote/release API actions remain authorization-only and do not start work.

## Evidence

- Focused/relevant: `python -m pytest tests/test_execution_gate_api.py tests/test_flex.py tests/test_team_server.py tests/test_http.py tests/test_orchestration.py tests/test_runtime_orchestration.py -q` -> `49 passed`.
- Full suite: `python -m pytest -q` -> `314 passed, 1 skipped, 2 failed`. The failures are pre-existing appearance/version assertions expecting `0.13.3` while the live health/UI reports `0.13.4`; the skipped test requires a local Windows EXE build.
- New regression coverage: concurrent stale suggestions produce one 200 and one 409; gate projection survives close/reopen; blocked Flex submit cannot reach the launch mock; failed local export requires explicit re-observation before retry.

## Remaining risks

- Full-suite appearance/version failures remain outside this bounded gate change.
- The Flex rollback callback is the existing named rollback contract placeholder; this patch records blocked failure and requires explicit re-observation but does not implement provider-specific job cancellation.

## PR status

Branch: `qihang/execution-safety-gates` targeting `main`; PR #10 remains open and unmerged. Push the fix commit, then re-check PR state and review this artifact before merge.
