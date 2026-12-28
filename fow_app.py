from __future__ import annotations

import argparse
import os
import sys
import threading
import webbrowser
from pathlib import Path

import fow
from fow.remote import RemoteSyncClient, default_server_ca_file, default_server_url
from fow.store import FowStore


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
        default=default_server_url(),
        help="optional HTTPS team server URL; omitted means local-only mode",
    )
    parser.add_argument(
        "--server-ca-file",
        default=default_server_ca_file(),
        help="optional external CA bundle for the HTTPS team server",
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
    desktop = not (args.browser or args.no_browser)
    if desktop:
        try:
            import webview
        except ImportError:
            parser.error("Install the desktop extra or start with --browser")
    args.db.parent.mkdir(parents=True, exist_ok=True)
    port = args.port if args.port is not None else (0 if desktop else 4174)
    store = FowStore(args.db)
    if args.no_server or not args.server_url:
        remote = None
    else:
        try:
            remote = RemoteSyncClient(args.server_url, args.server_ca_file)
        except ValueError as exc:
            parser.error(str(exc))
    server = serve(
        store,
        port=port,
        static_root=asset_root(),
        model=args.ollama_model,
        remote=remote,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}/"
    print(f"Frame Our Work: {url}", flush=True)
    try:
        if desktop:
            # WebView2 opens a native Save As dialog for JSON exports.
            if os.name == "nt":
                import ctypes

                ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
                    "FrameOurWork.Workbench"
                )
            webview.settings["ALLOW_DOWNLOADS"] = True
            webview.create_window(
                "Frame Our Work · 优化工作台 0.11",
                url,
                width=1380,
                height=900,
                min_size=(840, 620),
            )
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
