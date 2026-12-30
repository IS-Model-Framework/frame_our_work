import json

import pytest

from fow import proton
from fow.api.http import FowApi
from fow.domain import digest_json
from fow.orchestration import events, snapshot
from fow.store import FowStore


@pytest.fixture
def api(tmp_path, monkeypatch):
    cases = [
        dict(id="test_a", tpu=False),
        dict(id="test_tpu", tpu=True),
        dict(id="test_b", tpu=False),
    ]
    monkeypatch.setenv("FOW_PROTON_HOME", str(tmp_path))
    monkeypatch.setattr(proton, "CASE_DIGEST", digest_json(cases))
    monkeypatch.setattr(proton, "verify_source", lambda home: None)
    (tmp_path / "discovery.json").write_text(json.dumps(cases))
    store = FowStore(tmp_path / "run.db")
    api = FowApi(store)
    try:
        yield api
    finally:
        api.executor.close()
        store.close()


def request(api, route, data=None, status=200):
    code, body = api.dispatch("POST" if data is not None else "GET", "/api/v2/" + route, data)
    assert code == status, body
    return body


def freeze(api):
    params = dict(profile=proton.PROFILE, title=proton.NAME, objective="CPU")
    request(api, "works", dict(params, models={"test": 1}), 409)
    w = request(api, "works", params, 201)
    route = "works/" + w["work_id"]
    w = request(
        api,
        route + "/contract/freeze",
        dict(version=w["version"], digest=w["draft"]["digest"], confirmed=True),
    )
    return route, w


@pytest.mark.parametrize("outcome", ["passed", "failed", "blocked", "skipped"])
def test_formal_run(api, monkeypatch, outcome):
    calls = []

    def fake(home, folder, mode):
        calls.append(mode)
        assert (folder / "manifest.json").exists()
        rows = [dict(id="test_a", status="passed", executionMs=3.5, compileMs=1.25, log="test log")]
        if outcome != "blocked":
            rows.append(
                dict(id="test_b", status=outcome, executionMs=1.0, compileMs=None, log="case b")
            )
        (folder / "cases.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
        return int(outcome == "failed")

    monkeypatch.setattr(proton, "invoke", fake)
    assert request(api, "templates")["catalog"][-1]["graph"]["name"] == proton.NAME
    route, w = freeze(api)
    run = "runs/" + w["work_id"]
    assert all(
        b["executionMode"] == "code_only"
        for b in w["contract"]["budget"]["graph"]["botDefinitions"]
    )
    request(api, route + "/start", dict(version=w["version"], proposal={}), 409)
    request(api, route + "/step", dict(version=w["version"]), 409)
    request(api, run + "/roundtable/invite", dict(botId="x"), 409)
    result = request(api, route + "/start", dict(version=w["version"]), 202)
    assert snapshot(result)["status"] == ("succeeded" if outcome == "passed" else "failed")
    assert events(result)[0]["type"] == "run.started"
    assert events(result)[-1]["type"] == "run.finished"
    assert request(api, route + "/result")["cases"][1]["status"] == "skipped"
    assert request(api, route + "/result")["cases"][2]["status"] == outcome
    assert request(api, route + "/runs")["runs"] == [request(api, run)]
    assert request(api, run + "/metrics")["metrics"]["total"] == 3
    assert request(api, run + "/artifacts")["artifacts"]
    assert "test log" in request(api, run + "/artifacts/case-0001.json")["content"]
    request(api, run + "/artifacts/run.db", status=404)
    request(api, route + "/start", dict(version=result["version"]), 409)
    assert len(request(api, "works")["works"]) == 1
    request(api, "works", dict(profile=proton.PROFILE, title=proton.NAME, objective="CPU"), 409)
    assert request(api, "runs/compare")["runs"][0]["hardware"] == "CPU"
    recorded = request(api, run + "/events")["events"]
    assert [e["type"] for e in recorded].count("run.started") == 1
    assert all(e["execution_mode"] == "code_only" for e in recorded)
    assert calls == ["cpu"]


def test_fail_closed(api, tmp_path, monkeypatch):
    route, w = freeze(api)
    monkeypatch.setattr(proton, "invoke", lambda *args: pytest.fail("must not run"))
    (tmp_path / "discovery.json").write_text("[]")
    request(api, route + "/start", dict(version=w["version"]), 409)
    monkeypatch.delenv("FOW_PROTON_HOME")
    request(api, route + "/start", dict(version=w["version"]), 409)
    assert not any(e["profile"] == proton.PROFILE for e in request(api, "templates")["catalog"])


def test_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("SKYPILOT_API_SERVER_ENDPOINT", "not-allowed")
    monkeypatch.setenv("JAX_PLATFORMS", "tpu")
    monkeypatch.setenv("PYTEST_ADDOPTS", "--collect-only")
    env = proton.environment(tmp_path)
    assert not {"SKYPILOT_API_SERVER_ENDPOINT", "PYTEST_ADDOPTS"} & env.keys()
    assert env["JAX_PLATFORMS"] == "cpu" and env["GIT_ALLOW_PROTOCOL"] == "file"
    assert env["USERNAME"] == "fow-cpu"


def test_windows_audit_only_local_tools():
    import sys

    from fow.proton_pytest import offline

    offline("subprocess.Popen", (None, "git ls-files", None, None))
    offline("subprocess.Popen", (None, f'"{sys.executable}" -c pass', None, None))
    for cmd in ["sky launch", "bash export.sh", "git-shadow ls-files", "cmd.exe /c python"]:
        with pytest.raises(PermissionError):
            offline("subprocess.Popen", (None, cmd, None, None))
    with pytest.raises(PermissionError):
        offline("socket.connect", ())
