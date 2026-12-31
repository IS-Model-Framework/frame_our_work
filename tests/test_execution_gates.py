from __future__ import annotations

import pytest

from fow.execution_gates import ExecutionGate, GateError, GateStage, RollbackPlan

ENV = "env-v1"
ROLLBACK = RollbackPlan("restore-checkpoint", "checkpoint-1")


def prepared_gate() -> ExecutionGate:
    gate = ExecutionGate("run-1")
    gate.observe({"status": "ready", "revision": "r1"}, evidence_id="obs-1", environment_digest=ENV, actor="alice")
    gate.suggest({"action": "run-local", "target": "kernel"}, actor="alice")
    return gate


def test_observe_and_suggest_are_side_effect_free_and_audited():
    gate = prepared_gate()
    assert gate.state.stage == GateStage.SUGGEST
    assert gate.state.approval is None
    assert [entry.action for entry in gate.state.audit] == ["observe", "suggest"]
    assert all(entry.evidence_digest for entry in gate.state.audit)


def test_local_dispatch_requires_matching_approval_and_environment():
    gate = prepared_gate()
    gate.approve("local", actor="operator-1", authority="operator", rollback=ROLLBACK)
    with pytest.raises(GateError, match="environment"):
        gate.dispatch_local(
            environment_digest="env-v2",
            actor="operator-1",
            authority="operator",
            execute=lambda: {"ok": True},
            rollback=lambda _: None,
        )
    state = gate.dispatch_local(
        environment_digest=ENV,
        actor="operator-1",
        authority="operator",
        execute=lambda: {"ok": True, "artifact": "a1"},
        rollback=lambda _: None,
    )
    assert state.stage == GateStage.DISPATCH_LOCAL
    assert state.result_digest


def test_local_then_remote_requires_a_new_remote_approval():
    gate = prepared_gate()
    gate.approve("local", actor="operator-1", authority="operator", rollback=ROLLBACK)
    gate.dispatch_local(
        environment_digest=ENV,
        actor="operator-1",
        authority="operator",
        execute=lambda: {"ok": True},
        rollback=lambda _: None,
    )
    with pytest.raises(GateError, match="matching approval"):
        gate.authorize_remote(environment_digest=ENV, actor="remote-1", authority="remote-operator")
    gate.approve("remote", actor="remote-1", authority="remote-operator", rollback=ROLLBACK)
    assert gate.authorize_remote(environment_digest=ENV, actor="remote-1", authority="remote-operator").stage == GateStage.DISPATCH_REMOTE


def test_failed_local_dispatch_rolls_back_and_blocks_silent_retry():
    gate = prepared_gate()
    gate.approve("local", actor="operator-1", authority="operator", rollback=ROLLBACK)
    rolled_back = []

    def fail():
        raise RuntimeError("bad environment")

    with pytest.raises(GateError, match="cannot be silently retried"):
        gate.dispatch_local(
            environment_digest=ENV,
            actor="operator-1",
            authority="operator",
            execute=fail,
            rollback=lambda plan: rolled_back.append(plan.checkpoint),
        )
    assert gate.state.stage == GateStage.BLOCKED
    assert rolled_back == ["checkpoint-1"]
    with pytest.raises(GateError, match="blocked work requires new environment evidence"):
        gate.observe({"status": "ready"}, evidence_id="obs-2", environment_digest=ENV, actor="alice")


def test_remote_and_release_are_authorizations_only_and_require_separate_approval():
    gate = prepared_gate()
    gate.approve("remote", actor="remote-1", authority="remote-operator", rollback=ROLLBACK)
    state = gate.authorize_remote(environment_digest=ENV, actor="remote-1", authority="remote-operator")
    assert state.stage == GateStage.DISPATCH_REMOTE
    assert state.audit[-1].action == "authorize-remote"
    with pytest.raises(GateError, match="release approval"):
        gate.authorize_release(environment_digest=ENV, actor="release-1", authority="release-manager")


def test_release_requires_release_manager_approval_after_remote_authorization():
    gate = prepared_gate()
    gate.approve("remote", actor="remote-1", authority="remote-operator", rollback=ROLLBACK)
    gate.authorize_remote(environment_digest=ENV, actor="remote-1", authority="remote-operator")
    gate.approve("release", actor="release-1", authority="release-manager", rollback=ROLLBACK)
    state = gate.authorize_release(environment_digest=ENV, actor="release-1", authority="release-manager")
    assert state.stage == GateStage.RELEASE
    assert state.audit[-1].to_stage == "release"


def test_blocked_work_can_reenter_only_with_new_environment_observation():
    gate = prepared_gate()
    gate.block("pool unavailable", actor="operator-1", authority="operator")
    state = gate.observe({"status": "ready", "revision": "r2"}, evidence_id="obs-2", environment_digest="env-v2", actor="alice")
    assert state.stage == GateStage.OBSERVE
    assert state.evidence_id == "obs-2"

