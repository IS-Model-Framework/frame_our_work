from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

DEFAULT_LOGIN_MODE = "dingtalk"
DEFAULT_SERVER_URL = "https://fow.frame.infiscale.cn"
UPDATE_MANIFEST_URL_ENV = "FOW_UPDATE_MANIFEST_URL"
UPDATE_MANIFEST_URLS_ENV = "FOW_UPDATE_MANIFEST_URLS"


def configured_update_manifest_urls() -> list[str]:
    """Return administrator-provided update mirrors in priority order."""
    values = os.environ.get(UPDATE_MANIFEST_URLS_ENV, "")
    urls = [item.strip() for item in values.replace("\r", "\n").split("\n") for item in item.split(",") if item.strip()]
    explicit = os.environ.get(UPDATE_MANIFEST_URL_ENV)
    if explicit and explicit.strip():
        urls.insert(0, explicit.strip())
    return list(dict.fromkeys(urls))


def config_path() -> Path:
    override = os.environ.get("FOW_CLIENT_CONFIG", "").strip()
    if override:
        return Path(override).expanduser()
    root = Path(os.environ.get("LOCALAPPDATA", Path.home() / ".fow"))
    return root / "FrameOurWork" / "client_config.json"


def validate_server_url(value: str) -> str:
    value = str(value or "").strip().rstrip("/")
    parsed = urlsplit(value)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.path
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("团队服务器地址必须是无路径、无凭据的 HTTPS 地址")
    return value


@dataclass(frozen=True)
class FowClientConfig:
    login_mode: str = DEFAULT_LOGIN_MODE
    server_url: str = DEFAULT_SERVER_URL
    ca_file: str | None = None

    def __post_init__(self) -> None:
        if self.login_mode not in {"dingtalk", "local"}:
            raise ValueError("登录模式必须是 dingtalk 或 local")
        object.__setattr__(self, "server_url", validate_server_url(self.server_url))
        if self.ca_file is not None:
            ca_file = str(self.ca_file).strip()
            object.__setattr__(self, "ca_file", ca_file or None)

    def as_dict(self) -> dict[str, str | None]:
        return {
            "login_mode": self.login_mode,
            "server_url": self.server_url,
            "ca_file": self.ca_file,
        }

    def save(self, path: str | Path | None = None) -> None:
        destination = Path(path) if path is not None else config_path()
        destination.parent.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix="client_config-", suffix=".tmp", dir=destination.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(self.as_dict(), handle, ensure_ascii=False, indent=2)
                handle.write("\n")
            os.replace(name, destination)
        finally:
            if os.path.exists(name):
                os.unlink(name)


def load_client_config(path: str | Path | None = None) -> FowClientConfig:
    source = Path(path) if path is not None else config_path()
    values: dict[str, object] = {}
    if source.is_file():
        with source.open(encoding="utf-8") as handle:
            loaded = json.load(handle)
        if not isinstance(loaded, dict):
            raise ValueError("客户端配置必须是 JSON 对象")
        values.update(loaded)
    login_mode = os.environ.get("FOW_LOGIN_MODE", values.get("login_mode", DEFAULT_LOGIN_MODE))
    server_url = os.environ.get("FOW_SERVER_URL", values.get("server_url", DEFAULT_SERVER_URL))
    ca_file = os.environ.get("FOW_SERVER_CA_FILE", values.get("ca_file"))
    return FowClientConfig(
        str(login_mode), str(server_url), None if ca_file is None else str(ca_file)
    )
