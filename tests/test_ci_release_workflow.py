"""Unit tests for GitHub Actions CI/Release workflows and Windows smoke helper."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from scripts import windows_release_smoke as smoke

ROOT = Path(__file__).resolve().parents[1]
CI_WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"
RELEASE_WORKFLOW = ROOT / ".github" / "workflows" / "release-windows.yml"


def _load_yaml(path: Path) -> dict[str, Any]:
    yaml = pytest.importorskip("yaml")
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _workflow_triggers(data: dict[str, Any]) -> dict[str, Any]:
    # PyYAML 1.1 parses unquoted `on:` as boolean True.
    triggers = data.get("on", data.get(True))
    assert isinstance(triggers, dict)
    return triggers


def test_ci_workflow_contract_and_hardening() -> None:
    raw = CI_WORKFLOW.read_text(encoding="utf-8")
    data = _load_yaml(CI_WORKFLOW)
    triggers = _workflow_triggers(data)

    assert "pull_request" in triggers
    assert "pull_request_target" not in triggers
    assert triggers["pull_request"]["branches"] == ["main"]
    assert triggers["push"]["branches"] == ["main"]
    assert "workflow_dispatch" in triggers

    assert data["permissions"] == {"contents": "read"}
    assert "concurrency" in data
    assert "cancel-in-progress" in data["concurrency"]

    ci_job = data["jobs"]["ci"]
    assert ci_job["name"] == "Windows CI (tests, lint, JS, ISCC)"
    assert ci_job["runs-on"] == "windows-latest"

    uses = [step["uses"] for step in ci_job["steps"] if "uses" in step]
    assert "actions/checkout@v4" in uses
    assert "actions/setup-python@v5" in uses
    assert "actions/setup-node@v4" in uses

    python_step = next(s for s in ci_job["steps"] if s.get("uses") == "actions/setup-python@v5")
    node_step = next(s for s in ci_job["steps"] if s.get("uses") == "actions/setup-node@v4")
    assert python_step["with"]["python-version"] == "3.12"
    assert node_step["with"]["node-version"] == "22"

    assert "git diff --check" in raw
    assert "ruff check" in raw
    assert "node --check" in raw
    assert "python -m pytest" in raw
    assert "tzdata" in raw
    assert "packaging/windows/setup.iss" in raw
    assert "stage-iscc-dummy" in raw


def test_release_workflow_contract_and_hardening() -> None:
    raw = RELEASE_WORKFLOW.read_text(encoding="utf-8")
    data = _load_yaml(RELEASE_WORKFLOW)
    triggers = _workflow_triggers(data)

    assert triggers["push"]["tags"] == ["v*.*.*"]
    assert "workflow_dispatch" in triggers
    inputs = triggers["workflow_dispatch"]["inputs"]
    assert inputs["release_tag"]["required"] is False
    assert inputs["publish_release"]["type"] == "boolean"
    assert inputs["publish_release"]["default"] is True

    assert data["permissions"] == {"contents": "write"}

    job = data["jobs"]["release-windows"]
    assert job["runs-on"] == "windows-latest"

    uses = [step["uses"] for step in job["steps"] if "uses" in step]
    assert "actions/checkout@v4" in uses
    assert "actions/setup-python@v5" in uses
    assert "actions/upload-artifact@v4" in uses

    # Fail-closed main ancestry check, Pillow/tzdata dependencies, clean build, smoke, and conditional publish.
    assert "git fetch --no-tags origin main" in raw
    assert "git merge-base --is-ancestor HEAD origin/main" in raw
    assert 'pip install -e ".[packaging]" pillow tzdata' in raw
    assert "python packaging/windows/build.py" in raw
    assert "scripts/windows_release_smoke.py verify-and-smoke" in raw
    assert "should_publish == 'true'" in raw
    assert "GH_TOKEN: ${{ secrets.GITHUB_TOKEN }}" in raw


def test_read_app_version_and_validate_release_tag() -> None:
    version = smoke.read_app_version(ROOT)
    assert smoke.validate_release_tag(version, None) == f"v{version}"
    assert smoke.validate_release_tag(version, "") == f"v{version}"
    assert smoke.validate_release_tag(version, f"v{version}") == f"v{version}"

    with pytest.raises(ValueError, match="does not match canonical APP_VERSION tag"):
        smoke.validate_release_tag(version, "v9.9.9")


def test_normalize_and_validate_app_update_normalizes_crlf_and_verifies_hash(
    tmp_path: Path,
) -> None:
    version = "0.13.6"
    installer = tmp_path / f"Frame-Our-Work-{version}-Setup.exe"
    installer.write_bytes(b"fake-installer-payload")
    installer_sha = smoke.sha256_file(installer)

    manifest_payload = {
        "version": version,
        "releaseTag": f"v{version}",
        "platform": "windows-x64",
        "assetName": installer.name,
        "installerUrl": f"https://example.invalid/{installer.name}",
        "downloadUrl": f"https://example.invalid/{installer.name}",
        "sha256": installer_sha,
        "sizeBytes": installer.stat().st_size,
        "fileSizeBytes": installer.stat().st_size,
        "releaseNotes": "test",
    }
    app_update = tmp_path / "app-update.json"
    # Simulate UTF-8 BOM + CRLF from Windows tooling and confirm normalization.
    app_update.write_bytes(
        b"\xef\xbb\xbf" + json.dumps(manifest_payload, indent=2).replace("\n", "\r\n").encode()
    )

    parsed, meta = smoke.normalize_and_validate_app_update(
        app_update,
        expected_version=version,
        installer_path=installer,
    )
    assert parsed["version"] == version
    assert meta["fileName"] == "app-update.json"
    assert meta["bom"] is False
    assert meta["lfOnly"] is True
    assert meta["sha256"] == smoke.sha256_file(app_update)
    assert b"\r" not in app_update.read_bytes()


def test_normalize_and_validate_app_update_rejects_hash_mismatch(tmp_path: Path) -> None:
    version = "0.13.6"
    installer = tmp_path / f"Frame-Our-Work-{version}-Setup.exe"
    installer.write_bytes(b"fake-installer-payload")
    app_update = tmp_path / "app-update.json"
    app_update.write_text(
        json.dumps(
            {
                "version": version,
                "releaseTag": f"v{version}",
                "assetName": installer.name,
                "sha256": "0" * 64,
                "sizeBytes": installer.stat().st_size,
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="sha256 does not match"):
        smoke.normalize_and_validate_app_update(
            app_update,
            expected_version=version,
            installer_path=installer,
        )


def test_run_clean_room_smoke_and_manifest_schema(tmp_path: Path) -> None:
    version = "0.13.6"
    exe = tmp_path / "frame-our-work.exe"
    exe.write_bytes(b"MZ-fake-exe-content")
    installer = tmp_path / f"Frame-Our-Work-{version}-Setup.exe"
    installer.write_bytes(b"fake-setup-installer")
    app_update = tmp_path / "app-update.json"
    app_update.write_text(
        json.dumps(
            {
                "version": version,
                "releaseTag": f"v{version}",
                "assetName": installer.name,
                "sha256": smoke.sha256_file(installer),
                "sizeBytes": installer.stat().st_size,
            }
        )
        + "\n",
        encoding="utf-8",
    )
    _, app_update_meta = smoke.normalize_and_validate_app_update(
        app_update, expected_version=version, installer_path=installer
    )

    recorded_commands: list[list[str]] = []

    def fake_runner(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        recorded_commands.append(cmd)
        if cmd[0] == str(installer):
            dir_arg = next(part for part in cmd if part.startswith("/DIR="))
            install_dir = Path(dir_arg.split("=", 1)[1])
            install_dir.mkdir(parents=True, exist_ok=True)
            (install_dir / "frame-our-work.exe").write_bytes(exe.read_bytes())
            (install_dir / "unins000.exe").write_bytes(b"fake-uninstaller")
        elif Path(cmd[0]).name == "unins000.exe":
            install_dir = Path(cmd[0]).parent
            (install_dir / "frame-our-work.exe").unlink()
            (install_dir / "unins000.exe").unlink()
            install_dir.rmdir()
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    class _FakeProc:
        pid = 42424

        def __init__(self, cmd: list[str], **_kwargs: Any) -> None:
            recorded_commands.append(cmd)
            self._code: int | None = None

        def poll(self) -> int | None:
            return self._code

        def terminate(self) -> None:
            self._code = 0

        def kill(self) -> None:
            self._code = 0

        def wait(self, timeout: float | None = None) -> int:
            self._code = 0
            return 0

        def communicate(self, timeout: float | None = None) -> tuple[str, str]:
            return ("", "")

    def fake_http_get(url: str, *, timeout: float = 5.0) -> tuple[int, bytes]:
        if url.endswith("/api/v2/health"):
            return 200, json.dumps({"ok": True, "version": version}).encode("utf-8")
        if url.endswith("/api/v2/app/update"):
            return 200, json.dumps({"available": False, "currentVersion": version}).encode("utf-8")
        if url.endswith("/"):
            return 200, b"<!doctype html><html></html>"
        return 404, b""

    smoke_report = smoke.run_clean_room_smoke(
        installer,
        exe,
        app_update,
        expected_version=version,
        runner=fake_runner,
        popen=_FakeProc,
        http_get=fake_http_get,
    )
    assert smoke_report["mode"] == "headless-only"
    assert smoke_report["coversWebView2Ui"] is False
    assert smoke_report["installedExeSha256MatchesBuild"] is True
    assert smoke_report["httpSmoke"]["rootStatus"] == 200
    assert smoke_report["httpSmoke"]["healthStatus"] == 200
    assert smoke_report["httpSmoke"]["healthVersion"] == version
    assert smoke_report["uninstallClean"] is True
    assert any("--no-browser" in cmd and "--no-server" in cmd for cmd in recorded_commands)

    manifest = smoke.build_release_manifest(
        version=version,
        release_tag=f"v{version}",
        commit_sha="a" * 40,
        tree_sha="b" * 40,
        build_environment={
            "runnerOs": "Windows",
            "pythonVersion": "3.12.9",
            "isccVersion": "Inno Setup 6",
            "workflowRunId": "123456",
            "workflowRunUrl": "https://github.com/IS-Model-Framework/frame_our_work/actions/runs/123456",
        },
        exe_path=exe,
        installer_path=installer,
        app_update_meta=app_update_meta,
        headless_smoke=smoke_report,
    )
    assert manifest["version"] == version
    assert manifest["releaseTag"] == f"v{version}"
    assert manifest["commitSha"] == "a" * 40
    assert manifest["treeSha"] == "b" * 40
    assert set(manifest["buildEnvironment"]) == {
        "runnerOs",
        "pythonVersion",
        "isccVersion",
        "workflowRunId",
        "workflowRunUrl",
    }
    assert set(manifest["artifacts"]) == {"exe", "installer", "appUpdate"}
    assert manifest["headlessInstallSmoke"]["mode"] == "headless-only"
    assert manifest["uiUpgradeAcceptance"] == "pending"

    notes = smoke.render_release_notes(manifest)
    assert "`pending`" in notes
    assert installer.name in notes
    assert "headless-only" in notes
