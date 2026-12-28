import json
import sqlite3

import pytest

from fow import FowStore, bots, providers
from fow.api.http import FowApi


def test_builtin_pallaskernels_bot_is_strict_and_versioned():
    definition = bots.pallaskernels_bot()
    catalog = bots.BotCatalog([definition])

    assert definition.execution_mode == "code_only"
    assert definition.agent is None
    assert definition.code_entrypoint == "builtin:pallaskernels.full-workflow"
    assert not definition.callable_bots
    assert definition.acceptance_gate["mode"] == "both"
    assert {skill["id"] for skill in definition.skills} == {
        "precision-alignment",
        "code-constraint-check",
        "acceptance",
        "lloscope",
        "framework-adaptation",
    }
    assert catalog.get(definition.bot_id, definition.version) == definition
    with pytest.raises(KeyError):
        catalog.get(definition.bot_id, definition.version + 1)


def test_bot_http_payload_reuses_templates_route():
    store = FowStore()
    api = FowApi(store)
    try:
        status, payload = api.dispatch("GET", "/api/v2/templates", None)
        assert status == 200
        assert payload["bots"][0]["botId"] == "pallaskernels.full-workflow"
        assert payload["bots"][0]["executionMode"] == "code_only"
    finally:
        api.executor.close()
        store.close()


def test_legacy_assets_and_graphs_are_adapted_without_moving_dependencies():
    graph = {
        "stages": [
            {"id": "contract", "requires": [], "children": [{"id": "old", "name": "Old", "source": "legacy.py"}]},
            {"id": "run", "requires": ["contract"], "children": [{"id": "run", "name": "Run", "source": "run.py"}]},
        ],
        "nodes": [("contract", "Contract", "gate")],
    }
    adapted = bots.adapt_graph(graph)
    assert adapted["stages"][1]["children"][0]["bot"]["executionMode"] == "code_only"
    assert adapted["templateInstances"][1]["dependsOn"] == ["contract"]
    assert bots.legacy_asset_to_skill({"id": "asset", "version": 2, "title": "Skill"})["ref"] == "asset@2"


def test_event_compatibility_keeps_server_dedupe_key():
    event = bots.BotEvent("run", "event", "started", seq=3)
    assert event.dedupe_key == ("run", "event")
    assert event.to_dict()["seq"] == 3


def test_declared_efforts_accepts_cache_objects_and_normalizes():
    assert providers._declared_efforts(
        {
            "supported_reasoning_levels": [
                {"effort": "LOW"},
                {"effort": "high"},
                {"effort": "high"},
            ]
        }
    ) == ["low", "high"]


def test_codex_toml_effort_and_model_cache_alias_are_merged(monkeypatch, tmp_path):
    monkeypatch.setattr(providers, "codex_cli", lambda: "codex")
    cache = {
        "models": [
            {
                "slug": "gpt-6-astra",
                "visibility": "list",
                "supported_reasoning_levels": [{"effort": "low"}, {"effort": "high"}],
            },
            {
                "slug": "hidden-model",
                "visibility": "hide",
                "supported_reasoning_levels": [{"effort": "medium"}],
            },
        ]
    }
    cache_path = tmp_path / ".codex"
    cache_path.mkdir()
    (cache_path / "models_cache.json").write_text(json.dumps(cache), encoding="utf8")

    switch = tmp_path / ".cc-switch"
    switch.mkdir()
    db = sqlite3.connect(switch / "cc-switch.db")
    db.execute(
        "create table providers(id,name,app_type,settings_config,meta,is_current)"
    )
    config = (
        'model = "gpt-6.3-astra"\n'
        'model_provider = "openai"\n'
        'model_reasoning_effort = "HIGH"\n'
        "[model_providers.openai]\n"
        'base_url = "https://example.org/v1"\n'
    )
    settings = {
        "config": config,
        "auth": {"OPENAI_API_KEY": "secret"},
        "modelCatalog": {"models": []},
    }
    direct = providers.cc_config("codex", settings, {})
    assert direct["effortsByModel"]["gpt-6.3-astra"] == ["high"]
    db.execute(
        "insert into providers values(?,?,?,?,?,1)",
        ("codex", "My Codex", "codex", json.dumps(settings), "{}"),
    )
    db.commit()
    db.close()

    registry = providers.Providers(tmp_path)
    entries = registry.catalog()
    codex = next(item for item in entries if item.get("agent") == "codex")
    assert "gpt-6.3-astra" in codex["models"]
    assert codex["effortsByModel"]["gpt-6.3-astra"] == ["low", "high"]
