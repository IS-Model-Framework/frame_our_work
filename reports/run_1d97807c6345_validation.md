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

## Changes

- `fow.__version__` now uses `fow.update.APP_VERSION`, keeping the public Python
  version aligned with the API and package version.
- Appearance assertions use `APP_VERSION` and retain the existing strict UI
  assertions.
- Browser fixtures wait for `/api/v2/health` before yielding a live server and
  report the URL, timeout, thread state, and last startup error instead of
  surfacing an opaque browser connection refusal.

## Verification and remaining risks

- Focused command: `python -m pytest tests/test_appearance_settings.py
  tests/test_memory_refresh_ui.py tests/test_memory_refresh_e2e.py -q`.
- Before this patch: 2 appearance failures and 19 passes; memory-refresh UI and
  E2E tests passed.
- After the patch: focused appearance and memory-refresh UI tests pass, and the
  full `python -m pytest -q` result is `305 passed, 1 skipped in 286.54s`; the
  skip is the existing missing local Windows EXE fixture.
- `python -m pytest tests/test_appearance_settings.py
  tests/test_memory_refresh_ui.py tests/test_web_resilience.py -q` passes with
  `8 passed`; Ruff passes on all touched files and `git diff --check` is clean.
- A repository-wide Ruff run still reports the pre-existing unused `json` import
  in `fow/team_data.py`; it is outside this bounded validation patch.
- The original untraceable full-suite connection refusal remains unconfirmed as
  a reproducible failure; the new startup check now reports its URL, timeout,
  thread state, and last connection error if it recurs.
