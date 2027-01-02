"""Clean-room Windows release verification, smoke runner, and manifest generator."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import socket
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
UTF8_BOM = b"\xef\xbb\xbf"
ISCC_DUMMY_MARKER = ".fow-iscc-dummy-marker"
ISCC_DUMMY_EXE_BYTES = b"MZ\x00\x00frame-our-work-ci-iscc-placeholder\n"


def read_app_version(repo_root: Path = ROOT) -> str:
    """Read canonical APP_VERSION from fow/version.py without hardcoding."""
    root_str = str(repo_root.resolve())
    if root_str not in sys.path:
        sys.path.insert(0, root_str)
    version_path = repo_root / "fow" / "version.py"
    if not version_path.is_file():
        raise FileNotFoundError(f"Canonical version file not found: {version_path}")
    namespace: dict[str, Any] = {}
    exec(compile(version_path.read_text(encoding="utf-8"), str(version_path), "exec"), namespace)
    version = str(namespace.get("APP_VERSION", "")).strip()
    parts = version.split(".")
    if len(parts) != 3 or not all(part.isdigit() for part in parts):
        raise ValueError(f"APP_VERSION must be semantic major.minor.patch, got {version!r}")
    return version


def validate_release_tag(app_version: str, tag: str | None = None) -> str:
    """Validate an optional release tag against v<APP_VERSION> (fail-closed)."""
    expected = f"v{app_version}"
    candidate = (tag or "").strip()
    if not candidate:
        return expected
    if candidate != expected:
        raise ValueError(
            f"Release tag {candidate!r} does not match canonical APP_VERSION tag {expected!r}"
        )
    return expected


def parse_ls_remote_tag_commit(stdout: str, tag: str) -> str | None:
    """Resolve commit SHA for a remote tag from `git ls-remote --tags` output.

    Supports both lightweight tags (`refs/tags/<tag>`) and annotated tags
    (prefers peeled `refs/tags/<tag>^{}`). Returns None when the tag does not exist.
    """
    direct_ref = f"refs/tags/{tag}"
    peeled_ref = f"refs/tags/{tag}^{{}}"
    direct_sha: str | None = None
    peeled_sha: str | None = None
    for raw_line in stdout.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        sha, ref = parts[0].lower(), parts[1]
        if ref == peeled_ref:
            peeled_sha = sha
        elif ref == direct_ref:
            direct_sha = sha
    return peeled_sha or direct_sha


def verify_remote_tag_matches_commit(
    tag: str,
    expected_commit_sha: str,
    *,
    remote: str = "origin",
    repo_root: Path = ROOT,
    runner: Callable[..., subprocess.CompletedProcess[Any]] = subprocess.run,
) -> dict[str, Any]:
    """Fail closed if remote tag already exists and points to a different commit."""
    clean_tag = tag.strip()
    expected = expected_commit_sha.strip().lower()
    if not clean_tag:
        raise ValueError("Release tag must be non-empty")
    if not expected:
        raise ValueError("Expected commit SHA must be non-empty")

    completed = runner(
        [
            "git",
            "ls-remote",
            "--tags",
            remote,
            f"refs/tags/{clean_tag}",
            f"refs/tags/{clean_tag}^{{}}",
        ],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    if completed.returncode != 0:
        raise RuntimeError(
            f"Failed to query remote tag {clean_tag!r} on {remote!r} "
            f"(exit {completed.returncode}): {completed.stdout}{completed.stderr}"
        )

    resolved = parse_ls_remote_tag_commit(completed.stdout, clean_tag)
    if resolved is None:
        return {
            "tag": clean_tag,
            "remote": remote,
            "exists": False,
            "resolvedCommit": None,
            "expectedCommit": expected,
        }
    if resolved != expected:
        raise ValueError(
            f"Refusing to publish {clean_tag!r}: remote tag already resolves to commit "
            f"{resolved}, which does not match HEAD {expected}."
        )
    return {
        "tag": clean_tag,
        "remote": remote,
        "exists": True,
        "resolvedCommit": resolved,
        "expectedCommit": expected,
    }


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def normalize_and_validate_app_update(
    app_update_path: Path,
    *,
    expected_version: str,
    installer_path: Path,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Validate app-update.json against the built installer and ensure UTF-8 LF-only bytes."""
    if not app_update_path.is_file():
        raise FileNotFoundError(f"Missing app-update manifest: {app_update_path}")
    if not installer_path.is_file():
        raise FileNotFoundError(f"Missing Windows installer: {installer_path}")

    raw_bytes = app_update_path.read_bytes()
    if raw_bytes.startswith(UTF8_BOM):
        raw_bytes = raw_bytes[len(UTF8_BOM) :]
    text = raw_bytes.decode("utf-8")
    payload = json.loads(text)
    if not isinstance(payload, dict):
        raise ValueError("app-update.json must contain a JSON object")

    expected_tag = f"v{expected_version}"
    expected_asset = f"Frame-Our-Work-{expected_version}-Setup.exe"
    installer_sha = sha256_file(installer_path)
    installer_size = installer_path.stat().st_size

    if payload.get("version") != expected_version:
        raise ValueError(
            f"app-update.json version {payload.get('version')!r} != {expected_version!r}"
        )
    if payload.get("releaseTag") != expected_tag:
        raise ValueError(
            f"app-update.json releaseTag {payload.get('releaseTag')!r} != {expected_tag!r}"
        )
    if payload.get("assetName") != expected_asset:
        raise ValueError(
            f"app-update.json assetName {payload.get('assetName')!r} != {expected_asset!r}"
        )
    if str(payload.get("sha256", "")).lower() != installer_sha:
        raise ValueError("app-update.json sha256 does not match built installer")
    if payload.get("sizeBytes") != installer_size:
        raise ValueError(
            f"app-update.json sizeBytes {payload.get('sizeBytes')!r} != {installer_size!r}"
        )

    # Normalize to UTF-8 without BOM and LF-only line endings before computing asset SHA-256.
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    if not normalized.endswith("\n"):
        normalized += "\n"
    normalized_bytes = normalized.encode("utf-8")
    if app_update_path.read_bytes() != normalized_bytes:
        app_update_path.write_bytes(normalized_bytes)

    artifact_meta = {
        "fileName": app_update_path.name,
        "sha256": sha256_file(app_update_path),
        "sizeBytes": len(normalized_bytes),
        "bom": normalized_bytes.startswith(UTF8_BOM),
        "lfOnly": b"\r" not in normalized_bytes,
    }
    return payload, artifact_meta


def _free_local_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _start_manifest_server(app_update_bytes: bytes) -> tuple[ThreadingHTTPServer, str]:
    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            if self.path != "/app-update.json":
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(app_update_bytes)))
            self.end_headers()
            self.wfile.write(app_update_bytes)

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{server.server_port}/app-update.json"


def _http_get(url: str, *, timeout: float = 5.0) -> tuple[int, bytes]:
    request = Request(url, headers={"Accept": "*/*"})
    try:
        with urlopen(request, timeout=timeout) as response:
            return int(response.status), response.read()
    except HTTPError as exc:
        return int(exc.code), exc.read()


def _terminate_process_tree(
    proc: subprocess.Popen[Any],
    *,
    runner: Callable[..., subprocess.CompletedProcess[Any]] = subprocess.run,
    is_windows: bool | None = None,
) -> None:
    """Terminate the full process tree (including PyInstaller --onefile children)."""
    # Never invoke taskkill on an already-exited PID (while proc is alive and its OS
    # handle is open, Windows guarantees the PID cannot be recycled).
    if proc.poll() is not None:
        return

    windows = (os.name == "nt") if is_windows is None else is_windows
    if windows:
        # Run taskkill /F /T FIRST while the parent PID is still alive so Windows
        # tears down both the PyInstaller bootloader parent and its child worker.
        taskkill_ok = False
        try:
            completed = runner(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            taskkill_ok = completed.returncode == 0
        except (OSError, subprocess.SubprocessError):
            taskkill_ok = False
        if taskkill_ok and proc.poll() is None:
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass
    elif proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            pass

    if proc.poll() is None:
        try:
            proc.kill()
        except OSError:
            pass
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        pass


def _default_write_probe(path: Path) -> None:
    with path.open("r+b"):
        return


def _wait_for_executable_released(
    exe_path: Path,
    *,
    timeout_seconds: float = 10.0,
    poll_interval_seconds: float = 0.2,
    write_probe: Callable[[Path], Any] = _default_write_probe,
) -> None:
    """Wait until no process holds an execution/write lock on the installed EXE."""
    deadline = time.monotonic() + timeout_seconds
    last_error: OSError | None = None
    while True:
        if not exe_path.exists():
            return
        try:
            write_probe(exe_path)
            return
        except OSError as exc:
            last_error = exc
        if time.monotonic() >= deadline:
            raise RuntimeError(
                f"Installed executable remained locked after terminating process tree: "
                f"{exe_path} ({last_error})"
            )
        time.sleep(poll_interval_seconds)


def run_clean_room_smoke(
    installer_path: Path,
    built_exe_path: Path,
    app_update_path: Path,
    *,
    expected_version: str,
    runner: Callable[..., subprocess.CompletedProcess[Any]] = subprocess.run,
    popen: Callable[..., subprocess.Popen[Any]] = subprocess.Popen,
    http_get: Callable[..., tuple[int, bytes]] = _http_get,
    startup_timeout_seconds: float = 60.0,
    executable_release_timeout_seconds: float = 10.0,
    uninstall_wait_seconds: float = 20.0,
    write_probe: Callable[[Path], Any] = _default_write_probe,
) -> dict[str, Any]:
    """Silently install, HTTP-smoke, and uninstall the Windows installer in isolation."""
    if not installer_path.is_file():
        raise FileNotFoundError(f"Installer not found: {installer_path}")
    if not built_exe_path.is_file():
        raise FileNotFoundError(f"Built EXE not found: {built_exe_path}")

    built_exe_sha = sha256_file(built_exe_path)
    app_update_bytes = app_update_path.read_bytes()

    with tempfile.TemporaryDirectory(
        prefix="fow-clean-smoke-", ignore_cleanup_errors=True
    ) as temp_root:
        root = Path(temp_root)
        install_dir = root / "installed"
        data_dir = root / "data"
        local_appdata = root / "localappdata"
        data_dir.mkdir(parents=True, exist_ok=True)
        local_appdata.mkdir(parents=True, exist_ok=True)

        install_cmd = [
            str(installer_path),
            "/CURRENTUSER",
            f"/DIR={install_dir}",
            "/VERYSILENT",
            "/SUPPRESSMSGBOXES",
            "/NORESTART",
        ]
        install_proc = runner(
            install_cmd,
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )
        if install_proc.returncode != 0:
            raise RuntimeError(
                f"Silent install failed (exit {install_proc.returncode}): "
                f"{install_proc.stdout}{install_proc.stderr}"
            )

        installed_exe = install_dir / "frame-our-work.exe"
        if not installed_exe.is_file():
            raise RuntimeError(f"Installed executable missing after silent install: {installed_exe}")
        installed_exe_sha = sha256_file(installed_exe)
        if installed_exe_sha != built_exe_sha:
            raise RuntimeError(
                f"Installed EXE SHA-256 {installed_exe_sha} != built EXE SHA-256 {built_exe_sha}"
            )

        isolated_env = dict(os.environ)
        isolated_env["LOCALAPPDATA"] = str(local_appdata)
        isolated_env.pop("FOW_UPDATE_MANIFEST", None)

        help_proc = runner(
            [str(installed_exe), "--help"],
            env=isolated_env,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        if help_proc.returncode != 0:
            raise RuntimeError(
                f"Installed EXE --help failed (exit {help_proc.returncode}): "
                f"{help_proc.stdout}{help_proc.stderr}"
            )

        manifest_server, manifest_url = _start_manifest_server(app_update_bytes)
        server_env = dict(isolated_env)
        server_env["FOW_UPDATE_MANIFEST_URL"] = manifest_url
        app_port = _free_local_port()
        app_cmd = [
            str(installed_exe),
            "--no-browser",
            "--no-server",
            "--port",
            str(app_port),
            "--db",
            str(data_dir / "work.db"),
        ]
        app_proc: subprocess.Popen[Any] | None = None
        try:
            app_proc = popen(
                app_cmd,
                env=server_env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            base_url = f"http://127.0.0.1:{app_port}"
            deadline = time.monotonic() + startup_timeout_seconds
            health_status = 0
            health_payload: dict[str, Any] = {}
            last_error = ""
            while time.monotonic() < deadline:
                if app_proc.poll() is not None:
                    stdout, stderr = app_proc.communicate(timeout=5)
                    raise RuntimeError(
                        f"Installed EXE exited prematurely (code {app_proc.returncode}): "
                        f"{stdout}{stderr}"
                    )
                try:
                    status, body = http_get(f"{base_url}/api/v2/health", timeout=3.0)
                    if status == 200:
                        health_status = status
                        health_payload = json.loads(body.decode("utf-8"))
                        break
                    last_error = f"HTTP {status}"
                except (URLError, OSError, json.JSONDecodeError) as exc:
                    last_error = str(exc)
                time.sleep(0.5)

            if health_status != 200:
                raise RuntimeError(
                    f"Timed out waiting for /api/v2/health on {base_url} (last error: {last_error})"
                )
            if health_payload.get("ok") is not True:
                raise RuntimeError(f"/api/v2/health returned ok != True: {health_payload}")
            if health_payload.get("version") != expected_version:
                raise RuntimeError(
                    f"/api/v2/health version {health_payload.get('version')!r} != "
                    f"{expected_version!r}"
                )

            root_status, _ = http_get(f"{base_url}/", timeout=5.0)
            if root_status != 200:
                raise RuntimeError(f"GET / returned HTTP {root_status}, expected 200")

            update_status, update_body = http_get(f"{base_url}/api/v2/app/update", timeout=5.0)
            if update_status != 200:
                raise RuntimeError(
                    f"GET /api/v2/app/update returned HTTP {update_status}, expected 200"
                )
            update_payload = json.loads(update_body.decode("utf-8"))
            if update_payload.get("currentVersion") != expected_version:
                raise RuntimeError(
                    f"/api/v2/app/update currentVersion {update_payload.get('currentVersion')!r} "
                    f"!= {expected_version!r}"
                )
            if update_payload.get("available") is not False:
                raise RuntimeError(
                    f"/api/v2/app/update expected available=False for same-version manifest, "
                    f"got {update_payload!r}"
                )
        finally:
            if app_proc is not None:
                _terminate_process_tree(app_proc, runner=runner)
            manifest_server.shutdown()
            manifest_server.server_close()

        _wait_for_executable_released(
            installed_exe,
            timeout_seconds=executable_release_timeout_seconds,
            write_probe=write_probe,
        )

        uninstaller = install_dir / "unins000.exe"
        if not uninstaller.is_file():
            raise RuntimeError(f"Uninstaller not found in install dir: {uninstaller}")
        uninstall_cmd = [
            str(uninstaller),
            "/VERYSILENT",
            "/SUPPRESSMSGBOXES",
            "/NORESTART",
        ]
        uninstall_proc = runner(
            uninstall_cmd,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        if uninstall_proc.returncode != 0:
            raise RuntimeError(
                f"Silent uninstall failed (exit {uninstall_proc.returncode}): "
                f"{uninstall_proc.stdout}{uninstall_proc.stderr}"
            )

        cleanup_deadline = time.monotonic() + uninstall_wait_seconds
        while time.monotonic() < cleanup_deadline:
            if not installed_exe.exists() and not install_dir.exists():
                break
            time.sleep(0.5)

        uninstall_clean = (not installed_exe.exists()) and (not install_dir.exists())
        if not uninstall_clean:
            remaining = [p.name for p in install_dir.iterdir()] if install_dir.exists() else []
            raise RuntimeError(
                f"Uninstall was not clean; install dir still exists with entries: {remaining}"
            )

    return {
        "mode": "headless-only",
        "coversWebView2Ui": False,
        "coversLiveUpgradeFlow": False,
        "installCommand": (
            f"{installer_path.name} /CURRENTUSER /DIR=<isolated>\\installed "
            "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART"
        ),
        "installExitCode": 0,
        "installedExeSha256MatchesBuild": True,
        "helpExitCode": 0,
        "httpSmoke": {
            "rootStatus": root_status,
            "healthStatus": health_status,
            "healthVersion": str(health_payload.get("version")),
            "updateStatus": update_status,
            "updateAvailable": bool(update_payload.get("available")),
            "currentVersion": str(update_payload.get("currentVersion")),
        },
        "uninstallCommand": "unins000.exe /VERYSILENT /SUPPRESSMSGBOXES /NORESTART",
        "uninstallExitCode": 0,
        "uninstallClean": True,
    }


def build_release_manifest(
    *,
    version: str,
    release_tag: str,
    commit_sha: str,
    tree_sha: str,
    build_environment: dict[str, str],
    exe_path: Path,
    installer_path: Path,
    app_update_meta: dict[str, Any],
    headless_smoke: dict[str, Any],
) -> dict[str, Any]:
    """Assemble release-manifest.json matching clean-room release governance schema."""
    return {
        "version": version,
        "releaseTag": release_tag,
        "commitSha": commit_sha,
        "treeSha": tree_sha,
        "buildEnvironment": {
            "runnerOs": str(build_environment.get("runnerOs", "")),
            "pythonVersion": str(build_environment.get("pythonVersion", "")),
            "isccVersion": str(build_environment.get("isccVersion", "")),
            "workflowRunId": str(build_environment.get("workflowRunId", "")),
            "workflowRunUrl": str(build_environment.get("workflowRunUrl", "")),
        },
        "artifacts": {
            "exe": {
                "fileName": exe_path.name,
                "sha256": sha256_file(exe_path),
                "sizeBytes": exe_path.stat().st_size,
            },
            "installer": {
                "fileName": installer_path.name,
                "sha256": sha256_file(installer_path),
                "sizeBytes": installer_path.stat().st_size,
            },
            "appUpdate": app_update_meta,
        },
        "headlessInstallSmoke": headless_smoke,
        "uiUpgradeAcceptance": "pending",
    }


def render_release_notes(manifest: dict[str, Any]) -> str:
    """Render concise GitHub Release notes from release-manifest.json."""
    artifacts = manifest["artifacts"]
    installer = artifacts["installer"]
    app_update = artifacts["appUpdate"]
    exe = artifacts["exe"]
    smoke = manifest["headlessInstallSmoke"]
    http_smoke = smoke["httpSmoke"]
    env = manifest["buildEnvironment"]

    lines = [
        f"Automated clean-room Windows release `{manifest['releaseTag']}` built from `main`.",
        "",
        f"- **Source commit**: `{manifest['commitSha']}`",
        f"- **Source tree**: `{manifest['treeSha']}`",
        f"- **Workflow run**: {env['workflowRunUrl'] or env['workflowRunId'] or 'local'}",
        f"- **UI / upgrade acceptance**: `{manifest['uiUpgradeAcceptance']}` "
        "(headless install/HTTP/uninstall smoke does not replace WebView2 UI/upgrade acceptance)",
        "",
        "### Assets",
        f"- `{installer['fileName']}` (`{installer['sizeBytes']}` bytes, "
        f"SHA-256 `{installer['sha256']}`)",
        f"- `{app_update['fileName']}` (`{app_update['sizeBytes']}` bytes, "
        f"SHA-256 `{app_update['sha256']}`, UTF-8 no BOM, LF-only)",
        "- `release-manifest.json` (provenance, hashes, and headless smoke report)",
        "",
        "### Built EXE (same-source inside installer)",
        f"- `{exe['fileName']}` (`{exe['sizeBytes']}` bytes, SHA-256 `{exe['sha256']}`)",
        "",
        "### Automated Headless Clean-Room Smoke",
        f"- Mode: `{smoke['mode']}` (`coversWebView2Ui={smoke['coversWebView2Ui']}`, "
        f"`coversLiveUpgradeFlow={smoke['coversLiveUpgradeFlow']}`)",
        "- Silent install exit 0, installed EXE SHA-256 matches built EXE, `--help` exit 0.",
        f"- HTTP smoke: `/` {http_smoke['rootStatus']}, `/api/v2/health` "
        f"{http_smoke['healthStatus']} (`version={http_smoke['healthVersion']}`), "
        f"`/api/v2/app/update` {http_smoke['updateStatus']} "
        f"(`available={str(http_smoke['updateAvailable']).lower()}`, "
        f"`currentVersion={http_smoke['currentVersion']}`).",
        f"- Silent uninstall exit {smoke['uninstallExitCode']} "
        f"(`uninstallClean={str(smoke['uninstallClean']).lower()}`).",
    ]
    return "\n".join(lines) + "\n"


def _git_output(*args: str, repo_root: Path = ROOT) -> str:
    completed = subprocess.run(
        ["git", *args],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=True,
    )
    return completed.stdout.strip()


def _cmd_version(args: argparse.Namespace) -> int:
    app_version = read_app_version(ROOT)
    release_tag = validate_release_tag(app_version, args.check_tag)
    if args.github_output:
        output_path = Path(args.github_output)
        with output_path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(f"version={app_version}\n")
            handle.write(f"release_tag={release_tag}\n")
    print(json.dumps({"version": app_version, "releaseTag": release_tag}))
    return 0


def _parse_dummy_marker(marker_path: Path, expected_version: str) -> dict[str, Any]:
    """Parse and validate the JSON marker written by stage-iscc-dummy (fail-closed)."""
    try:
        payload = json.loads(marker_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Invalid ISCC dummy marker {marker_path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise RuntimeError(f"Invalid ISCC dummy marker {marker_path}: expected JSON object")
    if payload.get("version") != expected_version or payload.get("marker") != ISCC_DUMMY_MARKER:
        raise RuntimeError(
            f"ISCC dummy marker {marker_path} does not match expected version {expected_version!r}"
        )
    managed_hashes = payload.get("managedFileHashes")
    if not isinstance(managed_hashes, dict) or not managed_hashes:
        raise RuntimeError(
            f"Invalid ISCC dummy marker {marker_path}: missing managedFileHashes mapping"
        )
    validated_hashes: dict[str, str] = {}
    for name, digest in managed_hashes.items():
        if (
            not isinstance(name, str)
            or not name
            or name in {".", ".."}
            or "/" in name
            or "\\" in name
            or Path(name).name != name
        ):
            raise RuntimeError(
                f"Invalid ISCC dummy marker {marker_path}: unsafe managed file {name!r}"
            )
        clean_sha = str(digest).lower()
        if len(clean_sha) != 64 or any(ch not in "0123456789abcdef" for ch in clean_sha):
            raise RuntimeError(
                f"Invalid ISCC dummy marker {marker_path}: invalid SHA-256 for {name!r}"
            )
        validated_hashes[name] = clean_sha
    return {
        "version": expected_version,
        "marker": ISCC_DUMMY_MARKER,
        "managedFileHashes": validated_hashes,
    }


def stage_iscc_dummy(repo_root: Path = ROOT, *, cleanup: bool = False) -> dict[str, Any]:
    """Stage or clean up exact hash-verified dummy ISCC files without touching real builds."""
    app_version = read_app_version(repo_root)
    dist_dir = repo_root / "packaging" / "dist" / "windows" / app_version
    marker = dist_dir / ISCC_DUMMY_MARKER
    dummy_exe_name = "frame-our-work.exe"
    installer_name = f"Frame-Our-Work-{app_version}-Setup.exe"

    if cleanup:
        if not dist_dir.exists():
            return {
                "cleaned": False,
                "distDir": str(dist_dir),
                "reason": "not-found",
                "removedFiles": [],
                "preservedFiles": [],
                "dirRemoved": False,
            }
        if not marker.is_file():
            raise RuntimeError(
                f"Refusing to clean {dist_dir}: missing dummy marker {ISCC_DUMMY_MARKER!r} "
                "(directory may contain real build artifacts)."
            )
        marker_data = _parse_dummy_marker(marker, app_version)
        removed_files: list[str] = []
        preserved_files: list[str] = []

        # Only delete a managed file when its exact SHA-256 matches the recorded dummy hash.
        for name, expected_sha in marker_data["managedFileHashes"].items():
            target = dist_dir / name
            if not target.exists() and not target.is_symlink():
                continue
            if target.is_symlink() or not target.is_file():
                preserved_files.append(name)
                continue
            if sha256_file(target) != expected_sha:
                preserved_files.append(name)
                continue
            target.unlink()
            removed_files.append(name)

        marker.unlink()
        removed_files.append(ISCC_DUMMY_MARKER)

        remaining = sorted(entry.name for entry in dist_dir.iterdir())
        dir_removed = False
        if not remaining:
            dist_dir.rmdir()
            dir_removed = True
        else:
            preserved_files = sorted(set(preserved_files) | set(remaining))

        return {
            "cleaned": True,
            "distDir": str(dist_dir),
            "removedFiles": removed_files,
            "preservedFiles": preserved_files,
            "dirRemoved": dir_removed,
        }

    if dist_dir.exists():
        if not dist_dir.is_dir():
            raise RuntimeError(f"Expected directory at {dist_dir}, found non-directory path.")
        existing_names = sorted(entry.name for entry in dist_dir.iterdir())
        if existing_names:
            if not marker.is_file():
                raise RuntimeError(
                    f"Refusing to stage dummy ISCC files into non-empty directory {dist_dir} "
                    f"without marker {ISCC_DUMMY_MARKER!r} (may contain real build artifacts)."
                )
            existing_marker = _parse_dummy_marker(marker, app_version)
            managed_hashes = existing_marker["managedFileHashes"]
            allowed = set(managed_hashes) | {ISCC_DUMMY_MARKER}
            unexpected = [name for name in existing_names if name not in allowed]
            if unexpected:
                raise RuntimeError(
                    f"Refusing to stage dummy ISCC files into {dist_dir}: "
                    f"unexpected files present {unexpected!r}"
                )
            for name, expected_sha in managed_hashes.items():
                existing_file = dist_dir / name
                if existing_file.is_file() and sha256_file(existing_file) != expected_sha:
                    raise RuntimeError(
                        f"Refusing to overwrite non-dummy {existing_file} in {dist_dir}."
                    )

    dist_dir.mkdir(parents=True, exist_ok=True)
    dummy_exe = dist_dir / dummy_exe_name
    dummy_exe.write_bytes(ISCC_DUMMY_EXE_BYTES)
    dummy_sha = sha256_file(dummy_exe)
    managed_file_hashes = {dummy_exe_name: dummy_sha}
    marker_payload = {
        "version": app_version,
        "marker": ISCC_DUMMY_MARKER,
        "managedFileHashes": managed_file_hashes,
    }
    marker.write_text(json.dumps(marker_payload, indent=2) + "\n", encoding="utf-8", newline="\n")
    return {
        "version": app_version,
        "distDir": str(dist_dir),
        "marker": str(marker),
        "managedFileHashes": managed_file_hashes,
        "dummyExe": str(dummy_exe),
        "installerName": installer_name,
    }


def _cmd_stage_iscc_dummy(args: argparse.Namespace) -> int:
    result = stage_iscc_dummy(ROOT, cleanup=bool(args.cleanup))
    print(json.dumps(result))
    return 0


def _cmd_verify_remote_tag(args: argparse.Namespace) -> int:
    result = verify_remote_tag_matches_commit(
        args.tag,
        args.commit_sha,
        remote=args.remote,
        repo_root=ROOT,
    )
    print(json.dumps(result))
    return 0


def _cmd_verify_and_smoke(args: argparse.Namespace) -> int:
    app_version = read_app_version(ROOT)
    release_tag = validate_release_tag(app_version, args.release_tag)
    dist_dir = (
        Path(args.dist_dir).resolve()
        if args.dist_dir
        else (ROOT / "packaging" / "dist" / "windows" / app_version)
    )
    exe_path = dist_dir / "frame-our-work.exe"
    installer_path = dist_dir / f"Frame-Our-Work-{app_version}-Setup.exe"
    app_update_path = dist_dir / "app-update.json"

    _, app_update_meta = normalize_and_validate_app_update(
        app_update_path,
        expected_version=app_version,
        installer_path=installer_path,
    )
    headless_smoke = run_clean_room_smoke(
        installer_path,
        exe_path,
        app_update_path,
        expected_version=app_version,
    )

    commit_sha = args.commit_sha or _git_output("rev-parse", "HEAD")
    tree_sha = args.tree_sha or _git_output("rev-parse", "HEAD^{tree}")
    server_url = os.environ.get("GITHUB_SERVER_URL", "").rstrip("/")
    repo_slug = os.environ.get("GITHUB_REPOSITORY", "").strip("/")
    run_id = args.workflow_run_id or os.environ.get("GITHUB_RUN_ID", "")
    default_run_url = (
        f"{server_url}/{repo_slug}/actions/runs/{run_id}"
        if server_url and repo_slug and run_id
        else ""
    )
    build_env = {
        "runnerOs": args.runner_os or os.environ.get("RUNNER_OS") or platform.system(),
        "pythonVersion": args.python_version or platform.python_version(),
        "isccVersion": args.iscc_version or "",
        "workflowRunId": run_id,
        "workflowRunUrl": args.workflow_run_url or default_run_url,
    }

    manifest = build_release_manifest(
        version=app_version,
        release_tag=release_tag,
        commit_sha=commit_sha,
        tree_sha=tree_sha,
        build_environment=build_env,
        exe_path=exe_path,
        installer_path=installer_path,
        app_update_meta=app_update_meta,
        headless_smoke=headless_smoke,
    )
    manifest_path = (
        Path(args.output_manifest).resolve()
        if args.output_manifest
        else (dist_dir / "release-manifest.json")
    )
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    with manifest_path.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(manifest, handle, indent=2)
        handle.write("\n")

    if args.release_notes_file:
        notes_path = Path(args.release_notes_file).resolve()
        notes_path.parent.mkdir(parents=True, exist_ok=True)
        with notes_path.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write(render_release_notes(manifest))

    print(f"manifest: {manifest_path}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Windows CI/Release version validation, smoke verification, and manifest helper"
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    version_cmd = subparsers.add_parser("version", help="Read and optionally validate APP_VERSION")
    version_cmd.add_argument("--check-tag", default="", help="Optional v<VERSION> tag to assert")
    version_cmd.add_argument("--github-output", default="", help="Path to GITHUB_OUTPUT file")
    version_cmd.set_defaults(func=_cmd_version)

    stage_cmd = subparsers.add_parser(
        "stage-iscc-dummy",
        help="Stage or clean up a dummy frame-our-work.exe for CI Inno Setup syntax checks",
    )
    stage_cmd.add_argument("--cleanup", action="store_true", help="Remove staged CI output dir")
    stage_cmd.set_defaults(func=_cmd_stage_iscc_dummy)

    tag_cmd = subparsers.add_parser(
        "verify-remote-tag",
        help="Fail closed if remote release tag exists and resolves to a different commit",
    )
    tag_cmd.add_argument("--tag", required=True, help="Release tag name (e.g. v0.13.6)")
    tag_cmd.add_argument("--commit-sha", required=True, help="Expected target commit SHA")
    tag_cmd.add_argument("--remote", default="origin", help="Git remote name (default: origin)")
    tag_cmd.set_defaults(func=_cmd_verify_remote_tag)

    smoke_cmd = subparsers.add_parser(
        "verify-and-smoke",
        help="Validate build outputs, run clean-room install/HTTP/uninstall smoke, emit manifest",
    )
    smoke_cmd.add_argument("--dist-dir", default="", help="Directory containing built release files")
    smoke_cmd.add_argument("--output-manifest", default="", help="Output release-manifest.json path")
    smoke_cmd.add_argument("--release-notes-file", default="", help="Optional release notes output")
    smoke_cmd.add_argument("--release-tag", default="", help="Expected release tag (v<VERSION>)")
    smoke_cmd.add_argument("--commit-sha", default="", help="Git commit SHA")
    smoke_cmd.add_argument("--tree-sha", default="", help="Git tree SHA")
    smoke_cmd.add_argument("--runner-os", default="", help="Runner OS name")
    smoke_cmd.add_argument("--python-version", default="", help="Python version string")
    smoke_cmd.add_argument("--iscc-version", default="", help="Inno Setup version string")
    smoke_cmd.add_argument("--workflow-run-id", default="", help="GitHub Actions run ID")
    smoke_cmd.add_argument("--workflow-run-url", default="", help="GitHub Actions run URL")
    smoke_cmd.set_defaults(func=_cmd_verify_and_smoke)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
