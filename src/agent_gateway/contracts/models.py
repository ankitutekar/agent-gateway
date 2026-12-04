"""Contract v0: the agent manifest (what an agent asks for) and the registry (what it gets).

Agents *request* in their manifest (`agent.yaml`); the gateway deployment *grants* in its
registry (`agents.yaml`). The gateway will enforce only the registry (Phase 3). See ADR 0010.

Every model here is strict, in three ways (the same rule as the harness's tool arguments):

- ``extra="forbid"``: an unknown field is an error, not silently ignored. A typo such as
  ``aproval: none`` must fail loudly, not leave the default in place.
- ``strict=True``: no type coercion. ``max_tokens_per_run: "5000"`` (a string) is rejected.
- ``frozen=True``: once loaded, a contract can't be changed in memory.

Python checks a few rules JSON Schema can't express (no duplicates, one entry per identity).
"""

from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

API_VERSION = "agent-gateway/v0"

# Names are lowercase words joined by hyphens, e.g. "sre-agent", "sre-tools".
Name = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9-]{0,62}$")]
# Tool and argument names: the characters model APIs accept for tool names.
ToolName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,64}$")]
# Free text that must say something: surrounding spaces are stripped before the length check.
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
# An OpenRouter model ID, "vendor/model", e.g. "anthropic/claude-sonnet-5.5".
ModelId = Annotated[str, StringConstraints(pattern=r"^[a-z0-9-]+/[a-z0-9.:-]+$")]
# An Entra object ID (a GUID).
ObjectId = Annotated[
    str,
    StringConstraints(pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"),
]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


def _no_duplicates(kind: str, keys: list[str]) -> None:
    seen: set[str] = set()
    for key in keys:
        if key in seen:
            raise ValueError(f"duplicate {kind}: {key}")
        seen.add(key)


class ArgConstraint(Strict):
    """Narrows one tool argument. v0 has one kind: an allow-list of exact values."""

    one_of: list[Text] = Field(min_length=1, description="The only values allowed.")

    @model_validator(mode="after")
    def _unique(self) -> Self:
        _no_duplicates("value", self.one_of)
        return self


class ToolAccess(Strict):
    """One tool, named by its MCP server and its name on that server."""

    server: Name
    name: ToolName
    approval: Literal["required", "none"] = Field(
        description="Whether a human must approve each call. No default: say it explicitly."
    )
    args: dict[ToolName, ArgConstraint] = Field(
        default_factory=dict[str, ArgConstraint],
        description="Allow-lists for some arguments. Arguments not listed are unconstrained.",
    )

    @property
    def key(self) -> str:
        return f"{self.server}/{self.name}"


class ModelAccess(Strict):
    """One model route: a model at one provider, with its data policy (ADR 0008)."""

    id: ModelId
    provider: Name = Field(description='OpenRouter provider slug, e.g. "anthropic".')
    zdr: bool = Field(default=False, description="Require zero data retention at the provider.")

    @property
    def key(self) -> str:
        return f"{self.id}@{self.provider}"


class Budget(Strict):
    max_tokens_per_run: int = Field(gt=0)
    max_cost_usd_per_day: float = Field(gt=0)


class Access(Strict):
    """What an agent may use. Shared by the request (manifest) and the grant (registry)."""

    tools: list[ToolAccess] = Field(default_factory=list[ToolAccess])
    models: list[ModelAccess] = Field(min_length=1)
    budget: Budget

    @model_validator(mode="after")
    def _unique(self) -> Self:
        _no_duplicates("tool", [t.key for t in self.tools])
        _no_duplicates("model route", [m.key for m in self.models])
        return self


class AgentManifest(Access):
    """What an agent asks for. Written by the agent's team; lives in the agent's repo."""

    api_version: Literal["agent-gateway/v0"] = Field(alias="apiVersion")
    kind: Literal["AgentManifest"]
    agent_id: Name
    description: Text
    owner: Text = Field(description="The team or person to contact about this agent.")


class Identity(Strict):
    """The Entra agent identity this entry is bound to (ADR 0005). Platform-only."""

    agent_identity_id: ObjectId
    blueprint_id: ObjectId


class RegistryEntry(Access):
    """What one agent gets. Written by the platform; the only thing the gateway enforces."""

    agent_id: Name
    status: Literal["active", "suspended"]
    sponsor: Text = Field(description="The human accountable for this agent (ADR 0005).")
    identity: Identity


class Registry(Strict):
    """Every agent the gateway knows. Anything not listed here is refused (default deny)."""

    api_version: Literal["agent-gateway/v0"] = Field(alias="apiVersion")
    kind: Literal["AgentRegistry"]
    agents: list[RegistryEntry]

    @model_validator(mode="after")
    def _unique(self) -> Self:
        _no_duplicates("agent_id", [a.agent_id for a in self.agents])
        # Two entries on one identity would make "which rules apply to this token?" ambiguous.
        _no_duplicates("agent identity", [a.identity.agent_identity_id for a in self.agents])
        return self
