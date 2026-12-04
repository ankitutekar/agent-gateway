"""Contract v0: what a valid manifest and registry look like, and what is rejected.

Each invalid case starts from the committed example and breaks exactly one thing, so a
failure points at one rule.
"""

from pathlib import Path
from typing import Any

import pytest

from agent_gateway.contracts import (
    API_VERSION,
    ContractError,
    load_manifest,
    load_registry,
)
from conftest import MANIFEST, REGISTRY, WriteYaml


def test_the_examples_are_valid() -> None:
    manifest = load_manifest(MANIFEST)
    registry = load_registry(REGISTRY)
    assert manifest.api_version == API_VERSION
    assert manifest.agent_id == "sre-agent"
    assert [a.agent_id for a in registry.agents] == ["sre-agent"]
    restart = next(t for t in manifest.tools if t.name == "restart_app")
    assert restart.approval == "required"
    assert restart.args["app"].one_of == ["target-app"]


def _problems(path: Path, load: Any = load_manifest) -> str:
    with pytest.raises(ContractError) as caught:
        load(path)
    return "\n".join(caught.value.problems)


# --- The acceptance checks from the plan ---


@pytest.mark.parametrize(
    ("where", "field"),
    [
        ((), "colour"),  # top level
        (("tools", 0), "aproval"),  # a typo next to a real field
        (("budget",), "max_tokens_per_day"),
        (("models", 0), "fallbacks"),
    ],
)
def test_unknown_fields_are_rejected(
    manifest_data: dict[str, Any], write_yaml: WriteYaml, where: tuple[Any, ...], field: str
) -> None:
    target: Any = manifest_data
    for step in where:
        target = target[step]
    target[field] = "x"
    assert "Extra inputs are not permitted" in _problems(write_yaml(manifest_data))


@pytest.mark.parametrize("owner", [None, "", "   "])
def test_a_manifest_needs_an_owner(
    manifest_data: dict[str, Any], write_yaml: WriteYaml, owner: str | None
) -> None:
    if owner is None:
        del manifest_data["owner"]
    else:
        manifest_data["owner"] = owner
    assert "owner" in _problems(write_yaml(manifest_data))


@pytest.mark.parametrize("version", [None, "agent-gateway/v1", "v0", 0])
def test_the_version_is_required_and_checked(
    manifest_data: dict[str, Any], write_yaml: WriteYaml, version: Any
) -> None:
    if version is None:
        del manifest_data["apiVersion"]
    else:
        manifest_data["apiVersion"] = version
    assert "apiVersion" in _problems(write_yaml(manifest_data))


def test_the_kind_must_match_the_file(
    manifest_data: dict[str, Any], registry_data: dict[str, Any], write_yaml: WriteYaml
) -> None:
    # A registry handed to the manifest loader, and the other way round, must fail.
    assert "kind" in _problems(write_yaml(registry_data), load_manifest)
    assert "kind" in _problems(write_yaml(manifest_data), load_registry)


# --- Platform-only fields can't appear in a manifest ---


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("identity", {"agent_identity_id": "00000000-0000-0000-0000-000000000002"}),
        ("sponsor", "someone-else"),
        ("status", "active"),
    ],
)
def test_a_manifest_cannot_set_platform_fields(
    manifest_data: dict[str, Any], write_yaml: WriteYaml, field: str, value: Any
) -> None:
    manifest_data[field] = value
    assert "Extra inputs are not permitted" in _problems(write_yaml(manifest_data))


# --- Tools, models and budget ---


def test_approval_must_be_stated(manifest_data: dict[str, Any], write_yaml: WriteYaml) -> None:
    del manifest_data["tools"][4]["approval"]
    assert "tools.4.approval" in _problems(write_yaml(manifest_data))


@pytest.mark.parametrize("approval", ["maybe", True, "Required"])
def test_approval_has_two_values(
    manifest_data: dict[str, Any], write_yaml: WriteYaml, approval: Any
) -> None:
    manifest_data["tools"][4]["approval"] = approval
    assert "tools.4.approval" in _problems(write_yaml(manifest_data))


def test_an_allow_list_cannot_be_empty(
    manifest_data: dict[str, Any], write_yaml: WriteYaml
) -> None:
    manifest_data["tools"][4]["args"]["app"]["one_of"] = []
    assert "one_of" in _problems(write_yaml(manifest_data))


def test_duplicate_tools_are_rejected(manifest_data: dict[str, Any], write_yaml: WriteYaml) -> None:
    restart = dict(manifest_data["tools"][4], approval="none", args={})
    manifest_data["tools"].append(restart)
    assert "duplicate tool: sre-tools/restart_app" in _problems(write_yaml(manifest_data))


def test_duplicate_model_routes_are_rejected(
    manifest_data: dict[str, Any], write_yaml: WriteYaml
) -> None:
    manifest_data["models"].append(dict(manifest_data["models"][0]))
    assert "duplicate model route" in _problems(write_yaml(manifest_data))


def test_at_least_one_model(manifest_data: dict[str, Any], write_yaml: WriteYaml) -> None:
    manifest_data["models"] = []
    assert "models" in _problems(write_yaml(manifest_data))


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("max_tokens_per_run", "50000"),  # a string: no coercion
        ("max_tokens_per_run", 0),
        ("max_tokens_per_run", -1),
        ("max_tokens_per_run", 5.5),
        ("max_cost_usd_per_day", "2.0"),
        ("max_cost_usd_per_day", 0),
    ],
)
def test_budget_values_are_positive_numbers(
    manifest_data: dict[str, Any], write_yaml: WriteYaml, field: str, value: Any
) -> None:
    manifest_data["budget"][field] = value
    assert f"budget.{field}" in _problems(write_yaml(manifest_data))


@pytest.mark.parametrize("name", ["SRE-Agent", "sre agent", "-sre", "", "a" * 64])
def test_agent_ids_are_simple_names(
    manifest_data: dict[str, Any], write_yaml: WriteYaml, name: str
) -> None:
    manifest_data["agent_id"] = name
    assert "agent_id" in _problems(write_yaml(manifest_data))


# --- The registry ---


def test_the_registry_needs_platform_fields(
    registry_data: dict[str, Any], write_yaml: WriteYaml
) -> None:
    entry = registry_data["agents"][0]
    for field in ("identity", "sponsor", "status"):
        del entry[field]
    problems = _problems(write_yaml(registry_data), load_registry)
    for field in ("identity", "sponsor", "status"):
        assert f"agents.0.{field}: Field required" in problems


@pytest.mark.parametrize("status", ["enabled", "paused", None])
def test_status_is_active_or_suspended(
    registry_data: dict[str, Any], write_yaml: WriteYaml, status: Any
) -> None:
    registry_data["agents"][0]["status"] = status
    assert "status" in _problems(write_yaml(registry_data), load_registry)


@pytest.mark.parametrize("bad", ["not-a-guid", "00000000-0000-0000-0000-00000000000G", ""])
def test_identity_ids_are_guids(
    registry_data: dict[str, Any], write_yaml: WriteYaml, bad: str
) -> None:
    registry_data["agents"][0]["identity"]["agent_identity_id"] = bad
    assert "agent_identity_id" in _problems(write_yaml(registry_data), load_registry)


def _second_agent(registry_data: dict[str, Any]) -> dict[str, Any]:
    first = registry_data["agents"][0]
    second = dict(first, agent_id="other-agent", identity=dict(first["identity"]))
    second["identity"]["agent_identity_id"] = "00000000-0000-0000-0000-000000000002"
    registry_data["agents"].append(second)
    return second


def test_two_agents_are_fine(registry_data: dict[str, Any], write_yaml: WriteYaml) -> None:
    _second_agent(registry_data)
    assert len(load_registry(write_yaml(registry_data)).agents) == 2


def test_one_entry_per_agent(registry_data: dict[str, Any], write_yaml: WriteYaml) -> None:
    _second_agent(registry_data)["agent_id"] = "sre-agent"
    assert "duplicate agent_id: sre-agent" in _problems(write_yaml(registry_data), load_registry)


def test_one_entry_per_identity(registry_data: dict[str, Any], write_yaml: WriteYaml) -> None:
    # Two entries on one identity: the gateway couldn't tell which rules apply to a token.
    first_id = registry_data["agents"][0]["identity"]["agent_identity_id"]
    _second_agent(registry_data)["identity"]["agent_identity_id"] = first_id
    assert "duplicate agent identity" in _problems(write_yaml(registry_data), load_registry)


def test_an_empty_registry_is_valid(registry_data: dict[str, Any], write_yaml: WriteYaml) -> None:
    # No agents means everything is refused: valid, and the safest possible registry.
    registry_data["agents"] = []
    assert load_registry(write_yaml(registry_data)).agents == []
