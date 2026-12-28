from fow.packed import bridge


def test_user_handle_defaults_and_override(monkeypatch):
    monkeypatch.setenv("FOW_USER_HANDLE", "Alice Wang_01")
    assert bridge.user_handle() == "alice-wang-01"
    assert bridge.job_prefix() == "alice-wang-01-"


def test_user_handle_never_uses_global_name(monkeypatch):
    monkeypatch.delenv("FOW_USER_HANDLE", raising=False)
    monkeypatch.setattr(bridge.getpass, "getuser", lambda: "developer")
    assert bridge.job_prefix() == "developer-"
    assert "qihang" not in bridge.job_prefix()


def test_diagnose_is_read_only_and_reports_pool(monkeypatch):
    class Status:
        name = "UNHEALTHY"

    class Common:
        def get_server_url(self):
            return "https://sky.example/"

        def get_api_server_status(self):
            return type("Response", (), {"status": Status()})()

    monkeypatch.setattr(
        bridge, "_local_older_commits", lambda: [{"commit": "abc1234", "present": True}]
    )
    result = bridge.diagnose(Common())
    assert result["reachable"] is False
    assert result["pool"] == "shared-v6e"
    assert result["server"]["status"] == "UNHEALTHY"
    assert result["older_commits"] == [{"commit": "abc1234", "present": True}]


def test_diagnose_healthy_is_non_mutating():
    class Status:
        name = "HEALTHY"

    class Common:
        def get_server_url(self):
            return "https://sky.example"

        def get_api_server_status(self):
            return type("Response", (), {"status": Status()})()

    result = bridge.diagnose(Common())
    assert result["reachable"] is True
    assert result["compatible"] is True
    assert result["pool_status"] == "configured"


def test_bridge_source_has_no_launch_in_diagnosis():
    source = bridge.diagnose.__code__.co_names
    assert "subprocess" not in source
    assert "_server_status" in source
