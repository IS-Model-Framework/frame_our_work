"""Application update discovery and verified Windows installer launch."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from http.client import IncompleteRead
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .client_config import (
    UPDATE_MANIFEST_URL_ENV,
    configured_update_manifest_urls,
)
from .version import APP_VERSION

UPDATE_MANIFEST_ENV = "FOW_UPDATE_MANIFEST"
ALLOW_INSECURE_UPDATE_ENV = "FOW_ALLOW_INSECURE_UPDATE_URL"
DEFAULT_UPDATE_MANIFEST_URL = (
    "https://github.com/IS-Model-Framework/frame_our_work/releases/latest/download/app-update.json"
)
UPDATE_MANIFEST_PATHS = ("/app-update.json", "/downloads/app-update.json")
_UPDATE_TEMP_PREFIX = "fow-update-"
_UPDATE_OWNER_MARKER = ".fow-update-owner.json"
_UPDATE_OWNER_APP = "frame-our-work"
_STALE_DOWNLOAD_SECONDS = 24 * 60 * 60
_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}
_VERSION = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)(?:[-+].*)?$")
_SHA256 = re.compile(r"[0-9a-f]{64}")


def _is_windows() -> bool:
    return os.name == "nt"


def _version_key(value: str) -> tuple[int, int, int]:
    match = _VERSION.fullmatch(str(value).strip())
    if not match:
        raise ValueError("update version must use semantic versioning")
    return tuple(int(part) for part in match.groups())


def _manifest_from_env() -> dict | None:
    raw = os.environ.get(UPDATE_MANIFEST_ENV, "").strip()
    if not raw:
        return None
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError("update manifest must be a JSON object")
    return value


def _manifest_urls(server_url: str | None = None) -> list[str]:
    urls = configured_update_manifest_urls()
    explicit_disabled = (
        os.environ.get(UPDATE_MANIFEST_URL_ENV) is not None
        and not os.environ.get(UPDATE_MANIFEST_URL_ENV, "").strip()
    )
    if explicit_disabled and not urls and server_url is None:
        return []
    if server_url:
        origin = server_url.rstrip("/")
        urls.extend(f"{origin}{path}" for path in UPDATE_MANIFEST_PATHS)
    urls.append(DEFAULT_UPDATE_MANIFEST_URL)
    validated = []
    for url in dict.fromkeys(urls):
        try:
            validated.append(_validated_update_url(url, "manifest URL"))
        except ValueError:
            continue
    return validated


def _manifest_from_url(server_url: str | None = None) -> dict | None:
    errors = []
    for url in _manifest_urls(server_url):
        try:
            request = Request(url, headers={"Accept": "application/json"})
            with _open_update_url(request, timeout=8) as response:
                value = json.loads(response.read().decode("utf-8"))
            if not isinstance(value, dict):
                raise ValueError("update manifest must be a JSON object")
            return value
        except (HTTPError, URLError, IncompleteRead, OSError, ValueError, json.JSONDecodeError) as exc:
            errors.append(f"{url}: {exc}")
    if errors:
        raise URLError("; ".join(errors))
    return None


def _validated_update_url(value: str, field: str) -> str:
    parsed = urlsplit(str(value).strip())
    insecure_local = (
        parsed.scheme == "http"
        and parsed.hostname in _LOOPBACK_HOSTS
        and os.environ.get(ALLOW_INSECURE_UPDATE_ENV, "").strip().lower()
        in {"1", "true", "yes", "on"}
    )
    if parsed.scheme != "https" and not insecure_local:
        raise ValueError(f"update {field} must use https")
    if parsed.scheme not in {"https", "http"} or not parsed.hostname:
        raise ValueError(f"update {field} must be an https URL")
    return str(value).strip()


class _HTTPSRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _validated_update_url(newurl, "redirect URL")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open_update_url(request: Request, *, timeout: int):
    opener = build_opener(_HTTPSRedirectHandler())
    response = opener.open(request, timeout=timeout)
    _validated_update_url(response.geturl(), "final URL")
    return response


def _validated_manifest(manifest: dict) -> dict:
    latest = str(manifest["version"])
    _version_key(latest)
    installer = str(manifest.get("installerUrl") or manifest.get("downloadUrl") or "").strip()
    if not installer:
        raise ValueError("update manifest is missing installerUrl")
    installer = _validated_update_url(installer, "installerUrl")
    expected = str(manifest.get("sha256") or "").lower()
    if not _SHA256.fullmatch(expected):
        raise ValueError("update manifest is missing a valid SHA-256")
    size = manifest.get("sizeBytes", manifest.get("fileSizeBytes"))
    if not isinstance(size, int) or isinstance(size, bool) or size < 0:
        raise ValueError("update manifest is missing a valid sizeBytes")
    asset_name = str(manifest.get("assetName") or Path(installer).name).strip()
    if not asset_name or asset_name in {".", ".."} or "/" in asset_name or "\\" in asset_name:
        raise ValueError("update manifest has an invalid assetName")
    return {
        "version": latest,
        "installerUrl": installer,
        "sha256": expected,
        "sizeBytes": size,
        "assetName": asset_name,
        "releaseTag": str(manifest.get("releaseTag") or f"v{latest.lstrip('v')}"),
        "releaseNotes": str(manifest.get("releaseNotes") or ""),
    }


def update_status(server_url: str | None = None) -> dict:
    """Return update metadata without making an installer executable."""
    try:
        manifest = _manifest_from_env() or _manifest_from_url(server_url)
    except (HTTPError, URLError, IncompleteRead, OSError, ValueError, json.JSONDecodeError) as exc:
        return {
            "available": False,
            "currentVersion": APP_VERSION,
            "error": f"无法检查更新：{exc}",
        }
    if manifest is None:
        return {"available": False, "currentVersion": APP_VERSION, "configured": False}
    try:
        checked = _validated_manifest(manifest)
        available = _version_key(checked["version"]) > _version_key(APP_VERSION)
    except (KeyError, TypeError, ValueError) as exc:
        return {
            "available": False,
            "currentVersion": APP_VERSION,
            "error": f"更新信息无效：{exc}",
        }
    return {
        "available": available,
        "currentVersion": APP_VERSION,
        **checked,
    }


def _clean_stale_downloads() -> None:
    temp_root = Path(tempfile.gettempdir())
    now = time.time()
    for candidate in temp_root.glob(f"{_UPDATE_TEMP_PREFIX}*"):
        if not candidate.is_dir():
            continue
        try:
            marker = json.loads((candidate / _UPDATE_OWNER_MARKER).read_text(encoding="utf-8"))
            pid = marker["pid"]
            timestamp = marker["timestamp"]
            if (
                marker.get("app") != _UPDATE_OWNER_APP
                or not isinstance(pid, int)
                or isinstance(pid, bool)
                or pid <= 0
                or not isinstance(timestamp, (int, float))
                or isinstance(timestamp, bool)
                or now - timestamp < _STALE_DOWNLOAD_SECONDS
                or _process_is_running(pid)
            ):
                continue
        except (OSError, TypeError, ValueError, KeyError, json.JSONDecodeError):
            continue
        try:
            shutil.rmtree(candidate)
        except OSError:
            # A concurrent installer may still hold a file open; leave it alone.
            continue


def _process_is_running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _write_owner_marker(download_dir: Path) -> None:
    marker = {
        "app": _UPDATE_OWNER_APP,
        "pid": os.getpid(),
        "timestamp": time.time(),
    }
    (download_dir / _UPDATE_OWNER_MARKER).write_text(
        json.dumps(marker, separators=(",", ":")) + "\n", encoding="utf-8"
    )


def _setup_environment() -> dict[str, str]:
    """Remove PyInstaller one-file state before starting a second executable."""
    environment = os.environ.copy()
    for key, value in list(environment.items()):
        upper_key = key.upper()
        if upper_key.startswith("_MEI") or upper_key.startswith("_PYI_"):
            environment.pop(key, None)
            continue
        if "_MEI" not in value.upper():
            continue
        if key.upper() == "PATH":
            parts = [part for part in value.split(os.pathsep) if "_MEI" not in part.upper()]
            environment[key] = os.pathsep.join(parts)
        else:
            environment.pop(key, None)
    return environment


def _setup_process_kwargs() -> dict:
    kwargs = {"close_fds": True, "env": _setup_environment()}
    if _is_windows():
        kwargs["creationflags"] = (
            getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        )
    else:
        kwargs["start_new_session"] = True
    return kwargs


def install_windows_update(manifest: dict) -> dict:
    """Download, verify, and start a Windows Setup installer."""
    if not _is_windows():
        raise RuntimeError("Windows installer updates are only available on Windows")
    checked = _validated_manifest(manifest)
    _clean_stale_downloads()
    download_dir = Path(tempfile.mkdtemp(prefix=_UPDATE_TEMP_PREFIX))
    target = download_dir / checked["assetName"]
    try:
        _write_owner_marker(download_dir)
        request = Request(checked["installerUrl"], headers={"Accept": "application/octet-stream"})
        digest = hashlib.sha256()
        downloaded = 0
        with _open_update_url(request, timeout=30) as response, target.open("wb") as output:
            while chunk := response.read(1024 * 1024):
                digest.update(chunk)
                downloaded += len(chunk)
                output.write(chunk)
        if downloaded != checked["sizeBytes"]:
            raise ValueError("更新包文件大小校验失败")
        if digest.hexdigest() != checked["sha256"]:
            raise ValueError("更新包 SHA-256 校验失败")
        try:
            subprocess.Popen(
                [str(target), "/SILENT", "/NORESTART", "/FOWUPDATE"],
                **_setup_process_kwargs(),
            )
        except OSError as exc:
            raise RuntimeError(f"Windows Setup 启动失败：{exc}") from exc
        return {
            "started": True,
            "version": checked["version"],
            "path": str(target),
            "sizeBytes": downloaded,
            "sha256": checked["sha256"],
        }
    except (HTTPError, URLError, OSError, RuntimeError, ValueError):
        target.unlink(missing_ok=True)
        shutil.rmtree(download_dir, ignore_errors=True)
        raise

