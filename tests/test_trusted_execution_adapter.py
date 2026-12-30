"""Exercise the production Hub listener, allocator and RunGraph, without running a provider."""

import json
import secrets
import ssl
import threading
import time
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from http.client import HTTPSConnection
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from fow.cognition import CognitiveManager
from fow.orchestration import RunGraph, snapshot
from fow.runtime import FowRuntime
from fow.store import FowStore, StoreError
from fow.trusted_execution import _check_receipt, make_trusted_execution
from fow_app import trusted_executor
from server.fow_server import Problem, key
from server.test_tls_mtls import _ca, _certificate, _make_tls_files, _service, _write_pair

MAPPINGS = "FOW_TRUSTED_EXECUTION_MTLS_IDENTITIES_JSON"


@pytest.fixture(scope="module")
def tls():
    with TemporaryDirectory() as directory:
        yield _make_tls_files(Path(directory))


@contextmanager
def running(tmp_path, tls):
    service = _service(tmp_path, tls)
    service.start()
    thread = threading.Thread(target=service.serve_forever, daemon=True)
    thread.start()
    try:
        yield service
    finally:
        service.close()
        thread.join(timeout=3)
        assert not thread.is_alive()


@pytest.fixture
def service(tmp_path, tls):
    with running(tmp_path, tls) as instance:
        yield instance


def adapter(service, tls, *, rotated=False, **changes):
    prefix = "rotated" if rotated else "client"
    options = dict(
        base_url="https://" + service.internal_endpoint,
        ca_file=tls["ca"],
        client_cert=tls[prefix + "_cert"],
        client_key=tls[prefix + "_key"],
    )
    return make_trusted_execution(**(options | changes))


def deploy(monkeypatch, service, tls, *, rotated=False):
    prefix = "rotated" if rotated else "client"
    for name, value in {
        "ENABLED": "true",
        "URL": "https://" + service.internal_endpoint,
        "CA": tls["ca"],
        "CERT": tls[prefix + "_cert"],
        "KEY": tls[prefix + "_key"],
    }.items():
        monkeypatch.setenv("FOW_EXECUTOR_INTERNAL_" + name, str(value))


def request(service, tls, path, *, client="client", headers=None, body=b"", public=False):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cafile=str(tls["ca"]))
    if client:
        context.load_cert_chain(tls[client + "_cert"], tls[client + "_key"])
    listener = service.server if public else service.internal_server
    conn = HTTPSConnection("127.0.0.1", listener.server_port, timeout=3, context=context)
    try:
        conn.request("POST", path, body, {"Content-Type": "application/json", **(headers or {})})
        response = conn.getresponse()
        return response.status, json.load(response)
    finally:
        conn.close()


@pytest.fixture
def store(tmp_path):
    db = FowStore(tmp_path / "run.db")
    try:
        yield db
    finally:
        db.close()


def session(hub):
    token = secrets.token_urlsafe(24)
    hub.sessions[key(token)] = ("a", time.time() + 180)
    return token


def frozen(service, store, *, gate="none", register=True, **changes):
    hub = service.hub
    token = session(hub)
    if not hub.bots(token)["bots"]:
        hub.put_bot(token, None, {"botId": "trusted-bot", "name": "Trusted", "visibility": "team"})
    project = hub.create_project(token, {"name": secrets.token_hex(8)})
    task = hub.create_task(token, project["projectId"], {"title": "Local test"})
    runtime = FowRuntime(store)
    runtime.register_repository(
        binding_id="repo", team_id="alpha", name="Local", root="builtin", revision="rev-1"
    )
    draft = runtime.create_work(team_id="alpha", title="Fixture", objective="Test", created_by="a")
    work = runtime.freeze_contract(
        draft["work_id"],
        repository_binding_id="repo",
        template_graph={
            "bots": [{"id": "root", "botId": "trusted-bot", "version": 1, "gateMode": gate}]
        },
        bot_catalog=[{"botId": "trusted-bot", "version": 1, "name": "Trusted", "agent": "local"}],
    )
    if register:
        hub.save_run_metadata(
            token,
            work["work_id"],
            {
                "frozen": True,
                "projectId": project["projectId"],
                "taskId": task["taskId"],
                "botId": "trusted-bot",
                "botVersion": 1,
                "attemptId": "attempt-1",
                "nodeId": "root",
                "revision": "rev-1",
                "graphDigest": work["contract_digest"],
                **changes,
            },
        )
    return work


def rows(service):
    return service.hub.db.execute(
        "SELECT execution_id,binding_id,status FROM fow_trusted_executions"
    ).fetchall()


def test_graph_allocates_before_execution_and_runtime_injects_only_after_binding(
    service, tls, store
):
    binder = adapter(service, tls)
    manager = CognitiveManager()
    work = frozen(service, store)
    calls = []

    def agent(context, emit):
        calls.append(context)
        assert rows(service)[-1]["status"] == "bound"
        return {"output": {"ok": True}, "cognitiveEvidence": {"verified": True, "summary": "safe"}}

    run = RunGraph(work, store, {}, agent, None, manager, "team:alpha", trusted_execution=binder)
    assert not rows(service)
    state = run.advance()
    assert state["status"] == "succeeded" and calls[0]["cognitiveSnapshot"] is None
    receipt = run.trusted_binding
    assert len(rows(service)) == 1
    assert tuple(rows(service)[0]) == (receipt["executionId"], receipt["bindingId"], "bound")
    assert "executionId" not in work and "executionId" not in calls[0]
    assert state["trustedExecution"]["executionId"] == receipt["executionId"]
    record = manager.store.get_task_record("team:alpha", receipt["taskId"])
    ref = manager.approve(record.record_id, actor="reviewer", scope="team:alpha")
    second = frozen(service, store)
    runtime = FowRuntime(
        store,
        agent_runner=agent,
        trusted_execution=binder,
        cognitive=manager,
        cognitive_scope="team:alpha",
    )
    result = runtime.advance(second["work_id"], second["version"])
    assert result["runGraph"]["status"] == "succeeded"
    assert calls[1]["cognitiveSnapshot"]["ref"]["snapshotId"] == ref.snapshot_id
    assert len({row["execution_id"] for row in rows(service)}) == 2


def test_resume_after_both_databases_reopen_uses_same_execution(tmp_path, tls, monkeypatch):
    with running(tmp_path, tls) as service:
        deploy(monkeypatch, service, tls)
        assert service.endpoint != service.internal_endpoint
        assert (
            request(service, tls, "/internal/v1/executions/allocate", public=True, client=None)[0]
            == 404
        )
        db = FowStore(tmp_path / "run.db")
        try:
            work = frozen(service, db, gate="after_finish")
            rt = trusted_executor(db, agent_runner=lambda *_: {"output": {}})
            state = rt.advance(work["work_id"], work["version"])["runGraph"]
            assert state["status"] == "waiting_approval"
            original = tuple(rows(service)[0])
        finally:
            db.close()
    with running(tmp_path, tls) as service:
        db = FowStore(tmp_path / "run.db")
        try:
            run_id = work["work_id"]
            checkpoint = snapshot(db.get_work(run_id))["trustedExecution"]
            assert checkpoint["executionId"] == original[0]
            gate = state["gates"][0]["gateId"]
            with pytest.raises(StoreError, match="trusted execution required"):
                FowRuntime(db).resolve_gate(run_id, gate, decision="approve", actor="reviewer")
            deploy(monkeypatch, service, tls)
            rt = trusted_executor(db)
            result = rt.resolve_gate(run_id, gate, decision="approve", actor="reviewer")
            assert result["runGraph"]["status"] == "succeeded"
            assert [tuple(row) for row in rows(service)] == [original]
        finally:
            db.close()


def test_mtls_rejects_credentials_plaintext_untrusted_and_mismatched_certificates(
    service, tls, store
):
    with pytest.raises(ValueError, match="HTTPS"):
        adapter(service, tls, base_url="http://" + service.endpoint)
    with pytest.raises(ValueError, match="HTTPS"):
        adapter(service, tls, base_url="https://192.0.2.1")
    with pytest.raises(ValueError, match="token"):
        adapter(service, tls, service_token=secrets.token_urlsafe(24))
    with pytest.raises(TypeError):
        adapter(service, tls, service_identity={"authScheme": "mTLS"})
    with pytest.raises(TypeError):
        adapter(service, tls, allocate_execution=service.hub.freeze_and_allocate_execution)
    with pytest.raises(ValueError, match="certificate"):
        adapter(service, tls, client_cert=None)
    path = "/internal/v1/executions/unknown/trusted-run-binding"
    for cert in (None, "rogue"):
        with pytest.raises(OSError):
            request(service, tls, path, client=cert)
    assert request(service, tls, path)[0] == 404
    assert request(service, tls, path, client="rotated")[0] == 401
    for headers in (
        {"Authorization": "Bearer " + session(service.hub)},
        {"Authorization": "Service " + secrets.token_urlsafe(24)},
        {"X-FOW-Service-Identity": "executor"},
        {"X-Forwarded-Client-Cert": "untrusted"},
    ):
        status, _ = request(service, tls, path, headers=headers)
        assert status == 401
    assert request(service, tls, path, body=b'{"executionId":"untrusted"}')[0] == 400
    assert not rows(service)
    # A CA-signed certificate for 127.0.0.1 is not valid for localhost.
    binder = adapter(
        service, tls, base_url="https://localhost:" + str(service.internal_server.server_port)
    )
    work = frozen(service, store)
    run = RunGraph(
        work, store, {}, lambda *_: pytest.fail("hostname mismatch"), None, trusted_execution=binder
    )
    assert run.advance()["status"] == "failed" and not rows(service)
    assert run.trusted_binding is None


def test_expired_leaf_is_rejected_during_real_handshake(tmp_path, tls):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization

    with TemporaryDirectory() as directory:
        root = Path(directory)
        ca_key, ca = _ca("expiry-test")
        client_key, valid = _certificate(ca_key, ca, "expiry-client")
        now = datetime.now(UTC)
        expired = (
            x509.CertificateBuilder()
            .subject_name(valid.subject)
            .issuer_name(ca.subject)
            .public_key(client_key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(days=2))
            .not_valid_after(now - timedelta(days=1))
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()),
                critical=False,
            )
            .sign(ca_key, hashes.SHA256())
        )
        # Same client key and issuer, only the leaf differs. Trust the temporary
        # issuer on this isolated listener without changing the shared CA fixture.
        bundle = root / "ca.pem"
        bundle.write_bytes(tls["ca"].read_bytes() + ca.public_bytes(serialization.Encoding.PEM))
        files = dict(tls, ca=bundle)
        files["valid_cert"], files["valid_key"] = _write_pair(root, "valid", client_key, valid)
        files["expired_cert"], files["expired_key"] = _write_pair(
            root, "expired", client_key, expired
        )
        with running(tmp_path, files) as instance:
            path = "/internal/v1/executions/unknown/trusted-run-binding"
            assert request(instance, files, path, client="valid")[0] == 401
            with pytest.raises(OSError):
                request(instance, files, path, client="expired")


def test_mtls_replay_rotation_revocation_and_expiry(service, tls, store):
    binder = adapter(service, tls)
    work = frozen(service, store)
    run = RunGraph(work, store, {}, lambda *_: {"output": {}}, None, trusted_execution=binder)
    assert run.advance()["status"] == "succeeded"
    receipt = run.trusted_binding
    path = f"/internal/v1/executions/{receipt['executionId']}/trusted-run-binding"
    status, replay = request(service, tls, path, body=b"{}")
    assert (
        status == 200
        and replay["duplicate"] is True
        and replay["bindingId"] == receipt["bindingId"]
    )
    mapping = json.loads(service.cfg[MAPPINGS])[0]
    service.cfg[MAPPINGS] = json.dumps([mapping | {"expiresAt": "2000-01-01T00:00:00Z"}])
    assert request(service, tls, path)[0] == 401
    with pytest.raises(StoreError, match="401"):
        binder(work, work["work_id"], run.template.definitions["trusted-bot", 1])
    service.cfg[MAPPINGS] = json.dumps([mapping | {"permissions": ["allocate", "bind"]}])
    assert request(service, tls, path + "/revoke")[0] == 403
    service.cfg[MAPPINGS] = json.dumps(
        [
            mapping
            | {
                "credentialId": "mtls-v2",
                "fingerprint": tls["rotated_fingerprint"],
            }
        ]
    )
    assert request(service, tls, path)[0] == 401
    assert request(service, tls, path, client="rotated")[0] == 409
    new = frozen(service, store)
    rotated = adapter(service, tls, rotated=True)
    run = RunGraph(new, store, {}, lambda *_: {"output": {}}, None, trusted_execution=rotated)
    assert run.advance()["status"] == "succeeded"
    assert run.trusted_binding["executionId"] != receipt["executionId"]


def test_revoke_during_execution_blocks_completion_replay_and_review(service, tls, store):
    binder = adapter(service, tls)
    work = frozen(service, store)
    manager = CognitiveManager()
    run_id = work["work_id"]
    revoked = []

    def agent(context, emit):
        bot = run.template.definitions["trusted-bot", 1]
        revoked.append(binder.revoke(work, run_id, bot))
        revoked.append(binder.revoke(work, run_id, bot))
        return {"output": {}, "cognitiveEvidence": {"verified": True}}

    run = RunGraph(work, store, {}, agent, None, manager, "team:alpha", trusted_execution=binder)
    assert run.advance()["status"] == "failed"
    assert revoked[0]["status"] == "revoked" and revoked[1]["duplicate"] is True
    assert run.trusted_binding is None and rows(service)[0]["status"] == "revoked"
    assert manager.store.get_task_record("team:alpha", revoked[0]["taskId"]) is None
    with pytest.raises(Problem) as denied:
        service.hub.create_cognitive_review(
            session(service.hub), "alpha", {"runId": run_id, "observation": {"finding": "safe"}}
        )
    assert denied.value.status == 409
    retry = RunGraph(
        work,
        store,
        {},
        lambda *_: pytest.fail("revoked"),
        None,
        manager,
        "team:alpha",
        trusted_execution=binder,
    )
    assert retry.advance()["status"] == "failed" and len(rows(service)) == 1


def test_unbound_and_inconsistent_frozen_context_cannot_execute(service, tls, store):
    binder = adapter(service, tls)
    for change in (
        {"register": False},
        {"revision": "other"},
        {"graphDigest": "0" * 64},
        {"nodeId": "other"},
        {"botVersion": 2},
        {"frozen": False},
    ):
        work = frozen(service, store, **change)
        run = RunGraph(
            work, store, {}, lambda *_: pytest.fail("unbound"), None, trusted_execution=binder
        )
        assert run.advance()["status"] == "failed" and run.trusted_binding is None
    assert not any(row["binding_id"] for row in rows(service))


def test_strict_receipt_validation_uses_only_real_hub_receipts(service, tls, store):
    work = frozen(service, store)
    binder = adapter(service, tls)
    run = RunGraph(work, store, {}, lambda *_: {"output": {}}, None, trusted_execution=binder)
    assert run.advance()["status"] == "succeeded"
    receipt = run.trusted_binding
    for field in (
        "bindingId",
        "executionId",
        "teamId",
        "runId",
        "taskId",
        "botId",
        "botVersion",
        "issuedAt",
        "expiresAt",
        "status",
        "revision",
        "fingerprint",
    ):
        incomplete = receipt.copy()
        incomplete.pop(field)
        with pytest.raises(StoreError):
            _check_receipt(incomplete, receipt, "bound")
        with pytest.raises(StoreError):
            _check_receipt(
                receipt | {field: True if field == "botVersion" else "different"}, receipt, "bound"
            )
    with pytest.raises(StoreError, match="changed on resume"):
        binder(work, work["work_id"], run.template.definitions["trusted-bot", 1], checkpoint={})
    service.hub.clock = lambda: datetime.now(UTC) + timedelta(days=1)
    path = f"/internal/v1/executions/{receipt['executionId']}/trusted-run-binding"
    assert request(service, tls, path)[0] == 409
    with pytest.raises(StoreError):
        binder(work, work["work_id"], run.template.definitions["trusted-bot", 1])
