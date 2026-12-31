from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import pytest

from fow import templates
from fow.api.http import FowApi
from fow.domain import digest_json
from fow.hot_loading import HotLoadError, HotLoadRegistry
from fow.packed.campaign import PROFILE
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


def test_active_workflow_skill_config_and_policy_are_read_through_real_paths():
    store = FowStore(":memory:")
    api = FowApi(store, actor="alice")

    base_graph = templates.template(PROFILE)
    workflow_payload = {"profile": PROFILE, "graph": {**base_graph, "name": "Hot workflow"}}
    api.hot_load.register(
        f"workflow:{PROFILE}", "workflow", "2", workflow_payload, activate=True
    )
    assert templates.template(PROFILE, hot_load=api.hot_load)["name"] == "Hot workflow"

    api.hot_load.register(
        "skill:review", "skill", "3", {"id": "review", "title": "Review", "text": "hot skill"}, activate=True
    )
    skills = templates.library(store, "default", api.hot_load)
    assert next(item for item in skills if item["id"] == "review")["text"] == "hot skill"

    status, work = api.dispatch(
        "POST", "/api/v2/works", {"title": "Config", "objective": "Config"}
    )
    assert status == 201
    api.hot_load.register("config:workflow", "config", "1", {"maxTrials": 2}, activate=True)
    contract = api._preview(work, {"profile": api.runtime.harness.profile_id}).to_dict()
    assert contract["budget"]["maxTrials"] == 2

    status, frozen = api.dispatch(
        "POST",
        f"/api/v2/works/{work['work_id']}/contract/freeze",
        {"confirmed": True, "digest": work["draft"]["digest"], "version": work["version"]},
    )
    assert status == 200 and frozen["status"] == "contract_frozen"
    proposal = api.hot_load.register(
        "global-policy", "policy", "1", {"text": "approved policy"}, activate=True
    )["proposal"]
    api.hot_load.approve("global-policy", proposal["proposalId"])
    status, handoff = api.dispatch(
        "GET", f"/api/v2/works/{work['work_id']}/handoff/contract", None
    )
    assert status == 200
    assert handoff["evidencePolicy"] == "approved policy"


def test_frozen_contract_uses_active_workflow_graph():
    store = FowStore(":memory:")
    api = FowApi(store, actor="alice")
    profile = api.runtime.harness.profile_id
    base_graph = templates.template(profile)
    hot_graph = {**base_graph, "name": "frozen hot workflow"}
    api.hot_load.register(
        f"workflow:{profile}",
        "workflow",
        "2",
        {"profile": profile, "graph": hot_graph},
        activate=True,
    )

    status, work = api.dispatch(
        "POST", "/api/v2/works", {"title": "Freeze", "objective": "Freeze"}
    )
    assert status == 201
    api._draft(work, {"profile": profile})
    draft = store.get_work(work["work_id"])["draft"]
    status, frozen = api.dispatch(
        "POST",
        f"/api/v2/works/{work['work_id']}/contract/freeze",
        {"confirmed": True, "digest": draft["digest"], "version": work["version"]},
    )
    assert status == 200
    assert frozen["contract"]["budget"]["graph"]["name"] == "frozen hot workflow"


def test_skill_hot_load_cannot_replace_identity_or_provenance_fields():
    store = FowStore(":memory:")
    registry = HotLoadRegistry(store, actor="alice")
    registry.register(
        "skill:safe",
        "skill",
        "7",
        {
            "id": "evil",
            "kind": "node",
            "version": 99,
            "retired": True,
            "verified": True,
            "scope": "other",
            "text": "allowed text",
        },
        activate=True,
    )

    skills = templates.library(store, "default", registry)
    item = next(skill for skill in skills if skill["id"] == "safe")
    assert item["id"] == "safe"
    assert item["kind"] == "skill"
    assert item["version"] == 7
    assert item["retired"] is False
    assert item.get("verified") is not True
    assert item["text"] == "allowed text"
    assert not any(skill["id"] == "evil" for skill in skills)


def test_hot_load_active_reads_are_serialized_during_activation():
    store = FowStore(":memory:")
    registry = HotLoadRegistry(store, actor="alice")
    registry.register("workflow.main", "workflow", "0", {"value": 0}, activate=True)

    def read_active(_):
        values = []
        for _ in range(100):
            values.append(registry.active("workflow.main")["version"])
        return values

    def activate_versions(_):
        for index in range(1, 16):
            registry.register(
                "workflow.main", "workflow", str(index), {"value": index}, activate=True
            )

    with ThreadPoolExecutor(max_workers=8) as pool:
        reads = [pool.submit(read_active, index) for index in range(7)]
        writer = pool.submit(activate_versions, 0)
        for future in reads:
            assert all(value.isdigit() for value in future.result())
        writer.result()
    assert registry.active("workflow.main")["version"] == "15"


def test_hot_load_library_reads_are_serialized_during_activation():
    store = FowStore(":memory:")
    registry = HotLoadRegistry(store, actor="alice")
    registry.register("skill:review", "skill", "0", {"text": "zero"}, activate=True)

    def read_library(_):
        for _ in range(100):
            item = next(
                skill for skill in templates.library(store, "default", registry)
                if skill["id"] == "review"
            )
            assert item["kind"] == "skill"
            assert item["retired"] is False
            assert item["text"] in {"zero", "one"}

    def activate_versions(_):
        for index in range(1, 16):
            registry.register(
                "skill:review", "skill", str(index), {"text": "one"}, activate=True
            )

    with ThreadPoolExecutor(max_workers=8) as pool:
        readers = [pool.submit(read_library, index) for index in range(7)]
        writer = pool.submit(activate_versions, 0)
        for future in readers:
            future.result()
        writer.result()
    assert registry.active("skill:review")["version"] == "15"
