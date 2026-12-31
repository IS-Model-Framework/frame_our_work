"""Bounded persistent-run control plane."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from .store import FowStore


class PersistentRunController:
    """Record worker observations without dispatching or mutating the task graph."""

    def __init__(self, store: FowStore):
        self.store = store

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
        self.store.append_persistent_run_event(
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
        return self.store.reconcile_persistent_run(run_id, team_id)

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
