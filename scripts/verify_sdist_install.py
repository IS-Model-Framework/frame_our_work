"""Install an sdist in a fresh venv and verify installed version metadata."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from importlib import import_module
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

CHECKOUT_APP_VERSION = import_module("fow.version").APP_VERSION


def run_probe(venv_python: Path, probe_dir: Path) -> dict[str, str]:
    probe = subprocess.run(
        [
            str(venv_python),
            "-I",
            "-c",
            (
                "import json, sys, sysconfig; "
                "from importlib.metadata import version; "
                "from pathlib import Path; "
                "import fow; "
                "from fow.version import APP_VERSION; "
                "metadata_version = version('frame-our-work'); "
                "module_path = Path(fow.__file__).resolve(); "
                "site_packages = Path(sysconfig.get_paths()['purelib']).resolve(); "
                "assert module_path.is_relative_to(site_packages), (module_path, site_packages); "
                "assert not module_path.is_relative_to(Path(sys.argv[1])), module_path; "
                "assert metadata_version == APP_VERSION == sys.argv[2], "
                "(metadata_version, APP_VERSION, sys.argv[2]); "
                "print(json.dumps({'metadata_version': metadata_version, "
                "'installed_app_version': APP_VERSION, 'fow_file': str(module_path), "
                "'site_packages': str(site_packages)}, sort_keys=True))"
            ),
            str(ROOT),
            CHECKOUT_APP_VERSION,
        ],
        cwd=probe_dir,
        env={
            key: value
            for key, value in os.environ.items()
            if key not in {"PYTHONPATH", "PYTHONHOME"}
        },
        capture_output=True,
        text=True,
        check=False,
    )
    if probe.returncode:
        raise RuntimeError(
            f"isolated sdist probe failed (exit {probe.returncode})\n"
            f"{probe.stdout}{probe.stderr}"
        )
    return json.loads(probe.stdout)


def verify_sdist(sdist: Path) -> dict[str, str]:
    if sdist.suffixes[-2:] != [".tar", ".gz"]:
        raise SystemExit(f"sdist not found: {sdist}")
    sdist = sdist.resolve()
    if not sdist.is_file():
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
        installed = run_probe(venv_python, probe_dir)

    return {
        "sdist": str(sdist),
        "checkout_app_version": CHECKOUT_APP_VERSION,
        **installed,
    }


def main() -> int:
    if len(sys.argv) != 2:
        raise SystemExit(f"usage: {Path(sys.argv[0]).name} SDIST")
    print(json.dumps(verify_sdist(Path(sys.argv[1])), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
