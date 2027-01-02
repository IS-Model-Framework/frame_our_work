from __future__ import annotations

import hashlib
import http.server
import io
import json
import runpy
import shutil
import threading
from http.client import IncompleteRead
from pathlib import Path

import pytest

from fow import FowStore, update
from fow.api.http import FowApi
from fow.update import APP_VERSION, update_status
from fow.version import APP_VERSION as CANONICAL_APP_VERSION


def test_create_form_uses_one_local_repository_and_branch_source():
    source = (Path(__file__).parents[1] / "fow/web/workspace.js").read_text(encoding="utf-8")

    assert 'label>本地仓库<select name="repo"' in source
    assert 'adapt ? `<label>基准分支' in source
    assert 'Packed16 固定使用已验证的 perf/flex 基线' in source
    assert 'label>分支<input name="branch" list="local-branches-' in source
    assert 'function renderLocalBranches(repoInfo' in source
    app = (Path(__file__).parents[1] / "fow/web/app.js").read_text(encoding="utf-8")
    assert "window.confirm" in app


def test_update_status_reports_new_manifest(monkeypatch):
    monkeypatch.setenv(
        "FOW_UPDATE_MANIFEST",
        json.dumps(
            {
                "version": "0.13.9",
                "installerUrl": "https://downloads.example.test/Frame-Our-Work-0.13.9-Setup.exe",
                "assetName": "Frame-Our-Work-0.13.9-Setup.exe",
                "sha256": "a" * 64,
                "sizeBytes": 1234,
                "releaseNotes": "改进更新流程。",
            }
        ),
    )

    result = update_status()

    assert result["available"] is True
    assert result["currentVersion"] == APP_VERSION == "0.13.8"
    assert result["sizeBytes"] == 1234
    assert result["installerUrl"].endswith("Setup.exe")


def test_update_status_uses_official_manifest_by_default(monkeypatch):
    manifest = {
        "version": APP_VERSION,
        "installerUrl": "https://downloads.example.test/app.exe",
        "sha256": "a" * 64,
        "sizeBytes": 12,
    }
    monkeypatch.delenv("FOW_UPDATE_MANIFEST", raising=False)
    monkeypatch.delenv("FOW_UPDATE_MANIFEST_URL", raising=False)

    def fake_urlopen(request, timeout):
        assert request.full_url == update.DEFAULT_UPDATE_MANIFEST_URL
        assert timeout == 8
        return io.BytesIO(json.dumps(manifest).encode("utf-8"))

    monkeypatch.setattr(update, "urlopen", fake_urlopen)

    result = update_status()

    assert result["available"] is False
    assert result["currentVersion"] == APP_VERSION
    assert result["installerUrl"] == manifest["installerUrl"]


def test_update_status_allows_explicit_manifest_disable(monkeypatch):
    monkeypatch.delenv("FOW_UPDATE_MANIFEST", raising=False)
    monkeypatch.setenv("FOW_UPDATE_MANIFEST_URL", "")

    result = update_status()

    assert result == {"available": False, "currentVersion": APP_VERSION, "configured": False}


def test_update_status_handles_incomplete_manifest_response(monkeypatch):
    monkeypatch.delenv("FOW_UPDATE_MANIFEST", raising=False)
    monkeypatch.setenv("FOW_UPDATE_MANIFEST_URL", "https://updates.example.test/app-update.json")

    def fail_urlopen(request, timeout):
        raise IncompleteRead(b'{"version":', 32)

    monkeypatch.setattr(update, "urlopen", fail_urlopen)

    result = update_status()

    assert result["available"] is False
    assert result["currentVersion"] == APP_VERSION
    assert "IncompleteRead" in result["error"]


def test_packaging_uses_the_canonical_version_source():
    build = runpy.run_path(str(Path(__file__).parents[1] / "packaging/windows/build.py"))
    setup = (Path(__file__).parents[1] / "packaging/windows/setup.iss").read_text(encoding="utf-8")
    template = (Path(__file__).parents[1] / "packaging/windows/version-info.txt").read_text(encoding="utf-8")

    assert APP_VERSION == CANONICAL_APP_VERSION
    assert build["VERSION"] == CANONICAL_APP_VERSION
    assert '#define Version "' not in setup
    rendered = build["render_version_info"](template)
    assert "__VERSION__" not in rendered
    assert "__VERSION_TUPLE__" not in rendered
    parts = CANONICAL_APP_VERSION.split(".")
    assert f"filevers=({', '.join((*parts, '0'))})" in rendered
    assert f"prodvers=({', '.join((*parts, '0'))})" in rendered
    assert f"StringStruct('FileVersion', '{CANONICAL_APP_VERSION}')" in rendered
    assert f"StringStruct('ProductVersion', '{CANONICAL_APP_VERSION}')" in rendered
    assert build["iscc_command"]("ISCC.exe", Path("setup.iss")) == [
        "ISCC.exe",
        "/Q",
        f"/DVersion={CANONICAL_APP_VERSION}",
        "setup.iss",
    ]
    assert "skipifsilent" not in setup
    assert "ParamCount" in setup
    assert "ParamStr(I)" in setup
    assert "CmdLineParamExists" not in setup


def test_home_has_a_direct_update_entry_and_settings_link():
    root = Path(__file__).parents[1]
    workspace = (root / "fow/web/workspace.js").read_text(encoding="utf-8")

    assert "appUpdatePanel({ home: true })" in workspace
    assert 'data-action="install-update"' in workspace
    assert 'data-view="settings"' in workspace
    assert "update.configured === false" in workspace
    assert "应用更新已禁用" in workspace


def test_wheel_metadata_uses_the_canonical_version_source(tmp_path):
    import setuptools.build_meta

    metadata_dir = tmp_path / "metadata"
    metadata_dir.mkdir()
    dist_info = setuptools.build_meta.prepare_metadata_for_build_wheel(str(metadata_dir))
    metadata = (metadata_dir / dist_info / "METADATA").read_text(encoding="utf-8")

    assert f"Version: {CANONICAL_APP_VERSION}" in metadata


def test_runtime_surfaces_do_not_embed_a_stale_version_literal():
    root = Path(__file__).parents[1]
    app = (root / "fow/web/app.js").read_text(encoding="utf-8")
    http = (root / "fow/api/http.py").read_text(encoding="utf-8")

    assert 'appVersion: "0.13.4"' not in app
    assert "ui.appVersion = health.version" in app
    assert 'server_version = f"FOW/{APP_VERSION}"' in http


def test_update_status_rejects_manifest_without_release_fields(monkeypatch):
    monkeypatch.setenv(
        "FOW_UPDATE_MANIFEST",
        json.dumps({"version": "0.13.4", "installerUrl": "https://example.test/app.exe"}),
    )

    result = update_status()

    assert result["available"] is False
    assert "更新信息无效" in result["error"]


def test_update_status_reports_invalid_manifest_without_raising(monkeypatch):
    monkeypatch.setenv("FOW_UPDATE_MANIFEST", json.dumps({"version": "not-a-version"}))

    result = update_status()

    assert result["available"] is False
    assert "更新信息无效" in result["error"]


def test_update_endpoint_exposes_local_metadata(tmp_path, monkeypatch):
    monkeypatch.setenv(
        "FOW_UPDATE_MANIFEST",
        json.dumps(
            {
                "version": "0.13.9",
                "installerUrl": "https://example.test/app.exe",
                "sha256": "b" * 64,
                "sizeBytes": 10,
            }
        ),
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
    assert result["sizeBytes"] == 10


@pytest.fixture
def installer_server(tmp_path):
    payload = b"real local Windows Setup payload\x00"
    (tmp_path / "Frame-Our-Work-0.13.4-Setup.exe").write_bytes(payload)
    def handler(*args, **kwargs):
        return http.server.SimpleHTTPRequestHandler(*args, directory=str(tmp_path), **kwargs)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield (
            f"http://127.0.0.1:{server.server_port}/Frame-Our-Work-0.13.4-Setup.exe",
            payload,
        )
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


@pytest.fixture
def real_installer_server(tmp_path):
    source = Path(__file__).parents[1] / "packaging/dist/windows" / APP_VERSION / "frame-our-work.exe"
    if not source.exists():
        pytest.skip("local Windows EXE build is not available")
    target = tmp_path / source.name
    shutil.copy2(source, target)
    def handler(*args, **kwargs):
        return http.server.SimpleHTTPRequestHandler(*args, directory=str(tmp_path), **kwargs)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/{target.name}", target
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


def test_downloads_verifies_and_starts_local_real_payload(installer_server, monkeypatch):
    url, payload = installer_server
    digest = hashlib.sha256(payload).hexdigest()
    started = []
    monkeypatch.setattr(update, "_is_windows", lambda: True)
    monkeypatch.setattr(
        update.subprocess,
        "Popen",
        lambda command, **kwargs: started.append((command, kwargs)),
    )

    result = update.install_windows_update(
        {
            "version": "0.13.4",
            "installerUrl": url,
            "assetName": "Frame-Our-Work-0.13.4-Setup.exe",
            "sha256": digest,
            "sizeBytes": len(payload),
        }
    )

    assert result["started"] is True
    assert Path(result["path"]).read_bytes() == payload
    assert started[0][0][-3:] == ["/SILENT", "/NORESTART", "/FOWUPDATE"]


def test_download_hash_failure_never_starts_installer(installer_server, monkeypatch):
    url, payload = installer_server
    started = []
    monkeypatch.setattr(update, "_is_windows", lambda: True)
    monkeypatch.setattr(update.subprocess, "Popen", lambda *args, **kwargs: started.append(args))

    with pytest.raises(ValueError, match="SHA-256"):
        update.install_windows_update(
            {
                "version": "0.13.4",
                "installerUrl": url,
                "assetName": "Frame-Our-Work-0.13.4-Setup.exe",
                "sha256": "0" * 64,
                "sizeBytes": len(payload),
            }
        )

    assert started == []


def test_real_built_exe_round_trip(real_installer_server, monkeypatch):
    url, source = real_installer_server
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    started = []
    monkeypatch.setattr(update, "_is_windows", lambda: True)
    monkeypatch.setattr(
        update.subprocess,
        "Popen",
        lambda command, **kwargs: started.append((command, kwargs)),
    )

    result = update.install_windows_update(
        {
            "version": APP_VERSION,
            "installerUrl": url,
            "assetName": source.name,
            "sha256": digest,
            "sizeBytes": source.stat().st_size,
        }
    )

    assert Path(result["path"]).read_bytes() == source.read_bytes()
    assert result["sha256"] == digest
    assert started[0][0][-3:] == ["/SILENT", "/NORESTART", "/FOWUPDATE"]


def test_setup_start_failure_is_reported(installer_server, monkeypatch):
    url, payload = installer_server
    monkeypatch.setattr(update, "_is_windows", lambda: True)
    monkeypatch.setattr(
        update.subprocess,
        "Popen",
        lambda *args, **kwargs: (_ for _ in ()).throw(OSError("blocked")),
    )

    with pytest.raises(RuntimeError, match="启动失败"):
        update.install_windows_update(
            {
                "version": "0.13.4",
                "installerUrl": url,
                "assetName": "Frame-Our-Work-0.13.4-Setup.exe",
                "sha256": hashlib.sha256(payload).hexdigest(),
                "sizeBytes": len(payload),
            }
        )


def test_packaging_manifest_contains_real_artifact_metadata(tmp_path, monkeypatch):
    installer = tmp_path / f"Frame-Our-Work-{APP_VERSION}-Setup.exe"
    payload = b"real installer artifact"
    installer.write_bytes(payload)
    monkeypatch.setenv("FOW_UPDATE_INSTALLER_URL", "https://release.example.test/setup.exe")
    build = runpy.run_path(str(Path(__file__).parents[1] / "packaging/windows/build.py"))

    manifest = build["build_manifest"](installer)

    assert manifest["version"] == APP_VERSION
    assert manifest["installerUrl"] == "https://release.example.test/setup.exe"
    assert manifest["sha256"] == hashlib.sha256(payload).hexdigest()
    assert manifest["sizeBytes"] == len(payload)
    assert manifest["assetName"] == installer.name
