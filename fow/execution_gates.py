"""Bounded execution gates for orchestration work.

The gate is deliberately side-effect free until ``dispatch_local`` is called.
Remote dispatch and release only authorize a plan; an external adapter must
perform those actions explicitly after this policy has accepted the request.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Any, Callable, Mapping

from .domain import digest_json, utc_now


class GateError(ValueError):
    """A request violates the execution gate contract."""


class GateStage(StrEnum):
    OBSERVE = "observe"
    SUGGEST = "suggest"
    DISPATCH_LOCAL = "dispatch-local"
    DISPATCH_REMOTE = "dispatch-remote"
    RELEASE = "release"
    BLOCKED = "blocked"
    ROLLED_BACK = "rolled-back"


_KNOWN_AUTHORITIES = frozenset(
    {"observer", "reviewer", "operator", "remote-operator", "release-manager"}
)
_APPROVAL_AUTHORITIES = {
    "local": frozenset({"operator", "release-manager"}),
    "remote": frozenset({"remote-operator", "release-manager"}),
    "release": frozenset({"release-manager"}),
}


def _text(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise GateError(f"{name} must be a non-empty string")
    return value


@dataclass(frozen=True)
class RollbackPlan:
    """The named recovery action required before any mutating dispatch."""

    action: str
    checkpoint: str

    def __post_init__(self) -> None:
        _text(self.action, "rollback action")
        _text(self.checkpoint, "rollback checkpoint")

    @property
    def digest(self) -> str:
        return digest_json({"action": self.action, "checkpoint": self.checkpoint})

    def to_dict(self) -> dict[str, str]:
        return {"action": self.action, "checkpoint": self.checkpoint, "digest": self.digest}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "RollbackPlan":
        return cls(action=data["action"], checkpoint=data["checkpoint"])


@dataclass(frozen=True)
class Approval:
    scope: str
    actor: str
    authority: str
    evidence_digest: str
    environment_digest: str
    rollback_digest: str
    approved_at: str = field(default_factory=utc_now)

    def __post_init__(self) -> None:
        if self.scope not in _APPROVAL_AUTHORITIES:
            raise GateError("approval scope must be local, remote or release")
        _text(self.actor, "approval actor")
        if self.authority not in _KNOWN_AUTHORITIES:
            raise GateError("unknown approval authority")
        if self.authority not in _APPROVAL_AUTHORITIES[self.scope]:
            raise GateError(f"authority cannot approve {self.scope} dispatch")
        for value, name in (
            (self.evidence_digest, "approval evidence digest"),
            (self.environment_digest, "approval environment digest"),
            (self.rollback_digest, "approval rollback digest"),
        ):
            _text(value, name)

    def to_dict(self) -> dict[str, str]:
        return {
            "scope": self.scope,
            "actor": self.actor,
            "authority": self.authority,
            "evidenceDigest": self.evidence_digest,
            "environmentDigest": self.environment_digest,
            "rollbackDigest": self.rollback_digest,
            "approvedAt": self.approved_at,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Approval":
        return cls(
            scope=data["scope"],
            actor=data["actor"],
            authority=data["authority"],
            evidence_digest=data["evidenceDigest"],
            environment_digest=data["environmentDigest"],
            rollback_digest=data["rollbackDigest"],
            approved_at=data.get("approvedAt", utc_now()),
        )


@dataclass(frozen=True)
class GateAudit:
    sequence: int
    action: str
    from_stage: str | None
    to_stage: str
    actor: str
    authority: str
    evidence_digest: str | None
    environment_digest: str | None
    detail_digest: str
    created_at: str = field(default_factory=utc_now)

    def to_dict(self) -> dict[str, Any]:
        return {
            "sequence": self.sequence,
            "action": self.action,
            "fromStage": self.from_stage,
            "toStage": self.to_stage,
            "actor": self.actor,
            "authority": self.authority,
            "evidenceDigest": self.evidence_digest,
            "environmentDigest": self.environment_digest,
            "detailDigest": self.detail_digest,
            "createdAt": self.created_at,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "GateAudit":
        return cls(
            sequence=int(data["sequence"]),
            action=data["action"],
            from_stage=data.get("fromStage"),
            to_stage=data["toStage"],
            actor=data["actor"],
            authority=data["authority"],
            evidence_digest=data.get("evidenceDigest"),
            environment_digest=data.get("environmentDigest"),
            detail_digest=data["detailDigest"],
            created_at=data.get("createdAt", utc_now()),
        )


@dataclass(frozen=True)
class GateState:
    run_id: str
    stage: GateStage | None = None
    evidence_digest: str | None = None
    evidence_id: str | None = None
    environment_digest: str | None = None
    suggestion_digest: str | None = None
    approval: Approval | None = None
    approvals: tuple[Approval, ...] = ()
    rollback: RollbackPlan | None = None
    blocked_reason: str | None = None
    result_digest: str | None = None
    audit: tuple[GateAudit, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "runId": self.run_id,
            "stage": self.stage.value if self.stage else None,
            "evidenceDigest": self.evidence_digest,
            "evidenceId": self.evidence_id,
            "environmentDigest": self.environment_digest,
            "suggestionDigest": self.suggestion_digest,
            "approval": self.approval.to_dict() if self.approval else None,
            "approvals": [item.to_dict() for item in self.approvals],
            "rollback": self.rollback.to_dict() if self.rollback else None,
            "blockedReason": self.blocked_reason,
            "resultDigest": self.result_digest,
            "audit": [entry.to_dict() for entry in self.audit],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "GateState":
        stage = data.get("stage")
        raw_approvals = data.get("approvals") or []
        approvals = tuple(Approval.from_dict(item) for item in raw_approvals)
        latest = data.get("approval")
        return cls(
            run_id=data["runId"],
            stage=GateStage(stage) if stage else None,
            evidence_digest=data.get("evidenceDigest"),
            evidence_id=data.get("evidenceId"),
            environment_digest=data.get("environmentDigest"),
            suggestion_digest=data.get("suggestionDigest"),
            approval=Approval.from_dict(latest) if latest else (approvals[-1] if approvals else None),
            approvals=approvals,
            rollback=RollbackPlan.from_dict(data["rollback"]) if data.get("rollback") else None,
            blocked_reason=data.get("blockedReason"),
            result_digest=data.get("resultDigest"),
            audit=tuple(GateAudit.from_dict(item) for item in data.get("audit", ())),
        )


class ExecutionGate:
    """Enforce bounded transitions and retain an append-only audit trail."""

    def __init__(self, run_id: str, *, state: GateState | None = None):
        self.run_id = _text(run_id, "run id")
        if state is not None and state.run_id != self.run_id:
            raise GateError("state run id does not match gate run id")
        self.state = state or GateState(run_id=self.run_id)

    def _audit(
        self,
        action: str,
        to_stage: GateStage,
        *,
        actor: str,
        authority: str,
        detail: Mapping[str, Any] | None = None,
        evidence_digest: str | None = None,
        environment_digest: str | None = None,
    ) -> None:
        _text(actor, "actor")
        if authority not in _KNOWN_AUTHORITIES:
            raise GateError("unknown authority")
        entry = GateAudit(
            sequence=len(self.state.audit) + 1,
            action=action,
            from_stage=self.state.stage.value if self.state.stage else None,
            to_stage=to_stage.value,
            actor=actor,
            authority=authority,
            evidence_digest=evidence_digest,
            environment_digest=environment_digest,
            detail_digest=digest_json(dict(detail or {})),
        )
        self.state = replace(self.state, audit=(*self.state.audit, entry), stage=to_stage)

    def observe(
        self,
        evidence: Mapping[str, Any],
        *,
        evidence_id: str,
        environment_digest: str,
        actor: str,
        authority: str = "observer",
    ) -> GateState:
        if not isinstance(evidence, Mapping) or not evidence:
            raise GateError("observation evidence must be a non-empty object")
        _text(evidence_id, "evidence id")
        _text(environment_digest, "environment digest")
        if authority not in _KNOWN_AUTHORITIES:
            raise GateError("unknown authority")
        if self.state.stage == GateStage.BLOCKED and environment_digest == self.state.environment_digest:
            raise GateError("blocked work requires new environment evidence before re-observation")
        digest = digest_json(dict(evidence))
        self.state = replace(
            self.state,
            evidence_digest=digest,
            evidence_id=evidence_id,
            environment_digest=environment_digest,
            suggestion_digest=None,
            approval=None,
            approvals=(),
            rollback=None,
            blocked_reason=None,
            result_digest=None,
        )
        self._audit(
            "observe" if self.state.stage is None else "re-observe",
            GateStage.OBSERVE,
            actor=actor,
            authority=authority,
            detail={"evidenceId": evidence_id},
            evidence_digest=digest,
            environment_digest=environment_digest,
        )
        return self.state

    def suggest(
        self,
        suggestion: Mapping[str, Any],
        *,
        actor: str,
        authority: str = "reviewer",
    ) -> GateState:
        if self.state.stage != GateStage.OBSERVE or not self.state.evidence_digest:
            raise GateError("suggest requires current observation evidence")
        if not isinstance(suggestion, Mapping) or not suggestion:
            raise GateError("suggestion must be a non-empty object")
        suggestion_digest = digest_json(dict(suggestion))
        self.state = replace(self.state, suggestion_digest=suggestion_digest)
        self._audit(
            "suggest",
            GateStage.SUGGEST,
            actor=actor,
            authority=authority,
            detail={"suggestionDigest": suggestion_digest},
            evidence_digest=self.state.evidence_digest,
            environment_digest=self.state.environment_digest,
        )
        return self.state

    def approve(
        self,
        scope: str,
        *,
        actor: str,
        authority: str,
        rollback: RollbackPlan,
        evidence_digest: str | None = None,
        environment_digest: str | None = None,
    ) -> GateState:
        if self.state.stage not in {GateStage.SUGGEST, GateStage.DISPATCH_LOCAL, GateStage.DISPATCH_REMOTE} or not self.state.suggestion_digest:
            raise GateError("approval requires a current suggestion")
        if self.state.stage == GateStage.DISPATCH_LOCAL and scope != "remote":
            raise GateError("only remote approval may follow local dispatch")
        if self.state.stage == GateStage.DISPATCH_REMOTE and scope != "release":
            raise GateError("only release approval may follow remote authorization")
        if not isinstance(rollback, RollbackPlan):
            raise GateError("approval requires a rollback plan")
        approval = Approval(
            scope=scope,
            actor=actor,
            authority=authority,
            evidence_digest=evidence_digest or self.state.evidence_digest or "",
            environment_digest=environment_digest or self.state.environment_digest or "",
            rollback_digest=rollback.digest,
        )
        if approval.evidence_digest != self.state.evidence_digest:
            raise GateError("approval evidence does not match current observation")
        if approval.environment_digest != self.state.environment_digest:
            raise GateError("approval environment does not match current observation")
        self.state = replace(
            self.state,
            approval=approval,
            approvals=(*self.state.approvals, approval),
            rollback=rollback,
        )
        approval_stage = self.state.stage or GateStage.SUGGEST
        self._audit(
            f"approve:{scope}",
            approval_stage,
            actor=actor,
            authority=authority,
            detail={"approval": approval.to_dict()},
            evidence_digest=approval.evidence_digest,
            environment_digest=approval.environment_digest,
        )
        return self.state

    def _check_dispatch(self, scope: str, environment_digest: str) -> Approval:
        allowed_stages = {GateStage.SUGGEST, GateStage.DISPATCH_LOCAL}
        if scope == "release":
            allowed_stages = {GateStage.DISPATCH_REMOTE}
        if self.state.stage not in allowed_stages:
            raise GateError(f"{scope} dispatch is not allowed from {self.state.stage or 'empty'}")
        approval = next(
            (item for item in reversed(self.state.approvals) if item.scope == scope),
            self.state.approval if self.state.approval and self.state.approval.scope == scope else None,
        )
        if not approval or approval.scope != scope:
            raise GateError(f"{scope} dispatch requires matching approval")
        if environment_digest != self.state.environment_digest:
            raise GateError("execution environment does not match approved evidence")
        if not self.state.rollback or approval.rollback_digest != self.state.rollback.digest:
            raise GateError("execution requires the approved rollback plan")
        return approval

    def dispatch_local(
        self,
        *,
        environment_digest: str,
        actor: str,
        authority: str,
        execute: Callable[[], Any],
        rollback: Callable[[RollbackPlan], Any],
    ) -> GateState:
        approval = self._check_dispatch("local", environment_digest)
        if approval.actor != actor or approval.authority != authority:
            raise GateError("dispatch actor or authority does not match approval")
        try:
            result = execute()
        except Exception as exc:
            try:
                rollback(self.state.rollback)  # type: ignore[arg-type]
                rollback_detail = {"rollback": "completed"}
            except Exception as rollback_exc:
                rollback_detail = {"rollback": "failed", "error": type(rollback_exc).__name__}
            self.state = replace(self.state, blocked_reason=f"local dispatch failed: {type(exc).__name__}")
            self._audit(
                "dispatch-local-failed",
                GateStage.BLOCKED,
                actor=actor,
                authority=authority,
                detail={"error": type(exc).__name__, **rollback_detail},
                evidence_digest=self.state.evidence_digest,
                environment_digest=environment_digest,
            )
            raise GateError("local dispatch failed; work is blocked and cannot be silently retried") from exc
        self.state = replace(self.state, result_digest=digest_json(result))
        self._audit(
            "dispatch-local",
            GateStage.DISPATCH_LOCAL,
            actor=actor,
            authority=authority,
            detail={"resultDigest": self.state.result_digest},
            evidence_digest=self.state.evidence_digest,
            environment_digest=environment_digest,
        )
        return self.state

    def authorize_remote(self, *, environment_digest: str, actor: str, authority: str) -> GateState:
        approval = self._check_dispatch("remote", environment_digest)
        if approval.actor != actor or approval.authority != authority:
            raise GateError("remote authorization actor or authority does not match approval")
        self._audit(
            "authorize-remote",
            GateStage.DISPATCH_REMOTE,
            actor=actor,
            authority=authority,
            detail={"started": False},
            evidence_digest=self.state.evidence_digest,
            environment_digest=environment_digest,
        )
        return self.state

    def authorize_release(self, *, environment_digest: str, actor: str, authority: str) -> GateState:
        if self.state.stage != GateStage.DISPATCH_REMOTE:
            raise GateError("release authorization requires controlled remote dispatch authorization")
        approval = next(
            (item for item in reversed(self.state.approvals) if item.scope == "release"),
            None,
        )
        if not approval or approval.scope != "release":
            raise GateError("release authorization requires release approval")
        if approval.actor != actor or approval.authority != authority:
            raise GateError("release authorization actor or authority does not match approval")
        if environment_digest != self.state.environment_digest:
            raise GateError("release environment does not match approved evidence")
        self._audit(
            "authorize-release",
            GateStage.RELEASE,
            actor=actor,
            authority=authority,
            detail={"started": False},
            evidence_digest=self.state.evidence_digest,
            environment_digest=environment_digest,
        )
        return self.state

    def block(self, reason: str, *, actor: str, authority: str) -> GateState:
        _text(reason, "block reason")
        self.state = replace(self.state, blocked_reason=reason)
        self._audit("block", GateStage.BLOCKED, actor=actor, authority=authority, detail={"reason": reason})
        return self.state

    def rollback(self, *, actor: str, authority: str, apply: Callable[[RollbackPlan], Any]) -> GateState:
        if self.state.stage not in {GateStage.DISPATCH_LOCAL, GateStage.DISPATCH_REMOTE, GateStage.RELEASE}:
            raise GateError("rollback requires an authorized or completed dispatch")
        if authority not in {"operator", "remote-operator", "release-manager"}:
            raise GateError("authority cannot roll back execution")
        if not self.state.rollback:
            raise GateError("rollback plan is missing")
        apply(self.state.rollback)
        self._audit("rollback", GateStage.ROLLED_BACK, actor=actor, authority=authority, detail={"rollback": self.state.rollback.to_dict()})
        return self.state

