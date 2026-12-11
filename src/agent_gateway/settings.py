"""Gateway settings, read once at start-up from environment variables.

The OpenRouter key lives only here, in the gateway (key isolation, ADR 0011). It is a
SecretStr: printing the settings shows `**********`, never the key.
"""

import os
import re
from collections.abc import Mapping
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

API_KEY_ENV = "OPENROUTER_API_KEY"
# The tool servers the gateway forwards to: "name=url" pairs separated by ";",
# e.g. "sre-tools=http://sre-tools:8000/mcp". Names are as in the registry.
TOOL_SERVERS_ENV = "TOOL_SERVERS"
_SERVER_NAME = re.compile(r"^[a-z][a-z0-9-]{0,62}$")
OPENROUTER_URL = "https://openrouter.ai/api/v1"


class MissingAPIKeyError(Exception):
    pass


def parse_tool_servers(value: str) -> dict[str, str]:
    servers: dict[str, str] = {}
    for item in filter(None, (part.strip() for part in value.split(";"))):
        name, sep, url = item.partition("=")
        if not sep:
            raise ValueError(f"{TOOL_SERVERS_ENV}: expected name=url, got {item!r}")
        servers[name.strip()] = url.strip()
    return servers


class Settings(BaseModel):
    model_config = ConfigDict(frozen=True)

    openrouter_api_key: SecretStr
    openrouter_url: str = OPENROUTER_URL
    upstream_timeout_s: float = Field(default=300.0, gt=0)  # effort-max calls took ~3 minutes
    # Default deny: a server not listed here is unreachable through the gateway.
    tool_servers: dict[str, str] = Field(default_factory=dict[str, str])

    @field_validator("tool_servers")
    @classmethod
    def _check_servers(cls, servers: dict[str, str]) -> dict[str, str]:
        for name, url in servers.items():
            if not _SERVER_NAME.fullmatch(name):
                raise ValueError(f"tool server name {name!r} is not a simple lowercase name")
            parts = urlsplit(url)
            if parts.scheme not in ("http", "https") or not parts.hostname:
                raise ValueError(f"tool server {name!r}: {url!r} is not an http(s) URL")
        return servers

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> "Settings":
        env = os.environ if environ is None else environ
        key = env.get(API_KEY_ENV, "").strip()
        if not key:
            raise MissingAPIKeyError(f"{API_KEY_ENV} is not set; the gateway needs it to start")
        servers = parse_tool_servers(env.get(TOOL_SERVERS_ENV, ""))
        return cls(openrouter_api_key=SecretStr(key), tool_servers=servers)
