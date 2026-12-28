from __future__ import annotations

import json
import threading
import urllib.request
from http.server import ThreadingHTTPServer

from fow.api.http import FowApi, make_handler
from fow.store import FowStore


def request(server, method, path, payload=None):
    body = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        f"http://127.0.0.1:{server.server_port}{path}",
        data=body,
        method=method,
        headers={"Content-Type": "application/json"},
    )
    try:
        response = urllib.request.urlopen(req)
    except urllib.error.HTTPError as exc:
        response = exc
    with response:
        return response.status, json.loads(response.read())


def test_dispatch_rejects_non_object_body():
    store = FowStore(":memory:")
    api = FowApi(store)
    try:
        assert api.dispatch("POST", "/api/v2/library", 1) == (
            400,
            {"error": "request body must be a JSON object"},
        )
    finally:
        store.close()


def test_http_campaign_lifecycle():
    store = FowStore(":memory:")
    api = FowApi(store)
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(api))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, health = request(server, "GET", "/api/v2/health")
        assert status == 200 and health["ok"]
        status, _ = request(
            server,
            "POST",
            "/api/v2/repositories",
            {
                "bindingId": "repo_default",
                "name": "PallasKernels",
                "root": ".",
                "revision": "abc123",
            },
        )
        assert status == 404  # no client-controlled repository registration
        status, work = request(
            server, "POST", "/api/v2/works", {"title": "Attention", "objective": "Optimize Pallas"}
        )
        assert status == 201
        work_id = work["work_id"]
        status, frozen = request(
            server,
            "POST",
            f"/api/v2/works/{work_id}/contract/freeze",
            dict(confirmed=True, digest=work["draft"]["digest"], version=work["version"]),
        )
        assert status == 200 and frozen["status"] == "contract_frozen"
        status, doctor = request(server, "POST", f"/api/v2/works/{work_id}/doctor", {})
        assert status == 200 and doctor["status"] == "baseline_ready"
        status, search = request(server, "POST", f"/api/v2/works/{work_id}/search", {})
        assert status == 200 and search["candidates"]
        status, run = request(server, "POST", f"/api/v2/works/{work_id}/run", {})
        assert status == 200 and run["trials"]
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
        store.close()


def test_dev_entry_uses_separate_local_store_even_when_team_is_offline(tmp_path):
    from fow.api.http import serve
    from fow.remote import RemoteServerError

    class Offline:
        def request(self, path):
            assert path == "/health"
            raise RemoteServerError(503, "offline")

    store = FowStore(tmp_path / "work.db")
    dev = FowStore(tmp_path / "work-dev.db")
    server = serve(store, port=0, remote=Offline(), dev_store=dev)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, session = request(server, "GET", "/api/v2/server/session")
        assert status == 503 and session["devAvailable"]
        assert request(server, "GET", "/api/dev/server/session") == (200, {"configured": False})
        status, work = request(
            server, "POST", "/api/dev/works", {"title": "Dev", "objective": "Optimize Pallas"}
        )
        assert status == 201 and dev.get_work(work["work_id"])["title"] == "Dev"
        assert not store.list_works("default")
        assert request(server, "GET", "/api/v2/works")[0] == 401
        assert request(server, "POST", "/api/dev/server/share", {})[0] == 404
        assert server.api.session is None
    finally:
        server.shutdown()
        server.server_close()
        server.executor.close()
        server.dev_api.executor.close()
        dev.close()
        store.close()


def test_team_without_dev_store_does_not_offer_shortcut():
    from types import SimpleNamespace

    from fow.api.http import serve

    store = FowStore(":memory:")
    remote = SimpleNamespace(request=lambda _: {"dingtalkConfigured": True})
    server = serve(store, port=0, remote=remote)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, session = request(server, "GET", "/api/v2/server/session")
        assert status == 200 and session["ready"] and not session.get("devAvailable")
        assert request(server, "GET", "/api/dev/overview")[0] == 401
    finally:
        server.shutdown()
        server.server_close()
        server.executor.close()
        store.close()
