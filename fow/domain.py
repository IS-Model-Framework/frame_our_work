from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import StrEnum
from typing import Any, Mapping
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def canonical_json(value: Any) -> str:
    return json.dumps(
        value, allow_nan=False, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )


def digest_json(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


class WorkStatus(StrEnum):
    DRAFT = "draft"
    CONTRACT_FROZEN = "contract_frozen"
    BASELINE_READY = "baseline_ready"
    SEARCHING = "searching"
    VERIFYING = "verifying"
    PAUSED = "paused"
    BLOCKED = "blocked"
    CANCELLED = "cancelled"
    WAITING_APPROVAL = "waiting_approval"
    NO_WINNER = "no_winner"
    ARCHIVED = "archived"
    EXPORTED = "exported"


class CandidateStatus(StrEnum):
    ADMITTED = "admitted"


class TrialStatus(StrEnum):
    RUNNING = "running"
    MEASURED = "measured"
    FAILED = "failed"


class EvidenceKind(StrEnum):
    ENVIRONMENT = "environment"
    BASELINE = "baseline"
    MEASUREMENT = "measurement"
    VERIFICATION = "verification"
    FAILURE = "failure"
    APPROVAL = "approval"
    SEARCH = "search_decision"


class ExecutionMode(StrEnum):
    AGENT = "agent"
    CODE_ONLY = "code_only"


ACCEPTANCE_MODES = {"none", "before_start", "after_finish", "both"}
_AVATAR_ID = re.compile(r"avatar-(?:0[1-9]|1[0-9]|20)\Z")
_CLOCK_TIME = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]\Z")


def _value(data: Mapping[str, Any], camel: str, snake: str, default=None):
    """Read the wire spelling first, while accepting Python-native names."""
    return data[camel] if camel in data else data.get(snake, default)


@dataclass(frozen=True)
class BotDefinition:
    """Reusable static Bot contract shared by agent and pure-code execution."""

    bot_id: str
    version: int
    name: str
    description: str = ""
    domain: str = ""
    tags: tuple[str, ...] = ()
    visibility: str = "private"
    soul: str = ""
    memory_ref: str | None = None
    skills: tuple[Any, ...] = ()
    constraints: Mapping[str, Any] = field(default_factory=dict)
    execution_policy: Mapping[str, Any] = field(default_factory=dict)
    execution_mode: str = ExecutionMode.AGENT.value
    agent: str | None = None
    agent_source: str | None = None
    model: str | None = None
    reasoning_effort: str | None = None
    code_entrypoint: str | None = None
    callable_bots: tuple[str, ...] = ()
    inputs_schema: Mapping[str, Any] = field(default_factory=dict)
    outputs_schema: Mapping[str, Any] = field(default_factory=dict)
    topology: Mapping[str, Any] = field(default_factory=dict)
    collaboration: Mapping[str, Any] = field(default_factory=dict)
    acceptance_gate: Mapping[str, Any] = field(
        default_factory=lambda: {"mode": "none", "auto_checks": ()}
    )
    metrics_schema: Mapping[str, Any] = field(default_factory=dict)
    artifacts_schema: Mapping[str, Any] = field(default_factory=dict)
    avatar_id: str = "avatar-01"
    memory_refresh_time: str | None = None
    memory_refresh_timezone: str | None = None
    owner_id: str | None = None
    created_by: str | None = None
    created_at: str | None = None
    can_edit: bool = False

    def __post_init__(self):
        if (
            not isinstance(self.bot_id, str)
            or not self.bot_id.strip()
            or type(self.version) is not int
            or self.version < 1
            or not isinstance(self.name, str)
            or not self.name.strip()
        ):
            raise ValueError("bot_id, version and name are required")
        mode = str(self.execution_mode)
        if mode not in {item.value for item in ExecutionMode}:
            raise ValueError(f"unsupported execution_mode: {mode}")
        if mode == ExecutionMode.CODE_ONLY.value:
            if self.agent is not None or not self.code_entrypoint:
                raise ValueError("code_only bots require code_entrypoint and no agent")
            if self.agent_source is not None or self.model is not None or self.reasoning_effort is not None:
                raise ValueError("code_only bots cannot carry agent runtime settings")
            if self.callable_bots:
                raise ValueError("code_only bots cannot dynamically delegate to other bots")
        elif not self.agent:
            raise ValueError("agent bots require an agent")
        gate_mode = self.acceptance_gate.get("mode", "none")
        if gate_mode not in ACCEPTANCE_MODES:
            raise ValueError(f"unsupported acceptance gate mode: {gate_mode}")
        if not isinstance(self.avatar_id, str) or not _AVATAR_ID.fullmatch(self.avatar_id):
            raise ValueError("avatar_id must be avatar-01 through avatar-20")
        if self.memory_refresh_time is not None and (
            not isinstance(self.memory_refresh_time, str)
            or not _CLOCK_TIME.fullmatch(self.memory_refresh_time)
        ):
            raise ValueError("memory_refresh_time must be HH:MM or null")
        if self.memory_refresh_timezone is not None:
            if not isinstance(self.memory_refresh_timezone, str) or not self.memory_refresh_timezone.strip():
                raise ValueError("memory_refresh_timezone must be an IANA timezone")
            try:
                ZoneInfo(self.memory_refresh_timezone)
            except ZoneInfoNotFoundError as exc:
                raise ValueError("memory_refresh_timezone must be an IANA timezone") from exc
        if self.memory_refresh_time is not None and self.memory_refresh_timezone is None:
            raise ValueError("memory_refresh_timezone is required when memory refresh is enabled")
        if type(self.can_edit) is not bool:
            raise ValueError("can_edit must be a boolean")
        for value, name in ((self.owner_id, "owner_id"), (self.created_by, "created_by")):
            if value is not None and (not isinstance(value, str) or not value.strip()):
                raise ValueError(f"{name} must be a non-empty string or null")
        if self.created_at is not None:
            if not isinstance(self.created_at, str):
                raise ValueError("created_at must be an ISO timestamp or null")
            try:
                datetime.fromisoformat(self.created_at.replace("Z", "+00:00"))
            except ValueError as exc:
                raise ValueError("created_at must be an ISO timestamp or null") from exc

    @property
    def runtime(self) -> dict[str, str | None]:
        return {
            "agentSource": self.agent_source,
            "model": self.model,
            "reasoningEffort": self.reasoning_effort,
        }

    @property
    def memory_refresh_enabled(self) -> bool:
        return self.memory_refresh_time is not None

    @classmethod
    def from_dict(cls, data: Mapping[str, Any], *, trusted_metadata: bool = False) -> "BotDefinition":
        mode = _value(data, "executionMode", "execution_mode", ExecutionMode.AGENT.value)
        runtime = data.get("runtime", {})
        metadata = data if trusted_metadata else {}
        can_edit = _value(metadata, "canEdit", "can_edit", metadata.get("editable", False))
        if type(can_edit) is not bool:
            raise ValueError("can_edit must be a boolean")
        return cls(
            bot_id=_value(data, "botId", "bot_id"),
            version=int(data["version"]),
            name=data["name"],
            description=data.get("description", ""),
            domain=data.get("domain", ""),
            tags=tuple(data.get("tags", ())),
            visibility=data.get("visibility", "private"),
            soul=data.get("soul", ""),
            memory_ref=_value(data, "memoryRef", "memory_ref"),
            skills=tuple(data.get("skills", ())),
            constraints=data.get("constraints", {}),
            execution_policy=_value(data, "executionPolicy", "execution_policy", {}),
            execution_mode=mode,
            agent=data.get("agent"),
            agent_source=_value(data, "agentSource", "agent_source", runtime.get("agentSource")),
            model=data.get("model", runtime.get("model")),
            reasoning_effort=_value(
                data, "reasoningEffort", "reasoning_effort", runtime.get("reasoningEffort")
            ),
            code_entrypoint=_value(data, "codeEntrypoint", "code_entrypoint"),
            callable_bots=tuple(_value(data, "callableBots", "callable_bots", ())),
            inputs_schema=_value(data, "inputsSchema", "inputs_schema", {}),
            outputs_schema=_value(data, "outputsSchema", "outputs_schema", {}),
            topology=data.get("topology", {}),
            collaboration=data.get("collaboration", {}),
            acceptance_gate=_value(data, "acceptanceGate", "acceptance_gate", {"mode": "none"}),
            metrics_schema=_value(data, "metricsSchema", "metrics_schema", {}),
            artifacts_schema=_value(data, "artifactsSchema", "artifacts_schema", {}),
            avatar_id=_value(data, "avatar", "avatar_id", data.get("avatarId", "avatar-01")),
            memory_refresh_time=_value(data, "memoryRefreshTime", "memory_refresh_time"),
            memory_refresh_timezone=_value(
                data, "memoryRefreshTimezone", "memory_refresh_timezone"
            ),
            owner_id=_value(metadata, "owner", "owner_id", metadata.get("ownerId")),
            created_by=_value(metadata, "createdBy", "created_by"),
            created_at=_value(metadata, "createdAt", "created_at"),
            can_edit=can_edit,
        )

    @classmethod
    def from_server_dict(cls, data: Mapping[str, Any]) -> "BotDefinition":
        """Parse a trusted server projection, including owner and edit metadata."""
        return cls.from_dict(data, trusted_metadata=True)

    @classmethod
    def from_legacy_node(cls, node: Mapping[str, Any]) -> "BotDefinition":
        """Map the pre-Bot stage/node shape without changing its execution meaning."""
        agent = node.get("agent")
        mode = node.get("executionMode", node.get("execution_mode"))
        mode = mode or (ExecutionMode.AGENT.value if agent else ExecutionMode.CODE_ONLY.value)
        source = node.get("source") or node.get("codeEntrypoint") or node.get("code_entrypoint")
        return cls(
            bot_id=str(node["id"]),
            version=int(node.get("version", 1)),
            name=str(node.get("name", node["id"])),
            description=str(node.get("skill", "")),
            domain="legacy-stage-node",
            tags=("legacy",),
            skills=tuple(node.get("skills", ())),
            constraints={"skill": node.get("skill", "")},
            execution_policy={"source": "legacy-node"},
            execution_mode=mode,
            agent=agent,
            agent_source=node.get("agentSource", node.get("agent_source")),
            model=node.get("model"),
            reasoning_effort=node.get("reasoningEffort", node.get("reasoning_effort")),
            code_entrypoint=source if mode == ExecutionMode.CODE_ONLY.value else None,
            callable_bots=tuple(node.get("callableBots", node.get("callable_bots", ()))),
            inputs_schema=node.get("inputs", {}),
            outputs_schema=node.get("outputs", {}),
            topology={"legacySource": node.get("source")},
            acceptance_gate={"mode": "none", "auto_checks": ()},
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "botId": self.bot_id,
            "version": self.version,
            "name": self.name,
            "description": self.description,
            "domain": self.domain,
            "tags": list(self.tags),
            "visibility": self.visibility,
            "soul": self.soul,
            "memoryRef": self.memory_ref,
            "skills": list(self.skills),
            "constraints": dict(self.constraints),
            "executionPolicy": dict(self.execution_policy),
            "executionMode": self.execution_mode,
            "agent": self.agent,
            "runtime": {
                "agentSource": self.agent_source,
                "model": self.model,
                "reasoningEffort": self.reasoning_effort,
            },
            "codeEntrypoint": self.code_entrypoint,
            "callableBots": list(self.callable_bots),
            "inputsSchema": dict(self.inputs_schema),
            "outputsSchema": dict(self.outputs_schema),
            "topology": dict(self.topology),
            "collaboration": dict(self.collaboration),
            "acceptanceGate": dict(self.acceptance_gate),
            "metricsSchema": dict(self.metrics_schema),
            "artifactsSchema": dict(self.artifacts_schema),
            "avatar": self.avatar_id,
            "avatarId": self.avatar_id,
            "avatar_id": self.avatar_id,
            "memory_refresh_time": self.memory_refresh_time,
            "memory_refresh_timezone": self.memory_refresh_timezone,
            "memoryRefreshTime": self.memory_refresh_time,
            "memoryRefreshTimezone": self.memory_refresh_timezone,
            "owner": self.owner_id,
            "owner_id": self.owner_id,
            "createdBy": self.created_by,
            "created_by": self.created_by,
            "createdAt": self.created_at,
            "created_at": self.created_at,
            "canEdit": self.can_edit,
            "can_edit": self.can_edit,
            "editable": self.can_edit,
        }


@dataclass(frozen=True)
class RunBot:
    """Runtime identity; effective agent settings are captured per invocation."""

    run_id: str
    invocation_id: str
    bot_id: str
    version: int
    status: str
    parent_invocation_id: str | None = None
    artifact_refs: tuple[str, ...] = ()
    metrics_ref: str | None = None
    review_refs: tuple[str, ...] = ()
    effective_agent: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self):
        if not all(isinstance(value, str) and value.strip() for value in (self.run_id, self.invocation_id, self.bot_id)):
            raise ValueError("run_id, invocation_id and bot_id are required")
        if type(self.version) is not int or self.version < 1 or not isinstance(self.status, str):
            raise ValueError("version must be positive")

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "RunBot":
        return cls(
            run_id=_value(data, "runId", "run_id"),
            invocation_id=_value(data, "invocationId", "invocation_id"),
            bot_id=_value(data, "botId", "bot_id"),
            version=int(data["version"]),
            status=data["status"],
            parent_invocation_id=_value(data, "parentInvocationId", "parent_invocation_id"),
            artifact_refs=tuple(_value(data, "artifactRefs", "artifact_refs", ())),
            metrics_ref=_value(data, "metricsRef", "metrics_ref"),
            review_refs=tuple(_value(data, "reviewRefs", "review_refs", ())),
            effective_agent=_value(data, "effectiveAgent", "effective_agent", {}),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "runId": self.run_id,
            "invocationId": self.invocation_id,
            "botId": self.bot_id,
            "version": self.version,
            "status": self.status,
            "parentInvocationId": self.parent_invocation_id,
            "artifactRefs": list(self.artifact_refs),
            "metricsRef": self.metrics_ref,
            "reviewRefs": list(self.review_refs),
            "effectiveAgent": dict(self.effective_agent),
        }


@dataclass(frozen=True)
class BotTemplateInstance:
    id: str
    bot_id: str
    version: int
    depends_on: tuple[str, ...] = ()
    on_enter: tuple[Any, ...] = ()
    on_exit: tuple[Any, ...] = ()

    def __post_init__(self):
        if (
            not all(isinstance(value, str) and value.strip() for value in (self.id, self.bot_id))
            or type(self.version) is not int
            or self.version < 1
        ):
            raise ValueError("template instance id, bot_id and version are required")

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "BotTemplateInstance":
        return cls(
            id=data["id"],
            bot_id=_value(data, "botId", "bot_id"),
            version=int(data["version"]),
            depends_on=tuple(_value(data, "dependsOn", "depends_on", ())),
            on_enter=tuple(_value(data, "onEnter", "on_enter", ())),
            on_exit=tuple(_value(data, "onExit", "on_exit", ())),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "botId": self.bot_id,
            "version": self.version,
            "dependsOn": list(self.depends_on),
            "onEnter": list(self.on_enter),
            "onExit": list(self.on_exit),
        }


def normalize_bot_definition(data: Mapping[str, Any]) -> BotDefinition:
    return BotDefinition.from_dict(data)


def normalize_legacy_node(node: Mapping[str, Any]) -> dict[str, Any]:
    """Expose a legacy node as the new static Bot shape for old callers."""
    return BotDefinition.from_legacy_node(node).to_dict()


@dataclass(frozen=True)
class RepositoryBinding:
    binding_id: str
    team_id: str
    name: str
    root: str
    revision: str
    allowed_paths: tuple[str, ...] = ()
    execution_profile_id: str = "pallas-sim-v2"


@dataclass(frozen=True)
class WorkContract:
    contract_version: int
    work_id: str
    objective: str
    success_metric: str
    target_ratio: float
    repository_binding_id: str
    base_revision: str
    execution_profile_id: str
    target_paths: tuple[str, ...]
    immutable_paths: tuple[str, ...]
    workload: Mapping[str, Any]
    invariants: Mapping[str, Any]
    budget: Mapping[str, Any]
    approval_policy: Mapping[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @property
    def digest(self) -> str:
        return digest_json(self.to_dict())


@dataclass(frozen=True)
class CandidateSpec:
    candidate_id: str
    work_id: str
    contract_digest: str
    kind: str
    payload: Mapping[str, Any]
    source_experience_ids: tuple[str, ...] = ()
    expected_effect: str = ""
    risk: str = "medium"
    estimated_cost: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @property
    def digest(self) -> str:
        return digest_json(self.to_dict())


@dataclass(frozen=True)
class Receipt:
    receipt_id: str
    kind: str
    work_id: str
    trial_id: str | None
    contract_digest: str
    candidate_digest: str | None
    profile_id: str
    metrics: Mapping[str, Any]
    invariants: Mapping[str, Any]
    trusted: bool
    signer: str
    created_at: str = field(default_factory=utc_now)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @property
    def digest(self) -> str:
        return digest_json(self.to_dict())
