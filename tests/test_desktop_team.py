from types import SimpleNamespace

import pytest

from fow.domain import RepositoryBinding
from fow.remote import DesktopTeam
from fow.store import FowStore, StoreError


def make_team(source, target, member="member-a", team="infra"):
    source.register_repository(
        RepositoryBinding(
            "repo_default",
            "default",
            "Simulation",
            "simulation",
            "fixture-v2",
            ("attention",),
            "pallas-sim-v2",
        )
    )
    source.create_work(
        team_id="default", title="Attention", objective="Optimize", created_by="local-user"
    )
    desktop = DesktopTeam(source, None, lambda *_: None)
    desktop.session = SimpleNamespace(
        me={"member": member, "team": team},
        store=target,
        wake=SimpleNamespace(set=lambda: None),
    )
    return desktop


def test_legacy_import_is_transactional_and_claimed_once(tmp_path):
    source = FowStore(tmp_path / "legacy.db")
    target = FowStore(tmp_path / "account.db")
    try:
        desktop = make_team(source, target)
        result = desktop.migrate()
        assert result["ok"] is True
        assert result["imported"]["works"] == 1
        assert (
            target.get_work(target.list_works("default")[0]["work_id"])["created_by"] == "member-a"
        )
        assert desktop.migrate()["alreadyImported"] is True
        claim = source._conn.execute("SELECT member FROM migration_claim WHERE id=1").fetchone()
        assert claim["member"] == "member-a"
    finally:
        source.close()
        target.close()


def test_legacy_import_cannot_be_claimed_by_another_identity(tmp_path):
    source = FowStore(tmp_path / "legacy.db")
    first = FowStore(tmp_path / "first.db")
    second = FowStore(tmp_path / "second.db")
    try:
        make_team(source, first, "member-a").migrate()
        desktop = make_team(source, second, "member-b")
        with pytest.raises(StoreError) as exc:
            desktop.migrate()
        assert "其他钉钉账号" in str(exc.value)
        assert not second._conn.execute("SELECT 1 FROM works").fetchone()
    finally:
        source.close()
        first.close()
        second.close()
