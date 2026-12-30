from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
VERSION = "0.13.4-local-20261230"
DIST = ROOT / "packaging" / "dist" / "windows" / VERSION
INSTALLER_NAME = f"Frame-Our-Work-{VERSION}-Setup.exe"
DEFAULT_DOWNLOAD_URL = (
    "https://github.com/IS-Model-Framework/frame_our_work/releases/"
    f"download/v{VERSION}/{INSTALLER_NAME}"
)


def main() -> int:
    icon_builder = Path(__file__).with_name("make_icon.py")
    subprocess.run([sys.executable, str(icon_builder)], cwd=ROOT, check=True)
    source_assets = (ROOT / "fow" / "web", ROOT / "fow" / "packed", ROOT / "assets" / "fow.ico")
    missing = [path for path in source_assets if not path.exists()]
    if missing:
        raise FileNotFoundError("Missing bundle assets: " + ", ".join(map(str, missing)))
    DIST.mkdir(parents=True, exist_ok=True)
    work = ROOT / "packaging" / "build-v2"
    version_file = Path(__file__).with_name("version-info.txt")
    if not version_file.exists():
        raise FileNotFoundError(f"Missing version metadata: {version_file}")
    staging = work / "staging" / uuid4().hex
    command = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onefile",
        "--windowed",
        "--name",
        "frame-our-work",
        "--icon",
        str(ROOT / "assets" / "fow.ico"),
        "--version-file",
        str(version_file),
        "--add-data",
        f"{ROOT / 'assets' / 'icon.svg'};assets",
        "--distpath",
        str(staging),
        "--workpath",
        str(work / "work"),
        "--specpath",
        str(work / "spec"),
        "--add-data",
        f"{ROOT / 'fow' / 'web'};fow/web",
        "--add-data",
        f"{ROOT / 'fow' / 'packed'};fow/packed",
        "--add-data",
        f"{ROOT / 'assets' / 'fow.ico'};assets",
        "--paths",
        str(ROOT),
        str(ROOT / "fow_app.py"),
    ]
    print("+", " ".join(command))
    completed = subprocess.run(command, cwd=ROOT, check=False)
    if completed.returncode:
        return completed.returncode
    exe = DIST / "frame-our-work.exe"
    # Never replace the last working build with an unfinished PyInstaller image.
    # A new executable can be held briefly by another Windows process.
    for attempt in range(21):
        try:
            (staging / exe.name).replace(exe)
            break
        except PermissionError as exc:
            if exc.winerror != 32 or attempt == 20:
                raise
            time.sleep(0.5)
    staging.rmdir()
    print(f"built: {exe}")
    if "--exe-only" in sys.argv[1:]:
        return 0
    iscc = os.environ.get("FOW_ISCC") or shutil.which("ISCC.exe") or shutil.which("iscc")
    if not iscc:
        raise RuntimeError("Inno Setup compiler not found; install Inno Setup or set FOW_ISCC")
    setup = Path(__file__).with_name("setup.iss")
    subprocess.run([iscc, "/Q", str(setup)], cwd=setup.parent, check=True)
    installer = DIST / INSTALLER_NAME
    if not installer.exists():
        raise FileNotFoundError(f"Inno Setup did not produce {installer}")
    manifest = build_manifest(installer)
    manifest_path = DIST / "app-update.json"
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"built: {installer}")
    print(f"manifest: {manifest_path}")
    return 0


def build_manifest(installer: Path) -> dict:
    digest = hashlib.sha256()
    with installer.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return {
        "version": VERSION,
        "releaseTag": f"v{VERSION}",
        "platform": "windows-x64",
        "assetName": installer.name,
        "installerUrl": os.environ.get("FOW_UPDATE_INSTALLER_URL", DEFAULT_DOWNLOAD_URL),
        "downloadUrl": os.environ.get("FOW_UPDATE_INSTALLER_URL", DEFAULT_DOWNLOAD_URL),
        "sha256": digest.hexdigest(),
        "sizeBytes": installer.stat().st_size,
        "fileSizeBytes": installer.stat().st_size,
        "releaseNotes": os.environ.get("FOW_UPDATE_RELEASE_NOTES", ""),
    }


if __name__ == "__main__":
    raise SystemExit(main())
