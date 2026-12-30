"""Certificate-only client for the dedicated trusted execution listener."""

from __future__ import annotations

import json
import re
import ssl
from datetime import UTC, datetime
from http.client import HTTPException, HTTPSConnection
from urllib.parse import urlsplit

from .domain import digest_json
from .store import StoreError

_ROOT = "/internal/v1/executions"
_STABLE = (
    "executionId",
    "teamId",
    "runId",
    "taskId",
    "botId",
    "botVersion",
    "issuedAt",
    "expiresAt",
    "revision",
    "fingerprint",
)


def _text(value):
    return isinstance(value, str) and bool(value.strip()) and value == value.strip()


def _check_lifetime(receipt):
    try:
        issued = datetime.fromisoformat(receipt["issuedAt"])
        expires = datetime.fromisoformat(receipt["expiresAt"])
        if issued <= datetime.now(UTC) < expires:
            return
    except (KeyError, ValueError, TypeError, OverflowError):
        pass
    raise StoreError("invalid or expired trusted execution lifetime")


def _check_receipt(receipt, allocation, status):
    if (
        not isinstance(receipt, dict)
        or receipt.get("status") != status
        or not _text(receipt.get("bindingId"))
        or type(receipt.get("botVersion")) is not int
        or any(receipt.get(field) != allocation[field] for field in _STABLE)
        or (allocation.get("bindingId") and receipt["bindingId"] != allocation["bindingId"])
        or any(
            receipt[k] != allocation[k]
            for k in ("graphDigest", "attemptId", "nodeId")
            if k in receipt and k in allocation
        )
    ):
        raise StoreError("trusted execution receipt mismatch")
    if status == "bound":
        _check_lifetime(receipt)


class TrustedExecution:
    """The Hub alone authenticates the peer, allocates IDs and authorizes each POST."""

    @classmethod
    def from_deployment(cls, config):
        # Called only by the dedicated executor, never from desktop config or HTTP.
        if str(config.get("FOW_EXECUTOR_INTERNAL_ENABLED", "")).lower() not in {"true", "1"}:
            raise StoreError("trusted executor disabled")
        try:
            return cls(
                config["FOW_EXECUTOR_INTERNAL_URL"],
                ca_file=config["FOW_EXECUTOR_INTERNAL_CA"],
                client_cert=config["FOW_EXECUTOR_INTERNAL_CERT"],
                client_key=config["FOW_EXECUTOR_INTERNAL_KEY"],
            )
        except (KeyError, TypeError, ValueError, OSError):
            # Do not include secret locations or deployment values in diagnostics.
            raise StoreError("invalid trusted executor deployment") from None

    def __init__(self, base_url, *, ca_file, client_cert, client_key):
        if not _text(base_url):
            raise ValueError("trusted execution requires a loopback HTTPS origin")
        url = urlsplit(base_url)
        if (
            url.scheme != "https"
            or url.hostname not in ("127.0.0.1", "localhost", "::1")
            or not url.port
            or url.username is not None
            or url.path not in ("", "/")
            or url.query
            or url.fragment
        ):
            raise ValueError("trusted execution requires a loopback HTTPS origin")
        if not ca_file or not client_cert or not client_key:
            raise ValueError("trusted execution requires CA, client certificate and key")
        self.host, self.port = url.hostname, url.port
        self._context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self._context.load_verify_locations(cafile=str(ca_file))
        self._context.load_cert_chain(client_cert, client_key, password=b"")

    def _post(self, path, payload=None):
        conn = HTTPSConnection(self.host, self.port, timeout=5, context=self._context)
        try:
            body = b"" if payload is None else json.dumps(payload).encode()
            conn.request("POST", path, body=body, headers={"Content-Type": "application/json"})
            response = conn.getresponse()
            if response.status != 200:
                raise StoreError(f"trusted execution denied: {response.status}")
            data = response.read(65537)
            if len(data) > 65536:
                raise StoreError("oversized trusted execution response")
            return json.loads(data)
        except (HTTPException, OSError, ValueError):
            raise StoreError("trusted execution transport failed") from None
        finally:
            conn.close()

    def _allocation(self, work, run_id, bot, node_id, *, revoke=False):
        contract = work["contract"]
        digest = work["contract_digest"]
        revision = contract.get("base_revision")
        if (
            not _text(run_id)
            or run_id != work["work_id"]
            or run_id != contract["work_id"]
            or not _text(work["team_id"])
            or digest_json(contract) != digest
            or not _text(revision)
        ):
            raise StoreError("invalid frozen execution context")
        allocation = self._post(
            _ROOT + "/allocate",
            {"runId": run_id, "expectedRevision": revision, "graphDigest": digest},
        )
        if not isinstance(allocation, dict) or not all(
            _text(allocation.get(k)) for k in _STABLE if k != "botVersion"
        ):
            raise StoreError("incomplete trusted execution allocation")
        expected = {
            "teamId": work["team_id"],
            "runId": run_id,
            "botId": bot.bot_id,
            "botVersion": bot.version,
            "revision": revision,
        }
        status = allocation.get("status")
        if (
            status not in (("bound", "revoked") if revoke else ("allocated", "bound"))
            or not re.fullmatch(r"[a-zA-Z0-9_-]+", allocation["executionId"])
            or not re.fullmatch(r"[0-9a-f]{64}", allocation["fingerprint"])
            or type(allocation.get("botVersion")) is not int
            or any(allocation[k] != v for k, v in expected.items())
            or allocation.get("graphDigest", digest) != digest
            or (node_id is not None and allocation.get("nodeId", node_id) != node_id)
            or any(work[k] != allocation["taskId"] for k in ("task_id", "taskId") if k in work)
            or (status == "allocated" and allocation.get("bindingId") is not None)
        ):
            raise StoreError("trusted execution allocation mismatch")
        if not revoke:
            _check_lifetime(allocation)
        return allocation

    def _binding(self, work, run_id, bot, node_id, checkpoint, *, revoke):
        allocation = self._allocation(work, run_id, bot, node_id, revoke=revoke)
        if checkpoint is not None and (
            any(
                checkpoint.get(k) != allocation[k]
                for k in ("executionId", "fingerprint", "revision")
            )
            or not _text(checkpoint.get("bindingId"))
            or ("bindingId" in allocation and checkpoint["bindingId"] != allocation["bindingId"])
        ):
            raise StoreError("trusted execution changed on resume")
        path = f"{_ROOT}/{allocation['executionId']}/trusted-run-binding"
        receipt = self._post(path + ("/revoke" if revoke else ""))
        _check_receipt(receipt, allocation, "revoked" if revoke else "bound")
        if checkpoint is not None and checkpoint["bindingId"] != receipt["bindingId"]:
            raise StoreError("trusted binding changed on resume")
        return receipt

    def __call__(self, work, run_id, bot, *, node_id=None, checkpoint=None):
        return self._binding(work, run_id, bot, node_id, checkpoint, revoke=False)

    def revoke(self, work, run_id, bot, *, node_id=None, checkpoint=None):
        return self._binding(work, run_id, bot, node_id, checkpoint, revoke=True)


def make_trusted_execution(base_url, service_token=None, **options):
    if service_token is not None:
        raise ValueError("trusted execution does not accept token authentication")
    return TrustedExecution(base_url, **options)
