"""Explicit discovery and call adapter for FOW consumer workers."""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from typing import Any

from .domain import digest_json
from .store import FowStore

CAPABILITY_ID = "fow.consumer.runtime"
CAPABILITY_SCHEMA = "fow.runtime.capability.v1"

_CAPABILITY = {
    "id": CAPABILITY_ID,
    "schema": CAPABILITY_SCHEMA,
    "profile": "fow-consumer-workflow-v1",
    "operations": ["handshake", "call", "receipt"],
    "receiptSchema": "fow.consumer.receipt.v1",
    "environment": {
        "os": "linux",
        "hubPython": ">=3.11",
        "hubInstall": "pip install -e .",
        "loweringPython": "JAX==0.11.2 with JAX_PLATFORMS=cpu",
        "workerBundle": "/models/<name>.tar",
        "workerPython": "python312.tar.gz in worker bundle",
        "workerJax": "jax-0.11.2 wheel in wheels-new/",
        "workerJaxlib": "jaxlib wheel in wheels-new/; record its installed version",
        "workerLibTpu": "libtpu wheel in wheels-new/; record its installed version",
        "workerEntrypoint": "fow/packed/run.sh",
    },
    "endpoints": {
        "discover": "GET /api/v2/runtime/capabilities",
        "handshake": "POST /api/v2/runs/{runId}/runtime-handshake",
        "call": "POST /api/v2/runs/{runId}/runtime-call",
    },
}


def capability_descriptor() -> dict[str, Any]:
    return deepcopy(_CAPABILITY)


def discover_capabilities() -> list[dict[str, Any]]:
    return [capability_descriptor()]


class ConsumerRuntimeAdapter:
    """Bind a worker call to FOW's existing generic consumer receipt adapter."""

    def __init__(self, store: FowStore):
        self.store = store

    def handshake(
        self,
        run_id: str,
        request: Mapping[str, Any],
        *,
        team_id: str,
    ) -> dict[str, Any]:
        capability_id = str(request.get("capabilityId") or "").strip()
        if capability_id != CAPABILITY_ID:
            raise ValueError(f"unknown runtime capability: {capability_id or '<missing>'}")
        worker_id = str(request.get("workerId") or "").strip()
        if not worker_id:
            raise ValueError("workerId is required")
        run = self.store.get_run(run_id, team_id)
        descriptor = capability_descriptor()
        handshake_id = digest_json(
            {
                "runId": run_id,
                "workId": run["workId"],
                "workerId": worker_id,
                "capabilityId": CAPABILITY_ID,
                "descriptor": digest_json(descriptor),
            }
        )
        return {
            "handshakeId": f"hs_{handshake_id[:24]}",
            "runId": run_id,
            "workId": run["workId"],
            "workerId": worker_id,
            "capabilityId": CAPABILITY_ID,
            "descriptorDigest": digest_json(descriptor),
            "ready": True,
        }

    def call(
        self,
        run_id: str,
        request: Mapping[str, Any],
        *,
        team_id: str,
    ) -> dict[str, Any]:
        worker_id = str(request.get("workerId") or "").strip()
        if not worker_id:
            raise ValueError("workerId is required")
        handshake = self.handshake(
            run_id,
            {"capabilityId": CAPABILITY_ID, "workerId": worker_id},
            team_id=team_id,
        )
        if request.get("handshakeId") != handshake["handshakeId"]:
            raise ValueError("runtime handshakeId does not match the run, worker or capability")
        payload = dict(request)
        payload.pop("handshakeId", None)
        payload.pop("workerId", None)
        payload.setdefault("schema", "fow.consumer.receipt.v1")
        result = self.store.accept_consumer_receipt(run_id, payload, team_id)
        receipt = dict(result.get("consumer", {}).get("receipt") or {})
        return {
            "capabilityId": CAPABILITY_ID,
            "handshake": handshake,
            "result": {
                "runId": run_id,
                "status": result["status"],
                "blockedReason": result.get("blockedReason"),
            },
            "receipt": receipt,
            "run": result,
        }
