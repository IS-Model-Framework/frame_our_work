from fow_app import DesktopUpdateApi


class _Window:
    def __init__(self):
        self.destroyed = False

    def destroy(self):
        self.destroyed = True


def test_desktop_update_api_keeps_native_window_out_of_pywebview_api(monkeypatch):
    api = DesktopUpdateApi()
    window = _Window()
    api._window = window

    monkeypatch.setattr("fow_app.install_windows_update", lambda manifest: {"ok": manifest})

    class ImmediateTimer:
        def __init__(self, _delay, callback):
            self.callback = callback

        def start(self):
            self.callback()

    monkeypatch.setattr("fow_app.threading.Timer", ImmediateTimer)

    assert not hasattr(api, "window")
    assert api.install_update({"version": "test"}) == {"ok": {"version": "test"}}
    assert window.destroyed
