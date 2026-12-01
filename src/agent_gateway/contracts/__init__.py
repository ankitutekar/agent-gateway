"""Contracts shared by the gateway and agents: the agent manifest and the registry (v0)."""

from agent_gateway.contracts.compare import grant_exceeds_request
from agent_gateway.contracts.loader import ContractError, load_manifest, load_registry, load_yaml
from agent_gateway.contracts.models import (
    API_VERSION,
    AgentManifest,
    ArgConstraint,
    Budget,
    Identity,
    ModelAccess,
    Registry,
    RegistryEntry,
    ToolAccess,
)

__all__ = [
    "API_VERSION",
    "AgentManifest",
    "ArgConstraint",
    "Budget",
    "ContractError",
    "Identity",
    "ModelAccess",
    "Registry",
    "RegistryEntry",
    "ToolAccess",
    "grant_exceeds_request",
    "load_manifest",
    "load_registry",
    "load_yaml",
]
