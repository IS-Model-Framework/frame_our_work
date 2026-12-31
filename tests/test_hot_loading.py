from __future__ import annotations

import pytest

from fow.api.http import FowApi
from fow.domain import digest_json
from fow.hot_loading import HotLoadError, HotLoadRegistry
from fow.store import FowStore


def test_hot_load_versions_validate_checksum_and_activate_atomically():
    store = FowStore(":memory:")
    registry = HotLoadRegistry(store, actor="alice")
    payload = {"entrypoint": "fow.workflow:run", "limit": 4}

    created = registry.register(
        "workflow.main",
        "workflow",
        "2026.12.31-1",
        payload,
        checksum=digest_json(payload),
        activate=True,
    )
    assert created["checksum"] == digest_json(payload)
    assert registry.active("workflow.main")["version"] == "2026.12.31-1"

    with pytest.raises(HotLoadError, match="different checksum"):
        registry.register("workflow.main", "workflow", "2026.12.31-1", {"limit": 8})
    with pytest.raises(HotLoadError, match="does not match"):
        registry.register("workflow.other", "workflow", "1", {}, checksum="0" * 64)
    with pytest.raises(HotLoadError, match="incompatible"):
        registry.register(
            "workflow.bad",
            "workflow",
            "1",
            {},
            compatibility={"runtimeVersion": "999"},
        )


def test_protected_soul_requires_proposal_and_approval_and_can_rollback():
    store = FowStore(":memory:")
    registry = HotLoadRegistry(store, actor="alice")
    first = registry.register("soul", "policy", "1", {"text": "baseline"}, activate=True)
    assert first["proposal"]["status"] == "pending"
    assert registry.active("soul") is None

    approved = registry.approve("soul", first["proposal"]["proposalId"])
    assert approved["proposal"]["status"] == "approved"
    assert registry.active("soul")["version"] == "1"

    second = registry.register("soul", "policy", "2", {"text": "candidate"}, propose=True)
    assert second["proposal"]["status"] == "pending"
    registry.approve("soul", second["proposal"]["proposalId"])
    assert registry.active("soul")["version"] == "2"
    registry.rollback("soul")
    assert registry.active("soul")["version"] == "1"

    events = registry.audit("soul")
    assert [event["eventType"] for event in events] == [
        "hot_load.version_registered",
        "hot_load.proposed",
        "hot_load.approved",
        "hot_load.activate",
        "hot_load.version_registered",
        "hot_load.proposed",
        "hot_load.approved",
        "hot_load.activate",
        "hot_load.rollback",
    ]


def test_local_api_exposes_versioned_hot_load_contract():
    api = FowApi(FowStore(":memory:"), actor="alice")
    status, created = api.dispatch(
        "POST",
        "/api/v2/hot-load",
        {"resourceId": "skill.review", "kind": "skill", "version": "1", "payload": {"text": "check"}},
    )
    assert status == 201
    assert created["checksum"] == digest_json({"text": "check"})

    status, activated = api.dispatch(
        "POST", "/api/v2/hot-load/skill.review/activate", {"version": "1"}
    )
    assert status == 200
    assert activated["version"] == "1"
    status, detail = api.dispatch("GET", "/api/v2/hot-load/skill.review", None)
    assert status == 200
    assert detail["active"]["checksum"] == created["checksum"]
    assert detail["audit"][-1]["eventType"] == "hot_load.activate"

