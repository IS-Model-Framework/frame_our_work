"""Bounded persistent-run control plane."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any, Callable

from .domain import digest_json
from .execution_gates import ExecutionGate, GateError, GateStage, GateState, RollbackPlan
from .store import FowStore, StoreError


class PersistentRunController:
    """Record worker observations without dispatching or mutating the task graph."""

    def __init__(self, store: FowStore, *, allow_remote: bool = False, allow_release: bool = False):
        self.store = store
        self.allow_remote = allow_remote
        self.allow_release = allow_release

    def create(self, **kwargs: Any) -> dict[str, Any]:
        return self.store.create_persistent_run(**kwargs)

    def worker_finished(
        self,
        run_id: str,
        *,
        task_id: str,
        status: str = "succeeded",
        result: Mapping[str, Any] | None = None,
        next_actions: Iterable[Any] = (),
        artifact_refs: Iterable[Any] = (),
        reason: str | None = None,
        review_checkpoint: Mapping[str, Any] | None = None,
        event_id: str | None = None,
        actor: str = "worker",
        team_id: str | None = None,
    ) -> dict[str, Any]:
        event_id = event_id or f"{run_id}:{task_id}:finished"
        event = self.store.append_persistent_run_event(
            run_id,
            {
                "eventId": event_id,
                "eventType": "worker_finished",
                "taskId": task_id,
                "actor": actor,
                "data": {
                    "taskId": task_id,
                    "status": status,
                    "result": dict(result or {}),
                    "nextActions": list(next_actions),
                    "artifactRefs": list(artifact_refs),
                    "reason": reason,
                    "reviewCheckpoint": review_checkpoint,
                },
            },
            team_id,
        )
        if event["failureReason"]:
            raise StoreError(event["failureReason"])
        if event["processedAt"]:
            return self.store.reconcile_persistent_run(run_id, team_id)
        try:
            return self.store.reconcile_persistent_run(run_id, team_id)
        except StoreError as exc:
            self.store.fail_persistent_run_event(run_id, event_id, str(exc), team_id)
            raise

    def heartbeat(self, run_id: str, **kwargs: Any) -> dict[str, Any]:
        return self.store.heartbeat_persistent_run(run_id, **kwargs)

    def review_checkpoint(
        self,
        run_id: str,
        *,
        status: str,
        payload: Mapping[str, Any] | None = None,
        task_id: str | None = None,
        event_id: str | None = None,
        actor: str = "reviewer",
        team_id: str | None = None,
    ) -> dict[str, Any]:
        event_id = event_id or f"{run_id}:review:{status}"
        self.store.append_persistent_run_event(
            run_id,
            {
                "eventId": event_id,
                "eventType": "review_checkpoint",
                "taskId": task_id,
                "actor": actor,
                "data": {"status": status, **dict(payload or {})},
            },
            team_id,
        )
        return self.store.reconcile_persistent_run(run_id, team_id)

    def reconcile(self, run_id: str, team_id: str | None = None) -> dict[str, Any]:
        return self.store.reconcile_persistent_run(run_id, team_id)

    def pause(self, run_id: str, team_id: str | None = None) -> dict[str, Any]:
        return self.store.transition_persistent_run(run_id, "pause", team_id)

    def resume(self, run_id: str, team_id: str | None = None) -> dict[str, Any]:
        return self.store.transition_persistent_run(run_id, "resume", team_id)

    def cancel(self, run_id: str, team_id: str | None = None) -> dict[str, Any]:
        return self.store.transition_persistent_run(run_id, "cancel", team_id)

    def _gate(self, run_id: str, team_id: str | None = None) -> ExecutionGate:
        data = self.store.get_persistent_run(run_id, team_id).get("gate") or {}
        return ExecutionGate(run_id, state=GateState.from_dict(data)) if data else ExecutionGate(run_id)

    def _gate_event_exists(
        self,
        run_id: str,
        event_id: str,
        event_type: str,
        actor: str,
        data: Mapping[str, Any],
        team_id: str | None,
    ) -> bool:
        existing = next(
            (item for item in self.store.get_persistent_run_events(run_id, team_id) if item["eventId"] == event_id),
            None,
        )
        if existing is None:
            return False
        if (
            existing["eventType"] != event_type
            or existing["actor"] != actor
            or existing["data"] != dict(data)
        ):
            raise StoreError("gate event id is already used by a different command")
        return True

    def _persist_gate(self, gate: ExecutionGate, team_id: str | None = None) -> dict[str, Any]:
        return self.store.save_persistent_gate(gate.run_id, gate.state.to_dict(), team_id)

    def _gate_transition(
        self,
        run_id: str,
        *,
        event_id: str,
        event_type: str,
        actor: str,
        event_data: Mapping[str, Any],
        transition: Callable[[ExecutionGate], Any],
        team_id: str | None,
        persist_blocked_failure: bool = False,
    ) -> dict[str, Any]:
        failure: GateError | None = None
        with self.store.write():
            if self._gate_event_exists(run_id, event_id, event_type, actor, event_data, team_id):
                return self.store.get_persistent_run(run_id, team_id)
            gate = self._gate(run_id, team_id)
            try:
                transition(gate)
            except GateError as exc:
                if not persist_blocked_failure or gate.state.stage != GateStage.BLOCKED:
                    raise
                self._persist_gate(gate, team_id)
                self.store.append_persistent_run_event(
                    run_id,
                    {"eventId": event_id, "eventType": event_type, "actor": actor, "data": dict(event_data)},
                    team_id,
                )
                failure = exc
            else:
                state = self._persist_gate(gate, team_id)
                self.store.append_persistent_run_event(
                    run_id,
                    {"eventId": event_id, "eventType": event_type, "actor": actor, "data": dict(event_data)},
                    team_id,
                )
        if failure is not None:
            raise failure
        return state

    def observe(
        self,
        run_id: str,
        evidence: Mapping[str, Any],
        *,
        evidence_id: str,
        environment_digest: str,
        actor: str,
        authority: str = "observer",
        event_id: str | None = None,
        team_id: str | None = None,
    ) -> dict[str, Any]:
        event_id = event_id or f"{run_id}:gate:observe:{evidence_id}"
        event_data = {
            "evidenceId": evidence_id,
            "evidenceDigest": digest_json(dict(evidence)),
            "environmentDigest": environment_digest,
            "authority": authority,
        }
        return self._gate_transition(
            run_id,
            event_id=event_id,
            event_type="gate.observe",
            actor=actor,
            event_data=event_data,
            transition=lambda gate: gate.observe(
                evidence,
                evidence_id=evidence_id,
                environment_digest=environment_digest,
                actor=actor,
                authority=authority,
            ),
            team_id=team_id,
        )

    def suggest(
        self,
        run_id: str,
        suggestion: Mapping[str, Any],
        *,
        actor: str,
        authority: str = "reviewer",
        event_id: str | None = None,
        team_id: str | None = None,
    ) -> dict[str, Any]:
        event_id = event_id or f"{run_id}:gate:suggest:{digest_json(dict(suggestion))}"
        event_data = {"suggestion": dict(suggestion), "authority": authority}
        return self._gate_transition(
            run_id,
            event_id=event_id,
            event_type="gate.suggest",
            actor=actor,
            event_data=event_data,
            transition=lambda gate: gate.suggest(suggestion, actor=actor, authority=authority),
            team_id=team_id,
        )

    def approve(
        self,
        run_id: str,
        *,
        scope: str,
        actor: str,
        authority: str,
        rollback: RollbackPlan,
        event_id: str | None = None,
        team_id: str | None = None,
    ) -> dict[str, Any]:
        event_id = event_id or f"{run_id}:gate:approve:{scope}:{rollback.digest}"
        event_data = {"scope": scope, "authority": authority, "rollback": rollback.to_dict()}
        return self._gate_transition(
            run_id,
            event_id=event_id,
            event_type=f"gate.approve:{scope}",
            actor=actor,
            event_data=event_data,
            transition=lambda gate: gate.approve(scope, actor=actor, authority=authority, rollback=rollback),
            team_id=team_id,
        )

    def dispatch_local(
        self,
        run_id: str,
        *,
        environment_digest: str,
        actor: str,
        authority: str,
        execute: Callable[[], Any],
        rollback: Callable[[RollbackPlan], Any],
        event_id: str | None = None,
        team_id: str | None = None,
    ) -> dict[str, Any]:
        event_id = event_id or f"{run_id}:gate:dispatch-local:{environment_digest}"
        event_data = {"environmentDigest": environment_digest, "authority": authority}
        return self._gate_transition(
            run_id,
            event_id=event_id,
            event_type="gate.dispatch-local",
            actor=actor,
            event_data=event_data,
            transition=lambda gate: gate.dispatch_local(
                environment_digest=environment_digest,
                actor=actor,
                authority=authority,
                execute=execute,
                rollback=rollback,
            ),
            team_id=team_id,
            persist_blocked_failure=True,
        )

    def authorize_remote(self, run_id: str, *, actor: str, authority: str, event_id: str | None = None, team_id: str | None = None) -> dict[str, Any]:
        return self._disabled_transition(run_id, "dispatch-remote", actor, authority, event_id, team_id, self.allow_remote)

    def authorize_release(self, run_id: str, *, actor: str, authority: str, event_id: str | None = None, team_id: str | None = None) -> dict[str, Any]:
        return self._disabled_transition(run_id, "release", actor, authority, event_id, team_id, self.allow_release)

    def _disabled_transition(
        self,
        run_id: str,
        stage: str,
        actor: str,
        authority: str,
        event_id: str | None,
        team_id: str | None,
        enabled: bool,
    ) -> dict[str, Any]:
        event_id = event_id or f"{run_id}:gate:{stage}:disabled"
        event_type = f"gate.{stage}.disabled"
        event_data = {"stage": stage, "enabled": enabled, "authority": authority}
        if not self._gate_event_exists(run_id, event_id, event_type, actor, event_data, team_id):
            self.store.append_persistent_run_event(
                run_id,
                {"eventId": event_id, "eventType": event_type, "actor": actor, "data": event_data},
                team_id,
            )
        if not enabled:
            raise GateError(f"{stage} is disabled by default")
        raise GateError(f"{stage} requires an explicit adapter")
