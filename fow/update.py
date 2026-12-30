"""Version metadata and signed Windows installer discovery."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from urllib.request import Request, urlopen

APP_VERSION = "0.13.2"
UPDATE_MANIFEST_ENV = "FOW_UPDATE_MANIFEST"
UPDATE_MANIFEST_URL_ENV = "FOW_UPDATE_MANIFEST_URL"
_VERSION = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)(?:[-+].*)?$")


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
    url = os.environ.get(UPDATE_MANIFEST_URL_ENV, "").strip()
    if not url:
        return None
    request = Request(url, headers={"Accept": "application/json"})
    with urlopen(request, timeout=8) as response:
        value = json.loads(response.read().decode("utf-8"))
    if not isinstance(value, dict):
        raise ValueError("update manifest must be a JSON object")
    return value


def update_status() -> dict:
    """Return update metadata without making an installer executable."""
    try:
        manifest = _manifest_from_env() or _manifest_from_url()
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        return {
            "available": False,
            "currentVersion": APP_VERSION,
            "error": f"无法检查更新：{exc}",
        }
    if manifest is None:
        return {"available": False, "currentVersion": APP_VERSION, "configured": False}
    try:
        latest = str(manifest["version"])
        _version_key(latest)
        installer = str(manifest.get("installerUrl") or manifest.get("downloadUrl") or "").strip()
        if not installer:
            raise ValueError("update manifest is missing installerUrl")
        available = _version_key(latest) > _version_key(APP_VERSION)
    except (KeyError, TypeError, ValueError) as exc:
        return {
            "available": False,
            "currentVersion": APP_VERSION,
            "error": f"更新信息无效：{exc}",
        }
    return {
        "available": available,
        "currentVersion": APP_VERSION,
        "version": latest,
        "installerUrl": installer,
        "sha256": str(manifest.get("sha256") or "").lower(),
        "releaseNotes": str(manifest.get("releaseNotes") or ""),
    }


def install_windows_update(manifest: dict) -> dict:
    """Download a verified installer and start it; callers own app shutdown."""
    if os.name != "nt":
        raise RuntimeError("Windows installer updates are only available on Windows")
    installer = str(manifest.get("installerUrl") or "").strip()
    expected = str(manifest.get("sha256") or "").lower()
    if not installer or not expected or not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise ValueError("更新包缺少 SHA-256 校验值")
    suffix = ".exe"
    with tempfile.NamedTemporaryFile(prefix="fow-update-", suffix=suffix, delete=False) as handle:
        target = Path(handle.name)
        request = Request(installer, headers={"Accept": "application/octet-stream"})
        with urlopen(request, timeout=30) as response:
            digest = hashlib.sha256()
            while chunk := response.read(1024 * 1024):
                digest.update(chunk)
                handle.write(chunk)
    if digest.hexdigest() != expected:
        target.unlink(missing_ok=True)
        raise ValueError("更新包 SHA-256 校验失败")
    subprocess.Popen([str(target), "/SILENT", "/NORESTART"], close_fds=True)
    return {"started": True, "version": manifest.get("version"), "path": str(target)}

