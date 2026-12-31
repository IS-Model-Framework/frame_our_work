from __future__ import annotations

import json
from pathlib import Path

from fow.api.http import FowApi
from fow.workflow import artifact
from tests.test_run_observability_v11 import make_run

FIXTURE = Path(__file__).parent / "fixtures" / "lloscope_consumer_receipt.json"


def receipt_for(run_id: str, work_id: str) -> dict:
    payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
    payload["contract"]["workId"] = work_id
    payload["receipt"]["runId"] = run_id
    return payload


def test_consumer_receipt_persists_contract_block_reason_manifest_and_index():
    from fow.store import FowStore

    store = FowStore(":memory:")
    try:
        run = make_run(store)
        payload = receipt_for(run["runId"], run["work_id"])
        updated = store.accept_consumer_receipt(run["runId"], payload)

        assert updated["status"] == "blocked"
        assert updated["blockedReason"]["code"] == "target_runtime_unavailable"
        assert updated["consumerContract"]["executionProfileId"] == "lloscope-offline-v1"
        assert updated["consumer"]["manifest"]["schema"] == "lloscope.manifest.v1"
        assert [item["name"] for item in updated["artifactLinks"]] == ["manifest.json", "report.xml"]
        assert updated["nextAction"].startswith("retry on")
        assert [item["name"] for item in store.get_run_artifacts(run["runId"])] == [
            "manifest.json",
            "report.xml",
        ]
    finally:
        store.close()


def test_consumer_receipt_is_visible_through_run_and_product_paths():
    from fow.store import FowStore

    store = FowStore(":memory:")
    try:
        run = make_run(store)
        payload = receipt_for(run["runId"], run["work_id"])
        api = FowApi(store)
        status, response = api.dispatch(
            "POST", f"/api/v2/runs/{run['runId']}/consumer-receipt", payload
        )
        assert status == 200
        assert response["status"] == "blocked"

        status, response = api.dispatch("GET", f"/api/v2/runs/{run['runId']}", None)
        assert status == 200
        assert response["logs"] == payload["logs"]
        assert response["artifactLinks"][0]["uri"] == "local://manifest.json"
        assert response["nextAction"] == payload["nextAction"]

        product = artifact(store.get_work(run["work_id"]))
        consumer_run = next(item for item in product["runs"] if item["id"] == run["runId"])
        assert consumer_run["consumerStatus"] == "blocked"
        assert consumer_run["blockedReason"]["code"] == "target_runtime_unavailable"
    finally:
        store.close()


def test_blocked_receipt_requires_a_reason():
    from fow.store import FowStore, StoreError

    store = FowStore(":memory:")
    try:
        run = make_run(store)
        payload = receipt_for(run["runId"], run["work_id"])
        payload["receipt"].pop("blockedReason")
        try:
            store.accept_consumer_receipt(run["runId"], payload)
        except StoreError as exc:
            assert "blockedReason" in str(exc)
        else:
            raise AssertionError("blocked receipt without reason was accepted")
    finally:
        store.close()
