"""Install an sdist in a fresh venv and verify installed version metadata."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path


def main() -> int:
    if len(sys.argv) != 2:
        raise SystemExit(f"usage: {Path(sys.argv[0]).name} SDIST")
    sdist = Path(sys.argv[1]).resolve()
    if not sdist.is_file() or sdist.suffixes[-2:] != [".tar", ".gz"]:
        raise SystemExit(f"sdist not found: {sdist}")

    with tempfile.TemporaryDirectory(prefix="fow-sdist-install-") as work:
        work_dir = Path(work)
        venv_dir = work_dir / "venv"
        probe_dir = work_dir / "outside-source"
        probe_dir.mkdir()

        create = subprocess.run(
            [sys.executable, "-m", "venv", str(venv_dir)],
            capture_output=True,
            text=True,
            check=False,
        )
        if create.returncode:
            raise RuntimeError(
                f"venv creation failed (exit {create.returncode})\n"
                f"{create.stdout}{create.stderr}"
            )

        venv_python = venv_dir / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        install = subprocess.run(
            [str(venv_python), "-m", "pip", "install", "--no-deps", str(sdist)],
            capture_output=True,
            text=True,
            check=False,
        )
        if install.returncode:
            raise RuntimeError(
                f"sdist install failed (exit {install.returncode})\n"
                f"{install.stdout}{install.stderr}"
            )

        probe = subprocess.run(
            [
                str(venv_python),
                "-c",
                (
                    "from importlib.metadata import version; "
                    "from fow.version import APP_VERSION; "
                    "import fow; "
                    "actual = version('frame-our-work'); "
                    "assert actual == APP_VERSION, (actual, APP_VERSION); "
                    "print(f'metadata={actual} app_version={APP_VERSION} module={fow.__file__}')"
                ),
            ],
            cwd=probe_dir,
            env={key: value for key, value in os.environ.items() if key != "PYTHONPATH"},
            capture_output=True,
            text=True,
            check=False,
        )
        if probe.returncode:
            raise RuntimeError(
                f"installed metadata probe failed (exit {probe.returncode})\n"
                f"{probe.stdout}{probe.stderr}"
            )
        print(probe.stdout.strip())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
