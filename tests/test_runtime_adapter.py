import json
from pathlib import Path

from fow.api.http import FowApi
from fow.store import FowStore
from tests.test_run_observability_v11 import make_run

FIXTURE = Path(__file__).parent / "fixtures" / "lloscope_consumer_receipt.json"


def receipt_for(run_id: str, work_id: str) -> dict:
    payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
    payload["contract"]["workId"] = work_id
    payload["receipt"]["runId"] = run_id
    return payload


def test_runtime_discovery_handshake_call_result_and_receipt():
    store = FowStore(":memory:")
    try:
        run = make_run(store)
        api = FowApi(store)

        status, discovered = api.dispatch("GET", "/api/v2/runtime/capabilities", None)
        assert status == 200
        capability = discovered["capabilities"][0]
        assert capability["id"] == "fow.consumer.runtime"
        assert capability["receiptSchema"] == "fow.consumer.receipt.v1"
        assert capability["environment"]["loweringPython"] == "JAX==0.11.2 with JAX_PLATFORMS=cpu"

        status, handshake = api.dispatch(
            "POST",
            f"/api/v2/runs/{run['runId']}/runtime-handshake",
            {"capabilityId": capability["id"], "workerId": "contract-worker"},
        )
        assert status == 200 and handshake["ready"] is True

        payload = receipt_for(run["runId"], run["work_id"])
        payload.update(
            {"handshakeId": handshake["handshakeId"], "workerId": "contract-worker"}
        )
        status, called = api.dispatch(
            "POST", f"/api/v2/runs/{run['runId']}/runtime-call", payload
        )
        assert status == 200
        assert called["result"]["runId"] == run["runId"]
        assert called["result"]["status"] == "blocked"
        assert called["result"]["blockedReason"]["code"] == "target_runtime_unavailable"
        assert called["receipt"]["runId"] == run["runId"]
        assert called["run"]["consumer"]["receipt"]["receiptId"] == payload["receipt"]["receiptId"]
        events = store.get_run_events(run["runId"])["events"]
        assert any(event["eventType"] == "consumer_receipt" for event in events)
    finally:
        store.close()


def test_runtime_call_requires_the_discovered_handshake():
    store = FowStore(":memory:")
    try:
        run = make_run(store)
        api = FowApi(store)
        payload = receipt_for(run["runId"], run["work_id"])
        payload.update({"handshakeId": "hs-wrong", "workerId": "contract-worker"})
        status, body = api.dispatch("POST", f"/api/v2/runs/{run['runId']}/runtime-call", payload)
        assert status == 400
        assert "handshakeId" in body["error"]
    finally:
        store.close()
