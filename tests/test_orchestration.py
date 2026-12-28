from __future__ import annotations

import pytest

from fow import templates
from fow.domain import BotDefinition
from fow.orchestration import (
    TemplateGraph,
    draft_prompt,
    event_page,
    event_sink,
    prompt_draft,
    validate_prompt_draft,
)


def graph():
    return {
        "botDefinitions": [
            {"botId": "a", "version": 1, "name": "A", "executionMode": "agent", "agent": "agent-a", "callableBots": ["b"], "skills": ["skill-a"]},
            {"botId": "b", "version": 1, "name": "B", "executionMode": "agent", "agent": "agent-b"},
            {"botId": "code", "version": 1, "name": "Code", "executionMode": "code_only", "codeEntrypoint": "pkg.handler:run"},
        ],
        "templateInstances": [
            {"id": "root", "botId": "a", "version": 1, "dependsOn": [], "gateMode": "none"},
            {"id": "child", "botId": "b", "version": 1, "dependsOn": ["root"], "gateMode": "after_finish"},
        ],
    }


def test_template_graph_validates_acyclic_and_preserves_versions():
    graph_obj = TemplateGraph.from_graph(graph())
    assert [item["id"] for item in graph_obj.bots] == ["root", "child"]
    assert graph_obj.definitions[("a", 1)].agent == "agent-a"
    bad = graph()
    bad["templateInstances"][0]["dependsOn"] = ["child"]
    bad["templateInstances"][1]["dependsOn"] = ["root"]
    with pytest.raises(Exception, match="cycle"):
        TemplateGraph.from_graph(bad)


def test_legacy_graph_migration_preserves_archived_stage_fields():
    converted = templates.template("numpy-attention-v1")
    graph_obj = TemplateGraph.from_graph(converted)
    assert graph_obj.bots and converted["stages"] and converted["templateInstances"]


def test_server_assigned_seq_page_deduplicates_by_run_and_event():
    records = [
        {"runId": "r", "eventId": "x", "seq": 7},
        {"runId": "r", "eventId": "x", "seq": 7},
        {"runId": "r", "eventId": "y", "seq": 8},
    ]
    assert event_page(records, after_seq=7) == [records[-1]]
    assert len(event_page(records)) == 2


def test_prompt_warns_when_not_in_callable_scope():
    g = TemplateGraph.from_graph(graph())
    assert draft_prompt("invite:missing", g)["warnings"]


def test_prompt_draft_returns_frozen_structure_and_warnings():
    g = graph()
    result = prompt_draft("invite:b@1\ninvite:missing", g)
    assert result["valid"] is True
    assert result["template"]["prompt"] == "invite:b@1\ninvite:missing"
    assert result["template"]["warnings"]
    checked = validate_prompt_draft({"prompt": "invite:missing", "graph": g})
    assert checked["template"]["warnings"]


def test_event_sink_trusts_saved_server_seq_and_replays_original():
    saved = {}

    def writer(run_id, event):
        assert event["runId"] == run_id
        assert event["data"] == event["payload"]
        assert "seq" not in event
        key = (run_id, event["eventId"])
        if key not in saved:
            saved[key] = {**event, "seq": len(saved) + 1}
        return saved[key]

    sink = event_sink(writer)
    event = {"runId": "run-1", "eventId": "evt-1", "type": "code.log", "payload": {"x": 1}}
    assert sink(event) == {"seq": 1}
    assert sink({**event, "payload": {"x": 2}}) == {"seq": 1}
    assert "seq" not in event


def test_event_sink_supports_team_and_local_writer_signatures():
    from fow.store import StoreError

    calls = []

    class LocalStore:
        def append_run_event(self, run_id, event, team_id):
            calls.append((run_id, event["eventId"], team_id))
            assert isinstance(event["data"], dict)
            return {**event, "runId": run_id, "seq": 4}

    class TeamSession:
        def append_run_event(self, run_id, event):
            calls.append((run_id, event["eventId"]))
            assert isinstance(event["data"], dict)
            return {**event, "runId": run_id, "seq": 5}

    local = event_sink(LocalStore().append_run_event, "team-a")
    team = event_sink(TeamSession().append_run_event)
    assert local({"runId": "trial_2", "eventId": "evt-2", "type": "metrics", "payload": {}}) == {"seq": 4}
    assert team({"runId": "run-3", "eventId": "evt-3", "type": "code.log", "data": {}}) == {"seq": 5}
    with pytest.raises(StoreError, match="data must be an object"):
        team({"runId": "run-3", "eventId": "evt-4", "data": []})
    assert calls == [("trial_2", "evt-2", "team-a"), ("run-3", "evt-3")]


def test_code_only_validation_is_not_agent_fallback():
    with pytest.raises(ValueError):
        BotDefinition.from_dict(
            {
                "botId": "bad",
                "version": 1,
                "name": "bad",
                "executionMode": "code_only",
                "codeEntrypoint": "run",
                "agent": "not-allowed",
            }
        )
