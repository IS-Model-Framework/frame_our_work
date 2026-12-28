"""Runs under the operator's existing SkyPilot Python environment."""

import getpass
import importlib.metadata
import json
import os
import re
import subprocess
import sys
from pathlib import Path

POOL = "shared-v6e"


def user_handle():
    """Return a safe local handle; it is never a shared/global identity."""
    raw = os.getenv("FOW_USER_HANDLE") or getpass.getuser() or "local"
    handle = re.sub(r"[^a-z0-9-]+", "-", raw.lower()).strip("-")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,30}", handle):
        raise ValueError("请设置有效的 FOW_USER_HANDLE 花名。")
    return handle


def job_prefix():
    return user_handle() + "-"


def desktop_prefix():
    try:
        return job_prefix() + "fow-flex-"
    except ValueError:
        return None


def job_number(text):
    plain = re.sub(r"\x1b\[[0-9;]*m", "", text)
    ids = {
        int(x)
        for x in re.findall(r"(?:\bjob(?:\s+id)?\s*[:=#]?\s*|/tpu/jobs/)(\d+)\b", plain, re.I)
    }
    if len(ids) != 1 or 0 in ids:
        raise ValueError("uncertain submission")
    return ids.pop()


def _version(name):
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return None


def _server_status(common):
    value = common.get_api_server_status()
    status = getattr(value, "status", value)
    return getattr(status, "name", str(status))


def _local_older_commits():
    """Inspect known local SkyPilot commits without checkout, reset, or install."""
    repo = os.getenv("FOW_SKY_REPO")
    known = [
        x
        for x in os.getenv("FOW_SKY_COMPAT_COMMITS", "").split(",")
        if re.fullmatch(r"[0-9a-f]{7,40}", x)
    ]
    if not repo or not known:
        return []
    try:
        return [
            {
                "commit": commit,
                "present": subprocess.run(
                    ["git", "-C", repo, "cat-file", "-e", commit + "^{commit}"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=5,
                ).returncode
                == 0,
            }
            for commit in known
        ]
    except (OSError, subprocess.SubprocessError):
        return [{"commit": commit, "present": False} for commit in known]


def diagnose(common, requests_module=None):
    """Read-only SkyPilot diagnosis. Never launches, mutates, or changes a checkout."""
    result = {
        "reachable": False,
        "client": {"version": _version("skypilot") or _version("sky")},
        "server": {},
        "pool": POOL,
        "pool_status": "unknown",
        "compatible": False,
        "older_commits": _local_older_commits(),
        "advice": [],
    }
    try:
        status = _server_status(common)
        result["server"]["status"] = status
        result["reachable"] = status == "HEALTHY"
        if not result["reachable"]:
            if status == "VERSION_MISMATCH":
                result["advice"].append(
                    "客户端与 API 版本不匹配。先核对平台提供的兼容版本，不回退业务提交。"
                )
            else:
                result["advice"].append(
                    "API 健康检查失败，尚未验证共享池。请核对 WSL 网络、VPN、代理与服务状态。"
                )
            return result
        result["pool_status"] = "configured"
        result["compatible"] = True
        result["advice"].append("连接正常；提交前仍会再次核对作业身份。")
    except Exception as exc:
        result["server"]["error"] = type(exc).__name__
        result["advice"].append(
            "无法读取 SkyPilot API 状态；请检查 WSL、FOW_SKY_PYTHON 与服务端地址。"
        )
    return result


def main():
    import requests
    from sky.server import common

    command, folder, name, job = sys.argv[1:]
    url = common.get_server_url().rstrip("/") + "/tpu/jobs"
    if command == "probe":
        return diagnose(common, requests)
    root = Path(folder)
    if command == "launch":
        if not name.startswith(job_prefix() + "fow-flex-"):
            raise ValueError("unexpected job prefix")
        args = [
            str(Path(sys.executable).with_name("sky")),
            "jobs",
            "launch",
            "--name",
            name,
            "--pool",
            POOL,
            "--num-jobs",
            "1",
            "--yes",
            "--detach-run",
            str(root / "shared.yaml"),
        ]
        p = subprocess.run(
            args, cwd=root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=160
        )
        if p.returncode:
            raise ValueError("uncertain submission")
        return {"job": job_number(p.stdout)}
    if command != "observe" or not job.isdecimal():
        raise ValueError("invalid command")
    url += "/" + job
    r = requests.get(url, timeout=12)
    r.raise_for_status()
    data = r.json()
    if data.get("name") != name or data.get("pool") != POOL or int(data.get("id")) != int(job):
        raise ValueError("different job")
    if data["status"] == "SUCCEEDED":
        for case in ("base", "candidate"):
            for tail in ("-results.json", "-off.xplane.pb.gz"):
                filename = case + tail
                r = requests.get(url + "/files/" + filename, timeout=60)
                r.raise_for_status()
                (root / filename).write_bytes(r.content)
    receipt = {
        k: data.get(k)
        for k in ("id", "name", "pool", "status", "submitted_at", "start_at", "end_at")
    }
    if data["status"].startswith("FAILED"):
        for case in ("base", "candidate"):
            try:
                response = requests.get(url + "/files/" + case + "-results.json", timeout=10)
                if response.ok:
                    report = response.json()
                    stage = report.get("failed_stage")
                    if stage in (
                        "setup",
                        "schedule",
                        "aot_off",
                        "aot_on",
                        "correctness",
                        "host",
                        "xprof",
                    ):
                        receipt["failure"] = (
                            case
                            + ": "
                            + stage
                            + " / "
                            + str(report.get("error_type", "error"))[:60]
                        )
                        break
            except (requests.RequestException, ValueError):
                continue
    return receipt


if __name__ == "__main__":
    try:
        print(json.dumps(main()))
    except Exception as exc:
        print(json.dumps({"error": type(exc).__name__, "message": str(exc)[:160]}))
