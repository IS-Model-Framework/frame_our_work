"""Verify built distributions expose the canonical application version."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from importlib import import_module
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

APP_VERSION = import_module("fow.version").APP_VERSION


def verify_artifact(artifact: Path) -> str:
    with tempfile.TemporaryDirectory(prefix="fow-metadata-") as target:
        install = subprocess.run(
            [
                sys.executable,
                "-m",
                "pip",
                "install",
                "--no-deps",
                "--no-index",
                "--no-build-isolation",
                "--target",
                target,
                str(artifact.resolve()),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if install.returncode:
            raise RuntimeError(
                f"pip install failed for {artifact.name} (exit {install.returncode})\n"
                f"{install.stdout}{install.stderr}"
            )

        probe_env = {**os.environ, "PYTHONPATH": target}
        probe = subprocess.run(
            [
                sys.executable,
                "-c",
                "from importlib.metadata import version; print(version('frame-our-work'))",
            ],
            capture_output=True,
            text=True,
            env=probe_env,
            check=False,
        )
        if probe.returncode:
            raise RuntimeError(
                f"importlib.metadata.version failed for {artifact.name} "
                f"(exit {probe.returncode})\n{probe.stdout}{probe.stderr}"
            )
        actual = probe.stdout.strip()
        if actual != APP_VERSION:
            raise AssertionError(
                f"{artifact.name}: metadata {actual!r} != APP_VERSION {APP_VERSION!r}"
            )
        return actual


def main() -> int:
    if len(sys.argv) != 2:
        raise SystemExit(f"usage: {Path(sys.argv[0]).name} DIST_DIR")
    dist_dir = Path(sys.argv[1]).resolve()
    artifacts = sorted((*dist_dir.glob("*.whl"), *dist_dir.glob("*.tar.gz")))
    if not artifacts:
        raise SystemExit(f"no wheel or sdist found in {dist_dir}")
    for artifact in artifacts:
        print(f"{artifact.name}: metadata={verify_artifact(artifact)} expected={APP_VERSION}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
