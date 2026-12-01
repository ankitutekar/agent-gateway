"""Generate the JSON Schema files in ``contracts/v0/`` from the Pydantic models.

The Python models are the single source of truth. The JSON files are what other repos and
tools read: they describe the same shape without needing this package. A test fails if the
committed files drift from the models; ``agent-gateway contracts export`` rewrites them.

JSON Schema covers the *shape* (fields, types, patterns, unknown fields rejected). A few
rules live only in Python: no duplicate tools or model routes, one registry entry per agent
and per identity, and the grant-vs-request comparison.
"""

import json
from pathlib import Path

from pydantic import BaseModel

from agent_gateway.contracts.models import AgentManifest, Registry

SCHEMA_DIALECT = "https://json-schema.org/draft/2020-12/schema"
SCHEMAS: dict[str, type[BaseModel]] = {
    "agent-manifest.schema.json": AgentManifest,
    "registry.schema.json": Registry,
}


def render(model: type[BaseModel]) -> str:
    """The schema for one model, as the exact text committed to the repo."""
    schema = {"$schema": SCHEMA_DIALECT, **model.model_json_schema(by_alias=True)}
    return json.dumps(schema, indent=2, sort_keys=True) + "\n"


def stale_files(folder: Path) -> list[str]:
    """Schema files in ``folder`` that are missing or differ from the models."""
    return [
        name
        for name, model in SCHEMAS.items()
        if not (folder / name).is_file()
        or (folder / name).read_text(encoding="utf-8") != render(model)
    ]


def export(folder: Path) -> list[str]:
    """Rewrite the stale schema files; returns their names."""
    stale = stale_files(folder)
    folder.mkdir(parents=True, exist_ok=True)
    for name in stale:
        (folder / name).write_text(render(SCHEMAS[name]), encoding="utf-8", newline="\n")
    return stale
