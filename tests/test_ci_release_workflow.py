"""Unit tests for GitHub Actions CI/Release workflows and Windows smoke helper."""

from __future__ import annotations

import json
import subprocess
import sys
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
    assert "git -c core.quotePath=false diff --name-only" in raw
    assert "Test-Path -LiteralPath $_" in raw
    assert "ruff check" in raw
    assert "node --check" in raw
    assert "python -m pytest" in raw
    assert "tzdata" in raw
    assert "packaging/windows/setup.iss" in raw
    assert "stage-iscc-dummy" in raw
    assert '"/O$isccOutDir"' in raw

    ruff_step = next(s for s in ci_job["steps"] if s["name"] == "Lint changed Python files with ruff")
    assert ruff_step["run"].count("git -c core.quotePath=false diff --name-only") == 3
    assert "git diff --name-only" not in ruff_step["run"]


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

    # Fail-closed main ancestry check, remote tag integrity guard, Pillow/tzdata deps, build, smoke, publish.
    assert "git fetch --no-tags origin main" in raw
    assert "git merge-base --is-ancestor HEAD origin/main" in raw
    assert "scripts/windows_release_smoke.py verify-remote-tag" in raw
    assert 'pip install -e ".[packaging]" pillow tzdata' in raw
    assert "python packaging/windows/build.py" in raw
    assert "scripts/windows_release_smoke.py verify-and-smoke" in raw
    assert "should_publish == 'true'" in raw
    assert "GH_TOKEN: ${{ secrets.GITHUB_TOKEN }}" in raw

    publish_step = next(s for s in job["steps"] if s["name"] == "Publish or update GitHub Release")
    assert publish_step["run"].index("verify-remote-tag") < publish_step["run"].index(
        "gh release view"
    )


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


def test_parse_and_verify_remote_tag_handles_missing_lightweight_and_annotated_tags(
    tmp_path: Path,
) -> None:
    commit_a = "1" * 40
    commit_b = "2" * 40
    tag_obj = "9" * 40

    assert smoke.parse_ls_remote_tag_commit("", "v0.13.6") is None
    assert (
        smoke.parse_ls_remote_tag_commit(f"{commit_a}\trefs/tags/v0.13.6\n", "v0.13.6")
        == commit_a
    )
    annotated_out = (
        f"{tag_obj}\trefs/tags/v0.13.6\n"
        f"{commit_a}\trefs/tags/v0.13.6^{{}}\n"
    )
    assert smoke.parse_ls_remote_tag_commit(annotated_out, "v0.13.6") == commit_a

    # Missing remote tag -> allowed (fresh release)
    missing = smoke.verify_remote_tag_matches_commit(
        "v0.13.6",
        commit_a,
        runner=lambda cmd, **_kw: subprocess.CompletedProcess(cmd, 0, stdout="", stderr=""),
    )
    assert missing["exists"] is False

    # Annotated tag resolving to same commit -> allowed (e.g. tag exists before Release creation)
    matched = smoke.verify_remote_tag_matches_commit(
        "v0.13.6",
        commit_a,
        runner=lambda cmd, **_kw: subprocess.CompletedProcess(
            cmd, 0, stdout=annotated_out, stderr=""
        ),
    )
    assert matched["exists"] is True
    assert matched["resolvedCommit"] == commit_a

    # Annotated tag resolving to different commit -> fail closed
    with pytest.raises(ValueError, match="does not match HEAD"):
        smoke.verify_remote_tag_matches_commit(
            "v0.13.6",
            commit_b,
            runner=lambda cmd, **_kw: subprocess.CompletedProcess(
                cmd, 0, stdout=annotated_out, stderr=""
            ),
        )

    # Real git bare remote verification for both lightweight and annotated tags
    bare = tmp_path / "origin.git"
    work = tmp_path / "work"
    subprocess.run(["git", "init", "--bare", str(bare)], check=True, capture_output=True)
    subprocess.run(["git", "init", str(work)], check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "ci@example.test"], cwd=work, check=True)
    subprocess.run(["git", "config", "user.name", "CI"], cwd=work, check=True)
    subprocess.run(["git", "remote", "add", "origin", str(bare)], cwd=work, check=True)

    (work / "a.txt").write_text("first\n", encoding="utf-8")
    subprocess.run(["git", "add", "a.txt"], cwd=work, check=True)
    subprocess.run(["git", "commit", "-m", "first"], cwd=work, check=True, capture_output=True)
    sha_first = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=work, check=True, capture_output=True, text=True
    ).stdout.strip()
    subprocess.run(["git", "tag", "v0.1.0"], cwd=work, check=True)
    subprocess.run(
        ["git", "tag", "-a", "v0.1.1", "-m", "annotated release"], cwd=work, check=True
    )
    subprocess.run(["git", "push", "origin", "v0.1.0", "v0.1.1"], cwd=work, check=True)

    (work / "b.txt").write_text("second\n", encoding="utf-8")
    subprocess.run(["git", "add", "b.txt"], cwd=work, check=True)
    subprocess.run(["git", "commit", "-m", "second"], cwd=work, check=True, capture_output=True)
    sha_second = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=work, check=True, capture_output=True, text=True
    ).stdout.strip()

    assert (
        smoke.verify_remote_tag_matches_commit("v0.1.0", sha_first, repo_root=work)[
            "resolvedCommit"
        ]
        == sha_first
    )
    assert (
        smoke.verify_remote_tag_matches_commit("v0.1.1", sha_first, repo_root=work)[
            "resolvedCommit"
        ]
        == sha_first
    )
    with pytest.raises(ValueError, match="does not match HEAD"):
        smoke.verify_remote_tag_matches_commit("v0.1.0", sha_second, repo_root=work)
    with pytest.raises(ValueError, match="does not match HEAD"):
        smoke.verify_remote_tag_matches_commit("v0.1.1", sha_second, repo_root=work)


def test_changed_non_ascii_python_file_is_not_dropped_by_git_diff_and_ruff(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", str(repo)], check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "ci@example.test"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "CI"], cwd=repo, check=True)
    # Explicitly mirror Git's default core.quotePath=true to confirm -c core.quotePath=false overrides it.
    subprocess.run(["git", "config", "core.quotePath", "true"], cwd=repo, check=True)

    (repo / "README.md").write_text("init\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)

    cn_file = repo / "fow" / "数据处理.py"
    cn_file.parent.mkdir(parents=True, exist_ok=True)
    cn_file.write_text("import os\n", encoding="utf-8")
    subprocess.run(["git", "add", str(cn_file.relative_to(repo))], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "add cn py"], cwd=repo, check=True, capture_output=True)

    diff = subprocess.run(
        [
            "git",
            "-c",
            "core.quotePath=false",
            "diff",
            "--name-only",
            "--diff-filter=ACMR",
            "HEAD~1...HEAD",
            "--",
            "*.py",
        ],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    changed = [line.strip() for line in diff.stdout.splitlines() if line.strip()]
    assert changed == ["fow/数据处理.py"]
    assert (repo / changed[0]).is_file()

    lint = subprocess.run(
        [sys.executable, "-m", "ruff", "check", *changed],
        cwd=repo,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert lint.returncode == 1
    assert "F401" in lint.stdout


def test_stage_iscc_dummy_protects_real_build_outputs_and_requires_marker_for_cleanup(
    tmp_path: Path,
) -> None:
    version_file = tmp_path / "fow" / "version.py"
    version_file.parent.mkdir(parents=True, exist_ok=True)
    version_file.write_text('APP_VERSION = "0.13.6"\n', encoding="utf-8")

    dist_dir = tmp_path / "packaging" / "dist" / "windows" / "0.13.6"
    dist_dir.mkdir(parents=True, exist_ok=True)
    real_exe = dist_dir / "frame-our-work.exe"
    real_installer = dist_dir / "Frame-Our-Work-0.13.6-Setup.exe"
    real_exe.write_bytes(b"REAL-PYINSTALLER-EXE")
    real_installer.write_bytes(b"REAL-SETUP-EXE")

    # Must refuse to overwrite pre-existing real build artifacts.
    with pytest.raises(RuntimeError, match="without marker"):
        smoke.stage_iscc_dummy(tmp_path, cleanup=False)
    assert real_exe.read_bytes() == b"REAL-PYINSTALLER-EXE"
    assert real_installer.read_bytes() == b"REAL-SETUP-EXE"

    # Must refuse to delete a directory that lacks the dummy marker.
    with pytest.raises(RuntimeError, match="missing dummy marker"):
        smoke.stage_iscc_dummy(tmp_path, cleanup=True)
    assert real_exe.is_file()
    assert real_installer.is_file()

    # Once clean, staging creates the marker and dummy EXE (never managing Setup.exe in dist_dir),
    # and cleanup removes only hash-verified dummy files and removes the version directory when empty.
    real_exe.unlink()
    real_installer.unlink()
    staged = smoke.stage_iscc_dummy(tmp_path, cleanup=False)
    marker_path = Path(staged["marker"])
    assert marker_path.is_file()
    assert Path(staged["dummyExe"]).is_file()
    marker_doc = json.loads(marker_path.read_text(encoding="utf-8"))
    assert list(marker_doc["managedFileHashes"]) == ["frame-our-work.exe"]
    assert marker_doc["managedFileHashes"]["frame-our-work.exe"] == smoke.sha256_file(
        Path(staged["dummyExe"])
    )
    assert staged["installerName"] == "Frame-Our-Work-0.13.6-Setup.exe"

    cleaned = smoke.stage_iscc_dummy(tmp_path, cleanup=True)
    assert cleaned["cleaned"] is True
    assert cleaned["dirRemoved"] is True
    assert cleaned["preservedFiles"] == []
    assert not dist_dir.exists()


def test_stage_iscc_dummy_cleanup_never_deletes_coexisting_real_files_when_marker_present(
    tmp_path: Path,
) -> None:
    version_file = tmp_path / "fow" / "version.py"
    version_file.parent.mkdir(parents=True, exist_ok=True)
    version_file.write_text('APP_VERSION = "0.13.8"\n', encoding="utf-8")

    staged = smoke.stage_iscc_dummy(tmp_path, cleanup=False)
    dist_dir = Path(staged["distDir"])

    # Coexisting real Setup.exe and extra files alongside the marker must NEVER be deleted by --cleanup.
    real_setup = dist_dir / staged["installerName"]
    real_setup.write_bytes(b"REAL-SIGNED-SETUP-EXE")
    extra_manifest = dist_dir / "app-update.json"
    extra_manifest.write_text('{"version": "0.13.8"}\n', encoding="utf-8")
    extra_dir = dist_dir / "extra-real-artifacts"
    extra_dir.mkdir()
    extra_nested = extra_dir / "release-manifest.json"
    extra_nested.write_text('{"real": true}\n', encoding="utf-8")

    # Re-staging must also refuse while unexpected files (including real Setup.exe) coexist with the marker.
    with pytest.raises(RuntimeError, match="unexpected files present"):
        smoke.stage_iscc_dummy(tmp_path, cleanup=False)

    cleaned = smoke.stage_iscc_dummy(tmp_path, cleanup=True)
    assert cleaned["cleaned"] is True
    assert cleaned["dirRemoved"] is False
    assert set(cleaned["removedFiles"]) == {
        "frame-our-work.exe",
        smoke.ISCC_DUMMY_MARKER,
    }
    assert set(cleaned["preservedFiles"]) == {
        "Frame-Our-Work-0.13.8-Setup.exe",
        "app-update.json",
        "extra-real-artifacts",
    }
    assert dist_dir.is_dir()
    assert real_setup.read_bytes() == b"REAL-SIGNED-SETUP-EXE"
    assert extra_manifest.read_text(encoding="utf-8") == '{"version": "0.13.8"}\n'
    assert extra_nested.read_text(encoding="utf-8") == '{"real": true}\n'
    assert not (dist_dir / "frame-our-work.exe").exists()
    assert not (dist_dir / smoke.ISCC_DUMMY_MARKER).exists()

    # Also verify that if a real EXE replaced frame-our-work.exe while the marker was present,
    # --cleanup refuses to delete the real EXE (hash mismatch).
    real_setup.unlink()
    extra_manifest.unlink()
    extra_nested.unlink()
    extra_dir.rmdir()
    smoke.stage_iscc_dummy(tmp_path, cleanup=False)
    real_exe = dist_dir / "frame-our-work.exe"
    real_exe.write_bytes(b"REAL-REPLACED-PYINSTALLER-EXE")

    cleaned_after_replace = smoke.stage_iscc_dummy(tmp_path, cleanup=True)
    assert cleaned_after_replace["dirRemoved"] is False
    assert "frame-our-work.exe" in cleaned_after_replace["preservedFiles"]
    assert real_exe.read_bytes() == b"REAL-REPLACED-PYINSTALLER-EXE"
    assert not (dist_dir / smoke.ISCC_DUMMY_MARKER).exists()


def test_smoke_terminates_full_process_tree_and_waits_for_exe_release_before_uninstall(
    tmp_path: Path,
) -> None:
    # 1. Direct unit check of _terminate_process_tree on Windows: taskkill /F /T /PID runs
    #    FIRST (before any single-process terminate/kill) and falls back safely to proc.kill().
    events: list[str] = []

    class _SlowChildProc:
        pid = 51515

        def __init__(self, *, taskkill_terminates: bool) -> None:
            self._code: int | None = None
            self._taskkill_terminates = taskkill_terminates

        def poll(self) -> int | None:
            return self._code

        def terminate(self) -> None:
            events.append("terminate")
            self._code = 0

        def kill(self) -> None:
            events.append("kill")
            self._code = -9

        def wait(self, timeout: float | None = None) -> int:
            events.append("wait")
            if self._code is None:
                self._code = 0
            return self._code

    proc_ok = _SlowChildProc(taskkill_terminates=True)

    def fake_taskkill_ok(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        events.append(" ".join(cmd))
        proc_ok._code = 0
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    smoke._terminate_process_tree(proc_ok, runner=fake_taskkill_ok, is_windows=True)
    assert events[0] == "taskkill /F /T /PID 51515"
    assert "terminate" not in events
    assert "kill" not in events

    # 0. Already-exited process (poll() is not None) must NEVER invoke taskkill or kill.
    events.clear()
    proc_exited = _SlowChildProc(taskkill_terminates=False)
    proc_exited._code = 0

    def forbid_runner(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        raise AssertionError(f"runner must not be called for exited PID: {cmd}")

    smoke._terminate_process_tree(proc_exited, runner=forbid_runner, is_windows=True)
    assert events == []

    # Fallback to proc.kill() when taskkill fails (non-zero exit), times out, or raises OSError.
    events.clear()
    proc_nonzero = _SlowChildProc(taskkill_terminates=False)

    def fake_taskkill_nonzero(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        events.append("taskkill-nonzero")
        return subprocess.CompletedProcess(cmd, 128, stdout="", stderr="not found")

    smoke._terminate_process_tree(proc_nonzero, runner=fake_taskkill_nonzero, is_windows=True)
    assert events[:2] == ["taskkill-nonzero", "kill"]

    events.clear()
    proc_timeout = _SlowChildProc(taskkill_terminates=False)

    def fake_taskkill_timeout(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        events.append("taskkill-timeout")
        raise subprocess.TimeoutExpired(cmd, 30)

    smoke._terminate_process_tree(proc_timeout, runner=fake_taskkill_timeout, is_windows=True)
    assert events[:2] == ["taskkill-timeout", "kill"]

    events.clear()
    proc_fallback = _SlowChildProc(taskkill_terminates=False)

    def fake_taskkill_missing(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        events.append("taskkill-error")
        raise OSError("taskkill unavailable")

    smoke._terminate_process_tree(proc_fallback, runner=fake_taskkill_missing, is_windows=True)
    assert events[:2] == ["taskkill-error", "kill"]

    # 2. End-to-end smoke orchestration check: taskkill /F /T /PID AND executable-release wait
    #    both complete strictly BEFORE unins000.exe is invoked.
    version = "0.13.9"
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

    timeline: list[str] = []
    probe_attempts = {"count": 0}

    def fake_runner(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        if cmd[0] == "taskkill":
            timeline.append(" ".join(cmd))
        elif cmd[0] == str(installer):
            timeline.append("install")
            dir_arg = next(part for part in cmd if part.startswith("/DIR="))
            install_dir = Path(dir_arg.split("=", 1)[1])
            install_dir.mkdir(parents=True, exist_ok=True)
            (install_dir / "frame-our-work.exe").write_bytes(exe.read_bytes())
            (install_dir / "unins000.exe").write_bytes(b"fake-uninstaller")
        elif Path(cmd[0]).name == "unins000.exe":
            timeline.append("uninstall")
            install_dir = Path(cmd[0]).parent
            (install_dir / "frame-our-work.exe").unlink()
            (install_dir / "unins000.exe").unlink()
            install_dir.rmdir()
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    class _SmokeProc:
        pid = 62626

        def __init__(self, _cmd: list[str], **_kwargs: Any) -> None:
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

    def fake_write_probe(_path: Path) -> None:
        probe_attempts["count"] += 1
        if probe_attempts["count"] < 3:
            raise PermissionError("file briefly held by exiting PyInstaller child")
        timeline.append("exe-released")

    report = smoke.run_clean_room_smoke(
        installer,
        exe,
        app_update,
        expected_version=version,
        runner=fake_runner,
        popen=_SmokeProc,
        http_get=fake_http_get,
        executable_release_timeout_seconds=5.0,
        write_probe=fake_write_probe,
    )
    assert report["uninstallClean"] is True
    assert probe_attempts["count"] == 3
    assert timeline.index("exe-released") < timeline.index("uninstall")
    if smoke.os.name == "nt":
        assert "taskkill /F /T /PID 62626" in timeline
        assert timeline.index("taskkill /F /T /PID 62626") < timeline.index("exe-released")

    # 3. Fail closed when executable remains locked past timeout: NEVER invoke unins000.exe.
    locked_timeline: list[str] = []

    def locked_runner(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        if cmd[0] == "taskkill":
            locked_timeline.append("taskkill")
        elif cmd[0] == str(installer):
            locked_timeline.append("install")
            dir_arg = next(part for part in cmd if part.startswith("/DIR="))
            install_dir = Path(dir_arg.split("=", 1)[1])
            install_dir.mkdir(parents=True, exist_ok=True)
            (install_dir / "frame-our-work.exe").write_bytes(exe.read_bytes())
            (install_dir / "unins000.exe").write_bytes(b"fake-uninstaller")
        elif Path(cmd[0]).name == "unins000.exe":
            locked_timeline.append("uninstall")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    def always_locked_probe(_path: Path) -> None:
        raise PermissionError("still locked")

    with pytest.raises(RuntimeError, match="remained locked"):
        smoke.run_clean_room_smoke(
            installer,
            exe,
            app_update,
            expected_version=version,
            runner=locked_runner,
            popen=_SmokeProc,
            http_get=fake_http_get,
            executable_release_timeout_seconds=0.05,
            write_probe=always_locked_probe,
        )
    assert "uninstall" not in locked_timeline
