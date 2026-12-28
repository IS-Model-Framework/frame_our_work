from pathlib import Path

WEB = Path(__file__).parents[1] / "fow" / "web"


def read(name):
    return (WEB / name).read_text(encoding="utf-8")


def test_evidence_payloads_are_safe_for_null_dispatch_records():
    app = read("app.js")
    monitor = read("monitor.js")

    assert "const evidencePayload = (payload) =>" in app
    assert 'payload && typeof payload === "object" ? payload : {}' in app
    assert "map((e) => evidencePayload(e.payload))" in app
    assert "const p = evidencePayload(e.payload);" in app
    assert "calls.every((c) => Number.isInteger(c.usage?.[k]))" in monitor
    assert "c.usage?.input" in monitor
    assert "Number.isFinite(c.elapsedMs) ? c.elapsedMs : 0" in monitor
    assert "record.usage?.input" in read("workspace.js")


def test_legacy_graph_defaults_keep_workspace_renderable():
    workspace = read("workspace.js")

    assert "(s.children || []).map((n) => n.name)" in workspace
    assert "const stages = g.stages || (g.nodes || []).map(" in workspace
    assert "const lines = (g.edges || [])" in workspace
