"""Small helpers for deterministic browser-test service startup."""

from __future__ import annotations

import time
from threading import Thread
from urllib.error import HTTPError, URLError
from urllib.request import urlopen


def wait_for_local_server(server, *, thread: Thread | None = None, name: str, timeout: float = 5.0) -> None:
    """Fail with startup context instead of a browser-level connection refusal."""
    url = f"http://127.0.0.1:{server.server_port}/api/v2/health"
    deadline = time.monotonic() + timeout
    last_error: BaseException | None = None
    while time.monotonic() < deadline:
        remaining = deadline - time.monotonic()
        if remaining <= 0.001:
            break
        request_timeout = min(0.5, remaining)
        try:
            with urlopen(url, timeout=request_timeout) as response:
                if response.status == 200:
                    return
                last_error = RuntimeError(f"health returned HTTP {response.status}")
        except (HTTPError, URLError, OSError) as exc:
            last_error = exc
        sleep_for = min(0.02, max(0.0, deadline - time.monotonic()))
        if sleep_for:
            time.sleep(sleep_for)

    thread_state = "unknown" if thread is None else f"alive={thread.is_alive()}"
    detail = f"; last error: {last_error}" if last_error else ""
    raise RuntimeError(
        f"{name} did not become ready at {url} within {timeout:.1f}s "
        f"({thread_state}){detail}"
    )
