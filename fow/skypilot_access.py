"""Small FOW session adapter for the read-only SkyPilot monitor entry."""

from __future__ import annotations

import json
import os
from urllib.parse import urlsplit


def _safe_target(raw: object) -> str | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    value = raw.strip()
    parsed = urlsplit(value)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or parsed.port is None and ":" in parsed.netloc
    ):
        return None
    try:
        parsed.port
    except ValueError:
        return None
    return value


def local_dashboard_config(environ: dict[str, str] | None = None) -> dict[str, object]:
    """Resolve the explicitly configured local Dev target without contacting SkyPilot."""
    environ = os.environ if environ is None else environ
    direct = environ.get("FOW_SKYPILOT_LOCAL_URL") or environ.get("FOW_SKYPILOT_DASHBOARD_URL")
    if direct:
        url = _safe_target(direct)
        return (
            {"configured": True, "url": url}
            if url
            else {
                "configured": False,
                "reason": "invalid",
                "blockedReason": "invalid_dashboard_url",
            }
        )

    raw = environ.get("FOW_SKYPILOT_TEAMS_JSON", "")
    try:
        mapping = raw if isinstance(raw, dict) else json.loads(raw or "{}")
    except (TypeError, ValueError, json.JSONDecodeError):
        return {"configured": False, "reason": "invalid", "blockedReason": "invalid_binding"}
    if not isinstance(mapping, dict):
        return {"configured": False, "reason": "invalid", "blockedReason": "invalid_binding"}

    binding = next(
        (
            mapping.get(key)
            for key in ("local:local", "local", "dev:local", "dev")
            if isinstance(mapping.get(key), dict)
        ),
        None,
    )
    if binding is None or binding.get("enabled") is not True:
        return {
            "configured": False,
            "reason": "missing" if binding is None else "disabled",
            "blockedReason": "sky_pilot_target_missing"
            if binding is None
            else "sky_pilot_target_disabled",
        }
    if binding.get("reachable") is False:
        return {
            "configured": False,
            "reason": "unavailable",
            "blockedReason": "sky_pilot_target_unreachable",
        }
    url = _safe_target(binding.get("url"))
    if not url:
        return {"configured": False, "reason": "invalid", "blockedReason": "invalid_dashboard_url"}
    return {"configured": True, "url": url}


def dev_dashboard_response(token: str | None, sessions: dict[str, object]) -> tuple[int, dict[str, object]]:
    """Authorize a local Dev monitor request before resolving its target."""
    if not token or token not in sessions:
        return 401, {
            "error": "FOW Dev session required",
            "blockedReason": "fow_session_required",
        }
    return 200, local_dashboard_config()
