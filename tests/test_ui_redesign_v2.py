"""Tests for FOW v2 UI Redesign HTTP adapter layer and frontend contracts."""

from __future__ import annotations

from pathlib import Path

import pytest

from fow import FowStore, providers
from fow.api.http import FowApi

WEB = Path(__file__).parents[1] / "fow" / "web"


@pytest.fixture
def api(monkeypatch, tmp_path):
    store = FowStore(tmp_path / "ui_v2.db")
    api = FowApi(store)
    api.executor.providers = providers.Providers(tmp_path)
    monkeypatch.setattr(api.regression, "describe", lambda: dict(revision="b" * 40))
    monkeypatch.setattr(
        api.regression,
        "execute",
        lambda c: dict(
            passed=True, cases=[dict(name="test_demo::test_ok", state="pass")], total=1, success=1
        ),
    )
    yield api
    api.executor.close()
    store.close()


def test_bots_list_create_and_code_only_invariants(api):
    status, data = api.dispatch("GET", "/api/v2/bots", None)
    assert status == 200
    assert data["bots"]
    assert set(data["domains"]) == {"PallasKernels", "LLOScope", "开源框架适配", "通用"}
    required_keys = {
        "bot_id",
        "version",
        "name",
        "description",
        "domain",
        "tags",
        "visibility",
        "soul",
        "memory_ref",
        "skills",
        "constraints",
        "execution_mode",
        "runtime",
        "code_entrypoint",
        "callable_bots",
        "acceptance_gate",
        "metrics_schema",
        "artifacts_schema",
        "runtime_stats",
    }
    assert required_keys.issubset(data["bots"][0].keys())

    # Reject code_only bot without code_entrypoint
    st, _ = api.dispatch(
        "POST",
        "/api/v2/bots",
        {"name": "Bad Code Bot", "execution_mode": "code_only"},
    )
    assert st == 400

    # Reject code_only bot carrying model or callable_bots
    st, _ = api.dispatch(
        "POST",
        "/api/v2/bots",
        {
            "name": "Bad Code Bot 2",
            "execution_mode": "code_only",
            "code_entrypoint": "fow.check:run",
            "callable_bots": ["flex-static"],
        },
    )
    assert st == 400

    # Create valid code_only Bot
    st, created = api.dispatch(
        "POST",
        "/api/v2/bots",
        {
            "bot_id": "custom-checker",
            "name": "HLO 静态校验 Bot",
            "domain": "PallasKernels",
            "execution_mode": "code_only",
            "code_entrypoint": "fow.packed.lower:check",
            "acceptance_gate": {"mode": "after_finish", "auto_checks": ["hlo_valid"]},
        },
    )
    assert st == 201
    assert created["bot"]["execution_mode"] == "code_only"
    assert created["bot"]["runtime"] is None

    # Create valid agent Bot
    st, agent_bot = api.dispatch(
        "POST",
        "/api/v2/bots",
        {
            "bot_id": "roofline-advisor",
            "name": "Roofline 调优顾问",
            "domain": "PallasKernels",
            "execution_mode": "agent",
            "callable_bots": ["custom-checker"],
            "acceptance_gate": {"mode": "before_start"},
        },
    )
    assert st == 201
    assert agent_bot["bot"]["execution_mode"] == "agent"
    assert agent_bot["bot"]["callable_bots"] == ["custom-checker"]

    # Query filtering works
    st, filtered = api.dispatch("GET", "/api/v2/bots?mode=code_only&q=custom-checker", None)
    assert st == 200
    assert [b["bot_id"] for b in filtered["bots"]] == ["custom-checker"]


def test_template_draft_and_structured_save_validation(api):
    # Deterministic prompt draft
    st, res = api.dispatch(
        "POST",
        "/api/v2/templates/draft",
        {"prompt": "优化 Flex Attention Packed16 的 TPU Roofline 并独立复测"},
    )
    assert st == 200
    draft = res["draft"]
    assert draft["name"]
    assert len(draft["bots"]) >= 5
    assert all("dependsOn" in b and "gateMode" in b for b in draft["bots"])

    # allowedBotIds filtering produces warnings when excluding bots
    st, restricted = api.dispatch(
        "POST",
        "/api/v2/templates/draft",
        {"prompt": "优化 Flex Attention", "allowedBotIds": ["flex-initial"]},
    )
    assert st == 200
    assert len(restricted["draft"]["bots"]) == 1
    assert restricted["warnings"]

    # Structured template save with cycle detection
    st, err = api.dispatch(
        "POST",
        "/api/v2/templates",
        {
            "name": "Cyclic Template",
            "bots": [
                {"id": "a", "botId": "flex-contract", "version": 1, "dependsOn": ["b"], "gateMode": "none"},
                {"id": "b", "botId": "flex-static", "version": 1, "dependsOn": ["a"], "gateMode": "none"},
            ],
        },
    )
    assert st == 400
    assert "环" in err["error"]

    # Reject agent override on code_only bot
    st, err = api.dispatch(
        "POST",
        "/api/v2/templates",
        {
            "name": "Bad Code Override",
            "bots": [
                {
                    "id": "c",
                    "botId": "flex-static",
                    "version": 1,
                    "dependsOn": [],
                    "gateMode": "none",
                    "runtime": {"model": "gpt-5"},
                }
            ],
        },
    )
    assert st == 400

    # Valid structured template saves cleanly and shows in GET /api/v2/templates
    st, saved = api.dispatch(
        "POST",
        "/api/v2/templates",
        {
            "name": "两步精简验收模板",
            "domain": "通用",
            "bots": [
                {"id": "plan", "botId": "flex-initial", "version": 2, "dependsOn": [], "gateMode": "before_start"},
                {"id": "check", "botId": "flex-static", "version": 1, "dependsOn": ["plan"], "gateMode": "after_finish"},
            ],
        },
    )
    assert st == 201
    assert saved["structured"] is True
    assert saved["graph"]["edges"] == [[0, 1]]

    st, catalog = api.dispatch("GET", "/api/v2/templates", None)
    assert st == 200
    assert any(item.get("label") == "两步精简验收模板" for item in catalog["catalog"])


def test_run_events_gates_roundtable_artifacts_compare_and_activity(api):
    st, work = api.dispatch(
        "POST",
        "/api/v2/works",
        {"title": "Attention Sim Benchmark", "objective": "降低 Attention 延迟", "targetRatio": 0.9},
    )
    assert st == 201
    wid = work["work_id"]
    st, frozen = api.dispatch(
        "POST",
        f"/api/v2/works/{wid}/contract/freeze",
        {"confirmed": True, "digest": work["draft"]["digest"], "version": work["version"]},
    )
    assert st == 200
    st, _ = api.dispatch("POST", f"/api/v2/works/{wid}/doctor", {})
    assert st == 200
    st, _ = api.dispatch("POST", f"/api/v2/works/{wid}/search", {})
    assert st == 200
    st, _ = api.dispatch("POST", f"/api/v2/works/{wid}/run", {})
    assert st == 200

    # Invite Bot into roundtable without mutating frozen contract dependsOn
    orig_graph = api.store.get_work(wid)["contract"]["budget"]["graph"]
    st, inv = api.dispatch(
        "POST",
        f"/api/v2/runs/{wid}/roundtable/invite",
        {"botId": "llo-diagnose", "reason": "协助归因"},
    )
    assert st == 201
    assert inv["member"]["source"] == "dynamic"
    assert api.store.get_work(wid)["contract"]["budget"]["graph"] == orig_graph

    # Gate decision: reject requires comment
    st, _ = api.dispatch(
        "POST",
        f"/api/v2/runs/{wid}/gates/archive/decision",
        {"attempt": 1, "action": "reject", "comment": "", "requestId": "req-1"},
    )
    assert st == 400

    # Gate reject freezes downstream and allows explicit retry
    st, rej = api.dispatch(
        "POST",
        f"/api/v2/runs/{wid}/gates/archive/decision",
        {"attempt": 1, "action": "reject", "comment": "需要补充数值误差核验", "requestId": "req-1"},
    )
    assert st == 200
    assert rej["downstreamFrozen"] is True
    assert rej["canRetry"] is True
    assert rej["nextAttempt"] == 2

    # Idempotent replay
    st, replay = api.dispatch(
        "POST",
        f"/api/v2/runs/{wid}/gates/archive/decision",
        {"attempt": 1, "action": "reject", "comment": "需要补充数值误差核验", "requestId": "req-1"},
    )
    assert st == 200 and replay.get("idempotent") is True

    # Events incremental pagination
    st, ev1 = api.dispatch("GET", f"/api/v2/runs/{wid}/events?afterSeq=0&limit=3", None)
    assert st == 200
    assert len(ev1["events"]) == 3
    assert ev1["hasMore"] is True
    st, ev2 = api.dispatch(
        "GET", f"/api/v2/runs/{wid}/events?afterSeq={ev1['nextCursor']}&limit=100", None
    )
    assert st == 200
    assert all(e["seq"] > ev1["nextCursor"] for e in ev2["events"])
    assert any(e["type"] == "roundtable_invite" for e in ev2["events"])
    assert any(e["type"] == "gate_decision" for e in ev2["events"])

    # Artifacts list and inline preview
    st, arts = api.dispatch("GET", f"/api/v2/runs/{wid}/artifacts", None)
    assert st == 200
    art_ids = {a["artifact_id"] for a in arts["artifacts"]}
    assert {"summary-json", "contract-json", "run-log"}.issubset(art_ids)
    st, log_detail = api.dispatch("GET", f"/api/v2/runs/{wid}/artifacts/run-log", None)
    assert st == 200
    assert wid in log_detail["content"]

    # Cross-run compare never zero-fills missing roofline_pct
    st, cmp_data = api.dispatch("GET", "/api/v2/runs/compare", None)
    assert st == 200
    assert cmp_data["total"] == 1
    run_row = cmp_data["runs"][0]
    assert run_row["roofline_pct"] is None
    assert run_row["e2e_time_ms"] is not None
    assert run_row["baseline_ratio"] is not None
    assert run_row["optimization_summary"]

    # Regia Bot activity projection
    st, act = api.dispatch("GET", "/api/v2/bots/activity", None)
    assert st == 200
    assert act["summary"]["total"] == len(act["bots"])
    assert any(b["bot_id"] == "llo-diagnose" and b["invocation_count"] >= 1 for b in act["bots"])


def test_manual_provider_add_endpoint(api):
    st, res = api.dispatch(
        "POST",
        "/api/v2/providers",
        {
            "base": "https://example.org/v1",
            "model": "gpt-5-demo",
            "wire": "responses",
            "apiKey": "sk-demo-secret",
            "efforts": ["low", "high"],
        },
    )
    assert st == 201
    assert res["id"].startswith("api:")
    assert any(p["id"] == res["id"] and "gpt-5-demo" in p["models"] for p in res["providers"])
    assert "sk-demo-secret" not in str(res)


def test_frontend_redesign_contracts_and_terminology():
    html = (WEB / "index.html").read_text(encoding="utf-8")
    app = (WEB / "app.js").read_text(encoding="utf-8")
    ws = (WEB / "workspace.js").read_text(encoding="utf-8")
    mon = (WEB / "monitor.js").read_text(encoding="utf-8")
    bots = (WEB / "bots.js").read_text(encoding="utf-8")
    rt = (WEB / "roundtable.js").read_text(encoding="utf-8")

    # Sidebar: no Operations tab, has 5 Chinese nav tabs + settings
    assert 'data-view="operations"' not in html
    for view in ('data-view="home"', 'data-view="bots"', 'data-view="templates"', 'data-view="monitor"', 'data-view="library"', 'data-view="settings"'):
        assert view in html

    # Business card default model bar & broken effort handler removed
    assert "function businessConfig(" not in ws
    assert "data-business-effort" not in ws

    # Consistent reasoning effort empty text & no mixed Contract.json
    assert "当前模型未声明思考强度" in mon
    assert "Contract.json" not in ws

    # No global body aria-busy freeze
    assert 'document.body.setAttribute("aria-busy"' not in app
    assert "prevInspectorScroll" in app

    # Dynamic topological auto-layout DAG, Bot Library, Roundtable, Human Gate, Artifacts
    assert "function computeTopologicalDagLayout(" in ws
    assert "强代码约束 · 无 Agent" in bots
    assert "renderHumanGateBar" in rt
    assert "renderRoundtablePanel" in rt
    assert "renderArtifactsBrowser" in rt
    assert "function monitorCenterView(" in mon
