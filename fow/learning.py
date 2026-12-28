"""Evidence-driven, idempotent learning from completed 0.9 works.

The public entry point is :func:`learn(store, team, w)`.  It deliberately uses
``store._conn`` directly so a caller may invoke it from an already-open
``store.write()`` transaction without creating or committing a nested one.
Only the verified evidence selected by the local ledger can create a usable
skill or node.  Everything else is retained as an explicitly unsuccessful
observation.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Any

from .domain import canonical_json, digest_json, utc_now
from .templates import scope as template_scope

_PROOF_KINDS = ("verification", "regression_check", "regression")
_OBSERVATION_KINDS = _PROOF_KINDS + (
    "failure",
    "measurement",
    "dispatch",
    "approval",
    "branch_export",
)


def _without_timestamps(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {k: _without_timestamps(v) for k, v in value.items() if k != "createdAt"}
    if isinstance(value, list):
        return [_without_timestamps(v) for v in value]
    return value


def _same_asset(left: Mapping[str, Any], right: Mapping[str, Any]) -> bool:
    def stable(value: Any) -> Any:
        value = _without_timestamps(value)
        if isinstance(value, dict):
            return {
                key: stable(item)
                for key, item in value.items()
                if key not in {"id", "version", "retired", "_version", "filename"}
            }
        if isinstance(value, list):
            return [stable(item) for item in value]
        return value

    return canonical_json(stable(left)) == canonical_json(stable(right))


def _asset_rows(store, team: str) -> list[dict[str, Any]]:
    rows = store._conn.execute(
        "SELECT * FROM assets WHERE team_id=? ORDER BY asset_id, version", (team,)
    ).fetchall()
    result = []
    for row in rows:
        item = dict(json.loads(row["content"]))
        item["retired"] = bool(row["retired"])
        item["_version"] = int(row["version"])
        result.append(item)
    return result


def _proof(w: Mapping[str, Any]) -> dict[str, Any] | None:
    """Return the latest score-bearing record, or the latest observation."""
    evidence = w.get("evidence") or ()
    for wanted in (_PROOF_KINDS, _OBSERVATION_KINDS):
        for entry in reversed(evidence):
            if entry.get("kind") in wanted:
                payload = entry.get("payload") or {}
                return {
                    "kind": entry.get("kind"),
                    "digest": entry.get("digest") or digest_json(payload),
                    "evidenceId": entry.get("evidenceId") or entry.get("evidence_id"),
                    "payload": payload,
                }
    return None


def _candidate(w: Mapping[str, Any], proof: Mapping[str, Any] | None) -> dict[str, Any] | None:
    payload = (proof or {}).get("payload") or {}
    candidate_id = payload.get("candidateId")
    if not candidate_id:
        receipt = payload.get("receipt") or {}
        candidate_id = receipt.get("candidate_id") or receipt.get("candidateId")
    if not candidate_id and w.get("verification"):
        candidate_id = w["verification"].get("candidateId")
    for candidate in w.get("candidates") or ():
        if candidate.get("candidate_id") == candidate_id:
            return candidate
    return None


def _case_names(payload: Mapping[str, Any], contract: Mapping[str, Any]) -> list[str]:
    cases = payload.get("cases")
    if isinstance(cases, list):
        names = [c.get("name") for c in cases if isinstance(c, Mapping) and c.get("name")]
        if names:
            return sorted(set(names))
    tests = (contract.get("workload") or {}).get("tests")
    if isinstance(tests, (list, tuple)):
        return sorted(str(test) for test in tests)
    return []


def _metrics(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Keep audit-useful metrics, excluding raw traces and model output."""
    result: dict[str, Any] = {}
    for key in (
        "total",
        "success",
        "passed",
        "sameCases",
        "elapsedMs",
        "exitCode",
        "missingModules",
    ):
        if key in payload:
            result[key] = payload[key]
    pair = payload.get("pair")
    if isinstance(pair, Mapping):
        for side in ("base", "trial"):
            row = pair.get(side)
            if isinstance(row, Mapping):
                result[side] = {
                    key: row[key]
                    for key in ("kernelMs", "hostMs", "speedup", "roofPct", "idealMs")
                    if key in row
                }
    receipt = payload.get("receipt")
    if isinstance(receipt, Mapping) and isinstance(receipt.get("metrics"), Mapping):
        result["receipt"] = dict(receipt["metrics"])
    for key in ("targetMs", "checksPassed", "gate"):
        if key in payload:
            result[key] = payload[key]
    return result


def _params(w: Mapping[str, Any], candidate: Mapping[str, Any] | None) -> dict[str, Any]:
    contract = w.get("contract") or {}
    workload = contract.get("workload") or {}
    result: dict[str, Any] = {}
    if candidate and isinstance(candidate.get("payload"), Mapping):
        config = candidate["payload"].get("config")
        if config is not None:
            result["config"] = config
        result["candidateId"] = candidate.get("candidate_id")
        result["candidateDigest"] = candidate.get("digest")
    for key in (
        "kernel",
        "shape",
        "hardware",
        "dtype",
        "causal",
        "returnLse",
        "contiguousSegments",
        "grouping",
    ):
        if key in workload:
            result[key] = workload[key]
    if isinstance(workload.get("knobs"), Mapping):
        result["knobs"] = dict(workload["knobs"])
    return result


def _outcome(
    w: Mapping[str, Any], proof: Mapping[str, Any] | None, confirmed: bool
) -> dict[str, Any]:
    payload = (proof or {}).get("payload") or {}
    passed = payload.get("passed") is True
    return {
        "status": w.get("status"),
        "passed": passed,
        "success": bool(confirmed and passed),
        "confirmed": confirmed,
        "candidateId": payload.get("candidateId")
        or (w.get("verification") or {}).get("candidateId"),
        "proofKind": (proof or {}).get("kind"),
    }


def _limitations(
    w: Mapping[str, Any], proof: Mapping[str, Any] | None, confirmed: bool
) -> list[str]:
    contract = w.get("contract") or {}
    limitations = [
        "适用范围仅限冻结合同中的执行环境、负载、仓库修订和验收约束。",
        "节点复用仍必须按当前合同重新执行；已学习的通过状态不继承。",
    ]
    if not confirmed:
        limitations.insert(
            0, "本记录未获确认的有效通过证据，只能作为观察，不能声称成功或作为技能节点复用。"
        )
    if proof and proof.get("kind") == "verification":
        limitations.append(
            "独立复测只证明记录中的候选与输入条件；更换硬件、输入或依赖后需要重新验证。"
        )
    if contract.get("execution_profile_id"):
        limitations.append("执行 profile：" + str(contract["execution_profile_id"]))
    return limitations


def _id_for(key: str, existing: list[dict[str, Any]]) -> str:
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:24]
    candidate = "learn_" + digest
    collision = any(
        row.get("id") == candidate and row.get("learningKey") != key for row in existing
    )
    return (
        candidate
        if not collision
        else "learn_" + hashlib.sha256((key + ":collision").encode()).hexdigest()[:24]
    )


def _save(
    store, team: str, rows: list[dict[str, Any]], asset: dict[str, Any]
) -> tuple[dict[str, Any], bool, str | None]:
    """Insert a new version unless this exact automatic version already exists."""
    key = asset["learningKey"]
    prior = [row for row in rows if row.get("learningKey") == key]
    if prior and prior[-1].get("retired"):
        return prior[-1], False, "retired"
    for old in reversed(prior):
        if _same_asset(old, asset):
            return old, False, "duplicate"
    if prior and any(
        row["id"] == prior[-1]["id"] and row.get("learningKey") != key for row in rows
    ):
        # A user has revised this series. Never silently supersede that revision.
        key = asset["learningKey"] = key + ":continued"
        return _save(store, team, rows, asset)
    asset["version"] = max((int(row.get("version", 0)) for row in prior), default=0) + 1
    asset["id"] = prior[-1]["id"] if prior else _id_for(key, rows)
    if asset["kind"] == "skill":
        asset["filename"] = f"{asset['id']}-v{asset['version']}.md"
    asset["createdAt"] = utc_now()
    store._conn.execute(
        "INSERT INTO assets(team_id,asset_id,version,content,retired) VALUES(?,?,?,?,0)",
        (team, asset["id"], asset["version"], canonical_json(asset)),
    )
    asset["retired"] = False
    rows.append(dict(asset))
    return asset, True, None


def learn(store, team: str, w: Mapping[str, Any]) -> dict[str, Any]:
    """Learn assets from one 0.9 work without opening a nested transaction.

    ``w`` is the decoded result of ``store.get_work``.  The function returns a
    report with ``memory``, ``skill`` and ``node`` entries (or ``None``), plus
    ``created`` and ``reused`` asset lists.  It may be called inside
    ``with store.write():``; when called standalone it commits its own implicit
    SQLite write transaction.  Calling it repeatedly for the same ledger state
    is idempotent, and it never retires or mutates a manual asset.
    """
    if not isinstance(w, Mapping) or not w.get("work_id") or not w.get("contract"):
        raise ValueError("learn requires a decoded 0.9 work with a frozen contract")
    if w.get("team_id") != team:
        raise ValueError("work belongs to another team")
    conn = store._conn
    owns_transaction = not conn.in_transaction
    rows = _asset_rows(store, team)
    proof = _proof(w)
    payload = (proof or {}).get("payload") or {}
    contract = w["contract"]
    confirmed = (
        w.get("status") in ("archived", "exported")
        and proof is not None
        and proof.get("kind") in ("verification", "regression_check")
        and (
            proof["kind"] != "regression_check"
            or (payload.get("sameCases") is True and bool(payload.get("cases")))
        )
        and (proof["kind"] != "verification" or bool(_candidate(w, proof)))
        and payload.get("passed") is True
    )
    try:
        shared = {
            "workId": w["work_id"],
            "scope": template_scope(contract),
            "profile": contract["execution_profile_id"],
            "revision": contract["base_revision"],
            "proof": proof.get("digest") if proof else None,
            "proofDigest": proof.get("digest") if proof else None,
            "proofEvidence": {
                "evidenceId": proof.get("evidenceId"),
                "kind": proof.get("kind"),
                "digest": proof.get("digest"),
            }
            if proof
            else None,
            "outcome": _outcome(w, proof, confirmed),
            "metrics": _metrics(payload),
            "tests": _case_names(payload, contract),
            "params": _params(w, _candidate(w, proof)),
            "limitations": _limitations(w, proof, confirmed),
            "source": "automatic",
        }
        title = str(w.get("title") or w.get("objective") or "work").strip()[:100]
        module = str(contract.get("execution_profile_id") or "workflow")[:60]
        memory = {
            **shared,
            "id": "",
            "version": 0,
            "kind": "memory",
            "learningKey": f"automatic:{w['work_id']}:memory",
            "title": f"观察 · {title}" if not confirmed else f"结果 · {title}",
            "module": module,
            "verified": confirmed,
            "text": (
                f"# {'已验证结果' if confirmed else '实验观察'}：{title}\n\n"
                f"- 状态：`{w.get('status')}`\n"
                f"- 结论：{'合同门槛通过并已确认。' if confirmed else '仅记录事实，未确认成功。'}\n"
                f"- 证据：`{shared['proof'] or 'none'}`\n\n"
                "## 参数与指标\n\n"
                f"```json\n{canonical_json({'params': shared['params'], 'metrics': shared['metrics']})}\n```\n\n"
                "## 限制\n\n" + "\n".join(f"- {item}" for item in shared["limitations"])
            ),
        }
        saved: dict[str, dict[str, Any] | None] = {"memory": None, "skill": None, "node": None}
        created: list[dict[str, Any]] = []
        reused: list[dict[str, Any]] = []
        skipped: list[dict[str, str]] = []

        def save(kind: str, asset: dict[str, Any]) -> dict[str, Any] | None:
            result, did_create, reason = _save(store, team, rows, asset)
            if reason == "retired":
                skipped.append({"kind": kind, "reason": "retired"})
                return None
            saved[kind] = result
            (created if did_create else reused).append(result)
            return result

        save("memory", memory)
        if confirmed:
            # Extend only the automatic lineage actually reused and reverified by this work.
            inherited = contract["budget"].get("node") or {}
            if inherited.get("source") != "automatic" or inherited.get("scope") != shared["scope"]:
                inherited = {}
            skill_key = (
                inherited.get("skill", {}).get("learningKey") or f"automatic:{w['work_id']}:skill"
            )
            node_key = inherited.get("learningKey") or f"automatic:{w['work_id']}:node"
            if inherited:
                shared["derivedFrom"] = {
                    k: inherited[k] for k in ("id", "version", "proof", "workId")
                }
            method = (
                f"从固定提交提取 {len(contract['workload'].get('tests', []))} 个测试模块。独立复跑并核对 {len(shared['tests'])} 个用例身份；缺失、失败、跳过均不能通过。"
                if proof["kind"] == "regression_check"
                else f"固定 16 头基线，优先复验 {shared['params'].get('config', {}).get('heads')} 头分组。同机比较主核 P50、Roofline 和精度，换输入复测；Host 时间单列。"
            )
            skill_text = (
                f"# {title} · 可复用技能\n\n"
                "## 方法\n\n"
                f"{method}\n\n"
                f"## 参数\n\n```json\n{canonical_json(shared['params'])}\n```\n\n"
                f"## 证据\n\n通过 `{shared['proof']}`（{proof['kind']}），结果指标如下：\n\n"
                f"```json\n{canonical_json(shared['metrics'])}\n```\n\n"
                "## 限制\n\n" + "\n".join(f"- {item}" for item in shared["limitations"])
            )
            skill = {
                **shared,
                "id": "",
                "version": 0,
                "kind": "skill",
                "learningKey": skill_key,
                "title": f"方法 · {title}",
                "module": module,
                "text": skill_text,
                "verified": True,
            }
            skill_asset = save("skill", skill)
            if skill_asset is not None:
                candidate = _candidate(w, proof)
                config = (candidate or {}).get("payload", {}).get("config", {}) if candidate else {}
                node = {
                    **shared,
                    "id": "",
                    "version": 0,
                    "kind": "node",
                    "learningKey": node_key,
                    "title": f"节点 · {title}",
                    "module": module,
                    "text": f"# {title}\n\n绑定已验证技能，按当前合同重新执行并核对全部证据。",
                    "verified": True,
                    "skill": skill_asset,
                    "inputs": (contract.get("workload") or {}).get("tests")
                    or (contract.get("workload") or {}).get("knobs"),
                    "checks": contract.get("invariants"),
                    "output": contract.get("success_metric"),
                    "cases": shared["tests"],
                }
                if isinstance(config, Mapping):
                    node["config"] = dict(config)
                    if "heads" in config:
                        node["heads"] = config["heads"]
                save("node", node)
        if owns_transaction:
            conn.commit()
        return {
            "workId": w["work_id"],
            "teamId": team,
            "verified": confirmed,
            "proof": shared["proofEvidence"],
            "memory": saved["memory"],
            "skill": saved["skill"],
            "node": saved["node"],
            "assets": [asset for asset in saved.values() if asset is not None],
            "created": created,
            "reused": reused,
            "skipped": skipped,
        }
    except Exception:
        if owns_transaction:
            conn.rollback()
        raise
