"""White-zone, local-only ProtonSamples v1. No user-supplied commands or targets."""

import json
import os
import shutil
import subprocess
from pathlib import Path
from time import monotonic

from .domain import WorkContract, canonical_json, digest_json, utc_now
from .orchestration import TemplateGraph, snapshot
from .runtime import FowRuntime
from .store import StoreError

PROFILE = "proton-samples-cpu-v1"
NAME = "ProtoSamples的TPU验证"
SHA = "23779ea3274be09decdeafda2e57c54c61e77520"
CASE_DIGEST = "2e2eca438b2a480ba820e61d28adfcb843fa3b71343edd7136696117b1d84d2c"
LINKS = {
    "PallasKernels": "9979d4949ebc673fd7e81555e4af2ebfd1619d20",
    "ProtonFramework": "3560f71e242547186ffa6a43c714692a0e5da4cd",
    "llm-config": "5b834fbcebca102ecf708b67a535a6604da6092a",
}


def graph():
    nodes = [("protonCPU", "执行 CPU 用例"), ("protonCheck", "核验全量结果")]
    frozen = TemplateGraph.from_graph(
        dict(
            bots=[
                dict(id=k, botId=k, version=1, dependsOn=["protonCPU"] if i else [])
                for i, (k, _) in enumerate(nodes)
            ],
            botDefinitions=[
                dict(botId=k, version=1, name=name, executionMode="code_only", codeEntrypoint=k)
                for k, name in nodes
            ],
            maxCalls=2,
        )
    ).freeze()
    return dict(frozen, version=1, name=NAME, stages=[dict(id=k, name=name) for k, name in nodes])


def local_home(store):
    value = os.getenv("FOW_PROTON_HOME")
    if value and store.path != ":memory:" and Path(value).is_absolute():
        home = Path(value).resolve()
        if Path(store.path).resolve() == home / "run.db":
            return home
    return None


def environment(home):
    tmp = home / "scratch"
    tmp.mkdir(exist_ok=True)
    env = {
        key: os.environ[key]
        for key in ("SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT")
        if key in os.environ
    }
    git = Path(shutil.which("git") or "git").resolve()
    git_dir = git.parent
    if git_dir.name == "bin" and git_dir.parent.name == "mingw64":
        git_dir = git_dir.parents[1] / "cmd"
    scripts = home / "env" / ("Scripts" if os.name == "nt" else "bin")
    path = [scripts, git_dir]
    if os.name == "nt":
        path.append(Path(env["SYSTEMROOT"]) / "System32")
    return dict(
        env,
        PATH=os.pathsep.join(map(str, path)),
        HOME=str(tmp),
        USERPROFILE=str(tmp),
        USERNAME="fow-cpu",  # getpass.getuser() otherwise falls back to Unix pwd on Windows.
        USER="fow-cpu",
        TEMP=str(tmp),
        TMP=str(tmp),
        TMPDIR=str(tmp),
        JAX_PLATFORMS="cpu",
        CUDA_VISIBLE_DEVICES="",
        HF_HUB_OFFLINE="1",
        HF_HUB_DISABLE_TELEMETRY="1",
        PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
        PIP_NO_INDEX="1",
        PIP_DISABLE_PIP_VERSION_CHECK="1",
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_ALLOW_PROTOCOL="file",
        PYTHONUTF8="1",
        XLA_FLAGS=" ".join(
            flag
            for flag in ("--xla_force_host_platform_device_count=4", os.environ.get("XLA_FLAGS", ""))
            if flag
        ),
    )


def verify_source(home):
    source = home / "source"
    for path, sha in [(source, SHA), *((source / "third_party" / k, v) for k, v in LINKS.items())]:

        def git(*args):
            return subprocess.check_output(
                ["git", "-C", str(path), *args], env=environment(home), text=True, timeout=30
            ).strip()

        if git("rev-parse", "HEAD") != sha or git("status", "--porcelain", "--untracked-files=all"):
            raise StoreError(f"源码不匹配或有改动：{path.name}")


def invoke(home, folder, mode):
    python = home / "env" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    command = [
        python,
        "-I",
        "-B",
        "-X",
        "utf8",
        Path(__file__).with_name("proton_pytest.py"),
        folder,
        mode,
    ]
    with (folder / (mode + ".log")).open("xb") as log:
        return subprocess.run(
            command,
            cwd=home / "source",
            env=environment(home),
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            timeout=7200,
        ).returncode


def discover(home):
    verify_source(home)
    if invoke(home, home, "discover"):
        raise StoreError("pytest 收集不完整，见 discover.log")
    return manifest(home)


def manifest(home):
    try:
        cases = json.loads((home / "discovery.json").read_text(encoding="utf-8"))
    except (ValueError, OSError) as exc:
        raise StoreError("缺少本机完整发现清单。") from exc
    if digest_json(cases) != CASE_DIGEST:
        raise StoreError("发现清单与固定版本不一致。")
    return dict(
        repository="ProtonSamples",
        ref="origin/main",
        sha=SHA,
        gitlinks=LINKS,
        hardware="CPU",
        kernel="pytest",
        total=len(cases),
        caseDigest=CASE_DIGEST,
        discovery="pytest --collect-only",
        selection="not tpu",
        cases=cases,
    )


def preview(store, work, data):
    home = local_home(store)
    if (
        not home
        or set(data) != {"profile", "title", "objective", "maxTrials"}
        or data["maxTrials"] != 1
    ):
        raise StoreError("仅支持隔离本机数据库、固定 CPU 全量验证，禁止覆写参数。")
    if any(
        is_work(w) and w["work_id"] != work["work_id"] for w in store.list_works(work["team_id"])
    ):
        raise StoreError("隔离数据库已有 CPU 验证任务，请打开原记录。")
    workload = manifest(home)
    runtime = FowRuntime(store, CPU(home))
    runtime.register_repository(
        binding_id=PROFILE,
        team_id=work["team_id"],
        name="ProtonSamples",
        root=str(home / "source"),
        revision=SHA,
        allowed_paths=["tests"],
    )
    return WorkContract(
        2,
        work["work_id"],
        work["objective"],
        "allCpuCasesPass",
        1.0,
        PROFILE,
        SHA,
        PROFILE,
        ("tests",),
        ("third_party",),
        workload,
        {"hardware": "CPU", "caseDigest": CASE_DIGEST},
        {"maxTrials": 1, "maxParallelTrials": 1, "graph": graph()},
        {"allowApply": False},
    )


def results(folder, cases):
    pending = {case["id"] for case in cases if not case["tpu"]}
    records = {}
    path = folder / "cases.jsonl"
    invalid = False
    if path.exists():
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                try:
                    row = json.loads(line)
                    if row["id"] not in pending or row["status"] not in (
                        "passed",
                        "failed",
                        "skipped",
                        "blocked",
                    ):
                        invalid = True
                        continue
                    pending.remove(row["id"])
                    records[row["id"]] = row
                except (ValueError, TypeError, KeyError):
                    invalid = True
    rows = []
    for i, case in enumerate(cases, 1):
        row = records.get(case["id"]) or dict(
            id=case["id"],
            status="skipped" if case["tpu"] else "blocked",
            executionMs=None,
            compileMs=None,
            compileCount=0,
            log="pytest.mark.tpu · CPU 范围外，未执行"
            if case["tpu"]
            else "无完整 pytest 报告，见 cpu.log",
        )
        row["artifact"] = f"case-{i:04}.json"
        (folder / row["artifact"]).write_text(canonical_json(row), encoding="utf-8")
        rows.append(row)
    return rows, invalid


class CPU:
    profile_id = PROFILE

    def __init__(self, home):
        self.home = home

    def execute(self, context, progress):
        run_id = context["runId"]
        folder = self.home / run_id
        folder.mkdir()  # Exclusive, including after a crash or transaction rollback.
        manifest_data = context["workload"]
        (folder / "manifest.json").write_text(canonical_json(manifest_data), encoding="utf-8")
        progress(
            "code.log", dict(runId=run_id, sha=SHA, total=manifest_data["total"], backend="cpu")
        )
        start = monotonic()
        error = None
        code = None
        try:
            code = invoke(self.home, folder, "cpu")
        except (OSError, subprocess.SubprocessError) as exc:
            error = str(exc)
        elapsed = (monotonic() - start) * 1000
        rows, invalid = results(folder, manifest_data["cases"])
        counts = {
            k: sum(r["status"] == k for r in rows)
            for k in ("passed", "failed", "skipped", "blocked")
        }
        summary = dict(
            runId=run_id,
            sha=SHA,
            counts=counts,
            total=len(rows),
            exitCode=code,
            elapsedMs=elapsed,
            error=error,
            invalidReport=invalid,
            finishedAt=utc_now(),
            executionSource="pytest call duration",
            compileSource="JAX backend_compile_duration",
        )
        (folder / "summary.json").write_text(canonical_json(summary), encoding="utf-8")
        (folder / "results.json").write_text(canonical_json(rows), encoding="utf-8")
        artifacts = [
            dict(artifactId=name, relativePath=name)
            for name in ("manifest.json", "results.json", "summary.json", "cpu.log")
            if (folder / name).is_file()
        ]
        return dict(
            output=dict(
                summary=summary, cases=[{k: v for k, v in r.items() if k != "log"} for r in rows]
            ),
            metrics=dict(counts, e2e_time_ms=elapsed),
            artifacts=artifacts,
        )

    @staticmethod
    def judge(context, progress):
        summary = context["upstream"]["protonCPU"]["output"]["summary"]
        counts = summary["counts"]
        passed = (
            summary["exitCode"] == 0
            and not summary["invalidReport"]
            and not counts["failed"]
            and not counts["blocked"]
            and counts["passed"] == sum(not c["tpu"] for c in context["workload"]["cases"])
        )
        progress("code.progress", dict(verdict="passed" if passed else "failed", **counts))
        return dict(ok=passed, output=dict(passed=passed))


def start(store, executor, work, data):
    home = local_home(store)
    if not home or data != {"version": work["version"]} or work["status"] != "contract_frozen":
        raise StoreError("仅允许从已冻结的本机 CPU 合同启动一次。")
    if (
        work["contract"]["workload"] != manifest(home)
        or work["contract"]["budget"]["graph"] != graph()
    ):
        raise StoreError("合同与 CPU 模板不符。")
    try:
        verify_source(home)
    except (OSError, subprocess.SubprocessError) as exc:
        raise StoreError("无法核实已锁定的本机源码。") from exc
    harness = CPU(home)
    runtime = FowRuntime(
        store, harness, code_handlers={"protonCPU": harness.execute, "protonCheck": harness.judge}
    )
    return executor.start(runtime, work["work_id"], work["version"], None)


def is_work(work):
    spec = work.get("contract") or work.get("draft", {}).get("preview") or {}
    return spec.get("execution_profile_id") == PROFILE


def run_record(work):
    state = snapshot(work)
    if not state:
        raise StoreError("CPU Run 尚未启动。")
    return dict(
        runId=state["runId"],
        workId=work["work_id"],
        status=state["status"],
        executionMode="code_only",
        profile=PROFILE,
        sha=work["base_revision"],
        metrics=(output(work) or {}).get("summary", {}),
        result=output(work),
    )


def artifacts(work):
    data = output(work)
    if not data:
        return []
    names = [a["artifactId"] for a in snapshot(work)["calls"][0]["result"]["artifacts"]]
    names.extend(r["artifact"] for r in data["cases"])
    return [
        dict(
            artifact_id=name,
            name=name,
            type="log" if name.endswith(".log") else "json",
            bot_id="protonCPU",
            bot_version=1,
            previewable=True,
            created_at=work["updated_at"],
        )
        for name in names
    ]


def artifact_detail(store, work, artifact_id):
    home = local_home(store)
    meta = next((a for a in artifacts(work) if a["artifact_id"] == artifact_id), None)
    if meta and home:
        folder = home / work["work_id"]
        path = (folder / artifact_id).resolve()
        if folder.parent == home and path.parent == folder and path.is_file():
            return 200, dict(
                runId=work["work_id"],
                artifact=meta,
                content=path.read_text(encoding="utf-8", errors="replace"),
                contentType="application/json" if meta["type"] == "json" else "text/plain",
            )
    return 404, {"error": "artifact not found"}


def output(work):
    state = snapshot(work)
    return (state["calls"][0].get("result") or {}).get("output") if state else None
