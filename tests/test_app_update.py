from __future__ import annotations

import json

from fow import FowStore
from fow.api.http import FowApi
from fow.update import APP_VERSION, update_status


def test_create_form_uses_one_local_repository_and_branch_source():
    source = (__import__("pathlib").Path(__file__).parents[1] / "fow/web/workspace.js").read_text(encoding="utf-8")

    assert 'label>本地仓库<select name="repo"' in source
    assert 'adapt ? `<label>基准分支' in source
    assert 'Packed16 固定使用已验证的 perf/flex 基线' in source
    assert 'label>分支<input name="branch" list="local-branches-' in source
    assert 'const branchOptions = branches.length' in source


def test_update_status_reports_new_manifest(monkeypatch):
    monkeypatch.setenv(
        "FOW_UPDATE_MANIFEST",
        json.dumps(
            {
                "version": "0.13.5",
                "installerUrl": "https://downloads.example.test/Frame-Our-Work-0.13.5-Setup.exe",
                "sha256": "a" * 64,
                "releaseNotes": "修复启动表单并改进更新流程。",
            }
        ),
    )

    result = update_status()

    assert result["available"] is True
    assert result["currentVersion"] == APP_VERSION == "0.13.4"
    assert result["installerUrl"].endswith("Setup.exe")


def test_update_status_reports_invalid_manifest_without_raising(monkeypatch):
    monkeypatch.setenv("FOW_UPDATE_MANIFEST", json.dumps({"version": "not-a-version"}))

    result = update_status()

    assert result["available"] is False
    assert "更新信息无效" in result["error"]


def test_update_endpoint_exposes_local_metadata(tmp_path, monkeypatch):
    monkeypatch.setenv(
        "FOW_UPDATE_MANIFEST",
        json.dumps({"version": "0.13.5", "installerUrl": "https://example.test/app.exe", "sha256": "b" * 64}),
    )
    store = FowStore(tmp_path / "update.db")
    api = FowApi(store)
    try:
        status, result = api.dispatch("GET", "/api/v2/app/update", None)
    finally:
        api.executor.close()
        store.close()

    assert status == 200
    assert result["available"] is True

