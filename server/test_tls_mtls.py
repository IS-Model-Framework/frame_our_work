# ruff: noqa: I001

import datetime
import hashlib
import ipaddress
import json
import socket
import ssl
import threading
import time
from pathlib import Path

import pytest
pytest.importorskip("cryptography")
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from server.fow_server import FowServer, Problem, key


def _write_key(path: Path, key):
    path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        )
    )


def _certificate(ca_key, ca_cert, common_name, *, is_ca=False, ip=False):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])
    builder = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(ca_cert.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(datetime.datetime.now(datetime.UTC) - datetime.timedelta(minutes=1))
        .not_valid_after(datetime.datetime.now(datetime.UTC) + datetime.timedelta(hours=1))
        .add_extension(x509.BasicConstraints(ca=is_ca, path_length=None), critical=True)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
    )
    if not is_ca:
        builder = builder.add_extension(
            x509.SubjectAlternativeName(
                [x509.IPAddress(ipaddress.ip_address(common_name))] if ip else [x509.DNSName(common_name)]
            ),
            critical=False,
        )
    cert = builder.sign(ca_key, hashes.SHA256())
    return key, cert


def _ca(common_name):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(datetime.datetime.now(datetime.UTC) - datetime.timedelta(minutes=1))
        .not_valid_after(datetime.datetime.now(datetime.UTC) + datetime.timedelta(hours=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .sign(key, hashes.SHA256())
    )
    return key, cert


def _write_pair(directory, prefix, key, cert):
    key_path = directory / f"{prefix}.key"
    cert_path = directory / f"{prefix}.crt"
    _write_key(key_path, key)
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return cert_path, key_path


def _make_tls_files(tmp_path):
    ca_key, ca_cert = _ca("trusted-client-ca")
    server_key, server_cert = _certificate(ca_key, ca_cert, "127.0.0.1", ip=True)
    client_key, client_cert = _certificate(ca_key, ca_cert, "executor-client")
    rotated_key, rotated_cert = _certificate(ca_key, ca_cert, "executor-client-rotated")
    rogue_ca_key, rogue_ca_cert = _ca("rogue-ca")
    rogue_key, rogue_cert = _certificate(rogue_ca_key, rogue_ca_cert, "rogue-client")
    ca_path = tmp_path / "client-ca.crt"
    ca_path.write_bytes(ca_cert.public_bytes(serialization.Encoding.PEM))
    server_cert_path, server_key_path = _write_pair(tmp_path, "server", server_key, server_cert)
    client_cert_path, client_key_path = _write_pair(tmp_path, "client", client_key, client_cert)
    rotated_cert_path, rotated_key_path = _write_pair(tmp_path, "rotated", rotated_key, rotated_cert)
    rogue_cert_path, rogue_key_path = _write_pair(tmp_path, "rogue", rogue_key, rogue_cert)
    return {
        "ca": ca_path,
        "server_cert": server_cert_path,
        "server_key": server_key_path,
        "client_cert": client_cert_path,
        "client_key": client_key_path,
        "rotated_cert": rotated_cert_path,
        "rotated_key": rotated_key_path,
        "rogue_cert": rogue_cert_path,
        "rogue_key": rogue_key_path,
        "fingerprint": hashlib.sha256(client_cert.public_bytes(serialization.Encoding.DER)).hexdigest(),
        "rotated_fingerprint": hashlib.sha256(rotated_cert.public_bytes(serialization.Encoding.DER)).hexdigest(),
    }


def _members():
    return {"a": {"corpId": "corp", "team": "alpha", "handle": "a", "role": "author"}}


def _client_context(files, *, cert=True):
    context = ssl.create_default_context(cafile=str(files["ca"]))
    context.check_hostname = False
    if cert:
        context.load_cert_chain(str(files["client_cert"]), str(files["client_key"]))
    return context


def _get(context, host, port, path):
    return _request(context, host, port, "GET", path)


def _request(context, host, port, method, path, body=b"", headers=None):
    headers = dict(headers or {})
    headers.setdefault("Host", "127.0.0.1")
    headers.setdefault("Connection", "close")
    if body:
        headers.setdefault("Content-Length", str(len(body)))
    header_text = "".join(f"{name}: {value}\r\n" for name, value in headers.items())
    with socket.create_connection((host, port), timeout=3) as raw:
        with context.wrap_socket(raw, server_hostname="127.0.0.1") as sock:
            sock.sendall(f"{method} {path} HTTP/1.1\r\n{header_text}\r\n".encode() + body)
            response = bytearray()
            while b"\r\n\r\n" not in response:
                chunk = sock.recv(8192)
                if not chunk:
                    break
                response.extend(chunk)
            separator = response.find(b"\r\n\r\n")
            if separator < 0:
                return bytes(response)
            head_end = separator + 4
            head = bytes(response[:head_end])
            content_length = 0
            for line in head.split(b"\r\n")[1:]:
                name, _, value = line.partition(b":")
                if name.lower() == b"content-length":
                    content_length = int(value.strip())
                    break
            while len(response) - head_end < content_length:
                chunk = sock.recv(8192)
                if not chunk:
                    break
                response.extend(chunk)
            return bytes(response)


def _service(tmp_path, files):
    cfg = {
        "FOW_SERVER_HOST": "127.0.0.1", "FOW_SERVER_PORT": "0", "DINGTALK_CORP_ID": "corp",
        "FOW_SERVER_TLS": True, "FOW_TRUSTED_EXECUTION_INTERNAL_ENABLED": True,
        "FOW_SERVER_CERT": str(files["server_cert"]), "FOW_SERVER_KEY": str(files["server_key"]),
        "FOW_TRUSTED_EXECUTION_HOST": "127.0.0.1", "FOW_TRUSTED_EXECUTION_PORT": "0",
        "FOW_TRUSTED_EXECUTION_CERT": str(files["server_cert"]),
        "FOW_TRUSTED_EXECUTION_KEY": str(files["server_key"]),
        "FOW_TRUSTED_EXECUTION_CLIENT_CA": str(files["ca"]),
        "FOW_TRUSTED_EXECUTION_ENABLED": True,
        "FOW_TRUSTED_EXECUTION_MTLS_IDENTITIES_JSON": json.dumps([{
            "fingerprint": files["fingerprint"], "credentialId": "mtls-v1", "serviceId": "executor",
            "teams": ["alpha"], "permissions": ["allocate", "bind", "revoke"],
        }]),
    }
    return FowServer(cfg, _members(), db_path=tmp_path / "mtls.db")


def test_mtls_health_requires_trusted_client_certificate_and_uses_tls(tmp_path):
    files = _make_tls_files(tmp_path)
    service = _service(tmp_path, files)
    thread = threading.Thread(target=service.serve_forever, daemon=True)
    thread.start()
    while not service.server:
        pass
    try:
        response = _get(_client_context(files, cert=False), "127.0.0.1", service.server.server_port, "/health")
        assert response.startswith(b"HTTP/1.0 200") or response.startswith(b"HTTP/1.1 200")
        internal_health = _get(_client_context(files), "127.0.0.1", service.internal_server.server_port, "/health")
        assert internal_health.startswith(b"HTTP/1.0 404") or internal_health.startswith(b"HTTP/1.1 404")
        rogue_context = ssl.create_default_context(cafile=str(files["ca"]))
        rogue_context.check_hostname = False
        rogue_context.load_cert_chain(str(files["rogue_cert"]), str(files["rogue_key"]))
        with pytest.raises((ssl.SSLError, ConnectionError, OSError)):
            _get(rogue_context, "127.0.0.1", service.internal_server.server_port, "/health")
    finally:
        service.close()
        thread.join(timeout=2)


def test_mtls_fingerprint_whitelist_rejects_rogue_and_rotation(tmp_path):
    files = _make_tls_files(tmp_path)
    service = _service(tmp_path, files)
    identity = service.hub._authorize_internal_execution({}, ("127.0.0.1", 1), files["fingerprint"], require_mtls=True)
    assert identity["authScheme"] == "mTLS" and identity["serviceId"] == "executor"
    with pytest.raises(Problem) as rogue:
        service.hub._authorize_internal_execution({}, ("127.0.0.1", 1), "0" * 64, require_mtls=True)
    assert rogue.value.status == 401
    with pytest.raises(Problem) as token:
        service.hub._authorize_internal_execution(
            {"Authorization": "Service old-token"}, ("127.0.0.1", 1), files["fingerprint"], require_mtls=True
        )
    assert token.value.status == 401
    service.cfg["FOW_TRUSTED_EXECUTION_MTLS_IDENTITIES_JSON"] = json.dumps([{
        "fingerprint": files["rotated_fingerprint"], "credentialId": "mtls-v2", "serviceId": "executor",
        "teams": ["alpha"], "permissions": ["allocate", "bind"], "revoked": True,
    }])
    with pytest.raises(Problem) as revoked:
        service.hub._authorize_internal_execution({}, ("127.0.0.1", 1), files["fingerprint"], require_mtls=True)
    assert revoked.value.status == 401
    fresh_fingerprint = hashlib.sha256(b"fresh-mtls-client").hexdigest()
    service.cfg["FOW_TRUSTED_EXECUTION_MTLS_IDENTITIES_JSON"] = json.dumps([{
        "fingerprint": fresh_fingerprint, "credentialId": "mtls-v3", "serviceId": "executor",
        "teams": ["alpha"], "permissions": ["allocate", "bind"],
    }])
    rotated = service.hub._authorize_internal_execution({}, ("127.0.0.1", 1), fresh_fingerprint, require_mtls=True)
    assert rotated["credentialId"] == "mtls-v3"
    service.cfg["FOW_TRUSTED_EXECUTION_MTLS_IDENTITIES_JSON"] = json.dumps([{
        "fingerprint": fresh_fingerprint, "credentialId": "mtls-v3", "serviceId": "executor",
        "teams": ["alpha"], "permissions": ["allocate", "bind"],
        "expiresAt": "2000-01-01T00:00:00+00:00",
    }])
    with pytest.raises(Problem) as expired:
        service.hub._authorize_internal_execution({}, ("127.0.0.1", 1), files["rotated_fingerprint"], require_mtls=True)
    assert expired.value.status == 401
    service.close()


def test_mtls_internal_binding_uses_peer_certificate_and_rejects_headers(tmp_path):
    files = _make_tls_files(tmp_path)
    service = _service(tmp_path, files)
    service.hub.sessions[key("desktop")] = ("a", time.time() + 300)
    service.hub.db.execute(
        "INSERT INTO bots VALUES(?,?,?,?,?,?,?,?,?)",
        ("corp", "alpha", "review-bot", 1, service.hub.member("a")["member"],
         service.hub.member("a")["member"], "[]", json.dumps({"bot_id": "review-bot", "version": 1}), "now"),
    )
    service.hub.db.commit()
    identity = service.hub._authorize_internal_execution({}, ("127.0.0.1", 1), files["fingerprint"], require_mtls=True)
    service.hub.save_run_metadata("desktop", "run-mtls", {
        "taskId": "task-1", "botId": "review-bot", "botVersion": 1,
        "attemptId": "attempt-1", "nodeId": "node-1", "revision": "r1",
        "graphDigest": "a" * 64, "frozen": True,
    })
    execution = service.hub.freeze_and_allocate_execution(identity, "run-mtls", "a" * 64, "r1")
    thread = threading.Thread(target=service.serve_forever, daemon=True)
    thread.start()
    while not service.server:
        pass
    try:
        context = _client_context(files)
        path = f"/internal/v1/executions/{execution['executionId']}/trusted-run-binding"
        response = _request(context, "127.0.0.1", service.internal_server.server_port, "POST", path)
        assert response.startswith(b"HTTP/1.0 200") or response.startswith(b"HTTP/1.1 200")
        response = _request(
            context, "127.0.0.1", service.internal_server.server_port, "POST", path,
            headers={"Authorization": "Service old-token"},
        )
        assert response.startswith(b"HTTP/1.0 401") or response.startswith(b"HTTP/1.1 401")
        response = _request(
            context, "127.0.0.1", service.internal_server.server_port, "POST", path,
            headers={"X-Forwarded-Client-Cert": "forged"},
        )
        assert response.startswith(b"HTTP/1.0 401") or response.startswith(b"HTTP/1.1 401")
    finally:
        service.close()
        thread.join(timeout=2)


def test_mtls_allocator_is_only_on_internal_listener_and_generates_authoritative_id(tmp_path):
    files = _make_tls_files(tmp_path)
    service = _service(tmp_path, files)
    service.hub.sessions[key("desktop")] = ("a", time.time() + 300)
    service.hub.db.execute(
        "INSERT INTO bots VALUES(?,?,?,?,?,?,?,?,?)",
        ("corp", "alpha", "review-bot", 1, "a", "a", "[]", json.dumps({"bot_id": "review-bot", "version": 1}), "now"),
    )
    service.hub.db.commit()
    service.hub.save_run_metadata("desktop", "run-mtls", {
        "taskId": "task-1", "botId": "review-bot", "botVersion": 1,
        "attemptId": "attempt-1", "nodeId": "node-1", "revision": "r1",
        "graphDigest": "a" * 64, "frozen": True,
    })
    thread = threading.Thread(target=service.serve_forever, daemon=True)
    thread.start()
    while not service.server or not service.internal_server:
        pass
    try:
        body = json.dumps({"runId": "run-mtls", "expectedRevision": "r1", "graphDigest": "a" * 64}).encode()
        public = _request(_client_context(files, cert=False), "127.0.0.1", service.server.server_port,
                          "POST", "/internal/v1/executions/allocate", body,
                          {"Content-Type": "application/json"})
        assert public.startswith(b"HTTP/1.0 404") or public.startswith(b"HTTP/1.1 404")
        response = _request(_client_context(files), "127.0.0.1", service.internal_server.server_port,
                            "POST", "/internal/v1/executions/allocate", body,
                            {"Content-Type": "application/json"})
        assert response.startswith(b"HTTP/1.0 200") or response.startswith(b"HTTP/1.1 200")
        allocation = json.loads(response.split(b"\r\n\r\n", 1)[1])
        assert allocation["executionId"].startswith("exec_")
        assert allocation["teamId"] == "alpha" and allocation["revision"] == "r1"
        assert len(allocation["fingerprint"]) == 64 and allocation["issuedAt"] and allocation["expiresAt"]
        binding_path = f"/internal/v1/executions/{allocation['executionId']}/trusted-run-binding"
        binding = _request(_client_context(files), "127.0.0.1", service.internal_server.server_port,
                           "POST", binding_path)
        assert binding.startswith(b"HTTP/1.0 200") or binding.startswith(b"HTTP/1.1 200")
        binding_body = json.loads(binding.split(b"\r\n\r\n", 1)[1])
        assert binding_body["status"] == "bound" and binding_body["executionId"] == allocation["executionId"]
    finally:
        service.close()
        thread.join(timeout=2)


def test_mtls_config_requires_tls_ca_and_valid_mapping(tmp_path):
    files = _make_tls_files(tmp_path)
    cfg = {"FOW_SERVER_TLS": True, "FOW_TRUSTED_EXECUTION_INTERNAL_ENABLED": True, "FOW_TRUSTED_EXECUTION_CLIENT_CA": str(files["ca"])}
    with pytest.raises(ValueError):
        FowServer(cfg, _members(), db_path=tmp_path / "missing-map.db")
    cfg["FOW_TRUSTED_EXECUTION_MTLS_IDENTITIES_JSON"] = json.dumps([{
        "fingerprint": "bad", "credentialId": "x", "serviceId": "s", "teams": ["alpha"],
    }])
    with pytest.raises(ValueError):
        FowServer(cfg, _members(), db_path=tmp_path / "bad-map.db")


def test_revoked_mtls_fingerprint_cannot_be_resurrected_with_new_credential_id(tmp_path):
    files = _make_tls_files(tmp_path)
    db_path = tmp_path / "mtls-revoke.db"
    service = _service(tmp_path, files)
    service.close()

    base_cfg = dict(service.cfg)
    first = FowServer(base_cfg, _members(), db_path=db_path)
    try:
        revoked = first.hub.revoke_trusted_mtls_identity("mtls-v1")
        assert revoked == {"credentialId": "mtls-v1", "revoked": True}
        row = first.hub.db.execute(
            "SELECT status, revoked_at FROM fow_trusted_mtls_identities WHERE fingerprint=?",
            (files["fingerprint"],),
        ).fetchone()
        assert row["status"] == "revoked" and row["revoked_at"]
        original_revoked_at = row["revoked_at"]
    finally:
        first.close()

    renamed_cfg = dict(
        base_cfg,
        FOW_TRUSTED_EXECUTION_MTLS_IDENTITIES_JSON=json.dumps([{
            "fingerprint": files["fingerprint"],
            "credentialId": "mtls-v1-renamed",
            "serviceId": "executor",
            "teams": ["alpha"],
            "permissions": ["allocate", "bind", "revoke"],
        }]),
    )
    reopened = FowServer(renamed_cfg, _members(), db_path=db_path)
    try:
        row = reopened.hub.db.execute(
            "SELECT credential_id, status, revoked_at FROM fow_trusted_mtls_identities WHERE fingerprint=?",
            (files["fingerprint"],),
        ).fetchone()
        assert row["status"] == "revoked"
        assert row["revoked_at"] == original_revoked_at
        with pytest.raises(Problem) as denied:
            reopened.hub._authorize_internal_execution(
                {}, ("127.0.0.1", 1), files["fingerprint"], require_mtls=True
            )
        assert denied.value.status == 401
    finally:
        reopened.close()


def test_fow_server_context_manager_with_internal_listener_exits_without_deadlock(tmp_path):
    files = _make_tls_files(tmp_path)
    done = threading.Event()
    errors = []

    def run_context_manager():
        try:
            with _service(tmp_path, files) as instance:
                assert instance.internal_server is not None
                assert instance.internal_endpoint is not None
            assert instance.internal_server is None
            assert instance.server is None
        except Exception as exc:
            errors.append(exc)
        finally:
            done.set()

    worker = threading.Thread(target=run_context_manager, daemon=True)
    worker.start()
    assert done.wait(timeout=3.0), "FowServer context manager deadlocked on exit"
    worker.join(timeout=1.0)
    assert not errors, errors
