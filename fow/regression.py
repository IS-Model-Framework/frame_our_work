"""Read-only LLOScope regression against a committed, isolated snapshot."""

import os
import subprocess
import tempfile
import zipfile
from pathlib import Path
from threading import Lock
from time import monotonic
from xml.etree import ElementTree

from .domain import RepositoryBinding, WorkContract, WorkStatus, canonical_json, digest_json
from .packed.workspace import branches, git
from .store import StoreError
from .workflow import handoff

PROFILE = "lloscope-offline-v1"
FRAMEWORK = "jax-compat-v1"
PROFILES = (PROFILE, FRAMEWORK)
CORE = ("tests/test_real_kernels.py", "tests/test_hlo_association.py", "tests/test_metrics.py")
SUITES = {
    "compat": (
        "tests/test_jax_printer.py",
        "tests/test_backend_plugins.py",
        "tests/test_hlo_association.py",
    ),
    "anchors": CORE,
    "extended": CORE
    + ("tests/test_scan.py", "tests/test_diff_rendering.py", "tests/test_passes.py"),
}


SUITES["acceptance"] = SUITES["extended"] + tuple(
    "tests/test_" + n + ".py"
    for n in [
        "phase2_cli",
        "phase2_diff",
        "phase2_evidence_edges",
        "phase2_policy",
        "pass_statistics",
        "dma_audit",
        "gap_evidence",
        "scan_ranking",
        "roofline",
    ]
)


def run(args, cwd, **kwargs):
    try:
        return subprocess.run(
            args,
            cwd=cwd,
            timeout=120,
            capture_output=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            **kwargs,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise StoreError("LLOScope 执行失败或超过 120 秒，请检查 Git 和项目 .venv。") from exc


class Regression:
    def __init__(self, store):
        self.store = store
        default_repo = Path.home() / "projects" / "lloscope"
        self.repo = Path(os.getenv("FOW_LLOSCOPE_REPO", str(default_repo))).resolve()
        self.python = (
            self.repo / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        )
        self.lock = Lock()

    def describe(self):
        revision = None
        if self.python.is_file() and (self.repo / "src/lloscope").is_dir():
            result = run(["git", "rev-parse", "--verify", "HEAD^{commit}"], self.repo)
            if not result.returncode:
                revision = result.stdout.decode().strip()
        return {
            "repo": str(self.repo),
            "revision": revision,
            "suites": SUITES,
            "branches": branches(self.repo) if revision else {},
        }

    def preview(self, w, spec, models):
        desc = self.describe()
        profile = spec["profile"]
        compat = profile == FRAMEWORK
        base = spec.get("baseBranch", "main" if compat else None)
        rev = desc["branches"].get(base) if base else desc["revision"]
        if spec.get("repo", str(self.repo)) != str(self.repo) or (
            spec.get("branch") and not compat
        ):
            raise StoreError("回归只读，使用注册的 LLOScope 仓库快照。")
        suite = spec.get("suite", "compat" if compat else "extended")
        if compat != (suite == "compat"):
            raise StoreError("模板与验收范围不匹配。")
        branch = spec.get("branch") or "fow/" + w["work_id"]
        if compat and (
            not base
            or not isinstance(branch, str)
            or branch.startswith(("-", "refs/"))
            or branch in desc["branches"]
            or git(self.repo, "check-ref-format", "--branch", branch) != branch
        ):
            raise StoreError("请选择基准分支和未使用的实验分支名。")
        if not rev or suite not in SUITES:
            raise StoreError("请检查 FOW_LLOSCOPE_REPO、项目 .venv 与回归范围。")
        if base:
            files = (
                run(["git", "ls-tree", "-r", "--name-only", rev, "--", "tests"], self.repo)
                .stdout.decode()
                .splitlines()
            )
            missing = set(SUITES[suite]) - set(files)
            if missing:
                raise StoreError("该分支缺少 " + ", ".join(sorted(missing)))
        binding = ("jax-" if compat else "llo-") + digest_json([w["team_id"], str(self.repo), rev])[
            :20
        ]
        self.store.register_repository(
            RepositoryBinding(binding, w["team_id"], "LLOScope", str(self.repo), rev, (), profile)
        )
        return WorkContract(
            1,
            w["work_id"],
            w["objective"],
            "allPassed",
            1,
            binding,
            rev,
            profile,
            (),
            SUITES[suite],
            {
                "suite": suite,
                **({"branch": branch} if compat else {}),
                **({"baseBranch": base, "repo": str(self.repo)} if base else {}),
                "tests": SUITES[suite],
                "reference": "JAX printer 布局、外部插件入口与 HLO 关联断言"
                if compat
                else "仓库内的 libtpu 0.0.30 / 0.0.48 样例和预期断言",
            },
            {"failed": 0, "errors": 0, "skipped": 0, "sameCases": True},
            {"maxTrials": 1, "models": models},
            {"allowApply": False, "archiveRequiresConfirmation": True},
        )

    def execute(self, contract):
        started = monotonic()
        with tempfile.TemporaryDirectory(prefix="fow-llo-") as tmp:
            folder = Path(tmp)
            archive = folder / "snapshot.zip"
            result = run(
                [
                    "git",
                    "archive",
                    "--format=zip",
                    "-o",
                    str(archive),
                    contract["base_revision"],
                    "src",
                    "tests",
                    "pyproject.toml",
                    "examples",
                ],
                self.repo,
            )
            if result.returncode:
                raise StoreError("无法读取合同固定的 Git 快照。")
            with zipfile.ZipFile(archive) as z:
                z.extractall(folder)
            report = folder / "report.xml"
            env = {
                k: v
                for k, v in os.environ.items()
                if k.upper()
                in {
                    "PATH",
                    "SYSTEMROOT",
                    "TEMP",
                    "TMP",
                    "HOME",
                    "USERPROFILE",
                    "LOCALAPPDATA",
                    "WINDIR",
                    "COMSPEC",
                    "SYSTEMDRIVE",
                    "APPDATA",
                    "PATHEXT",
                }
            }
            env.update(
                PYTHONPATH=str(folder / "src"), PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", PYTHONUTF8="1"
            )
            result = run(
                [
                    str(self.python),
                    "-m",
                    "pytest",
                    "-q",
                    "--junitxml",
                    str(report),
                    *contract["workload"]["tests"],
                ],
                folder,
                env=env,
            )
            if not report.is_file():
                raise StoreError(
                    "未生成测试报告。请在 LLOScope 的 .venv 安装开发依赖 pytest、PyYAML。"
                )
            cases = []
            for case in ElementTree.parse(report).iter("testcase"):
                problem = next((c for c in case if c.tag in ("failure", "error", "skipped")), None)
                cases.append(
                    dict(
                        name=case.get("classname", "") + "::" + case.get("name", ""),
                        state=problem.tag if problem is not None else "pass",
                        reason=problem.get("message", "")[:600] if problem is not None else "",
                    )
                )
            passed = sum(c["state"] == "pass" for c in cases)
            covered = {case["name"].split("::")[0].split(".")[-1] for case in cases}
            missing = [p for p in contract["workload"]["tests"] if Path(p).stem not in covered]
            return dict(
                missingModules=missing,
                cases=cases,
                total=len(cases),
                success=passed,
                exitCode=result.returncode,
                passed=not missing and result.returncode == 0 and 0 < passed == len(cases),
                elapsedMs=round(1000 * (monotonic() - started)),
                revision=contract["base_revision"],
                contractDigest=digest_json(contract),
            )

    def diagnose(self, w, providers):
        route = w["contract"]["budget"]["models"].get("diagnose")
        entry = next(
            (e for e in reversed(w["evidence"]) if e["kind"] in ("regression", "regression_check")),
            None,
        )
        if not route or not entry:
            raise StoreError("需要回归报告与已配置的分析模型。")
        result = entry["payload"]
        node = w["contract"]["budget"].get("node")
        facts = {
            "goal": w["objective"],
            "handoff": handoff(w, "diagnose"),
            "tests": w["contract"]["workload"]["tests"],
            "passCount": result["success"],
            "total": result["total"],
            "problems": [
                {k: c[k] for k in ("name", "state")}
                for c in result["cases"]
                if c["state"] != "pass"
            ][:20],
            "gatePassed": result["passed"],
            "skill": node["skill"]["text"] if node else None,
        }
        prompt = (
            "请用中文概括回归覆盖、遗漏和下一步检查建议（200字内）。只根据以下事实，不改变验收结论："
            + canonical_json(facts)
        )
        record = dict(
            round=2 if entry["kind"] == "regression_check" else 1,
            stage="diagnose",
            provider=route["label"],
            model=route["model"],
            input=prompt,
            sourceDigest=entry["digest"],
            usage={},
            status="failed",
        )
        start = monotonic()
        try:
            text, record["usage"] = providers.invoke(route, prompt)
            if not isinstance(text, str) or not text.strip():
                raise StoreError("分析模型没有返回内容。")
            record.update(output=text[:4000], status="ok")
        finally:
            record["elapsedMs"] = round((monotonic() - start) * 1000)
            self.store.add_evidence(w["work_id"], "model_call", record, trusted=False)
        return self.store.get_work(w["work_id"])

    def action(self, w, action, data, providers):
        if not self.lock.acquire(False):
            raise StoreError("另一项回归正在执行。")
        try:
            wid = w["work_id"]
            contract = w["contract"]
            if (
                w["version"] != data.get("version")
                or digest_json(contract) != w["contract_digest"]
                or self.store.get_repository(contract["repository_binding_id"])["root"]
                != str(self.repo)
            ):
                raise StoreError("任务或工作区已更新，请核对合同。")
            if action == "diagnose":
                return self.diagnose(w, providers)
            state = w["status"]
            if (
                action == "archive"
                and state == "waiting_approval"
                and data.get("confirmed") is True
            ):
                with self.store.write():
                    self.store.add_evidence(
                        wid,
                        "approval",
                        {"actor": w["created_by"], "digest": w["contract_digest"]},
                        trusted=False,
                    )
                    return self.store.update_work_status(
                        wid, WorkStatus.ARCHIVED, expected=[WorkStatus.WAITING_APPROVAL]
                    )
            if (state, action) not in [("contract_frozen", "run"), ("verifying", "verify")]:
                raise StoreError("请按合同顺序执行回归、复跑和归档。")
            if contract["execution_profile_id"] == FRAMEWORK and action == "run":
                root = (
                    Path(
                        os.getenv("FOW_RUN_ROOT", str(Path.home() / "FrameOurWork" / "runs"))
                    ).resolve()
                    / wid
                )
                tree = root / "source"
                branch = contract["workload"]["branch"]
                if not tree.exists():
                    root.mkdir(parents=True, exist_ok=True)
                    git(
                        self.repo,
                        "worktree",
                        "add",
                        "-b",
                        branch,
                        str(tree),
                        contract["base_revision"],
                    )
                if (
                    git(tree, "branch", "--show-current") != branch
                    or git(tree, "rev-parse", "HEAD") != contract["base_revision"]
                ):
                    raise StoreError("实验工作树与冻结提交不一致。")
            result = self.execute(contract)
            node = contract["budget"].get("node")
            if node:
                result["matchesNode"] = node["cases"] == sorted(x["name"] for x in result["cases"])
                result["passed"] &= result["matchesNode"]
            if action == "verify":
                initial = next(e["payload"] for e in w["evidence"] if e["kind"] == "regression")
                result["sameCases"] = sorted(c["name"] for c in initial["cases"]) == sorted(
                    c["name"] for c in result["cases"]
                )
                result["passed"] &= result["sameCases"]
            status = (
                (WorkStatus.VERIFYING if action == "run" else WorkStatus.WAITING_APPROVAL)
                if result["passed"]
                else WorkStatus.NO_WINNER
            )
            with self.store.write():
                self.store.add_evidence(
                    wid,
                    "regression" if action == "run" else "regression_check",
                    result,
                    trusted=False,
                )
                return self.store.update_work_status(wid, status, expected=[WorkStatus(state)])
        finally:
            self.lock.release()
