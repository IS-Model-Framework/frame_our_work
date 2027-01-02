"""Versioned workflow definitions and scoped, evidence-linked assets."""

import json
from dataclasses import replace
from uuid import uuid4

from . import local_run, regression, workflow
from .domain import canonical_json, digest_json, utc_now
from .packed.campaign import PROFILE
from .store import StoreError

# IDs also identify the route used by the corresponding model call.
LOCAL = [
    ("contract", "合同确认", "确认固定负载和目标"),
    ("reference", "参考基线", "建立基线"),
    ("initial", "首轮方案", "选择首批参数"),
    ("candidate", "候选测量", "逐组记录结果"),
    ("compare", "对照分析", "对比候选和参考耗时"),
    ("feedback", "调整方案", "按上一轮结果生成后续提案"),
    ("verify", "独立复测", "按合同重新验收"),
    ("archive", "确认归档", "人工确认配置"),
]

_SKILL_PROTECTED_FIELDS = frozenset(
    {
        "id",
        "version",
        "kind",
        "retired",
        "workId",
        "work_id",
        "scope",
        "profile",
        "revision",
        "proof",
        "verified",
        "createdAt",
        "created_at",
        "filename",
        "skill",
    }
)


def _local_graph():
    stages = []
    for index, (key, name, rule) in enumerate(LOCAL):
        child = workflow.node(key, name, rule, "local-attention-v1", 1)
        child["ref"] = f"{key}@1"
        stages.append(
            dict(
                id=key,
                name=name,
                gate=rule,
                requires=[LOCAL[index - 1][0]] if index else [],
                version=1,
                versions=[1],
                children=[child],
                selected=None,
                attachedNode=None,
            )
        )
    return workflow.attach_bot_contracts(dict(
        version=1,
        name="Attention · 本地实验",
        stages=stages,
        nodes=LOCAL,
        edges=[[0, 1], [1, 2], [2, 3], [3, 4], [4, 5], [5, 3], [4, 6], [6, 7]],
    ))


def template(profile, tests=(), choices=None, *, stage_versions=None, hot_load=None):
    """Build the selected workflow graph, applying only an active local version."""
    if profile == local_run.PROFILE:
        return local_run.graph()
    if profile == regression.FRAMEWORK:
        graph = workflow.graph(
            True,
            tests or regression.SUITES["compat"],
            choices,
            compat=True,
            stage_versions=stage_versions,
        )
    elif profile in (PROFILE, regression.PROFILE):
        graph = workflow.graph(
            profile == regression.PROFILE,
            tests or regression.SUITES["acceptance"],
            choices,
            stage_versions=stage_versions,
        )
    else:
        graph = _local_graph()
    if hot_load is None:
        return graph
    payload = hot_load.active_payload(f"workflow:{profile}", kind="workflow")
    if payload is None:
        return graph
    candidate = payload.get("graph", payload) if isinstance(payload, dict) else None
    if not isinstance(candidate, dict) or not isinstance(candidate.get("stages"), list):
        raise StoreError("active workflow hot-load has an invalid graph")
    if candidate.get("profile", profile) != profile:
        raise StoreError("active workflow hot-load profile does not match")
    return candidate


def catalog(hot_load=None):
    """Return the three supported business compositions for stage pickers."""
    return [
        {"profile": PROFILE, "graph": template(PROFILE, hot_load=hot_load)},
        {"profile": regression.PROFILE, "graph": template(regression.PROFILE, hot_load=hot_load)},
        {"profile": regression.FRAMEWORK, "graph": template(regression.FRAMEWORK, hot_load=hot_load)},
    ]


def _compatible_stages(profile):
    if profile == PROFILE:
        return ("initial", "feedback")
    if profile in regression.PROFILES:
        return ("candidate",)
    return ()


def _asset_stage(profile, requested):
    options = _compatible_stages(profile)
    if requested is None:
        return options[0] if options else None
    if not isinstance(requested, str) or requested not in options:
        raise StoreError("该资产不能绑定到所选阶段。")
    return requested


def suggest(store, team, contract_dict, asset_id, hot_load=None):
    """Suggest compatible draft placements; never mutates a graph or executes a node."""
    if not isinstance(contract_dict, dict) or not asset_id:
        raise StoreError("需要合同和资产。")
    asset = next(
        (a for a in library(store, team, hot_load) if a["id"] == asset_id and a["kind"] == "node"),
        None,
    )
    if (
        not asset
        or asset["retired"]
        or not asset.get("verified")
        or not asset.get("skill", {}).get("verified")
    ):
        raise StoreError("节点已停用或不存在。")
    if asset.get("scope") != scope(contract_dict):
        raise StoreError("节点与合同的输入、执行环境或验收范围不一致。")
    profile = contract_dict.get("execution_profile_id")
    options = list(_compatible_stages(profile))
    if profile == PROFILE and contract_dict["budget"]["maxTrials"] < 2:
        options.remove("feedback")
    if not options:
        raise StoreError("此执行环境不支持可复用节点。")
    return {
        "stage": options[0],
        "options": options,
        "reason": "资产已通过验证且与合同 scope 一致；仅建议放入兼容阶段，仍需在草稿中人工确认。",
    }


def scope(c):
    load = {k: v for k, v in c["workload"].items() if k not in ("branch", "baseBranch", "repo")}
    return digest_json(
        [
            c["execution_profile_id"],
            c["base_revision"],
            load,
            c["invariants"],
            c["repository_binding_id"],
        ]
    )


def library(store, team, hot_load=None):
    with store.read():
        assets = [
            dict(json.loads(row["content"]), retired=bool(row["retired"]))
            for row in store._conn.execute(
                "SELECT * FROM assets WHERE team_id=? ORDER BY rowid DESC", (team,)
            )
        ]
        if hot_load is None:
            return assets
        by_id = {asset["id"]: asset for asset in assets}
        for record in hot_load.active_payloads(kind="skill"):
            payload = record["payload"]
            if not isinstance(payload, dict):
                raise StoreError("active skill hot-load must be an object")
            asset_id = record["resourceId"].removeprefix("skill:").strip()
            if not asset_id:
                raise StoreError("active skill hot-load is missing an id")
            overlay = {
                key: value
                for key, value in payload.items()
                if key not in _SKILL_PROTECTED_FIELDS
            }
            current = by_id.get(asset_id)
            if current is not None:
                current.update(overlay)
                current["retired"] = False
                continue
            item = {
                "id": asset_id,
                "version": int(record["version"]) if str(record["version"]).isdigit() else 1,
                "kind": "skill",
                "title": str(payload.get("title") or asset_id),
                "module": str(payload.get("module") or "hot-load"),
                "text": str(payload.get("text") or ""),
                "retired": False,
                **overlay,
            }
            assets.insert(0, item)
            by_id[asset_id] = item
        return assets


def source(work):
    if work["status"] not in ("exported", "archived", "no_winner", "waiting_approval"):
        raise StoreError("需要复测或未达标记录。")
    evidence = next(
        (
            e
            for e in reversed(work["evidence"])
            if e["kind"]
            in (
                "regression_check",
                "regression",
                "verification",
                "failure",
                "dispatch",
                "measurement",
            )
        ),
        None,
    )
    if not evidence:
        raise StoreError("未找到验证证据。")
    return evidence


def maintain(store, team, data):
    assets = library(store, team)
    prior = next((a for a in assets if a["id"] == data.get("id")), None)
    if data.get("id") and (
        not prior or prior["version"] != data.get("version") or prior["retired"]
    ):
        raise StoreError("资产版本已变化，请刷新。")
    if prior and data.get("retire") is True:
        if prior["kind"] == "skill":
            for linked in {a["id"]: a for a in reversed(assets) if a["kind"] == "node"}.values():
                if linked["skill"]["id"] == prior["id"]:
                    store._conn.execute(
                        "UPDATE assets SET retired=1 WHERE team_id=? AND asset_id=?",
                        (team, linked["id"]),
                    )
        store._conn.execute(
            "UPDATE assets SET retired=1 WHERE team_id=? AND asset_id=?", (team, prior["id"])
        )
        return
    w = store.get_work(prior["workId"] if prior else data["workId"])
    if w["team_id"] != team:
        raise StoreError("任务不在此工作区。")
    c = w["contract"]
    proof = source(w)
    kind = prior["kind"] if prior else data["kind"]
    if kind not in ("memory", "skill", "node") or not all(
        isinstance(data.get(k), str) and 0 < len(data[k].strip()) <= n
        for k, n in [("title", 100), ("module", 60), ("text", 2000)]
    ):
        raise StoreError("请填写名称、模块和具体经验。")
    verified = w["status"] in ("archived", "exported") and proof["payload"].get("passed") is True
    if kind != "memory" and c["execution_profile_id"] not in (*regression.PROFILES, PROFILE):
        raise StoreError("旧版实验可记录观察，不发布业务节点。")
    if kind != "memory" and not verified:
        raise StoreError("只有确认归档的通过记录可以提炼为技能或节点。")
    asset = dict(
        id=prior["id"] if prior else uuid4().hex,
        version=prior["version"] + 1 if prior else 1,
        kind=kind,
        title=data["title"].strip(),
        module=data["module"].strip(),
        text=data["text"].strip(),
        workId=w["work_id"],
        scope=scope(c),
        profile=c["execution_profile_id"],
        revision=c["base_revision"],
        proof=proof["digest"],
        verified=verified,
        createdAt=utc_now(),
        filename=f"{data['module'].strip().replace('/', '_')}-v{prior['version'] + 1 if prior else 1}.md",
    )
    if kind == "node":
        skill = next(
            (
                a
                for a in assets
                if a["id"] == data.get("skillId")
                and a["kind"] == "skill"
                and not a["retired"]
                and a["scope"] == asset["scope"]
            ),
            None,
        )
        if not skill:
            raise StoreError("请选择同环境和负载的有效技能。")
        asset.update(
            skill=skill,
            inputs=c["workload"].get("tests") or c["workload"].get("knobs"),
            checks=c["invariants"],
            output=c["success_metric"],
        )
        if c["execution_profile_id"] in regression.PROFILES:
            asset["cases"] = sorted(x["name"] for x in proof["payload"]["cases"])
        if c["execution_profile_id"] == PROFILE:
            asset["heads"] = store.get_candidate(w["verification"]["candidateId"])["payload"][
                "config"
            ]["heads"]
    store._conn.execute(
        "INSERT INTO assets(team_id,asset_id,version,content) VALUES(?,?,?,?)",
        (team, asset["id"], asset["version"], canonical_json(asset)),
    )


def bind(
    store,
    w,
    contract,
    asset_id,
    choices=None,
    advisors=None,
    *,
    stage_versions=None,
    node_stage=None,
    pinned=None,
    hot_load=None,
):
    profile = contract.execution_profile_id
    graph = template(
        profile,
        contract.workload.get("tests"),
        choices,
        stage_versions=stage_versions,
        hot_load=hot_load,
    )
    budget = {**contract.budget, "graph": graph}
    if advisors:
        if set(advisors) - {
            s["id"]
            for s in graph.get("stages", [])
            if s["id"] not in ("initial", "feedback", "diagnose")
        }:
            raise StoreError("无效的阶段顾问。")
        budget["advisors"] = advisors
    if node_stage is not None and not asset_id:
        raise StoreError("请先选择经验节点。")
    if asset_id:
        suggestion = suggest(store, w["team_id"], contract.to_dict(), asset_id, hot_load)
        if node_stage is not None and node_stage not in suggestion["options"]:
            raise StoreError("该节点不能在指定阶段执行。")
        assets = library(store, w["team_id"], hot_load)
        node = next(
            (
                a
                for a in assets
                if a["id"] == asset_id
                and a["kind"] == "node"
                and not a["retired"]
                and (not pinned or a == pinned)
            ),
            None,
        )
        if (
            not node
            or node["scope"] != scope(contract.to_dict())
            or not any(a["id"] == node["skill"]["id"] and not a["retired"] for a in assets)
        ):
            raise StoreError("节点已停用，或版本、输入、执行环境和验收范围不一致。")
        budget["node"] = node
        selected_stage = _asset_stage(profile, node_stage)
        budget["nodeStage"] = selected_stage
        if selected_stage:
            stage = next(s for s in graph["stages"] if s["id"] == selected_stage)
            stage["attachedNode"] = node
    return replace(contract, budget=budget)
