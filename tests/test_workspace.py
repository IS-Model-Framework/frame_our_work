"""Work contracts, regression evidence, and versioned library boundaries."""

import json
import sqlite3

import pytest

from fow import FowStore, providers, regression
from fow.api.http import FowApi


@pytest.fixture
def api(monkeypatch, tmp_path):
    store = FowStore(tmp_path / "workspace.db")
    api = FowApi(store)
    api.executor.providers = providers.Providers(tmp_path)
    monkeypatch.setattr(api.regression, "describe", lambda: dict(revision="a" * 40))
    monkeypatch.setattr(
        api.regression,
        "execute",
        lambda c: dict(
            passed=True, cases=[dict(name="reference", state="pass")], total=1, success=1
        ),
    )
    yield api
    api.executor.close()
    store.close()


def post(api, path, expected=200, **data):
    status, value = api.dispatch("POST", "/api/v2/" + path, data)
    assert status == expected, value
    return value


def draft(api, expected=201, **options):
    return post(
        api,
        "works",
        expected,
        title="work",
        objective="check",
        profile=regression.PROFILE,
        **options,
    )


def step(api, w, action, expected=200, **data):
    return post(api, "works/" + w["work_id"] + "/" + action, expected, version=w["version"], **data)


def confirm(api, w, expected=200):
    return step(api, w, "contract/freeze", expected, confirmed=True, digest=w["draft"]["digest"])


def test_draft_must_match_human_review(api):
    w = post(api, "works", 201, title="test", objective="test", targetRatio=0.8)
    assert w["status"] == "draft" and w["contract"] is None
    for action in ("simulate", "doctor", "start", "step", "run", "prepare", "verify"):
        step(api, w, action, 409)
    for consent in (1, "true", False):
        step(api, w, "contract/freeze", 409, confirmed=consent, digest=w["draft"]["digest"])
    edited = step(
        api, w, "contract/edit", objective="edited", digest=w["draft"]["digest"], maxTrials=2
    )
    confirm(api, w, 409)
    assert not edited["evidence"] and edited["draft"]["digest"] != w["draft"]["digest"]
    frozen = confirm(api, edited)
    assert frozen["contract_digest"] == edited["draft"]["digest"] and frozen["max_trials"] == 2
    assert frozen["objective"] == "edited" and frozen["status"] == "contract_frozen"
    confirm(api, edited, 409)


def test_default_route_survives_edit_and_explicit_builtin_override(api):
    ref = api.executor.providers.add(
        dict(base="https://example.org/v1", wire="chat", model="foo", apiKey="secret")
    )
    route = dict(id=ref, model="foo")
    w = post(api, "works", 201, title="test", objective="test", models={"defaultRoute": route})
    assert set(w["draft"]["preview"]["budget"]["models"]) == {"initial", "feedback"}
    overrides = {"defaultRoute": route, "feedback": None}
    w = step(api, w, "contract/edit", digest=w["draft"]["digest"], models=overrides)
    assert w["draft"]["spec"]["models"] == overrides
    frozen = confirm(api, w)
    assert list(frozen["contract"]["budget"]["models"]) == ["initial"]
    assert frozen["contract"]["budget"]["models"]["initial"]["id"] == ref
    draft(api, 409, models={"defaultRoute": route})


def test_regression_rejects_different_cases_and_unapproved_skill(api, monkeypatch):
    w = confirm(api, draft(api))
    step(api, w, "verify", 409)
    w = step(api, w, "run")
    monkeypatch.setattr(
        api.regression, "execute", lambda c: dict(passed=True, cases=[dict(name="different")])
    )
    w = step(api, w, "verify")
    assert w["status"] == "no_winner" and not w["evidence"][-1]["payload"]["sameCases"]
    step(api, w, "archive", 409, confirmed=True)
    fields = dict(workId=w["work_id"], module="analysis", title="watch", text="check evidence")
    post(api, "library", 409, kind="skill", **fields)
    assert not post(api, "library", kind="memory", **fields)["assets"][0]["verified"]


def test_scoped_versioned_skill_node_and_retirement(api, monkeypatch):
    w = step(api, step(api, confirm(api, draft(api)), "run"), "verify")
    fields = dict(workId=w["work_id"], module="analysis", title="watch", text="check evidence")
    post(api, "library", 409, kind="skill", **fields)
    step(api, w, "archive", 409, confirmed="false")
    w = step(api, w, "archive", confirmed=True)
    skill = post(api, "library", kind="skill", **fields)["assets"][0]
    node = post(api, "library", kind="node", skillId=skill["id"], **fields)["assets"][0]
    assert node["cases"] == ["reference"] and node["proof"] == w["evidence"][1]["digest"]
    assert api.dispatch("GET", "/api/v2/library", None)[1]["assets"][0] == node
    other = FowApi.__new__(FowApi)
    other.store = api.store
    other.team_id = "second"
    assert other.dispatch("GET", "/api/v2/library", None)[1]["assets"] == []
    post(other, "library", 409, kind="memory", **fields)
    draft(api, 409, nodeId=node["id"], suite="anchors")
    child = confirm(api, draft(api, nodeId=node["id"]))
    assert child["contract"]["budget"]["node"]["skill"]["version"] == 1
    assert not child["evidence"]
    post(api, "library", id=skill["id"], version=1, **fields)
    post(api, "library", 409, id=skill["id"], version=1, retire=True)
    post(api, "library", id=skill["id"], version=2, retire=True)
    draft(api, 409, nodeId=node["id"])
    monkeypatch.setattr(
        api.regression, "execute", lambda c: dict(passed=True, cases=[dict(name="another")])
    )
    result = step(api, child, "run")
    assert not result["evidence"][0]["payload"]["matchesNode"] and result["status"] == "no_winner"


def test_versioned_template_reuses_immutable_node_after_learning(api):
    def finish(w):
        return step(
            api, step(api, step(api, confirm(api, w), "run"), "verify"), "archive", confirmed=True
        )

    finish(draft(api))
    node = api.dispatch("GET", "/api/v2/library", None)[1]["assets"][0]
    assert node["kind"] == "node" and node["version"] == 1
    w = draft(api, nodeId=node["id"], nodeStage="candidate", stageVersions={"candidate": 2})
    template = post(
        api,
        "works/" + w["work_id"] + "/save-template",
        201,
        digest=w["draft"]["digest"],
        version=w["version"],
    )
    finish(w)
    latest = api.dispatch("GET", "/api/v2/library", None)[1]["assets"][0]
    assert latest["id"] == node["id"] and latest["version"] == 2
    frozen = confirm(
        api, draft(api, templateVersion=template["graph"]["version"], **template["preset"])
    )
    assert frozen["contract"]["budget"]["node"]["version"] == 1
    assert not frozen["evidence"]
    draft(api, 409, stageVersions={"compare": -1})
    draft(api, 409, stageVersions={"compare": True})
    draft(api, 409, nodeId=node["id"], nodeStage="archive")


def test_diagnosis_is_optional_and_does_not_grade(api, monkeypatch):
    registry = api.executor.providers
    ref = registry.add(
        dict(base="https://example.org/v1", wire="chat", model="foo", apiKey="secret")
    )
    w = confirm(api, draft(api, models={"diagnose": dict(id=ref, model="foo")}))
    assert w["contract"]["budget"]["graph"]["nodes"][-1][0] == "diagnose"
    step(api, w, "diagnose", 409)
    w = step(api, w, "run")
    monkeypatch.setattr(
        registry, "invoke", lambda route, prompt: ("failed", {"input": 22, "output": 1})
    )
    after = step(api, w, "diagnose")
    assert after["status"] == w["status"] == "verifying"
    assert after["evidence"][-1]["payload"]["output"] == "failed"
    assert "secret" not in str(after)


def test_discovery_keeps_agent_identity_and_excludes_empty_presets(api):
    registry = api.executor.providers
    path = registry.home / ".cc-switch"
    path.mkdir()
    db = sqlite3.connect(path / "cc-switch.db")
    db.execute("create table providers(id,name,app_type,settings_config,meta,is_current)")
    for agent in ("claude", "claude-desktop", "gemini", "agy", "other"):
        env = (
            {
                "ANTHROPIC_AUTH_TOKEN": "sentinel",
                "ANTHROPIC_DEFAULT_SONNET_MODEL": "x",
                "ANTHROPIC_MODEL": "x[1M]",
            }
            if agent.startswith("claude")
            else {"GEMINI_API_KEY": "sentinel", "GEMINI_MODEL": "y"}
            if agent != "other"
            else {}
        )
        db.execute(
            "insert into providers values(?,?,?,?,?,1)",
            ("same", "Local", agent, json.dumps({"env": env}), "{}"),
        )
    db.commit()
    db.close()
    entries = [p for p in registry.catalog() if "agent" in p]
    assert len(set(e["id"] for e in entries)) == 5 and "sentinel" not in str(entries)
    assert [p["models"] for p in entries if p["agent"] == "claude"] == [["x"]]
    assert next(p for p in entries if p["agent"] == "other")["models"] == []
    assert next(p for p in entries if p["agent"] == "agy")["wire"] == "gemini"


@pytest.mark.parametrize("wire", ["anthropic", "gemini"])
def test_native_provider_transport(monkeypatch, wire):
    class Connection:
        status = 200

        def __init__(self, *args, **kwargs):
            pass

        def request(self, method, path, body, headers):
            assert method == "POST" and "sentinel" not in path + body.decode()
            if wire == "gemini":
                assert (
                    path == "/v1beta/models/demo:generateContent"
                    and headers["x-goog-api-key"] == "sentinel"
                )
            else:
                assert path == "/v1/messages" and headers["x-api-key"] == "sentinel"

        def getresponse(self):
            return self

        def getheader(self, *args):
            return "application/json"

        def read(self, *args):
            if wire == "gemini":
                return b'{"candidates":[{"content":{"parts":[{"text":"ok"}]}}],"usageMetadata":{"promptTokenCount":2}}'
            return b'{"content":[{"type":"text","text":"ok"}],"usage":{"input_tokens":2}}'

        def close(self):
            pass

    monkeypatch.setattr(providers.http.client, "HTTPSConnection", Connection)
    text, usage = providers.request_api(
        dict(wire=wire, base="https://example.org", key="sentinel"), "demo", "test"
    )
    assert text == "ok" and usage["input"] == 2


def test_canonical_preview_rolls_back_and_stale_save_rejected(api):
    spec = dict(profile=regression.PROFILE, title="first", objective="check")
    draft = post(api, "preview", **spec)
    assert not api.store.list_works()
    spec.update(workId=draft["preview"]["work_id"], previewDigest=draft["digest"])
    post(api, "works", 409, **(spec | dict(objective="different")))
    assert not api.store.list_works()
    w = post(api, "works", 201, **spec)
    assert w["draft"] == draft
    edited = post(
        api,
        "preview",
        editId=w["work_id"],
        digest=draft["digest"],
        version=w["version"],
        objective="next",
    )
    assert edited["digest"] != draft["digest"] and api.store.get_work(w["work_id"]) == w
    assert confirm(api, w)["contract_digest"] == draft["digest"]


def test_handoff_contains_ledger_not_credentials_or_private_session(api, monkeypatch):
    ref = api.executor.providers.add(
        dict(base="https://example.org/v1", model="test", wire="responses", apiKey="secret")
    )
    route = dict(id=ref, model="test")
    w = confirm(api, draft(api, advisors={"compare": route}, models={"diagnose": route}))
    w = step(api, w, "run")
    prompts = []

    def model(r, prompt):
        prompts.append(prompt)
        return ("check repeats", {})

    monkeypatch.setattr(api.executor.providers, "invoke", model)
    w = step(api, w, "review", stage="compare")
    w = step(api, w, "diagnose")
    assert (
        "handoff.v1" in prompts[-1]
        and "check repeats" in prompts[-1]
        and "secret" not in str(prompts)
    )
    assert w["status"] == "verifying" and w["calls"][-2]["node"] == "review@1"
    _, result = api.dispatch("GET", "/api/v2/works/" + w["work_id"] + "/result", None)
    assert result["schema"] == "lloscope.check.v1" and "check repeats" not in str(result)
    assert len(result["runs"]) == 1


def test_unknown_skill_and_foreign_advisor_blocked(api):
    draft(api, 409, choices={"initial": "not-registered"})
    draft(api, 409, advisors={"missing": {"id": "unknown", "model": "unknown"}})


def test_stage_effort_override_and_inheritance(api):
    ref = api.executor.providers.add(
        dict(base="https://example.org/v1", wire="responses", model="foo", apiKey="test", efforts=["high", "low"])
    )
    route = dict(id=ref, model="foo", effort="high")
    w = post(api, "works", 201, title="test", objective="test", models={"defaultRoute": route})
    assert w["draft"]["preview"]["budget"]["models"]["feedback"]["effort"] == "high"
    for effort, status in [("unknown", 409), ("low", 200)]:
        edited = step(api, w, "contract/edit", status, digest=w["draft"]["digest"],
                      models={"defaultRoute": route, "feedback": dict(route, effort=effort)})
    models = confirm(api, edited)["contract"]["budget"]["models"]
    assert models["initial"]["effort"] == "high"
    assert models["feedback"]["effort"] == "low"
