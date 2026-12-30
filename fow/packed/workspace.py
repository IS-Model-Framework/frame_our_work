"""Only the frozen Git tree and explicit numeric overrides enter a SkyPilot job."""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path
from tempfile import NamedTemporaryFile

from ..store import StoreError
from .metrics import ROOT, ensure, request_bytes, sha

CONFIG = "pallas_kernels/configs/flex_attention.yaml"
REVISION = "9779d7de0cafdf773078479beb46c9e6aba8f179"
HISTORY = "dump/round13-predicated-dispatch-compare-9779d7de/results"
FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def git(root, *args):
    try:
        return (
            subprocess.run(
                ["git", "-C", str(root), *args],
                check=True,
                capture_output=True,
                timeout=45,
                creationflags=FLAGS,
            )
            .stdout.decode("utf8")
            .strip()
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise StoreError("Git 操作失败，请检查 PallasKernels、perf/flex 和工作树权限。") from exc


def linux(path):
    if os.name != "nt":
        return str(path)
    return "/mnt/" + path.drive[0].lower() + path.as_posix()[2:]


def sky(command, folder=None, name="", job=0):
    python = os.environ.get("FOW_SKY_PYTHON") or "python3"
    args = (
        ["wsl.exe", "-d", os.getenv("FOW_WSL_DISTRO", "Ubuntu-22.04"), "--"]
        if os.name == "nt"
        else []
    )
    from .bridge import user_handle

    # WSL often uses a different Unix account. Pass the Windows operator's handle explicitly.
    if os.name == "nt":
        args.extend(["env", "FOW_USER_HANDLE=" + user_handle()])
    args.extend(
        [python, "-I", "-", command, linux(folder) if folder else "-", name or "-", str(job)]
    )
    try:
        p = subprocess.run(
            args,
            input=(ROOT / "bridge.py").read_bytes(),
            capture_output=True,
            timeout=270 if command == "observe" else 185 if command == "launch" else 25,
            creationflags=FLAGS,
        )
        result = json.loads(p.stdout.splitlines()[-1])
    except (OSError, subprocess.SubprocessError, ValueError, IndexError) as exc:
        raise StoreError("SkyPilot 未返回有效状态，请检查 WSL 与 FOW_SKY_PYTHON。") from exc
    if "error" in result:
        raise StoreError("SkyPilot shared-v6e 访问失败：" + result["error"])
    return result


def branches(repo):
    return dict(
        line.split(" ", 1)
        for line in git(
            repo, "for-each-ref", "--format=%(refname:short) %(objectname)", "refs/heads/"
        ).splitlines()
    )


def lower(folder, heads):
    args = (
        ["wsl.exe", "-d", os.getenv("FOW_WSL_DISTRO", "Ubuntu-22.04"), "--exec"]
        if os.name == "nt"
        else []
    )
    python = os.getenv("FOW_LOWER_PYTHON")
    interpreter = (
        [python]
        if python
        else [
            "bash",
            "-c",
            'py="$HOME/.venvs/flex-cycles-f9ee0be/bin/python"; if [ ! -x "$py" ]; then py=python3; fi; exec "$py" "$@"',
            "fow-lower",
        ]
    )
    try:
        p = subprocess.run(
            [*args, *interpreter, "-I", "-", linux(folder / "payload"), *map(str, heads)],
            input=(ROOT / "lower.py").read_bytes(),
            capture_output=True,
            timeout=180,
            creationflags=FLAGS,
            check=True,
        )
        rows = [json.loads(line) for line in p.stdout.splitlines() if line.startswith(b"{")]
        ensure(
            [(r["heads"], r["lse"]) for r in rows]
            == [(n, lse) for n in heads for lse in (False, True)],
            "离线报告不完整",
        )
        return rows
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        raise StoreError("离线 lowering 失败，请检查 FOW_LOWER_PYTHON 与 JAX 0.11.2。") from exc


class Workspace:
    def __init__(self):
        default = Path.home() / "projects"
        self.repo = Path(os.getenv("FOW_PALLAS_REPO", str(default / "PallasKernels"))).resolve()
        self.docs = Path(
            os.getenv("FOW_FLEX_DOCS", str(default / "flex-attention-tuning"))
        ).resolve()
        self.home = Path(
            os.getenv("FOW_RUN_ROOT", str(Path.home() / "FrameOurWork" / "runs"))
        ).resolve()

    def describe(self):
        try:
            revision = git(self.repo, "rev-parse", "--verify", REVISION + "^{commit}")
        except StoreError:
            revision = None
        try:
            local_branches = branches(self.repo)
        except StoreError:
            local_branches = {}
        return {
            "repo": str(self.repo),
            "revision": revision,
            "supported": revision == REVISION,
            "branches": local_branches,
            "history": (self.docs / HISTORY / "control-results.json").is_file(),
        }

    def checkout(self, work):
        root = self.home / work["work_id"]
        tree = root / "source"
        branch = work["contract"]["workload"]["branch"]
        ensure(work["base_revision"] == REVISION, "基线版本不受支持")
        if not tree.exists():
            root.mkdir(parents=True, exist_ok=True)
            git(self.repo, "worktree", "add", "-b", branch, str(tree), REVISION)
        ensure(
            git(tree, "branch", "--show-current") == branch
            and git(tree, "rev-parse", "HEAD") == REVISION
            and Path(git(tree, "rev-parse", "--show-toplevel")).resolve() == tree
            and tree.resolve() == tree
            and tree != self.repo
            and Path(git(tree, "rev-parse", "--path-format=absolute", "--git-common-dir")).resolve()
            == Path(
                git(self.repo, "rev-parse", "--path-format=absolute", "--git-common-dir")
            ).resolve(),
            "隔离分支或提交已改变",
        )
        return tree

    def prepare(self, w, request, name):
        tree = self.checkout(w)
        folder = tree.parent / name
        payload = folder / "payload"
        payload.mkdir(parents=True, exist_ok=False)
        # Package from Git objects, not the user's checkout or untracked files.
        git(
            tree,
            "archive",
            "--format=zip",
            "--output=" + str(payload / "source.zip"),
            REVISION,
            "--",
            "pallas_kernels",
            "jax_ops",
            "benchmarks",
            "tools",
        )
        for src, dst in [
            ("runner.py", "runner.py"),
            ("trace.py", "trace_reader.py"),
            ("run.sh", "run.sh"),
            ("packed16.json", "segments.json"),
        ]:
            (payload / dst).write_bytes((ROOT / src).read_bytes().replace(b"\r\n", b"\n"))
        (payload / "request.json").write_bytes(request_bytes(request))
        files = "".join(f"{sha(f.read_bytes())}  {f.name}\n" for f in sorted(payload.iterdir()))
        (payload / "TRANSPORT.sha256").write_bytes(files.encode())
        bundle = os.getenv("FOW_FLEX_BUNDLE", "")
        if not bundle:
            original = self.docs / "dump/round13-predicated-dispatch-compare-9779d7de/shared.yaml"
            if original.is_file():
                m = re.search(r"export FLEX_ENV_BUNDLE=([^\s]+)", original.read_text("utf8"))
                if m:
                    bundle = m[1]
        if ".." in Path(bundle).parts or not re.fullmatch(r"/models/[\w./-]+\.tar", bundle):
            raise StoreError("请设置 FOW_FLEX_BUNDLE 为已部署的 JAX 0.11.2 环境包路径。")
        config = f'''name: {name}
num_nodes: 1
resources:
  accelerators: tpu-v6e-1
  use_spot: false
workdir: {json.dumps(linux(payload))}
run: |
  set -euo pipefail
  echo "{sha(files.encode())}  TRANSPORT.sha256" | sha256sum --strict -c -
  export FLEX_ENV_BUNDLE={bundle}
  out=$(realpath "${{TPU_OUTPUT_DIR:?missing output directory}}")
  bash ./run.sh "$PWD" "$out" measure 2>&1 | tee "$out/run.log"
'''
        (folder / "shared.yaml").write_bytes(config.encode())
        return {
            "folder": str(folder),
            "branch": w["contract"]["workload"]["branch"],
            "tree": str(tree),
            "manifest": sha(files.encode()),
            "yaml": sha(config.encode()),
        }

    def check(self, w, attempt):
        folder = self.home / w["work_id"] / attempt["name"]
        payload = folder / "payload"
        ensure(
            folder == Path(attempt["folder"])
            and attempt["request"]["name"] == attempt["name"]
            and (payload / "request.json").read_bytes() == request_bytes(attempt["request"])
            and sha((folder / "shared.yaml").read_bytes()) == attempt["yaml"],
            "作业文件已改变",
        )
        manifest = (payload / "TRANSPORT.sha256").read_bytes()
        ensure(sha(manifest) == attempt["manifest"], "文件清单已改变")
        expected = {
            line.split("  ")[1]: line.split("  ")[0] for line in manifest.decode().splitlines()
        }
        ensure(
            set(expected) | {"TRANSPORT.sha256"} == {f.name for f in payload.iterdir()}
            and all(
                not (payload / n).is_symlink() and sha((payload / n).read_bytes()) == v
                for n, v in expected.items()
            ),
            "提交文件已改变，请勿修改已冻结的作业包",
        )
        return folder

    def export(self, w, heads):
        tree = self.checkout(w)
        target = tree / CONFIG
        ensure(
            target.resolve() == target and not git(tree, "status", "--porcelain", "--", CONFIG),
            "实验分支配置已有修改，未覆盖",
        )
        raw = target.read_bytes()
        out, n = re.subn(
            rb"(?m)^(    (?:dma_heads|q_compute_heads|kv_compute_heads): )16(?=\r?$)",
            lambda m: m[1] + str(heads).encode(),
            raw,
        )
        ensure(n == 3 and out != raw, "基线分组与合同不符")
        with NamedTemporaryFile(dir=target.parent, delete=False) as tmp:
            tmp.write(out)
        staged = Path(tmp.name)
        try:
            ensure(target.read_bytes() == raw, "实验配置已被修改")
            staged.replace(target)
        finally:
            staged.unlink(missing_ok=True)
        return str(target)
