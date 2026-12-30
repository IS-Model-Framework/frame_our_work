import pytest

from fow import bots
from fow.cognition import CognitiveError, CognitiveManager
from fow.domain import BotDefinition
from fow.providers import Providers
from fow.store import FowStore, StoreError


def agent_bot():
    return BotDefinition.from_dict(
        {
            "botId": "shared-review",
            "version": 3,
            "name": "Shared review",
            "agent": "codex",
            "agentSource": "local-secret-route",
            "model": "local-model",
        }
    )


def test_shared_bot_payload_keeps_logic_and_drops_local_runtime():
    payload = bots.shared_bot_payload(agent_bot())

    assert payload["botId"] == "shared-review"
    assert payload["agent"] == "codex"
    assert payload["soul"] == ""
    assert payload["runtime"] == {"agentSource": None, "model": None, "reasoningEffort": None}
    assert "local-secret-route" not in str(payload)
    assert "local-model" not in str(payload)


def test_preflight_requires_explicit_account_binding_and_separates_users(tmp_path):
    first = Providers(tmp_path / "first")
    second = Providers(tmp_path / "second")
    first_ref = first.add(
        {"base": "https://example.org/v1", "apiKey": "secret-a", "model": "local-model", "wire": "responses"}
    )
    second_ref = second.add(
        {"base": "https://example.org/v1", "apiKey": "secret-b", "model": "local-model", "wire": "responses"}
    )
    bot = agent_bot()

    assert first.preflight(bot, "alice").code == "missing_binding"
    alice_binding = first.bind("shared-review", 3, "alice", "local_llm", first_ref, "local-model")
    bob_binding = second.bind("shared-review", 3, "bob", "local_llm", second_ref, "local-model")
    assert first.preflight(bot, "alice", alice_binding).ok
    assert second.preflight(bot, "bob", bob_binding).ok
    assert first.preflight(bot, "bob", alice_binding).code == "binding_mismatch"
    assert "secret-a" not in str(alice_binding.to_dict())
    assert "example.org" not in str(alice_binding.to_dict())


def test_preflight_distinguishes_model_cli_and_team_hub_errors(tmp_path, monkeypatch):
    registry = Providers(tmp_path)
    bot = agent_bot()
    ref = registry.add(
        {"base": "https://example.org/v1", "apiKey": "secret", "model": "other-model", "wire": "responses"}
    )
    missing_model = registry.bind("shared-review", 3, "alice", "local_llm", ref, "missing")
    assert registry.preflight(bot, "alice", missing_model).code == "missing_model"
    team = registry.bind("shared-review", 3, "alice", "team_hub", "hub-route", "remote-model")
    assert registry.preflight(bot, "alice", team).code == "team_hub_not_local"
    tool = registry.bind("shared-review", 3, "alice", "local_tool", "cli", "model")
    monkeypatch.setattr("fow.providers.codex_cli", lambda: None)
    assert registry.preflight(bot, "alice", tool).code in {"provider_unavailable", "missing_cli"}


def test_cognitive_observe_approve_inject_revoke_is_idempotent_and_scoped():
    manager = CognitiveManager()
    first = manager.complete_task(
        "task-1",
        bot_id="shared-review",
        bot_version=3,
        scope="account:alice",
        evidence={"verified": True, "result": "pass"},
    )
    assert first is not None
    assert manager.complete_task(
        "task-1",
        bot_id="shared-review",
        bot_version=3,
        scope="account:alice",
        evidence={"verified": True, "result": "different"},
    ) == first
    assert manager.complete_task(
        "task-2",
        bot_id="shared-review",
        bot_version=3,
        scope="account:alice",
        evidence={"result": "not verified"},
    ) is None

    snapshot = manager.approve(first.record_id, actor="reviewer", scope="team:team-a", redacted=True)
    injected = manager.inject("shared-review", 3, "team:team-a")
    assert injected is not None
    assert injected.ref.snapshot_id == snapshot.snapshot_id
    with pytest.raises(TypeError):
        injected.entries[0]["result"] = "changed"
    assert manager.inject("shared-review", 3, "account:alice") is None
    assert manager.inject("shared-review", 3, "account:bob") is None
    manager.revoke(snapshot.snapshot_id, actor="reviewer")
    assert manager.inject("shared-review", 3, "team:team-a") is None


def test_cognitive_authorization_and_redaction_are_explicit():
    manager = CognitiveManager(authorizer=lambda action, actor, scope: actor == "owner")
    record = manager.observe(
        "task-1",
        bot_id="bot",
        bot_version=1,
        scope="team:team-a",
        evidence={"verifiable": True, "note": "safe"},
    )
    with pytest.raises(CognitiveError, match="not authorized"):
        manager.approve(record.record_id, actor="member", scope="team:team-a", redacted=True)
    with pytest.raises(CognitiveError, match="redacted"):
        manager.approve(record.record_id, actor="owner", scope="team:team-a", redacted=False)
    with pytest.raises(CognitiveError, match="redacted"):
        manager.observe(
            "task-2",
            bot_id="bot",
            bot_version=1,
            scope="team:team-a",
            evidence={"verified": True, "apiKey": "secret"},
        )


def test_fowstore_adapter_isolates_accounts_and_fails_closed_on_snapshot_binding(tmp_path):
    alice_store = FowStore(tmp_path / "alice.db")
    alice = CognitiveManager(
        alice_store,
        actor="alice",
        team_id="team-a",
        account_id="alice",
        authorizer=lambda action, actor, scope: actor == "alice",
    )
    first = alice.complete_task(
        "task-a",
        bot_id="shared-review",
        bot_version=3,
        scope="account:alice",
        evidence={"verified": True, "result": "pass"},
    )
    assert first is not None
    assert alice.complete_task(
        "task-a",
        bot_id="shared-review",
        bot_version=3,
        scope="account:alice",
        evidence={"verified": True, "result": "changed"},
    ) == first
    assert alice.complete_task(
        "task-b",
        bot_id="shared-review",
        bot_version=3,
        scope="account:alice",
        evidence=None,
    ) is None
    snapshot = alice.approve(first.record_id, actor="alice", scope="team:team-a")
    assert snapshot.snapshot_id
    assert snapshot.bot_id == "shared-review"
    assert snapshot.bot_version == 3

    assert alice_store.list_cognitive_records(
        team_id="team-a", account_id="alice"
    )[0]["recordId"] == first.record_id
    with pytest.raises(StoreError):
        alice_store.get_cognitive_record(
            first.record_id, team_id="team-a", account_id="bob", include_private=True
        )
    visible = alice_store.get_cognitive_snapshot(
        snapshot.snapshot_id, team_id="team-a", account_id="bob"
    )
    # Point lookup and selector both expose the persisted Bot binding.
    assert visible["botId"] == "shared-review"
    assert visible["botVersion"] == 3
    bob_view = CognitiveManager(
        alice_store,
        actor="bob",
        team_id="team-a",
        account_id="bob",
    )
    injected = bob_view.inject("shared-review", 3, "team:team-a")
    assert injected is not None
    assert injected.ref.bot_id == "shared-review"
    assert injected.ref.bot_version == 3
    assert injected.entries[0]["observation"]["result"] == "pass"

    alice.revoke(snapshot.snapshot_id, actor="alice")
    with pytest.raises(StoreError):
        alice_store.get_cognitive_snapshot(
            snapshot.snapshot_id, team_id="team-a", account_id="bob"
        )
    assert bob_view.inject("shared-review", 3, "team:team-a") is None

    bob_store = FowStore(tmp_path / "bob.db")
    bob = CognitiveManager(bob_store, actor="bob", team_id="team-a", account_id="bob")
    other = bob.complete_task(
        "task-a",
        bot_id="shared-review",
        bot_version=3,
        scope="account:bob",
        evidence={"verified": True, "result": "pass"},
    )
    assert other is not None and other.record_id != first.record_id


def test_fowstore_snapshot_selector_is_exact_and_rejects_unbound_dtos(tmp_path, monkeypatch):
    store = FowStore(tmp_path / "team.db")
    alice = CognitiveManager(
        store,
        actor="alice",
        team_id="team-a",
        account_id="alice",
        authorizer=lambda action, actor, scope: actor == "alice",
    )

    current = alice.complete_task(
        "current-task",
        bot_id="shared-review",
        bot_version=3,
        scope="account:alice",
        evidence={"verified": True, "result": "current"},
    )
    old = alice.complete_task(
        "old-task",
        bot_id="shared-review",
        bot_version=2,
        scope="account:alice",
        evidence={"verified": True, "result": "old"},
    )
    other_bot = alice.complete_task(
        "other-bot-task",
        bot_id="other-bot",
        bot_version=3,
        scope="account:alice",
        evidence={"verified": True, "result": "other"},
    )
    assert current and old and other_bot
    current_snapshot = alice.approve(current.record_id, actor="alice", scope="team:team-a")
    old_snapshot = alice.approve(old.record_id, actor="alice", scope="team:team-a")
    other_snapshot = alice.approve(other_bot.record_id, actor="alice", scope="team:team-a")

    bob = CognitiveManager(store, actor="bob", team_id="team-a", account_id="bob")
    selected = bob.inject("shared-review", 3, "team:team-a")
    assert selected is not None
    assert selected.ref.snapshot_id == current_snapshot.snapshot_id
    assert selected.entries[0]["observation"]["result"] == "current"
    assert bob.inject("shared-review", 2, "team:team-a").ref.snapshot_id == old_snapshot.snapshot_id
    assert bob.inject("other-bot", 3, "team:team-a").ref.snapshot_id == other_snapshot.snapshot_id
    assert bob.inject("shared-review", 4, "team:team-a") is None

    team_b = CognitiveManager(store, actor="carol", team_id="team-b", account_id="carol")
    assert team_b.inject("shared-review", 3, "team:team-b") is None

    monkeypatch.setattr(
        store,
        "get_latest_cognitive_snapshot",
        lambda *args, **kwargs: {
            "snapshotId": "unbound",
            "recordId": current.record_id,
            "taskId": current.task_id,
            "version": 1,
            "observation": {"result": "unsafe"},
            "approvedBy": "alice",
            "createdAt": "now",
            "revoked": False,
        },
    )
    with pytest.raises(CognitiveError, match="bot/version validation failed"):
        bob.inject("shared-review", 3, "team:team-a")

    monkeypatch.setattr(
        store,
        "get_latest_cognitive_snapshot",
        lambda *args, **kwargs: {
            "snapshotId": "mismatched",
            "recordId": current.record_id,
            "taskId": current.task_id,
            "botId": "other-bot",
            "botVersion": 3,
            "version": 1,
            "observation": {"result": "unsafe"},
            "approvedBy": "alice",
            "createdAt": "now",
            "revoked": False,
        },
    )
    with pytest.raises(CognitiveError, match="bot/version validation failed"):
        bob.inject("shared-review", 3, "team:team-a")


def test_fowstore_two_sqlite_accounts_are_isolated(tmp_path):
    alice_store = FowStore(tmp_path / "alice.db")
    bob_store = FowStore(tmp_path / "bob.db")
    alice = CognitiveManager(
        alice_store,
        actor="alice",
        team_id="team-a",
        account_id="alice",
        authorizer=lambda action, actor, scope: actor == "alice",
    )
    record = alice.complete_task(
        "isolated-task",
        bot_id="shared-review",
        bot_version=3,
        scope="account:alice",
        evidence={"verified": True, "result": "alice-only"},
    )
    assert record is not None
    snapshot = alice.approve(record.record_id, actor="alice", scope="team:team-a")

    bob = CognitiveManager(bob_store, actor="bob", team_id="team-a", account_id="bob")
    assert bob.inject("shared-review", 3, "team:team-a") is None
    with pytest.raises(StoreError):
        bob_store.get_cognitive_snapshot(snapshot.snapshot_id, team_id="team-a", account_id="bob")
