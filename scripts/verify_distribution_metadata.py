"""Verify wheel metadata and installed version against the checkout source."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import zipfile
from email.parser import Parser
from importlib import import_module
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

CHECKOUT_APP_VERSION = import_module("fow.version").APP_VERSION


def wheel_metadata_version(wheel: Path) -> str:
    with zipfile.ZipFile(wheel) as archive:
        metadata_names = [
            name for name in archive.namelist() if name.endswith(".dist-info/METADATA")
        ]
        if len(metadata_names) != 1:
            raise AssertionError(f"expected one wheel METADATA file, found {metadata_names}")
        metadata = Parser().parsestr(archive.read(metadata_names[0]).decode("utf-8"))
    version = metadata.get("Version")
    if not version:
        raise AssertionError(f"wheel METADATA has no Version: {metadata_names[0]}")
    return version


def run_probe(venv_python: Path, probe_dir: Path, expected: str) -> dict[str, str]:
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
                "assert metadata_version == APP_VERSION == sys.argv[1], "
                "(metadata_version, APP_VERSION, sys.argv[1]); "
                "print(json.dumps({'metadata_version': metadata_version, "
                "'installed_app_version': APP_VERSION, 'fow_file': str(module_path), "
                "'site_packages': str(site_packages)}, sort_keys=True))"
            ),
            expected,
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
            f"isolated wheel probe failed (exit {probe.returncode})\n"
            f"{probe.stdout}{probe.stderr}"
        )
    return json.loads(probe.stdout)


def verify_wheel(wheel: Path) -> dict[str, str]:
    if wheel.suffix != ".whl":
        raise SystemExit(f"wheel not found: {wheel}")
    wheel = wheel.resolve()
    wheel_metadata = wheel_metadata_version(wheel)
    if wheel_metadata != CHECKOUT_APP_VERSION:
        raise AssertionError(
            f"wheel METADATA Version {wheel_metadata!r} != checkout APP_VERSION "
            f"{CHECKOUT_APP_VERSION!r}"
        )

    with tempfile.TemporaryDirectory(prefix="fow-wheel-install-") as work:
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
            [
                str(venv_python),
                "-m",
                "pip",
                "install",
                "--no-deps",
                "--no-index",
                "--no-build-isolation",
                str(wheel),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if install.returncode:
            raise RuntimeError(
                f"wheel install failed (exit {install.returncode})\n"
                f"{install.stdout}{install.stderr}"
            )
        installed = run_probe(venv_python, probe_dir, CHECKOUT_APP_VERSION)

    return {
        "wheel": str(wheel),
        "wheel_metadata_version": wheel_metadata,
        "checkout_app_version": CHECKOUT_APP_VERSION,
        **installed,
    }


def main() -> int:
    if len(sys.argv) != 2:
        raise SystemExit(f"usage: {Path(sys.argv[0]).name} WHEEL")
    print(json.dumps(verify_wheel(Path(sys.argv[1])), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
