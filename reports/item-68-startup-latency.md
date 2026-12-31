# Item 68: FOW startup latency diagnosis

Measurement timestamp: 2026-12-31 19:09 CST (Windows, PowerShell).

## Scope and environment

- FOW version: `0.13.4` from `pyproject.toml`.
- Revision under test: `9475c8e` before the fix; working tree after the fix.
- Python: `3.14.2`; NumPy `2.4.1`; pytest `8.4.2`; Ruff `0.14.1`.
- Entry point: `python fow_app.py --no-server --no-browser --db <temporary db>`.
- The team/network path was not used; all measurements are local mode with a disposable SQLite database.

## Reproduction

The baseline command was run four times with a new temporary database each time. The process-ready line is printed after `load_client_config`, `FowStore`, `serve`, and `FowApi` construction.

| run | process ready |
| --- | ---: |
| cold sample | 1094.30 ms |
| warm 1 | 699.72 ms |
| warm 2 | 871.62 ms |
| warm 3 | 908.17 ms |

The same endpoint probe showed `/bots` at 404.01-521.06 ms and `/bots/activity` at 404.01-548.58 ms across the four runs. `/templates` returned 370,953 bytes in 26.52-58.24 ms. The process itself was ready before these requests, so the dominant visible startup delay was in the first-page request barrier rather than server bind or SQLite schema creation.

## Evidence and root cause

`fow/web/app.js:startWorkspace` awaited 11 API requests before the first render: config/session, health, models, flex, templates, overview, bots, bot activity, compare, and update. The two bot requests both call `FowApi._list_bots()`; the profile of each request showed:

- `23` calls to `memory_refresh.status_for_bot`.
- `96`/`92` SQLite connection calls and `207`/`191` SQLite execute calls.
- `0.407 s` for `GET /api/v2/bots` and `0.384 s` for `GET /api/v2/bots/activity` in `cProfile`.
- The repeated cost is in `memory_refresh.status_for_bot -> status_for -> connect`, not network I/O or template rendering.

The Bot and Monitor navigation paths already call `loadBotsData()` and `loadMonitorData()` on demand. The minimum fix removes bot, activity, and compare from the initial `Promise.all`; those pages continue to fetch their data when opened.

## Validation

Using the same local server, in-memory database, Edge headless browser, and request instrumentation:

| build | initial API requests | first rendered page |
| --- | ---: | ---: |
| baseline | 11 | 1585.03 ms |
| fixed | 8 | 1112.05 ms |

This is a 29.8% reduction in measured first render. The fixed request list contains no `/bots`, `/bots/activity`, or `/runs/compare`; entering Bot or Monitor still triggers the existing on-demand loaders.

### Runtime request-order evidence

The Playwright request listener in `tests/test_startup_latency.py` recorded these paths from the fixed runtime:

```text
startup_api_paths=['/api/v2/server/config', '/api/v2/server/session', '/api/v2/health', '/api/v2/models', '/api/v2/flex', '/api/v2/templates', '/api/v2/overview', '/api/v2/app/update']
bots_view_api_paths=['/api/v2/bots', '/api/v2/bots/activity']
monitor_view_api_paths=['/api/v2/runs/compare', '/api/v2/bots', '/api/v2/bots/activity', '/api/v2/bots', '/api/v2/bots/activity']
```

The first rendered page has no Bot or compare requests. Opening Bot requests its two Bot endpoints, and opening Monitor requests compare plus the existing Bot loaders; the repeated Bot pair reflects the current Monitor navigation path and is outside this minimum startup fix.

Tests:

- `python -m pytest tests/test_startup_latency.py -q`: 1 passed.
- `python -m pytest tests/test_ui_redesign_v2.py -q`: 5 passed.
- `python -m pytest tests/test_memory_refresh_ui.py -q`: 3 passed, including Playwright UI coverage.
- Combined focused run: 9 passed in 38.23 s.
- `ruff check tests/test_startup_latency.py`: passed.
- `ruff check fow fow_app.py tests/test_startup_latency.py`: reports one pre-existing unrelated issue, `fow/team_data.py:6 F401 json imported but unused`.

## Remaining risks and unverified assumptions

- Headless Edge measures the local browser path, not native WebView2 window creation or Windows packaged executable startup.
- Team mode, TLS, and remote Hub latency were not included; this diagnosis isolates local startup.
- `/bots` remains expensive when the Bot or Monitor page is opened; this PR intentionally does not change that backend behavior.
- The process-ready samples are variable across OS cache state; no process-startup regression was observed, and the measurable improvement is the first-render request barrier.
