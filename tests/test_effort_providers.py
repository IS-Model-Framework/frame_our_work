import json

import pytest

from fow import providers
from fow.providers import Providers
from fow.store import StoreError


def test_responses_effort_is_forwarded(monkeypatch):
    class Connection:
        def __init__(self, *args, **kwargs):
            pass

        def request(self, method, path, body, headers):
            payload = json.loads(body)
            assert payload["reasoning"] == {"effort": "high"}

        def getresponse(self):
            return self

        status = 200

        def getheader(self, name):
            return "application/json"

        def read(self, *_):
            return b'{"output":[{"type":"message","content":[{"type":"output_text","text":"ok"}]}],"usage":{}}'

        def close(self):
            pass

    monkeypatch.setattr(providers.http.client, "HTTPSConnection", Connection)
    assert (
        providers.request_api(
            {"wire": "responses", "key": "k", "base": "https://example.org/v1"},
            "model",
            "prompt",
            "high",
        )[0]
        == "ok"
    )


def test_chat_rejects_effort():
    with pytest.raises(StoreError, match="仅支持 Responses"):
        providers.request_api(
            {"wire": "chat", "key": "k", "base": "https://example.org/v1"},
            "model",
            "prompt",
            "low",
        )


def test_route_effort_is_catalog_validated(tmp_path):
    registry = Providers(tmp_path)
    ref = registry.add(
        {
            "base": "https://example.org/v1",
            "apiKey": "secret",
            "model": "model",
            "wire": "responses",
            "efforts": ["low", "high"],
        }
    )
    assert (
        registry.routes({"initial": {"id": ref, "model": "model", "effort": "low"}})["initial"][
            "effort"
        ]
        == "low"
    )
    with pytest.raises(StoreError, match="未声明"):
        registry.routes({"initial": {"id": ref, "model": "model", "effort": "medium"}})


def test_cli_per_model_setting_reaches_command(monkeypatch):
    import subprocess

    def run(args, **kwargs):
        assert args[args.index("-c") + 1] == "model_reasoning_effort=high"
        assert kwargs["input"] == "prompt"
        return subprocess.CompletedProcess(args, 0, stdout="")

    monkeypatch.setattr(subprocess, "run", run)
    providers.request_cli(
        {"cli": "codex", "efforts": [], "effortsByModel": {"model": ["high"]}},
        "model",
        "prompt",
        "high",
    )


def test_old_route_stays_valid(tmp_path):
    registry = Providers(tmp_path)
    ref = registry.add(
        {
            "base": "https://example.org/v1",
            "apiKey": "secret",
            "model": "model",
            "wire": "responses",
        }
    )
    assert (
        registry.routes({"initial": {"id": ref, "model": "model"}})["initial"]["model"] == "model"
    )


def test_custom_provider_persists_encrypted_key_and_supports_protocols(tmp_path):
    registry = Providers(tmp_path)
    secret = "do-not-write-this"
    ref = registry.add(
        {
            "base": "https://api.anthropic.com",
            "apiKey": secret,
            "model": "claude-sonnet",
            "wire": "anthropic",
        }
    )
    saved = (tmp_path / "providers.json").read_text(encoding="utf-8")
    assert secret not in saved
    restored = Providers(tmp_path)
    assert restored.sources()[ref]["key"] == secret
    assert restored.sources()[ref]["wire"] == "anthropic"
    restored.remove(ref)
    assert ref not in Providers(tmp_path).sources()
