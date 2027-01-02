from __future__ import annotations

import argparse
import ctypes
import os
import sys
import threading
import webbrowser
from pathlib import Path

import fow
from fow.client_config import FowClientConfig, load_client_config
from fow.store import FowStore
from fow.update import APP_VERSION, install_windows_update

WINDOW_APP_USER_MODEL_ID = "FrameOurWork.Workbench.Calico"


def asset_root():
    return Path(fow.__file__).parent / "web"


def bundled_icon() -> Path:
    """Return the icon from the installed package, source checkout, or bundle."""
    bundled = Path(getattr(sys, "_MEIPASS", Path(__file__).parent))
    candidates = (
        bundled / "fow" / "web" / "fow.ico",
        bundled / "assets" / "fow.ico",
        Path(fow.__file__).resolve().parent / "web" / "fow.ico",
        Path(__file__).resolve().parent / "assets" / "fow.ico",
    )
    return next((candidate for candidate in candidates if candidate.exists()), candidates[-1])


def set_windows_app_user_model_id() -> None:
    if os.name == "nt":
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            WINDOW_APP_USER_MODEL_ID
        )


def set_windows_window_icon(window, icon_path: Path) -> None:
    """Set the Win32 class and window icons after pywebview creates the HWND."""
    if os.name != "nt" or not icon_path.exists():
        return
    native = getattr(window, "native", None)
    handle = getattr(native, "Handle", None)
    if handle is None:
        return
    hwnd = int(handle.ToInt64()) if hasattr(handle, "ToInt64") else int(handle.ToInt32())
    user32 = ctypes.windll.user32
    user32.LoadImageW.argtypes = [
        ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint, ctypes.c_int, ctypes.c_int, ctypes.c_uint
    ]
    user32.LoadImageW.restype = ctypes.c_void_p
    user32.SendMessageW.argtypes = [
        ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_void_p
    ]
    user32.SendMessageW.restype = ctypes.c_void_p
    user32.SetClassLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p]
    user32.SetClassLongPtrW.restype = ctypes.c_void_p
    icon = user32.LoadImageW(None, str(icon_path), 1, 0, 0, 0x10 | 0x40)
    if icon:
        for class_icon in (-14, -34):
            user32.SetClassLongPtrW(hwnd, class_icon, icon)
        for icon_size in (0, 1):
            user32.SendMessageW(hwnd, 0x0080, icon_size, icon)


class DesktopUpdateApi:
    def __init__(self):
        # Keep the native Window private so pywebview does not recurse into its WinForms graph.
        self._window = None

    def install_update(self, manifest):
        result = install_windows_update(manifest)
        if self._window is not None:
            threading.Thread(target=self._window.destroy, daemon=True).start()
        return result


def trusted_executor(
    store, *, code_handlers=None, agent_runner=None, cognitive=None, cognitive_scope=None
):
    """Dedicated service entry, not a desktop CLI mode or an HTTP endpoint.

    The service host owns the environment, ledger and registered executors. Never
    start a desktop server or use a client configuration in this process.
    """
    from fow.runtime import FowRuntime
    from fow.trusted_execution import TrustedExecution

    return FowRuntime(
        store,
        trusted_execution=TrustedExecution.from_deployment(os.environ),
        code_handlers=code_handlers,
        agent_runner=agent_runner,
        cognitive=cognitive,
        cognitive_scope=cognitive_scope,
    )


def main():
    # Keep this standalone process single-threaded inside BLAS for reproducible trials.
    for name in ("OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "OMP_NUM_THREADS"):
        os.environ[name] = "1"
    from fow.api.http import serve

    parser = argparse.ArgumentParser(description="Frame Our Work · local experiments")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--webview", action="store_true", help="open desktop window (default)")
    mode.add_argument("--browser", action="store_true", help="use the system browser")
    mode.add_argument("--no-browser", action="store_true", help="serve on 127.0.0.1 only")
    parser.add_argument(
        "--ollama-model", help="optional model already installed on the local Ollama service"
    )
    parser.add_argument(
        "--server-url",
        help="HTTPS team server URL; defaults to the saved client configuration",
    )
    parser.add_argument(
        "--server-ca-file",
        help="optional external CA bundle for the HTTPS team server",
    )
    parser.add_argument(
        "--login-mode",
        choices=("dingtalk", "local"),
        help="login mode override; dingtalk is the default",
    )
    parser.add_argument("--no-server", action="store_true", help="disable team server sync")
    parser.add_argument("--port", type=int)
    home = (
        Path(os.environ.get("LOCALAPPDATA", Path.home() / ".local/share"))
        / "FrameOurWork"
        / "simulation"
    )
    parser.add_argument("--db", type=Path, default=home / "work.db")
    args = parser.parse_args()
    try:
        client_config = load_client_config()
        if args.login_mode or args.server_url is not None or args.server_ca_file is not None:
            client_config = FowClientConfig(
                args.login_mode or client_config.login_mode,
                args.server_url or client_config.server_url,
                args.server_ca_file if args.server_ca_file is not None else client_config.ca_file,
            )
        if args.no_server:
            client_config = FowClientConfig("local", client_config.server_url, client_config.ca_file)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    desktop = not (args.browser or args.no_browser)
    if desktop:
        set_windows_app_user_model_id()
        try:
            import webview
        except ImportError:
            parser.error("Install the desktop extra or start with --browser")
    args.db.parent.mkdir(parents=True, exist_ok=True)
    port = args.port if args.port is not None else (0 if desktop else 4174)
    store = FowStore(args.db)
    server = serve(
        store,
        port=port,
        static_root=asset_root(),
        model=args.ollama_model,
        client_config=client_config,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}/"
    print(f"Frame Our Work: {url}", flush=True)
    try:
        if desktop:
            # WebView2 opens a native Save As dialog for JSON exports.
            webview.settings["ALLOW_DOWNLOADS"] = True
            update_api = DesktopUpdateApi()
            webview.create_window(
                f"Frame Our Work {APP_VERSION}",
                url,
                width=1380,
                height=900,
                min_size=(840, 620),
                js_api=update_api,
            )
            window = webview.windows[0]
            update_api._window = window
            window.events.shown += lambda: set_windows_window_icon(window, bundled_icon())
            webview.start(icon=str(bundled_icon()))
        else:
            if args.browser:
                webbrowser.open(url)
            thread.join()
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        server.executor.close()
        server.server_close()
        store.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
