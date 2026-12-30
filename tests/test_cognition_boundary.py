import pytest

from fow.cognition import CognitiveError, CognitiveManager, InMemoryCognitiveStore


def test_agent_boundary_injects_and_completes_without_event_payload(tmp_path):
    manager = CognitiveManager(InMemoryCognitiveStore(), actor='local', team_id='team', account_id='acct')
    assert manager.complete_task('task-1', bot_id='agent', bot_version=2, scope='team:team') is None
    record = manager.complete_task('task-1', bot_id='agent', bot_version=2, scope='team:team', evidence={'verified': True, 'summary': 'safe'})
    assert record.bot_id == 'agent' and record.bot_version == 2
    ref = manager.approve(record.record_id, actor='local', scope='team:team')
    snap = manager.inject('agent', 2, 'team:team')
    assert snap is not None and snap.ref.snapshot_id == ref.snapshot_id
    class BadStore:
        def get_latest_snapshot(self, bot_id, bot_version, scope):
            ref = type("BadRef", (), {"revoked": False, "bot_id": bot_id, "bot_version": bot_version + 1})()
            return type("BadSnapshot", (), {"ref": ref})()
    with pytest.raises(CognitiveError):
        CognitiveManager(BadStore()).inject('agent', 2, 'team:team')
    with pytest.raises(CognitiveError):
        manager.complete_task('task-2', bot_id='agent', bot_version=2, scope='team:team', evidence={'verified': True, 'path': 'C:/private'})


def test_exact_complete_task_requires_keywords():
    manager = CognitiveManager(InMemoryCognitiveStore(), actor='local', team_id='team', account_id='acct')
    with pytest.raises(TypeError):
        manager.complete_task('task-1', 'agent', 1, 'team:team')
