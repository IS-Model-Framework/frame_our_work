"""Generic consumer workflow receipts.

The consumer owns profile-specific facts. FOW stores the contract and receipt
as opaque JSON, while exposing the common run observability fields.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

RECEIPT_SCHEMA = "fow.consumer.receipt.v1"


def _object(value: Any, name: str) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{name} must be an object")
    return dict(value)


def normalize_receipt(payload: Mapping[str, Any], *, run_id: str, work_id: str) -> dict[str, Any]:
    """Validate the generic envelope without interpreting consumer policy."""
    data = dict(payload)
    contract = _object(data.get("contract", data.get("consumerContract")), "contract")
    if contract.get("schema") != "fow.consumer.workflow.v1":
        raise ValueError("contract schema must be fow.consumer.workflow.v1")
    if contract.get("workId", work_id) != work_id:
        raise ValueError("consumer contract workId does not match the run")

    receipt = _object(data.get("receipt"), "receipt")
    status = receipt.get("status")
    if not isinstance(status, str) or not status.strip():
        raise ValueError("receipt status is required")
    if receipt.get("runId", run_id) != run_id:
        raise ValueError("consumer receipt runId does not match the run")
    reason = receipt.get("blockedReason", receipt.get("reason"))
    if status == "blocked" and reason in (None, "", {}):
        raise ValueError("blocked receipt requires blockedReason")

    artifact_index = data.get("artifactIndex", data.get("artifacts", []))
    if not isinstance(artifact_index, list) or not all(isinstance(item, Mapping) for item in artifact_index):
        raise ValueError("artifactIndex must be a list of objects")
    normalized_artifacts = []
    for item in artifact_index:
        entry = dict(item)
        if not str(entry.get("name") or entry.get("path") or "").strip():
            raise ValueError("artifact index entries require name or path")
        if not str(entry.get("uri") or entry.get("url") or entry.get("path") or "").strip():
            raise ValueError("artifact index entries require uri, url or path")
        normalized_artifacts.append(entry)

    logs = data.get("logs", [])
    if not isinstance(logs, list):
        raise ValueError("logs must be a list")
    next_action = data.get("nextAction")
    if next_action is not None and not isinstance(next_action, (str, Mapping)):
        raise ValueError("nextAction must be a string, object or null")
    return {
        "schema": str(data.get("schema") or RECEIPT_SCHEMA),
        "contract": contract,
        "receipt": receipt,
        "manifest": data.get("manifest"),
        "artifactIndex": normalized_artifacts,
        "logs": list(logs),
        "nextAction": next_action,
    }
