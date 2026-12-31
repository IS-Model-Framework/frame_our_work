from fow.skypilot_access import dev_dashboard_response, local_dashboard_config


def test_dev_session_with_local_target_is_allowed(monkeypatch):
    monkeypatch.setenv("FOW_SKYPILOT_LOCAL_URL", "https://sky.example.test/tpu")

    status, payload = dev_dashboard_response("dev-token", {"dev-token": {"member": "dev"}})

    assert status == 200
    assert payload == {"configured": True, "url": "https://sky.example.test/tpu"}


def test_dev_session_without_target_returns_concrete_blocked_reason(monkeypatch):
    monkeypatch.delenv("FOW_SKYPILOT_LOCAL_URL", raising=False)
    monkeypatch.delenv("FOW_SKYPILOT_DASHBOARD_URL", raising=False)
    monkeypatch.delenv("FOW_SKYPILOT_TEAMS_JSON", raising=False)

    assert local_dashboard_config() == {
        "configured": False,
        "reason": "missing",
        "blockedReason": "sky_pilot_target_missing",
    }


def test_invalid_dev_token_is_denied_before_target_resolution(monkeypatch):
    monkeypatch.setenv("FOW_SKYPILOT_LOCAL_URL", "https://sky.example.test/tpu")

    status, payload = dev_dashboard_response("wrong-token", {"dev-token": {}})

    assert status == 401
    assert payload["blockedReason"] == "fow_session_required"


def test_unreachable_local_target_is_blocked_without_claiming_success(monkeypatch):
    monkeypatch.setenv(
        "FOW_SKYPILOT_TEAMS_JSON",
        '{"local:local":{"enabled":true,"reachable":false,"url":"https://sky.example.test/tpu"}}',
    )

    assert local_dashboard_config() == {
        "configured": False,
        "reason": "unavailable",
        "blockedReason": "sky_pilot_target_unreachable",
    }
