"""Measured, fixed CPU workload. No user code and no Pallas or TPU claims."""

from __future__ import annotations

import math
import platform
from statistics import median
from time import perf_counter_ns

import numpy as np

from ..domain import Receipt, digest_json, utc_now

PROFILE = "numpy-attention-v1"
BINDING = "repo_cpu_v1"
TILES = (16, 32, 64, 128, 256, 512, 1024)
ATTENTION = {"tile": TILES, "pack": (0, 1), "inplace": (0, 1)}
PROJECT = {"columns": (8, 16, 32, 64, 128, 256, 512), "fuse": (0, 1), "pack": (0, 1)}
BASE = {"tile": 1024, "pack": 0, "inplace": 0}
BASE_PROJECT = {"columns": 512, "fuse": 0, "pack": 0}
TOLERANCE = {"atol": 2e-5, "rtol": 2e-4}


def workload(parent=None):
    return {
        "kernel": "attention_projection" if parent else "attention",
        "shape": [1024, 64],
        "dtype": "float32",
        "hardware": "cpu",
        "numpy": np.__version__,
        "processor": platform.processor() or platform.machine(),
        "blas": np.show_config(mode="dicts")["Build Dependencies"]["blas"].get("version"),
        "tolerance": TOLERANCE,
        "samples": 5,
        "verificationPairs": 7,
        "knobs": PROJECT if parent else ATTENTION,
        "reference": BASE_PROJECT if parent else BASE,
        **({"parent": parent, "outputWidth": 512} if parent else {}),
    }


def inputs(seed, project):
    rng = np.random.default_rng(seed)
    q, k, v = rng.standard_normal((3, 1024, 64), dtype=np.float32)
    w = rng.standard_normal((64, 512), dtype=np.float32) / 8 if project else None
    return q, k, v, w


def reference(q, k, v, w):
    scores = q.astype("float64") @ k.astype("float64").T / 8
    weights = np.exp(scores - np.max(scores, axis=1, keepdims=True))
    out = (weights / weights.sum(axis=1, keepdims=True)) @ v.astype("float64")
    return out if w is None else out @ w.astype("float64")


def execute(data, config, inherited=None):
    q, k, v, w = data
    kernel = inherited if inherited else config
    keys = k.T.copy() if kernel["pack"] else k.T
    tile = kernel["tile"]
    fused = w is not None and config["fuse"]
    out = np.empty((len(q), 512 if w is not None else 64), dtype=np.float32)
    if w is not None:
        width = config["columns"]
        weights = [w[:, i : i + width] for i in range(0, w.shape[1], width)]
        if config["pack"]:
            weights = [a.copy() for a in weights]
        if not fused:
            hidden = np.empty_like(q)

        def project(rows, dst):
            for i, weight in enumerate(weights):
                np.matmul(rows, weight, out=dst[:, i * width : (i + 1) * width])

    for start in range(0, len(q), tile):
        rows = slice(start, start + tile)
        scores = q[rows] @ keys
        if kernel["inplace"]:
            scores *= 0.125
            scores -= scores.max(axis=1, keepdims=True)
            np.exp(scores, out=scores)
            scores /= scores.sum(axis=1, keepdims=True)
        else:
            scores = scores / 8
            weights_exp = np.exp(scores - scores.max(axis=1, keepdims=True))
            scores = weights_exp / weights_exp.sum(axis=1, keepdims=True)
        if fused:
            project(scores @ v, out[rows])
        else:
            np.matmul(scores, v, out=(out if w is None else hidden)[rows])
    if w is not None and not fused:
        project(hidden, out)
    return out


def paired_gate(base, candidate, ratio):
    logs = [math.log(b / c) for b, c in zip(base, candidate, strict=True)]
    center = median(logs)
    sigma = 1.4826 * median(abs(v - center) for v in logs)
    margin = math.expm1(2 * sigma)
    gain = median(base) / median(candidate) - 1
    return {
        "targetMet": median(candidate) <= median(base) * ratio,
        "noiseCleared": gain > margin,
        "speedGain": gain,
        "noiseMargin": margin,
        "sigmaLogRatio": sigma,
        "pairs": len(logs),
    }


def measure(spec, config, verify=False):
    parent = spec.get("parent", {}).get("config")
    seed = 2402 if verify else 1701
    data = inputs(seed, parent is not None)
    gold = reference(*data)
    configs = [config, spec["reference"]] if verify else [config]
    results = []
    for item in configs:
        # The correctness pass also warms each implementation before timing it.
        actual = execute(data, item, parent)
        ok = bool(np.allclose(actual, gold, **TOLERANCE))
        error = np.max(np.abs(actual - gold))
        results.append(
            {
                "correctness": "pass" if ok else "fail",
                "seed": seed,
                "maxAbsError": float(error) if np.isfinite(error) else None,
                "samplesMs": [],
                "latencyMs": None,
                "config": item,
            }
        )
    if any(r["correctness"] != "pass" for r in results):
        results[0]["reason"] = "数值检查未通过，跳过计时。"
        return results
    for n in range(spec["verificationPairs"] if verify else spec["samples"]):
        for index in range(len(configs)) if n % 2 == 0 else reversed(range(len(configs))):
            start = perf_counter_ns()
            execute(data, configs[index], parent)
            elapsed = (perf_counter_ns() - start) / 1e6
            results[index]["samplesMs"].append(elapsed)
    for result in results:
        result["latencyMs"] = median(result["samplesMs"])
    return results


class CpuAttentionHarness:
    profile_id = PROFILE
    signer = "unsigned-local-cpu"

    def doctor(self, contract, repository):
        spec = contract.workload
        if digest_json(workload(spec.get("parent"))) != digest_json(spec):
            raise ValueError("本机 CPU 或 NumPy 环境与冻结合同不一致，请新建任务。")
        return {
            "profileId": PROFILE,
            "signer": self.signer,
            "repositoryBindingId": repository["bindingId"],
            "repositoryRevision": repository["revision"],
            "platform": platform.platform(),
            "python": platform.python_version(),
            "hardware": "cpu",
            "workload": spec,
            "baseline": measure(spec, spec["reference"])[0],
            "status": "ready",
            "createdAt": utc_now(),
        }

    def run(self, contract, candidate, *, trial_id, independent=False):
        spec = contract.workload
        if digest_json(workload(spec.get("parent"))) != digest_json(spec):
            raise ValueError("执行环境已改变，请新建任务。")
        metrics, *fresh = measure(spec, candidate["payload"]["config"], independent)
        if fresh:
            metrics["pairedBaseline"] = fresh[0]
        return Receipt(
            receipt_id="cpu_" + trial_id,
            kind="verification" if independent else "measurement",
            work_id=contract.work_id,
            trial_id=trial_id,
            contract_digest=contract.digest,
            candidate_digest=candidate["digest"],
            profile_id=PROFILE,
            metrics=metrics,
            invariants={"contract": True, "correctness": metrics["correctness"] == "pass"},
            trusted=False,
            signer=self.signer,
        )


def valid_samples(metrics, spec, verify, config):
    samples = metrics.get("samplesMs", [])
    return (
        metrics.get("correctness") == "pass"
        and metrics.get("config") == config
        and metrics.get("seed") == (2402 if verify else 1701)
        and isinstance(samples, list)
        and len(samples) == spec["verificationPairs" if verify else "samples"]
        and all(type(x) in (float, int) and math.isfinite(x) and x > 0 for x in samples)
        and metrics.get("latencyMs") == median(samples)
    )
