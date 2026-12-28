"""Bounded parameter proposals. Never execute model-supplied code or commands."""

from __future__ import annotations

import itertools
import json
from http.client import HTTPConnection, HTTPException

from .domain import canonical_json
from .store import StoreError

KNOBS = {"tile": (64, 128, 192, 256), "pipeline": (1, 2, 3, 4), "prefetch": (0, 1, 2)}


def validate_proposal(data, digest, knobs=KNOBS):
    if (
        not isinstance(data, dict)
        or set(data) != {"contractDigest", "candidates"}
        or data["contractDigest"] != digest
    ):
        raise StoreError("提案必须包含当前合同的 contractDigest 和 candidates。")
    candidates = data["candidates"]
    if not isinstance(candidates, list) or not 1 <= len(candidates) <= 3:
        raise StoreError("每次可提出 1 至 3 组配置。")
    for item in candidates:
        if (
            not isinstance(item, dict)
            or set(item) != set(knobs)
            or any(type(item[k]) is not int or item[k] not in values for k, values in knobs.items())
        ):
            raise StoreError(f"只接受这些参数及对应的整数值：{canonical_json(knobs)}")
    return candidates


def brief(work, *, automatic=False):
    from .workflow import handoff

    contract = work["contract"]
    knobs = contract["workload"].get("knobs", KNOBS)
    example = {k: vals[len(vals) // 2] for k, vals in knobs.items()}
    response = {"candidates": [example]}
    workload = contract["workload"]
    if automatic:
        # Only the local caller binds a synchronous response to this work and version.
        workload = {
            k: v
            for k, v in workload.items()
            if k not in {"runnerDigest", "segmentDigest", "branch", "repo", "baseBranch"}
        }
    else:
        response["contractDigest"] = work["contract_digest"]
    node = contract["budget"].get("node")
    stage = "feedback" if work["search_generation"] else "initial"
    if contract["budget"].get("nodeStage", stage) != stage:
        node = None
    advice = (
        ("已绑定的技能与节点说明：" + canonical_json([node["skill"]["text"], node["text"]]) + "\n")
        if node
        else ""
    )
    if contract["budget"].get("graph", {}).get("stages"):
        transfer = handoff(work, "feedback" if work["search_generation"] else "initial")
        if automatic:
            transfer = {
                key: value
                for key, value in transfer.items()
                if key
                not in {
                    "contract",
                    "revision",
                    "evidence",
                    "attempts",
                    "failures",
                    "skill",
                    "attachedNode",
                }
            }
            transfer["evidence"] = [
                {k: r[k] for k in ("stage", "node", "ok")} for r in work.get("calls", [])[-30:]
            ]
        advice += "交接：" + canonical_json(transfer) + "\n"
    results = {t["candidate_id"]: t for t in work["trials"]}
    history = [
        {
            "config": c["payload"]["config"],
            "speedup": (
                (results[c["candidate_id"]]["result"].get("pair") or {}).get("trial") or {}
            ).get("speedup"),
            "result": results[c["candidate_id"]]["result"]["metrics"].get("latencyMs")
            if results[c["candidate_id"]]["status"] == "measured"
            else results[c["candidate_id"]]["failure_reason"],
        }
        for c in work["candidates"]
        if c["candidate_id"] in results
    ]
    return (
        "为 Attention 优化提出 1 至 3 组未试过的配置。只输出严格 JSON，不要写代码或评测结果。\n"
        f"{advice}目标：{contract['objective']}\n工作负载：{canonical_json(workload)}\n"
        f"延迟比 ≤ {contract['target_ratio']}。参数范围：{canonical_json(knobs)}\n"
        f"已试配置与结果（ms 或失败原因）：{canonical_json(history)}\n"
        f"格式示例：{canonical_json(response)}"
    )


def ask_ollama(model, work):
    # The host and model are local launch settings, never supplied by an HTTP client.
    connection = HTTPConnection("127.0.0.1", 11434, timeout=90)
    try:
        body = canonical_json(
            {
                "model": model,
                "stream": False,
                "format": "json",
                "messages": [{"role": "user", "content": brief(work)}],
            }
        ).encode()
        connection.request("POST", "/api/chat", body, {"Content-Type": "application/json"})
        response = connection.getresponse()
        if response.status != 200:
            raise StoreError(
                f"本机 Ollama 返回 HTTP {response.status}，请确认服务已开启、模型已安装。"
            )
        data = json.loads(json.loads(response.read(65536))["message"]["content"])
    except (OSError, HTTPException) as exc:
        raise StoreError("不能连接本机 Ollama，或生成超时。可以改用手动提案。") from exc
    except (ValueError, TypeError, KeyError) as exc:
        raise StoreError("本机模型未返回有效 JSON，请重试或使用手动提案。") from exc
    finally:
        connection.close()
    validate_proposal(
        data, work["contract_digest"], work["contract"]["workload"].get("knobs", KNOBS)
    )
    return data


def scope(contract):
    return {
        "profile": contract.execution_profile_id,
        "binding": contract.repository_binding_id,
        "revision": contract.base_revision,
        "workload": dict(contract.workload),
        "paths": list(contract.target_paths),
    }


def best_trial(work):
    valid = [t for t in work["trials"] if t["status"] == "measured"]
    return min(valid, key=lambda t: t["result"]["metrics"]["latencyMs"], default=None)


def seeds(spec):
    if spec["hardware"] == "simulated":
        keys = tuple(KNOBS)
        values = [(64, 1, 0), (128, 2, 1), (192, 2, 1)]
    elif "parent" in spec:
        keys = ("columns", "fuse", "pack")
        values = [(512, 1, 0), (128, 0, 1), (256, 1, 1)]
    else:
        keys = ("tile", "pack", "inplace")
        values = [(64, 0, 1), (256, 1, 1), (512, 0, 0)]
    return [dict(zip(keys, v, strict=True)) for v in values]


def feedback(work):
    """Rank neighbours of the fastest feasible config, retreat from failed combinations."""
    spec = work["contract"]["workload"]
    knobs = spec.get("knobs", KNOBS)
    configs = {c["candidate_id"]: c["payload"]["config"] for c in work["candidates"]}
    best = best_trial(work)
    anchor = configs[best["candidate_id"]] if best else seeds(spec)[0]
    failures = [t for t in work["trials"] if t["status"] == "failed"]
    failed = [configs[t["candidate_id"]] for t in failures]
    space = [dict(zip(knobs, v)) for v in itertools.product(*knobs.values())]

    def rank(config):
        near_failure = any(
            all(config[k] >= bad[k] for k in knobs) for bad in failed if bad.keys() == knobs.keys()
        )
        distance = sum(abs(knobs[k].index(config[k]) - knobs[k].index(anchor[k])) for k in knobs)
        return (
            near_failure,
            distance,
            -config.get("tile", config.get("columns")),
            -config.get("pipeline", config.get("fuse", 0)),
            -config.get("prefetch", config.get("inplace", 0)),
        )

    options = sorted(
        (v for v in space if v not in configs.values() and v != spec.get("reference")), key=rank
    )
    reason = (
        f"以 #{work['trials'].index(best) + 1:02d} 为起点，它是已通过检查的最快配置（{best['result']['metrics']['latencyMs']:.3f} ms）。优先改变一个参数。"
        if best
        else "没有通过检查的配置，退回保守组合。"
    )
    if failed:
        reason += f"降低 {len(failed)} 组失败配置及其更高参数组合的优先级。"
    return options, reason
