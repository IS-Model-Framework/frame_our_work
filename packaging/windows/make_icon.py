"""Generate browser and Windows icons from the canonical SVG asset.

Uses the installed Edge or Chrome headless renderer to preserve SVG fidelity.
"""

from __future__ import annotations

from io import BytesIO
import os
from pathlib import Path
import subprocess
import tempfile
import time

from PIL import Image

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "assets" / "icon.svg"
SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)


def browser() -> Path:
    configured = os.environ.get("FOW_ICON_BROWSER")
    candidates = (
        Path(configured) if configured else None,
        Path(os.environ.get("ProgramFiles(x86)", ""))
        / "Microsoft/Edge/Application/msedge.exe",
        Path(os.environ.get("ProgramFiles", "")) / "Microsoft/Edge/Application/msedge.exe",
        Path(os.environ.get("ProgramFiles", "")) / "Google/Chrome/Application/chrome.exe",
    )
    for candidate in candidates:
        if candidate and candidate.exists():
            return candidate
    raise FileNotFoundError(
        "A Chromium browser is required to rasterize assets/icon.svg; "
        "set FOW_ICON_BROWSER to its executable path."
    )


def render(size: int) -> Image.Image:
    with tempfile.TemporaryDirectory(prefix="fow-icon-", ignore_cleanup_errors=True) as temp_dir:
        temp = Path(temp_dir)
        png = temp / "icon.png"
        page = temp / "icon.html"
        page.write_text(
            "<!doctype html><style>html,body{margin:0;width:256px;height:256px;"
            "background:transparent;"
            "overflow:hidden}img{display:block;width:256px;height:256px}"
            f"</style><img src=\"{SOURCE.as_uri()}\">",
            encoding="utf-8",
        )
        process = subprocess.Popen(
            [
                str(browser()),
                "--headless=new",
                "--disable-gpu",
                "--disable-extensions",
                "--hide-scrollbars",
                "--no-first-run",
                "--default-background-color=00000000",
                f"--user-data-dir={temp / 'profile'}",
                "--window-size=256,256",
                f"--screenshot={png}",
                page.as_uri(),
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        deadline = time.monotonic() + 30
        while not png.exists():
            if process.poll() is not None:
                raise RuntimeError("The browser failed to rasterize assets/icon.svg")
            if time.monotonic() >= deadline:
                process.kill()
                raise TimeoutError("Timed out rasterizing assets/icon.svg")
            time.sleep(0.1)
        subprocess.run(
            ["taskkill", "/PID", str(process.pid), "/T", "/F"],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return Image.open(png).convert("RGBA").resize(
            (size, size), Image.Resampling.LANCZOS
        )


def main() -> None:
    targets = (ROOT / "assets", ROOT / "fow" / "web")
    source = SOURCE.read_bytes()
    for target in targets:
        (target / "icon.svg").write_bytes(source)

    master = render(max(SIZES))
    ico = targets[0] / "fow.ico"
    master.save(ico, format="ICO", sizes=[(size, size) for size in SIZES])
    (targets[1] / "fow.ico").write_bytes(ico.read_bytes())


if __name__ == "__main__":
    main()
