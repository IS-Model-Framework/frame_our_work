# Validation report: run_1d97807c6345

## Failures

- Appearance tests failed because the checks still expected `0.13.3`, while the
  current package metadata, API health response, update module, and frontend
  runtime are `0.13.4`.
- The root cause was a stale duplicated version value in `fow.__version__` and
  version-sensitive test literals, not an appearance behavior regression.
- The memory-refresh UI failure was reported as `ERR_CONNECTION_REFUSED` in the
  original full-suite run, but that run did not preserve a stack, URL, or
  service log. The focused UI and E2E suites reproduce successfully locally, so
  there is no evidence for a memory-refresh product defect.
- The Wave 1 artifact Toast timeout was caused by the test asserting UI state
  before the routed overview, retention-preview, and artifact-content requests
  had completed; teardown could then close the service while an overview
  handler was still in `route.fetch()`. Response synchronization fixes the
  ordering without weakening any Toast, status, download, or security checks.

## Changes

- `fow.__version__` now uses `fow.update.APP_VERSION`, keeping the public Python
  version aligned with the API and package version.
- Appearance assertions use `APP_VERSION` and retain the existing strict UI
  assertions.
- Browser fixtures wait for `/api/v2/health` before yielding a live server and
  report the URL, timeout, thread state, and last startup error instead of
  surfacing an opaque browser connection refusal. The startup wait is inside
  each fixture's `try` block so a failed wait still runs server cleanup.
- `wait_for_local_server` bounds each health request and retry sleep by the
  caller's remaining total timeout; a short timeout cannot be exceeded by the
  fixed 0.5-second request timeout.
- The Wave 1 artifact test waits for the overview, retention preview, and
  artifact content responses before asserting UI Toasts/downloads. This keeps
  assertions strict while preventing teardown from racing an in-flight
  `/api/v2/overview` route fetch.

## Verification and remaining risks

- Focused command: `python -m pytest tests/test_appearance_settings.py
  tests/test_memory_refresh_ui.py tests/test_memory_refresh_e2e.py -q`.
- Before this patch: 2 appearance failures and 19 passes; memory-refresh UI and
  E2E tests passed.
- After the patch: `python -m pytest tests/test_appearance_settings.py
  tests/test_memory_refresh_ui.py tests/test_web_resilience.py
  tests/test_ui_wave1.py::test_wave1_artifact_content_download_security_and_retention_preview -q`
  passes with `9 passed in 88.18s`; the exact Wave 1 artifact test also passes
  in three consecutive runs (`20.50s`, `15.40s`, and `18.39s`).
- `python -m pytest tests/test_ui_wave1.py -q` passes with `4 passed in 79.92s`.
- The full `python -m pytest -q` result is `305 passed, 1 skipped in 546.90s`;
  the skip is the existing missing local Windows EXE fixture.
- `python -m ruff check fow/__init__.py tests/test_appearance_settings.py
  tests/test_memory_refresh_ui.py tests/test_web_resilience.py
  tests/web_test_support.py tests/test_ui_wave1.py` passes, and
  `git diff --check` is clean.
- A repository-wide Ruff run still reports the pre-existing unused `json` import
  in `fow/team_data.py`; it is outside this bounded validation patch.
- The original untraceable full-suite connection refusal remains unconfirmed as
  a reproducible failure; the new startup check now reports its URL, timeout,
  thread state, and last connection error if it recurs.

## PR7 rebase validation

- Rebased `qihang/validation-fixes` onto `origin/main` at
  `4c39b798ac185f98cc9b64a48576c9ac896b2aac`; the reviewed fixes remain the
  only branch changes relative to that base.
- Focused appearance, memory-refresh, web-resilience, and artifact command:
  `9 passed in 77.74s`.
- `python -m pytest tests/test_ui_wave1.py -q` passed three times:
  `4 passed` in `61.95s`, `76.27s`, and `82.26s`.
- Full `python -m pytest -q`: `320 passed, 1 skipped in 455.02s`; the skip is
  the existing missing local Windows EXE fixture.
- Touched-file Ruff passed, `git diff --check` passed, and both
  `git merge-base --is-ancestor origin/main HEAD` and `git merge-tree --write-tree
  origin/main HEAD` completed successfully.
- GitHub checks are not reported for the branch in this environment; Quality
  Gate Bot must re-run policy gating after the force-with-lease push.
