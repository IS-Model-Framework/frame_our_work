---
version: 1
slug: "fow-web-index-html"
primary_target: "fow/web/index.html"
related_targets: ["fow/web/styles.css","fow/web/graph.css","fow/web/workspace.css","fow/web/app.js","fow/web/workspace.js","fow/web/monitor.js","fow/web/operations.js"]
---

# Frame Our Work — Workbench Surface Brief

- **Mode:** Operate
- **Scope:** Full desktop workbench UI (`fow/web/index.html`, `styles.css`, `graph.css`, `workspace.css`, `app.js`, `workspace.js`, `monitor.js`, `operations.js`, `chart.js`, `icon.svg`, `fow.ico`, plus `assets/icon.svg`, `assets/fow.ico`, `packaging/windows/make_icon.py`) and local template editing endpoint in `fow/api/http.py` (without touching `server/` or DingTalk auth/sync).
- **Audience & Job:** ML systems, compiler, and TPU kernel engineers operating contract-driven optimization (PallasKernels Flex Attention on TPU v6e-1) and deterministic regression verification (LLOScope / JAX compatibility) on Windows desktop (WebView2, 1380×900 down to narrow 840px / mobile 390px) in Chinese with English technical identifiers.
- **Confirmed User Requirements:**
  1. Dual-theme Light / Dark switchable workbench (persisted, matching daytime & dark IDE scenes), with Catppuccin Icons automatically adapting between Catppuccin Latte (Light) and Catppuccin Mocha (Dark) semantic pastel palettes.
  2. Authentic Catppuccin Icons across every functional area, sidebar, action, workflow stage, asset type, and redesigned app mark (`icon.svg` + multi-resolution `fow.ico`).
  3. Complete overhaul of Template Catalog, direct visual Template Editing & version derivation, Live Work workflow execution studio (non-blocking interactive DAG + right-side Stage Inspector), and Monitoring dashboards (TPU Monitor + Operations + Execution Telemetry).
  4. Do not touch `server/` or DingTalk login/sync endpoints. Keep all existing contract-freeze/executor safety gates and E2E/unit test contracts passing.

## Direction contract

THESIS: Frame Our Work is a precision engineering specification workbench ("Nordic Spec") where contracts, DAG topologies, and hardware telemetry read like an unmistakable functional specification sheet — refusing the generic purple-on-white SaaS dashboard and cluttering stacked modals.

OWN-WORLD: Architectural dual-theme matte neutral surfaces (Light: `#eef0f4` ground, `#e5e8ee` rail, `#ffffff` crisp flush modules, `#cfd5e0` 1px structural borders; Dark: `#16181f` ground, `#111319` rail, `#1d2029` flush modules, `#2d3240` 1px borders), single elevation via hairline borders (no border+shadow ghost cards), tabular-numerals typography, and official Catppuccin Latte/Mocha semantic pastel accents strictly serving state, data series, and authentic 16×16 Catppuccin Icons across every feature and the framed-graph app mark.

STORY: On arrival, an engineer immediately sees which tasks need confirmation, which TPU jobs or regressions are running, and how each business template is structured; opening any template, draft, or active work reveals the exact numbered stage DAG with live color-coded paths alongside a non-blocking right-side inspector to configure versions, Agent models, skills, and experience nodes or audit Roofline/regression evidence.

FIRST VIEWPORT: Fixed 224px matte navigation rail (new framed-graph Catppuccin app mark, primary create action, icon-led navigation, recent runs, workspace footer with Light/Dark theme toggle) paired with a 50px crisp top bar (breadcrumb, exports, profile badge, refresh) and structured main workspace: hub filter bar + collapsible business task groups, or inside templates/works a 4-column flush KPI strip over a full-width dot-grid interactive DAG canvas (registered numbered stages, state-encoded Bezier connectors, floating zoom bar) docked beside a 350px inline Stage Inspector.

FORM: Nordic Spec · Precision Industrial Spec Sheet (candidate 6 of 7 grounded directions, raised with registered fixed-scale stage alignment from botanical folio, frameless full-width DAG canvas from vertical feed, and state-carrying topology paths from guide map), seed:9b90ce66204cf421. Signature move: Interactive state-encoded DAG canvas with registered numbered stage plates and zero-modal inline right-side stage editor/inspector, anchored by unified Catppuccin semantic iconography across both Light and Dark themes.

FINISH: unreviewed and undocumented is unfinished; this build ends with the finish review, the verdict, DESIGN.md, and every shipping raster carrying its provenance
