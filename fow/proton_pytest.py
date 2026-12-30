"""Isolated pytest child. Run only via the pinned local ProtonSamples profile."""

import json
import os
import shlex
import sys
from pathlib import Path


def offline(event, args):
    if event in {"socket.connect", "socket.sendto", "socket.getaddrinfo", "os.system"}:
        raise PermissionError("CPU validation is offline")
    if event == "subprocess.Popen":
        executable, command = args[:2]
        # Windows audits a serialized command with executable=None by default.
        # Match only the approved first token, never run the string through a shell.
        if isinstance(command, str):
            tokens = shlex.shlex(command, posix=False)
            tokens.whitespace_split = True
            tokens.commenters = ""
            first = tokens.get_token().strip('"')
        else:
            first = str(command[0])
        if (executable is not None and str(executable) != first) or first not in (
            sys.executable,
            "git",
            "git.exe",
        ):
            raise PermissionError(f"Not an approved local test tool: {first}")


class Recorder:
    def __init__(self, folder, expected):
        self.folder = folder
        self.expected = expected
        self.current = None
        self.compiles = []
        self.records = []
        self.skipped_modules = []
        self.deselected = []

    def pytest_deselected(self, items):
        self.deselected.extend(i.nodeid for i in items)

    def pytest_collectreport(self, report):
        if report.skipped:
            self.skipped_modules.append(report.nodeid)

    def pytest_collection_finish(self, session):
        import pytest

        if session.testsfailed or self.skipped_modules:
            pytest.exit(f"Incomplete collection: {self.skipped_modules}", returncode=4)
        cases = [
            dict(id=i.nodeid, tpu=i.get_closest_marker("tpu") is not None) for i in session.items
        ]
        if self.expected is None:
            (self.folder / "discovery.json").write_text(json.dumps(cases), encoding="utf-8")
            return
        cpu = [c for c in self.expected if not c["tpu"]]
        excluded = [c["id"] for c in self.expected if c["tpu"]]
        if cases != cpu or self.deselected != excluded:
            pytest.exit("Collection differs from frozen manifest", returncode=4)

    def duration(self, event, seconds, **kwargs):
        if self.current and event == "/jax/core/compile/backend_compile_duration":
            self.compiles.append(seconds * 1000)

    def pytest_runtest_logstart(self, nodeid, location):
        self.current = nodeid
        self.compiles = []
        self.records = []

    def pytest_runtest_logreport(self, report):
        self.records.append(report)

    def pytest_runtest_logfinish(self, nodeid, location):
        self.current = None
        phases = {r.when: r for r in self.records}
        call = phases.get("call")
        if any(r.failed for r in self.records):
            status = "failed"
        elif any(r.skipped for r in self.records):
            status = "skipped"
        elif call and call.passed and set(phases) == {"setup", "call", "teardown"}:
            status = "passed"
        else:
            status = "blocked"
        lines = [nodeid, status]
        for r in self.records:
            lines.append(f"{r.when}: {r.outcome} ({r.duration:.6f} s)")
            if r.longrepr:
                lines.append(str(r.longrepr))
            for heading, body in r.sections:
                if heading.endswith(" " + r.when):
                    lines.extend([heading, body])
        row = dict(
            id=nodeid,
            status=status,
            executionMs=call.duration * 1000 if call else None,
            compileMs=sum(self.compiles) if self.compiles else None,
            compileCount=len(self.compiles),
            log="\n".join(lines),
        )
        with (self.folder / "cases.jsonl").open("a", encoding="utf-8") as stream:
            print(json.dumps(row, ensure_ascii=True), file=stream)


def main():
    if os.environ.get("JAX_PLATFORMS") != "cpu" or os.environ.get("CUDA_VISIBLE_DEVICES") != "":
        raise RuntimeError("Missing CPU isolation")
    sys.addaudithook(offline)
    import jax
    import pytest
    import torch

    if (
        jax.__version__ != "0.8.1"
        or {d.platform for d in jax.devices()} != {"cpu"}
        or torch.version.cuda
    ):
        raise RuntimeError("Expected only CPU devices")
    folder = Path(sys.argv[1])
    args = ["-p", "pytest_cov.plugin", "--no-cov", "-p", "no:cacheprovider", "-q", "-rs"]
    expected = None
    if sys.argv[2] == "discover":
        args.append("--collect-only")
    elif sys.argv[2] == "cpu":
        args.extend(["-m", "not tpu"])
        expected = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))["cases"]
    else:
        raise RuntimeError("Unknown invocation")
    recorder = Recorder(folder, expected)
    jax.monitoring.register_event_duration_secs_listener(recorder.duration)
    return pytest.main(args, plugins=[recorder])


if __name__ == "__main__":
    sys.exit(main())
