"""Local providers and the boundary between suggestions and measured trials."""

import json
import sqlite3
from types import SimpleNamespace

import pytest

from fow import providers
from fow.api.http import FowApi
from fow.providers import Providers, usage
from fow.store import FowStore, StoreError


@pytest.fixture
def registry(monkeypatch, tmp_path):
    monkeypatch.delenv("FOW_API_KEY", raising=False)
    monkeypatch.setattr(providers, "codex_cli", lambda: None)
    return Providers(tmp_path)


def test_full_directory_and_binding(registry):
    folder = registry.home / ".cc-switch"
    folder.mkdir()
    db = sqlite3.connect(folder / "cc-switch.db")
    db.execute(
        "create table providers(id text, name text, settings_config text, app_type text, is_current integer)"
    )
    cfg = {
        "config": 'model="first"\nmodel_provider="demo"\n[model_providers.demo]\nbase_url="https://example.org/api/v1"',
        "modelCatalog": {"models": [{"model": f"test-{i}"} for i in range(13)]},
        "auth": {"OPENAI_API_KEY": "secret-sentinel"},
    }
    db.execute(
        "insert into providers values(?,?,?, ?,1)", ("local", "Local", json.dumps(cfg), "codex")
    )
    db.commit()
    catalog = registry.catalog()
    assert catalog[0]["models"] == [f"test-{i}" for i in range(13)] + ["first"]
    selection = registry.routes({"feedback": {"id": "cc:local", "model": "test-12"}})
    assert "secret-sentinel" not in str((catalog, selection))
    assert "example.org" not in str((catalog, selection))
    db.execute(
        "update providers set settings_config = replace(settings_config,'example.org','example.com')"
    )
    db.commit()
    db.close()
    with pytest.raises(StoreError, match="来源失效"):
        registry.invoke(selection["feedback"], "unused")


def test_two_stages_and_retry_without_silent_fallback(registry, monkeypatch):
    store = FowStore()
    api = FowApi(store)
    api.executor.providers = registry
    route = {}
    for name in ("initial", "feedback"):
        key = registry.add(
            {
                "base": "https://example.org/v1",
                "apiKey": "private-value",
                "model": name,
                "wire": "responses",
            }
        )
        route[name] = {"id": key, "model": name}
    status, w = api.dispatch(
        "POST",
        "/api/v2/works",
        {"title": "x", "objective": "y", "targetRatio": 0.9, "models": route, "maxTrials": 5},
    )
    assert status == 201
    code, w = api.dispatch(
        "POST",
        "/api/v2/works/" + w["work_id"] + "/contract/freeze",
        dict(confirmed=True, digest=w["draft"]["digest"], version=w["version"]),
    )
    assert code == 200, w
    endpoint = "/api/v2/works/" + w["work_id"] + "/step"

    def step(w):
        return api.dispatch("POST", endpoint, {"version": w["version"]})

    _, w = step(w)
    assert w["status"] == "baseline_ready"
    calls = []

    def invoke(p, m, prompt):
        assert "private-value" not in prompt and w["contract_digest"] not in prompt
        calls.append(m)
        if len(calls) == 1:
            raise OSError("private-value")
        return json.dumps(
            {
                "candidates": [
                    {"tile": 64 if m == "initial" else 128, "pipeline": 1, "prefetch": 0}
                ],
            }
        ), usage(
            {
                "usage": {
                    "input_tokens": 21,
                    "output_tokens": 7,
                    "input_tokens_details": {"cached_tokens": 17},
                }
            }
        )

    monkeypatch.setattr(providers, "request_api", invoke)
    code, err = step(w)
    assert code == 409 and "private-value" not in str(err)
    w = store.get_work(w["work_id"])
    assert w["candidates"] == []
    for _ in range(9):
        code, w = step(w)
        assert code == 200, w
        if len(calls) == 3:
            break
    assert calls == ["initial", "initial", "feedback"]
    ledger = [e["payload"] for e in w["evidence"] if e["kind"] == "model_call"]
    assert [e["status"] for e in ledger] == ["failed", "ok", "ok"]
    assert ledger[-1]["usage"] == {"input": 21, "output": 7, "cached": 17}
    assert "private-value" not in str(w) and all(e["elapsedMs"] >= 0 for e in ledger)
    store.close()


def test_account_detect_does_not_login(monkeypatch, registry):
    monkeypatch.setattr(providers, "codex_cli", lambda: "local-cli")

    def status(args, **kwargs):
        assert args == ["local-cli", "login", "status"]
        return SimpleNamespace(returncode=0, stdout=b"", stderr=b"Logged in using ChatGPT")

    monkeypatch.setattr(providers.subprocess, "run", status)
    assert registry.account() == {"state": "account"}
    assert registry.account(True) == {"state": "account"}


@pytest.mark.parametrize("wire", ["responses", "chat"])
def test_api_protocol(monkeypatch, wire):
    class Connection:
        def __init__(self, *args, **kwargs):
            pass

        def request(self, method, path, body, headers):
            assert method == "POST" and path == "/v1/" + (
                "responses" if wire == "responses" else "chat/completions"
            )
            assert (
                headers["Authorization"] == "Bearer sentinel"
                and json.loads(body)["model"] == "model"
            )

        def getresponse(self):
            return self

        status = 200

        def getheader(self, *_):
            return "text/event-stream" if wire == "responses" else "application/json"

        lines = iter(
            [
                b'data: {"type":"response.output_text.delta","delta":"test"}',
                b'data: {"type":"response.completed","response":{"usage":{"input_tokens":4,"output_tokens":1}}}',
            ]
        )

        def readline(self, *_):
            return next(self.lines, b"")

        def read(self, *_):
            return b'{"choices":[{"message":{"content":"test"}}],"usage":{"prompt_tokens":4,"completion_tokens":1}}'

        def close(self):
            pass

    monkeypatch.setattr(providers.http.client, "HTTPSConnection", Connection)
    assert providers.request_api(
        {"wire": wire, "key": "sentinel", "base": "https://example.org/v1"}, "model", "prompt"
    ) == ("test", {"input": 4, "output": 1, "cached": None})
