"""A grant wider than its request is flagged for a reviewer."""

from collections.abc import Callable
from typing import Any

import pytest

from agent_gateway.contracts import AgentManifest, RegistryEntry, grant_exceeds_request

type Grant = dict[str, Any]


def _pair(
    manifest_data: dict[str, Any], registry_data: dict[str, Any]
) -> tuple[AgentManifest, RegistryEntry]:
    manifest = AgentManifest.model_validate(manifest_data)
    entry = RegistryEntry.model_validate(registry_data["agents"][0])
    return manifest, entry


def test_the_example_grant_is_within_the_request(
    manifest_data: dict[str, Any], registry_data: dict[str, Any]
) -> None:
    # The example grants less than asked: one model route of two, half the daily budget.
    assert grant_exceeds_request(*_pair(manifest_data, registry_data)) == []


def _restart(data: dict[str, Any]) -> dict[str, Any]:
    return next(t for t in data["tools"] if t["name"] == "restart_app")


# Each case widens the example grant in one way. The declared type lets the type checker
# know what `g` is inside each lambda.
WIDER: list[tuple[Callable[[Grant], object], str]] = [
    (
        lambda g: g["tools"].append(
            {"server": "sre-tools", "name": "scale_app", "approval": "required"}
        ),
        "tool sre-tools/scale_app: granted but not requested",
    ),
    (
        lambda g: _restart(g).update(approval="none"),
        "request needs approval, grant does not",
    ),
    (
        lambda g: _restart(g).update(args={}),
        "argument 'app' unconstrained in the grant",
    ),
    (
        lambda g: _restart(g)["args"]["app"]["one_of"].append("prod-db"),
        "argument 'app' also allows ['prod-db']",
    ),
    (
        lambda g: g["models"].append({"id": "openai/gpt-6", "provider": "openai"}),
        "model openai/gpt-6@openai: granted but not requested",
    ),
    (
        lambda g: g["models"][0].update(zdr=False),
        "request needs zero data retention, grant does not",
    ),
    (
        lambda g: g["budget"].update(max_tokens_per_run=999_999),
        "max_tokens_per_run is higher than requested",
    ),
    (
        lambda g: g["budget"].update(max_cost_usd_per_day=100.0),
        "max_cost_usd_per_day is higher than requested",
    ),
]


@pytest.mark.parametrize(("change", "finding"), WIDER)
def test_wider_grants_are_flagged(
    manifest_data: dict[str, Any],
    registry_data: dict[str, Any],
    change: Callable[[Grant], object],
    finding: str,
) -> None:
    change(registry_data["agents"][0])
    findings = grant_exceeds_request(*_pair(manifest_data, registry_data))
    assert len(findings) == 1
    assert finding in findings[0]


def test_narrower_grants_are_fine(
    manifest_data: dict[str, Any], registry_data: dict[str, Any]
) -> None:
    grant = registry_data["agents"][0]
    grant["tools"] = [t for t in grant["tools"] if t["name"] != "restart_app"]  # no restarts
    assert grant_exceeds_request(*_pair(manifest_data, registry_data)) == []


def test_a_constraint_the_request_lacked_is_fine(
    manifest_data: dict[str, Any], registry_data: dict[str, Any]
) -> None:
    logs = next(t for t in registry_data["agents"][0]["tools"] if t["name"] == "query_logs")
    logs["args"] = {"app": {"one_of": ["target-app"]}}  # the platform narrows further
    assert grant_exceeds_request(*_pair(manifest_data, registry_data)) == []


def test_a_different_agent_is_reported(
    manifest_data: dict[str, Any], registry_data: dict[str, Any]
) -> None:
    registry_data["agents"][0]["agent_id"] = "other-agent"
    findings = grant_exceeds_request(*_pair(manifest_data, registry_data))
    assert findings == ["manifest is for 'sre-agent', registry entry is for 'other-agent'"]
