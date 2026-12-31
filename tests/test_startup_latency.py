from pathlib import Path

APP = Path(__file__).parents[1] / "fow" / "web" / "app.js"


def test_startup_does_not_block_on_deferred_bot_and_monitor_data():
    source = APP.read_text(encoding="utf-8")
    startup = source[source.index("async function startWorkspace()"):]
    startup = startup[: startup.index("action(startWorkspace)")]

    assert 'api("/bots")' not in startup
    assert 'api("/bots/activity")' not in startup
    assert 'api("/runs/compare")' not in startup
    assert "loadBotsData()" in source
    assert "loadMonitorData()" in source
