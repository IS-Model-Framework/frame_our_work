import socket
from pathlib import Path
from threading import Thread

import pytest
from web_test_support import wait_for_local_server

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


def test_local_server_startup_failure_includes_diagnostics():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]

    with pytest.raises(RuntimeError, match=r"diagnostic live server.*alive=False"):
        wait_for_local_server(
            type("Server", (), {"server_port": port})(),
            thread=Thread(),
            name="diagnostic live server",
            timeout=0.01,
        )
