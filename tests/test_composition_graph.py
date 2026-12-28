from fow import FowStore, regression, templates
from fow.api.http import FowApi
from fow.packed.campaign import PROFILE


def test_catalog_has_three_profiles_and_versioned_stage_options():
    entries = templates.catalog()
    assert [entry["profile"] for entry in entries] == [
        PROFILE,
        regression.PROFILE,
        regression.FRAMEWORK,
    ]
    for entry in entries:
        assert entry["graph"]["stages"]
        assert all(stage["versions"] == [1, 2] for stage in entry["graph"]["stages"])
        assert all(
            node["filename"].endswith(".md")
            for stage in entry["graph"]["stages"]
            for node in stage["children"]
        )


def test_stage_version_is_separate_from_skill_choice():
    graph = templates.template(
        PROFILE, choices={"initial": "q-minor@1"}, stage_versions={"initial": 2}
    )
    stage = next(item for item in graph["stages"] if item["id"] == "initial")
    assert stage["version"] == 2
    assert stage["selected"] == "q-minor@1"
    assert stage["selected"] != str(stage["version"])


def test_local_graph_has_composition_shape():
    graph = templates.template("numpy-attention-v1")
    assert len(graph["stages"]) == 8
    assert all("attachedNode" in stage for stage in graph["stages"])


def test_direct_template_derivation_api_saves_valid_versioned_entry(tmp_path):
    store = FowStore(tmp_path / "templates.db")
    api = FowApi(store)
    try:
        status, entry = api.dispatch(
            "POST",
            "/api/v2/templates",
            {
                "profile": PROFILE,
                "derivedFrom": 2,
                "label": "高 Roofline 探索",
                "note": "首轮采用对照优先策略，预算 5 次",
                "stageVersions": {"initial": 2, "compare": 2},
                "choices": {"initial": "q-minor@1", "feedback": "wave@1"},
                "targetRatio": 1 / 1.05,
                "minRooflinePct": 50,
                "maxTrials": 5,
            },
        )
        assert status == 201, entry
        assert entry["graph"]["version"] == 3
        assert entry["label"] == "高 Roofline 探索"
        assert entry["preset"]["choices"] == {"initial": "q-minor@1", "feedback": "wave@1"}
        assert entry["preset"]["maxTrials"] == 5

        status, listing = api.dispatch("GET", "/api/v2/templates", None)
        assert status == 200
        saved = [
            item
            for item in listing["catalog"]
            if item["profile"] == PROFILE and item["graph"]["version"] == 3
        ]
        assert len(saved) == 1
        assert saved[0]["label"] == "高 Roofline 探索"

        # Invalid skill choice or stage version must still be blocked
        bad_status, _ = api.dispatch(
            "POST",
            "/api/v2/templates",
            {"profile": PROFILE, "choices": {"initial": "nonexistent@9"}},
        )
        assert bad_status == 409
    finally:
        api.executor.close()
        store.close()
