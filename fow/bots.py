"""Reusable Bot definitions and compatibility adapters for existing workflows."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from .domain import BotDefinition, BotTemplateInstance, RunBot

__all__ = [
    "BotCatalog",
    "BotDefinition",
    "BotEvent",
    "BotTemplateInstance",
    "RunBot",
    "adapt_graph",
    "builtin_catalog",
    "legacy_asset_to_skill",
    "legacy_node_to_bot",
    "pallaskernels_bot",
]


@dataclass(frozen=True)
class BotEvent:
    """Compatibility envelope; persistence and server-side sequencing stay elsewhere."""

    run_id: str
    event_id: str
    event_type: str
    payload: Mapping[str, Any] = field(default_factory=dict)
    seq: int | None = None

    def __post_init__(self):
        if not self.run_id or not self.event_id or not self.event_type:
            raise ValueError("run_id, event_id and event_type are required")
        if self.seq is not None and (type(self.seq) is not int or self.seq < 0):
            raise ValueError("seq must be a non-negative integer")

    @property
    def dedupe_key(self) -> tuple[str, str]:
        return self.run_id, self.event_id

    def to_dict(self) -> dict[str, Any]:
        return {
            "runId": self.run_id,
            "eventId": self.event_id,
            "eventType": self.event_type,
            "payload": dict(self.payload),
            "seq": self.seq,
        }


class BotCatalog:
    """Version-pinned registry; callers must select an explicit Bot version."""

    def __init__(self, definitions: Iterable[BotDefinition] = ()):
        self._definitions: dict[tuple[str, int], BotDefinition] = {}
        for definition in definitions:
            self.register(definition)

    def register(self, definition: BotDefinition) -> BotDefinition:
        if not isinstance(definition, BotDefinition):
            raise TypeError("catalog entries must be BotDefinition instances")
        key = (definition.bot_id, definition.version)
        previous = self._definitions.get(key)
        if previous is not None and previous != definition:
            raise ValueError(f"Bot version already registered: {definition.bot_id}@{definition.version}")
        self._definitions[key] = definition
        return definition

    def get(self, bot_id: str, version: int) -> BotDefinition:
        try:
            return self._definitions[(bot_id, version)]
        except KeyError as exc:
            raise KeyError(f"unknown Bot version: {bot_id}@{version}") from exc

    def list(self) -> list[BotDefinition]:
        return [self._definitions[key] for key in sorted(self._definitions)]

    def to_dict(self) -> list[dict[str, Any]]:
        return [definition.to_dict() for definition in self.list()]


def pallaskernels_bot(version: int = 1) -> BotDefinition:
    """Return the built-in, code-only PallasKernels workflow Bot."""
    return BotDefinition.from_dict(
        {
            "botId": "pallaskernels.full-workflow",
            "version": version,
            "name": "PallasKernels 全流程",
            "description": "精度对齐、代码约束、验收、LLOScope 与开源框架适配的可复用流程 Bot。",
            "domain": "kernel-optimization",
            "tags": ["pallaskernels", "precision", "lloscope", "framework-adaptation"],
            "visibility": "builtin",
            "soul": "以可复现证据驱动优化；代码约束和验收门禁优先于模型建议。",
            "memoryRef": "builtin:pallaskernels",
            "skills": [
                {"id": "precision-alignment", "name": "精度对齐"},
                {"id": "code-constraint-check", "name": "强代码约束校验与执行"},
                {"id": "acceptance", "name": "验收"},
                {"id": "lloscope", "name": "LLOScope"},
                {"id": "framework-adaptation", "name": "开源框架适配"},
            ],
            "constraints": {
                "mode": "strict",
                "network": "disabled",
                "allowAgentFallback": False,
                "allowDynamicDelegation": False,
                "requiredEvidence": ["code-check", "acceptance", "measurement"],
            },
            "executionPolicy": {
                "sandbox": "repository",
                "writeScope": "declared_paths",
                "requireCodeChecks": True,
                "requireAcceptance": True,
            },
            "executionMode": "code_only",
            "codeEntrypoint": "builtin:pallaskernels.full-workflow",
            "callableBots": [],
            "inputsSchema": {"type": "object", "required": ["repository", "objective"]},
            "outputsSchema": {"type": "object", "required": ["evidence", "acceptance"]},
            "acceptanceGate": {
                "mode": "both",
                "auto_checks": ["precision", "code_constraints", "lloscope", "framework"],
            },
            "metricsSchema": {"type": "object", "properties": {"speedup": {"type": "number"}}},
            "artifactsSchema": {"type": "object", "required": ["report", "evidence"]},
        }
    )


def builtin_catalog() -> BotCatalog:
    return BotCatalog((pallaskernels_bot(),))


def legacy_node_to_bot(node: Mapping[str, Any]) -> BotDefinition:
    """Keep old stage/strategy nodes as an input adapter only."""
    return BotDefinition.from_legacy_node(node)


def legacy_asset_to_skill(asset: Mapping[str, Any]) -> dict[str, Any]:
    """Represent an experience asset as a skill reference without coupling ownership."""
    return {
        "id": asset.get("id"),
        "version": asset.get("version", 1),
        "name": asset.get("title") or asset.get("module") or asset.get("id"),
        "kind": asset.get("kind", "skill"),
        "ref": f"{asset.get('id')}@{asset.get('version', 1)}",
    }


def adapt_graph(graph: Mapping[str, Any]) -> dict[str, Any]:
    """Add Bot views while retaining legacy graph/stage/node fields for old clients."""
    result = dict(graph)
    definitions: dict[tuple[str, int], dict[str, Any]] = {}
    instances: list[dict[str, Any]] = []
    for stage in graph.get("stages", ()):
        for node in stage.get("children", ()):
            definition = legacy_node_to_bot(node)
            definition_payload = definition.to_dict()
            definitions[(definition.bot_id, definition.version)] = definition_payload
            instance = BotTemplateInstance(
                id=f"{stage['id']}::{node.get('ref', definition.bot_id)}",
                bot_id=definition.bot_id,
                version=definition.version,
                depends_on=tuple(stage.get("requires", ())),
            ).to_dict()
            node["bot"] = definition_payload
            node["templateInstance"] = instance
            instances.append(instance)
    result["botDefinitions"] = list(definitions.values())
    result["templateInstances"] = instances
    return result


def http_payload(catalog: BotCatalog | None = None) -> dict[str, Any]:
    """Payload added to the existing /templates response for HTTP consumers."""
    return {"bots": (catalog or builtin_catalog()).to_dict()}
