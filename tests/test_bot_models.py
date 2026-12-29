import pytest

from fow import templates
from fow.domain import BotDefinition, BotTemplateInstance, RunBot, normalize_legacy_node


def test_code_only_bot_has_no_agent_fallback():
    bot = BotDefinition.from_dict(
        {
            "botId": "formatter",
            "version": 1,
            "name": "Formatter",
            "executionMode": "code_only",
            "codeEntrypoint": "tools.format:run",
            "constraints": {"network": "disabled"},
            "executionPolicy": {"timeoutSeconds": 30},
        }
    )

    assert bot.agent is None
    assert bot.code_entrypoint == "tools.format:run"
    assert bot.execution_policy["timeoutSeconds"] == 30
    assert bot.to_dict()["runtime"] == {
        "agentSource": None,
        "model": None,
        "reasoningEffort": None,
    }

    with pytest.raises(ValueError, match="dynamically delegate"):
        BotDefinition.from_dict(
            {
                "botId": "bad",
                "version": 1,
                "name": "Bad",
                "executionMode": "code_only",
                "codeEntrypoint": "tools.bad:run",
                "callableBots": ["other"],
            }
        )


def test_agent_bot_keeps_runtime_contract():
    bot = BotDefinition.from_dict(
        {
            "botId": "reviewer",
            "version": 2,
            "name": "Reviewer",
            "executionMode": "agent",
            "agent": "codex",
            "runtime": {"agentSource": "local", "model": "gpt", "reasoningEffort": "high"},
            "callableBots": ["formatter"],
            "acceptanceGate": {"mode": "both", "auto_checks": ["lint"]},
        }
    )

    assert bot.agent == "codex"
    assert bot.model == "gpt"
    assert bot.agent_source == "local"
    assert bot.callable_bots == ("formatter",)
    assert bot.acceptance_gate["mode"] == "both"


def test_bot_profile_fields_validate_and_round_trip():
    bot = BotDefinition.from_server_dict(
        {
            "botId": "reviewer",
            "version": 3,
            "name": "Reviewer",
            "agent": "codex",
            "avatar_id": "avatar-20",
            "memory_refresh_time": "09:05",
            "memory_refresh_timezone": "Asia/Shanghai",
            "owner": "member-1",
            "createdBy": "Qihang",
            "createdAt": "2026-12-29T01:00:00+00:00",
            "editable": True,
        }
    )

    payload = bot.to_dict()
    assert payload["avatarId"] == "avatar-20"
    assert payload["memoryRefreshTime"] == "09:05"
    assert payload["memoryRefreshTimezone"] == "Asia/Shanghai"
    assert payload["owner"] == "member-1"
    assert payload["createdBy"] == "Qihang"
    assert payload["canEdit"] is True
    assert payload["editable"] is True

    untrusted = BotDefinition.from_dict(
        {**payload, "owner": "forged", "createdBy": "forged", "canEdit": True}
    )
    assert untrusted.owner_id is None
    assert untrusted.created_by is None
    assert untrusted.can_edit is False

    with pytest.raises(ValueError, match="avatar_id"):
        BotDefinition.from_dict({"botId": "bad", "version": 1, "name": "Bad", "agent": "codex", "avatarId": "avatar-21"})
    with pytest.raises(ValueError, match="HH:MM"):
        BotDefinition.from_dict({"botId": "bad", "version": 1, "name": "Bad", "agent": "codex", "memoryRefreshTime": "9:05", "memoryRefreshTimezone": "UTC"})
    with pytest.raises(ValueError, match="required"):
        BotDefinition.from_dict({"botId": "bad", "version": 1, "name": "Bad", "agent": "codex", "memoryRefreshTime": "09:05"})


def test_run_bot_requires_invocation_and_preserves_effective_agent():
    run = RunBot.from_dict(
        {
            "runId": "run-1",
            "invocationId": "inv-1",
            "botId": "reviewer",
            "version": 2,
            "status": "running",
            "effectiveAgent": {"agent": "codex", "model": "gpt"},
        }
    )

    assert run.to_dict()["invocationId"] == "inv-1"
    assert run.effective_agent["model"] == "gpt"
    with pytest.raises((TypeError, ValueError)):
        RunBot.from_dict({"runId": "run-1", "botId": "reviewer", "version": 1, "status": "running"})


def test_legacy_node_maps_to_code_bot_and_template_edge():
    legacy = {"id": "old-node", "name": "Old", "version": 1, "skill": "check", "source": "legacy.md"}
    bot = normalize_legacy_node(legacy)
    assert bot["executionMode"] == "code_only"
    assert bot["agent"] is None
    assert bot["codeEntrypoint"] == "legacy.md"

    graph = templates.template("numpy-attention-v1")
    instance = graph["templateInstances"][1]
    assert set(instance) == {"id", "botId", "version", "dependsOn", "onEnter", "onExit"}
    assert instance["dependsOn"] == ["contract"]
    assert "templateInstance" in graph["stages"][1]["children"][0]


def test_template_instance_round_trip():
    instance = BotTemplateInstance.from_dict(
        {"id": "stage::bot@1", "botId": "bot", "version": 1, "dependsOn": ["contract"]}
    )
    assert instance.to_dict()["dependsOn"] == ["contract"]
