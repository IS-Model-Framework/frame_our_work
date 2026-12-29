from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
VERSION = "0.11.0-local-20261229-a878ba05"
DIST = ROOT / "packaging" / "dist" / "windows" / VERSION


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
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
