"""Gateway settings, read once at start-up from environment variables.

The OpenRouter key lives only here, in the gateway (key isolation, ADR 0011). It is a
SecretStr: printing the settings shows `**********`, never the key.
"""

import os
from collections.abc import Mapping

from pydantic import BaseModel, ConfigDict, Field, SecretStr

API_KEY_ENV = "OPENROUTER_API_KEY"
OPENROUTER_URL = "https://openrouter.ai/api/v1"


class MissingAPIKeyError(Exception):
    pass


class Settings(BaseModel):
    model_config = ConfigDict(frozen=True)

    openrouter_api_key: SecretStr
    openrouter_url: str = OPENROUTER_URL
    upstream_timeout_s: float = Field(default=300.0, gt=0)  # effort-max calls took ~3 minutes

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> "Settings":
        env = os.environ if environ is None else environ
        key = env.get(API_KEY_ENV, "").strip()
        if not key:
            raise MissingAPIKeyError(f"{API_KEY_ENV} is not set; the gateway needs it to start")
        return cls(openrouter_api_key=SecretStr(key))
