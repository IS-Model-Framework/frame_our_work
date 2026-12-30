"""Trusted execution service credentials and authenticated identity helpers."""

from __future__ import annotations

import hashlib
import json
import secrets
from datetime import datetime, timezone

PERMISSIONS = frozenset({"allocate", "bind", "revoke", "admin"})


class TrustedServiceIdentity(dict):
    """Authenticated context created only by the server credential verifier."""

    __slots__ = ("_authenticated",)

    def __init__(self, values):
        super().__init__(values)
        self._authenticated = True


def enabled(value) -> bool:
    return value is True or str(value or "").strip().lower() in {
        "1", "true", "yes", "on"
    }


def parse_time(value):
    if value in (None, ""):
        return None
    if not isinstance(value, str):
        raise ValueError("trusted execution expiry must be an ISO timestamp")
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        raise ValueError("trusted execution expiry must include a timezone")
    return parsed.astimezone(timezone.utc)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def normalize_fingerprint(value: str) -> str:
    text = str(value or "").replace(":", "").replace(" ", "").strip().lower()
    if len(text) != 64 or any(char not in "0123456789abcdef" for char in text):
        raise ValueError("trusted execution certificate fingerprint must be SHA-256")
    return text


def configured_mtls_identities(cfg: dict) -> list[dict]:
    raw = cfg.get("FOW_TRUSTED_EXECUTION_MTLS_IDENTITIES_JSON")
    if raw in (None, ""):
        return []
    try:
        entries = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise ValueError("FOW_TRUSTED_EXECUTION_MTLS_IDENTITIES_JSON is invalid") from exc
    if isinstance(entries, dict):
        entries = [dict(value, fingerprint=fingerprint) for fingerprint, value in entries.items()]
    if not isinstance(entries, list):
        raise ValueError("trusted execution mTLS identities must be a list or object")
    normalized = []
    seen = set()
    for item in entries:
        if not isinstance(item, dict):
            raise ValueError("trusted execution mTLS identities must contain objects")
        fingerprint = normalize_fingerprint(item.get("fingerprint"))
        credential_id = str(item.get("credentialId", item.get("keyId", ""))).strip()
        service_id = str(item.get("serviceId", "")).strip()
        if not credential_id or not service_id:
            raise ValueError("trusted execution mTLS identity requires credentialId and serviceId")
        if fingerprint in seen:
            raise ValueError("trusted execution mTLS fingerprints must be unique")
        seen.add(fingerprint)
        teams = item.get("teams", [])
        if isinstance(teams, str):
            teams = [part.strip() for part in teams.split(",") if part.strip()]
        if not isinstance(teams, list) or any(not isinstance(team, str) or not team.strip() for team in teams):
            raise ValueError("trusted execution mTLS identity teams are invalid")
        permissions = item.get("permissions", ["allocate", "bind"])
        if not isinstance(permissions, list) or not set(permissions) <= PERMISSIONS:
            raise ValueError("trusted execution mTLS identity permissions are invalid")
        expiry = parse_time(item.get("expiresAt"))
        normalized.append(
            {
                "fingerprint": fingerprint,
                "credential_id": credential_id,
                "service_id": service_id,
                "teams": sorted(set(teams)),
                "permissions": sorted(set(permissions)),
                "expires_at": expiry.isoformat() if expiry else None,
                "revoked": bool(item.get("revoked", False)),
            }
        )
    return normalized


def authorize_mtls_identity(cfg: dict, fingerprint: str, now: datetime):
    normalized = normalize_fingerprint(fingerprint)
    for item in configured_mtls_identities(cfg):
        if item["fingerprint"] != normalized or item["revoked"]:
            continue
        if item["expires_at"]:
            expiry = parse_time(item["expires_at"])
            if expiry and expiry <= now:
                continue
        return TrustedServiceIdentity(
            {
                "credentialId": item["credential_id"],
                "serviceId": item["service_id"],
                "teams": set(item["teams"]),
                "permissions": set(item["permissions"]),
                "expiresAt": item["expires_at"],
                "fingerprint": normalized,
                "authScheme": "mTLS",
            }
        )
    return None


def authorize_mtls_row(row, now: datetime):
    if not row or row["status"] != "active":
        return None
    if row["expires_at"]:
        expiry = parse_time(row["expires_at"])
        if expiry and expiry <= now:
            return None
    return TrustedServiceIdentity(
        {
            "credentialId": row["credential_id"],
            "serviceId": row["service_id"],
            "teams": set(json.loads(row["teams"] or "[]")),
            "permissions": set(json.loads(row["permissions"] or "[]")),
            "expiresAt": row["expires_at"],
            "fingerprint": row["fingerprint"],
            "authScheme": "mTLS",
        }
    )


def configured_credentials(cfg: dict) -> tuple[list[dict], str | None]:
    raw = cfg.get("FOW_TRUSTED_EXECUTION_CREDENTIALS_JSON")
    if raw not in (None, ""):
        try:
            entries = json.loads(raw) if isinstance(raw, str) else raw
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ValueError("FOW_TRUSTED_EXECUTION_CREDENTIALS_JSON is invalid") from exc
        if not isinstance(entries, list) or not entries:
            raise ValueError("trusted execution credentials must be a non-empty list")
    else:
        token = str(cfg.get("FOW_TRUSTED_EXECUTION_SERVICE_TOKEN") or "")
        service_id = str(cfg.get("FOW_TRUSTED_EXECUTION_SERVICE_ID") or "").strip()
        if not token or not service_id:
            if enabled(cfg.get("FOW_TRUSTED_EXECUTION_ENABLED")):
                raise ValueError("trusted execution service credentials are required")
            return [], None
        entries = [
            {
                "keyId": "legacy",
                "serviceId": service_id,
                "token": token,
                "teams": cfg.get("FOW_TRUSTED_EXECUTION_TEAMS", ""),
                "permissions": ["allocate", "bind", "revoke"],
                "expiresAt": cfg.get("FOW_TRUSTED_EXECUTION_TOKEN_EXPIRES_AT"),
                "revoked": enabled(cfg.get("FOW_TRUSTED_EXECUTION_REVOKED")),
            }
        ]
    active = cfg.get("FOW_TRUSTED_EXECUTION_ACTIVE_KEY_ID")
    active = str(active).strip() if active not in (None, "") else None
    normalized = []
    for item in entries:
        if not isinstance(item, dict):
            raise ValueError("trusted execution credentials must contain objects")
        key_id = str(item.get("keyId", item.get("credentialId", item.get("id", "")))).strip()
        service_id = str(item.get("serviceId", "")).strip()
        token = str(item.get("token", ""))
        if not key_id or not service_id or not token:
            raise ValueError("trusted execution credential requires keyId, serviceId and token")
        teams = item.get("teams", [])
        if isinstance(teams, str):
            teams = [part.strip() for part in teams.split(",") if part.strip()]
        if not isinstance(teams, list) or any(not isinstance(team, str) or not team.strip() for team in teams):
            raise ValueError("trusted execution credential teams are invalid")
        permissions = item.get("permissions", ["allocate", "bind"])
        if not isinstance(permissions, list) or not set(permissions) <= PERMISSIONS:
            raise ValueError("trusted execution credential permissions are invalid")
        expiry = parse_time(item.get("expiresAt"))
        normalized.append(
            {
                "key_id": key_id,
                "service_id": service_id,
                "token_hash": token_hash(token),
                "teams": sorted(set(teams)),
                "permissions": sorted(set(permissions)),
                "expires_at": expiry.isoformat() if expiry else None,
                "revoked": bool(item.get("revoked", False)),
            }
        )
    ids = {item["key_id"] for item in normalized}
    if len(ids) != len(normalized):
        raise ValueError("trusted execution credential keyIds must be unique")
    if active is None:
        active = normalized[0]["key_id"]
    if active not in ids:
        raise ValueError("FOW_TRUSTED_EXECUTION_ACTIVE_KEY_ID is unknown")
    return normalized, active


def authorize_row(row, presented: str, now: datetime):
    if not row or not secrets.compare_digest(row["token_hash"], token_hash(presented)):
        return None
    if row["revoked"]:
        return None
    if row["expires_at"]:
        expiry = parse_time(row["expires_at"])
        if expiry and expiry <= now:
            return None
    return TrustedServiceIdentity({
        "credentialId": row["credential_id"],
        "serviceId": row["service_id"],
        "teams": set(json.loads(row["teams"] or "[]")),
        "permissions": set(json.loads(row["permissions"] or "[]")),
        "expiresAt": row["expires_at"],
        "authScheme": "Service",
    })
