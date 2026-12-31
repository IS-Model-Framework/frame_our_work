# PR22 FOW Core Acceptance Report

Date: 2027-01-01
Branch: `qihang/fix-persistent-run-lifecycle-routes`
Scope: local FOW Persistent Run lifecycle routes and their SQLite store transition contract.

## Change under test

- `fow/store.py` performs the lifecycle read, validation, and status-conditional update in one `BEGIN IMMEDIATE` transaction. The update checks both run/team identity and the allowed source states, so a `cancel` transition cannot be overwritten by a later `resume`.
- `tests/test_persistent_run.py` uses two SQLite connections. Each round reads and asserts the same `paused` snapshot on both connections, releases a snapshot barrier, releases a submit barrier, runs `resume` and `cancel`, and asserts the final persisted status is `cancelled`.
- The concurrency regression runs five rounds to cover scheduling variation while keeping the test deterministic and bounded.

## Test evidence

Commands were run from the PR22 worktree on 2027-01-01:

| Check | Result |
| --- | --- |
| `python -m pytest tests/test_persistent_run.py -q` | 15 passed in 1.69s |
| `python -m pytest tests/test_persistent_run.py tests/test_runtime_adapter.py tests/test_runtime_orchestration.py tests/test_run_observability_v11.py server/test_serve_service.py -q` | 31 passed in 3.81s |
| `python -m pytest -q` | 374 passed, 1 skipped in 215.87s; skip: `tests/test_app_update.py:185` (local Windows EXE build unavailable) |
| `python -m ruff check fow/store.py tests/test_persistent_run.py` | passed |
| `python -m compileall -q fow server tests` | passed |
| `git diff --check` | passed |

Full Ruff was also run with `python -m ruff check .`. It reports 16 pre-existing findings, all outside the PR22 modified files: `fow/team_data.py` (F401), `packaging/windows/make_icon.py` (I001 and F401), `server/test_serve_service.py` (I001), `tests/test_cognitive_review_hub.py` (F401), `tests/test_desktop_projects_tasks.py` (nine E702 findings), and `tests/test_team_scope_backend.py` (I001 and F841).

## Acceptance boundary

This report covers the local FOW acceptance path, including the `/api/v2/runs/prun_...` lifecycle aliases for pause, resume, and cancel. Team Hub has no Persistent Run lifecycle storage or remote pause/resume/cancel API in this scope; worker scheduling and remote cancellation are not claimed by this report.

No merge or publish was performed. The next action is read-only FOW Quality Gate acceptance against the pushed PR22 head.
