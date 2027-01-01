from __future__ import annotations

import hashlib
import hmac
import os
import secrets
from urllib.parse import urlsplit

from .client_config import FowClientConfig, config_path, load_client_config
from .remote import DesktopTeam, RemoteSyncClient
from .skypilot_access import dev_dashboard_response


class DesktopRuntime:
    """Switch the local and DingTalk-backed desktop APIs without restarting."""

    def __init__(self, legacy, config: FowClientConfig, factory, config_file=None, dev_sessions=None):
        self.legacy = legacy
        self.factory = factory
        self.config_file = config_file or config_path()
        self._dev_sessions_provided = dev_sessions is not None
        self._dev_sessions = dev_sessions if dev_sessions is not None else {}
        self.team = None
        self.local_api = None
        self.local_refresh = None
        self._refresh_factory = None
        self.config = config
        self._apply(config)

    @property
    def dev_sessions(self):
        local_sessions = getattr(self.local_api, "dev_sessions", None)
        return local_sessions if local_sessions is not None else self._dev_sessions

    @dev_sessions.setter
    def dev_sessions(self, sessions):
        self._dev_sessions_provided = True
        self._dev_sessions = sessions

    @property
    def session(self):
        return self.team.session if self.team else None

    def _apply(self, config):
        if self.local_refresh:
            self.local_refresh.request_stop()
            self.local_refresh.stop(timeout=None)
            self.local_refresh = None
        if self.team:
            self.team.close()
        if self.local_api:
            self.local_api.executor.close()
        self.config = config
        self.team = None
        self.local_api = None
        if config.login_mode == "local":
            self.local_api = self.factory(self.legacy, "local-user")
            if not self._dev_sessions_provided and hasattr(self.local_api, "dev_sessions"):
                self._dev_sessions = self.local_api.dev_sessions
            self.executor = self.local_api.executor
            if self._refresh_factory:
                self.local_refresh = self._refresh_factory(self.local_api)
        else:
            self.team = DesktopTeam(
                self.legacy,
                RemoteSyncClient(config.server_url, config.ca_file),
                self.factory,
            )
            self.executor = self

    def set_refresh_factory(self, factory):
        self._refresh_factory = factory
        if self.config.login_mode == "local" and self.local_refresh is None:
            self.local_refresh = factory(self.local_api)

    def config_payload(self):
        return {**self.config.as_dict(), "configured": self.config.login_mode == "dingtalk"}

    @staticmethod
    def _dev_auth_config():
        return (
            os.environ.get("FOW_DEV_USERNAME", "").strip(),
            os.environ.get("FOW_DEV_PASSWORD_SHA256", "").strip().lower(),
        )

    def _dev_auth_payload(self):
        username, password_sha256 = self._dev_auth_config()
        return {
            "devConfigured": bool(username and password_sha256),
            "username": username,
            "password_sha256": password_sha256,
        }

    def _local_principal(self, username):
        return {
            "corpId": "local",
            "teamId": "local",
            "team": "local",
            "member": username,
            "handle": username,
            "role": "dev",
            "permissions": [],
        }

    def _local_session(self, token):
        principal = self.dev_sessions.get(token) if token else None
        payload = {
            **self.config_payload(),
            "login_mode": self.config.login_mode,
            "server_url": self.config.server_url,
            "authenticated": isinstance(principal, dict),
            "principal": dict(principal) if isinstance(principal, dict) else None,
            "devConfigured": self._dev_auth_payload()["devConfigured"],
        }
        return 200, payload

    def _local_login(self, body):
        auth = self._dev_auth_payload()
        if not auth["devConfigured"]:
            return 503, {
                "authenticated": False,
                "devConfigured": False,
                "blockedReason": "dev_auth_unconfigured",
            }
        username = body.get("username", "") if isinstance(body, dict) else ""
        password = body.get("password") if isinstance(body, dict) else None
        digest = hashlib.sha256(password.encode("utf-8")).hexdigest() if isinstance(password, str) else ""
        if not isinstance(username, str) or not hmac.compare_digest(username.strip(), auth["username"]):
            return 401, {
                "authenticated": False,
                "devConfigured": True,
                "blockedReason": "dev_auth_invalid",
            }
        if not hmac.compare_digest(digest, auth["password_sha256"]):
            return 401, {
                "authenticated": False,
                "devConfigured": True,
                "blockedReason": "dev_auth_invalid",
            }
        token = secrets.token_urlsafe(32)
        principal = self._local_principal(auth["username"])
        self.dev_sessions[token] = principal
        return 200, {
            "authenticated": True,
            "devConfigured": True,
            "principal": principal,
            "token": token,
        }

    def configure(self, body):
        if not isinstance(body, dict):
            raise ValueError("客户端配置必须是 JSON 对象")
        config = FowClientConfig(
            body.get("login_mode", self.config.login_mode),
            body.get("server_url", self.config.server_url),
            body.get("ca_file", self.config.ca_file),
        )
        if config.login_mode == "dingtalk":
            RemoteSyncClient(config.server_url, config.ca_file)
        config.save(self.config_file)
        self._apply(load_client_config(self.config_file))
        return self.config_payload()

    def dispatch(self, method, path, body, *, token=None):
        route = urlsplit(path).path.rstrip("/")
        if self.config.login_mode == "local":
            if route == "/api/v2/server/session" and method == "GET":
                return self._local_session(token)
            if route == "/api/v2/server/login" and method == "POST":
                return self._local_login(body)
            if route == "/api/v2/server/logout" and method == "POST":
                if token:
                    self.dev_sessions.pop(token, None)
                return 200, {"ok": True}
        if route == "/api/v2/app/update" and method == "GET":
            from .update import update_status

            return 200, update_status()
        if route == "/api/v2/server/config":
            if method == "GET":
                return 200, self.config_payload()
            if method == "POST":
                try:
                    return 200, self.configure(body)
                except (OSError, ValueError) as exc:
                    return 400, {"error": str(exc)}
        if self.config.login_mode == "local" and route == "/api/v2/skypilot/dashboard":
            return dev_dashboard_response(token, self.dev_sessions)
        active = self.team or self.local_api
        status, payload = active.dispatch(method, path, body)
        if route == "/api/v2/server/session":
            payload = {**self.config_payload(), **payload}
            payload["login_mode"] = self.config.login_mode
            payload["server_url"] = self.config.server_url
        return status, payload

    def close(self):
        if self.local_refresh:
            self.local_refresh.request_stop()
            self.local_refresh.stop(timeout=None)
            self.local_refresh = None
        if self.team:
            self.team.close()
        if self.local_api:
            self.local_api.executor.close()
