"""One denominator for every Flex Packed16 trial. Only XPlane contributes device time."""

from __future__ import annotations

import gzip
import hashlib
import json
import math
import re
from pathlib import Path
from statistics import median

from ..store import StoreError
from .trace import inspect_xspace

ROOT = Path(__file__).parent
PACKED = json.loads((ROOT / "packed16.json").read_text("utf8"))
SHAPE = dict(
    batch=1, num_q_heads=96, num_kv_heads=96, q_seq_len=8192, kv_seq_len=8192, head_dim=128
)
PEAK = 918e9  # BF16 FLOP/ms, one v6e chip
BANDWIDTH = 1638e6  # byte/ms


def roof(lengths):
    flops = 4 * 96 * 128 * sum(s * (s + 1) // 2 for s in lengths)
    compute = flops / PEAK
    memory = 4 * 96 * 8192 * 128 * 2 / BANDWIDTH
    return {
        "usefulFlops": flops,
        "idealMs": max(compute, memory),
        "computeMs": compute,
        "memoryMs": memory,
        "bound": "MXU" if compute >= memory else "HBM",
    }


def ensure(ok, why):
    if not ok:
        raise StoreError("Packed16 校验失败：" + why)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def read_case(folder, name, request=None):
    raw = (folder / f"{name}-results.json").read_bytes()
    result = json.loads(raw)
    ensure(
        result["case"] == name and result["complete"] is True and result["gates_passed"] is True,
        "执行或精度检查未完成",
    )
    ensure(
        result["device"] == "TPU v6 lite"
        and result["shape"] == SHAPE
        and result["jax"] == "0.11.2",
        "设备、JAX 或形状不符",
    )
    ensure(
        result["tolerance"] == {"atol": 0.01, "rtol": 0.01}
        and result["aot_off"]
        and result["aot_on"],
        "精度或编译记录不符",
    )
    if request:
        heads = request["heads"][name]
        ensure(
            result["request"] == sha(request_bytes(request))
            and result["source"] == request["revision"],
            "合同或提交不符",
        )
        ensure(
            result["q_minor"] is (heads == 16)
            and result["dtype"] == "bfloat16"
            and result["causal"] is True
            and result["return_lse"] is False
            and result["contiguous_segments"] is True,
            "负载不符",
        )
        ensure(
            result["tiling"]
            == dict(
                dma_heads=heads,
                q_dma_tile=512,
                kv_dma_tile=512,
                q_compute_tile=512,
                kv_compute_tile=512,
                q_compute_heads=heads,
                kv_compute_heads=heads,
            ),
            "分组配置不符",
        )
    blob = (folder / f"{name}-off.xplane.pb.gz").read_bytes()
    ensure(sha(blob) == result["xprof"]["sha256"], "XPlane 摘要不符")
    devices = inspect_xspace(gzip.decompress(blob))
    ensure(len(devices) == 1, "需要单芯片 XPlane")
    events = [
        e["duration_ps"] / 1e9
        for e in devices[0]["forward"]
        if e["line"] == "XLA Ops" and e["name"].lstrip("%").startswith("flex_attention_fwd")
    ]
    cases = PACKED | {"align_512": [512] * 16, "align_1024": [1024] * 8}
    rows = result["results"]
    n = 10 if request else 5
    ensure(
        len(events) == result["xprof"]["events"] == len(cases) * n and len(rows) == len(cases),
        "设备采样数不符",
    )
    points = []
    for i, (row, (sample, lengths)) in enumerate(zip(rows, cases.items(), strict=True)):
        ensure(
            row["name"] == sample
            and row["lengths"] == lengths
            and row["gate"]["name"] == sample
            and 0 <= row["gate"]["lse_max_abs"] <= 0.08,
            "分段、顺序或 LSE 不符",
        )
        t = row["timing"]
        host = t["samples_ms"]
        dev = events[i * n : (i + 1) * n]
        ensure(
            len(host) == 20
            and all(type(v) in (float, int) and math.isfinite(v) and v > 0 for v in host + dev),
            "采样无效",
        )
        ensure(
            dev == t["kernel_samples_ms"]
            and math.isclose(median(dev), t["kernel_p50_ms"])
            and math.isclose(median(host), t["median_ms"]),
            "原始采样与 P50 不一致",
        )
        if sample not in PACKED:
            continue
        point = roof(lengths)
        ensure(point["usefulFlops"] == row["metrics"]["useful_flops"], "有效 FLOPs 不符")
        points.append(
            dict(
                point,
                name=sample,
                hostMs=median(host),
                kernelMs=median(dev),
                roofPct=100 * point["idealMs"] / median(dev),
            )
        )
    totals = {k: sum(p[k] for p in points) for k in ("kernelMs", "hostMs", "idealMs")}
    return dict(
        totals,
        roofPct=100 * totals["idealMs"] / totals["kernelMs"],
        rows=points,
        case=name,
        source=result["source"],
        inputHashes=result["input_hashes"],
        runtime=[result[k] for k in ("jax", "jaxlib", "libtpu")],
        resultSha=sha(raw),
        traceSha=sha(blob),
        events=len(events),
    )


def request_bytes(request):
    return json.dumps(request, sort_keys=True, separators=(",", ":")).encode()


def compare(folder, names=("base", "candidate"), request=None):
    try:
        base, trial = [read_case(Path(folder), name, request) for name in names]
        ensure(
            all(base[k] == trial[k] for k in ("inputHashes", "runtime", "source"))
            and len(base["inputHashes"]) == 3
            and all(
                isinstance(h, str) and re.fullmatch("[0-9a-f]{64}", h) for h in base["inputHashes"]
            )
            and all(base["runtime"])
            and base["traceSha"] != trial["traceSha"],
            "输入或运行环境不一致",
        )
        for a, b in [(base, trial), *zip(base["rows"], trial["rows"], strict=True)]:
            b["speedup"] = a["kernelMs"] / b["kernelMs"]
            b["hostSpeedup"] = a["hostMs"] / b["hostMs"]
        return {"base": base, "trial": trial}
    except (ValueError, KeyError, TypeError, IndexError, OSError, EOFError) as exc:
        raise StoreError("找不到完整的 Packed16 JSON 或 XPlane 原件，不能计分。") from exc
