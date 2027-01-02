"""Application update discovery and verified Windows installer launch."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from http.client import IncompleteRead
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .version import APP_VERSION

UPDATE_MANIFEST_ENV = "FOW_UPDATE_MANIFEST"
UPDATE_MANIFEST_URL_ENV = "FOW_UPDATE_MANIFEST_URL"
DEFAULT_UPDATE_MANIFEST_URL = (
    "https://github.com/IS-Model-Framework/frame_our_work/releases/latest/download/app-update.json"
)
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


def _manifest_from_url() -> dict | None:
    configured = os.environ.get(UPDATE_MANIFEST_URL_ENV)
    if configured is None:
        url = DEFAULT_UPDATE_MANIFEST_URL
    else:
        url = configured.strip()
    if not url:
        return None
    request = Request(url, headers={"Accept": "application/json"})
    with urlopen(request, timeout=8) as response:
        value = json.loads(response.read().decode("utf-8"))
    if not isinstance(value, dict):
        raise ValueError("update manifest must be a JSON object")
    return value


def _validated_manifest(manifest: dict) -> dict:
    latest = str(manifest["version"])
    _version_key(latest)
    installer = str(manifest.get("installerUrl") or manifest.get("downloadUrl") or "").strip()
    if not installer:
        raise ValueError("update manifest is missing installerUrl")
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


def update_status() -> dict:
    """Return update metadata without making an installer executable."""
    try:
        manifest = _manifest_from_env() or _manifest_from_url()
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


def install_windows_update(manifest: dict) -> dict:
    """Download, verify, and start a Windows Setup installer."""
    if not _is_windows():
        raise RuntimeError("Windows installer updates are only available on Windows")
    checked = _validated_manifest(manifest)
    download_dir = Path(tempfile.mkdtemp(prefix="fow-update-"))
    target = download_dir / checked["assetName"]
    try:
        request = Request(checked["installerUrl"], headers={"Accept": "application/octet-stream"})
        digest = hashlib.sha256()
        downloaded = 0
        with urlopen(request, timeout=30) as response, target.open("wb") as output:
            while chunk := response.read(1024 * 1024):
                digest.update(chunk)
                downloaded += len(chunk)
                output.write(chunk)
        if downloaded != checked["sizeBytes"]:
            raise ValueError("更新包文件大小校验失败")
        if digest.hexdigest() != checked["sha256"]:
            raise ValueError("更新包 SHA-256 校验失败")
        try:
            subprocess.Popen([str(target), "/SILENT", "/NORESTART", "/FOWUPDATE"], close_fds=True)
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

