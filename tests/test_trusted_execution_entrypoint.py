import os

import pytest

from fow.api.http import FowApi
from fow.store import FowStore
from fow.trusted_execution import TrustedExecution


def test_desktop_api_rejects_trusted_runtime(tmp_path):
    store = FowStore(tmp_path / "local.db")
    try:
        with pytest.raises(ValueError, match="outside the desktop API"):
            FowApi(store, runtime=type("Runtime", (), {"trusted_execution": object()})())
    finally:
        store.close()


def test_dedicated_executor_entrypoint_uses_runtime_factory(monkeypatch, tmp_path):
    monkeypatch.setenv("FOW_EXECUTOR_INTERNAL_ENABLED", "false")
    from fow_app import trusted_executor

    store = FowStore(tmp_path / "executor.db")
    try:
        with pytest.raises(Exception, match="disabled"):
            trusted_executor(store)
    finally:
        store.close()

    for name in (
        "FOW_EXECUTOR_INTERNAL_ENABLED",
        "FOW_EXECUTOR_INTERNAL_URL",
        "FOW_EXECUTOR_INTERNAL_CA",
        "FOW_EXECUTOR_INTERNAL_CERT",
        "FOW_EXECUTOR_INTERNAL_KEY",
    ):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(Exception, match="disabled"):
        TrustedExecution.from_deployment(os.environ)
    monkeypatch.setenv("FOW_EXECUTOR_INTERNAL_ENABLED", "true")
    with pytest.raises(Exception, match="invalid trusted executor deployment"):
        TrustedExecution.from_deployment(os.environ)
