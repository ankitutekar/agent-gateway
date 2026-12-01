"""The committed JSON Schema files, and the command line."""

import json
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from agent_gateway.cli import main
from agent_gateway.contracts.schemas import SCHEMAS, export, stale_files
from conftest import CONTRACTS, MANIFEST, REGISTRY, WriteYaml


def _validator(name: str) -> Draft202012Validator:
    schema = json.loads((CONTRACTS / name).read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)  # the file is itself a valid JSON Schema
    return Draft202012Validator(schema)


def _errors(validator: Draft202012Validator, instance: dict[str, Any]) -> list[str]:
    # jsonschema's type hints are incomplete for iter_errors.
    return [e.message for e in validator.iter_errors(instance)]  # pyright: ignore[reportUnknownMemberType]


# --- The JSON Schema files ---


def test_committed_schemas_match_the_models() -> None:
    assert stale_files(CONTRACTS) == [], "run `uv run agent-gateway contracts export`"


def test_examples_pass_the_json_schemas(
    manifest_data: dict[str, Any], registry_data: dict[str, Any]
) -> None:
    # Another repo can check its files with the JSON alone, without importing this package.
    assert not _errors(_validator("agent-manifest.schema.json"), manifest_data)
    assert not _errors(_validator("registry.schema.json"), registry_data)


def test_the_json_schemas_reject_the_same_basics(manifest_data: dict[str, Any]) -> None:
    validator = _validator("agent-manifest.schema.json")
    unknown = dict(manifest_data, colour="blue")
    no_owner = {k: v for k, v in manifest_data.items() if k != "owner"}
    wrong_version = dict(manifest_data, apiVersion="agent-gateway/v1")
    for bad in (unknown, no_owner, wrong_version):
        assert _errors(validator, bad)


def _objects(node: Any) -> list[dict[str, Any]]:
    """Every JSON Schema object definition (with "properties") anywhere in the tree."""
    found: list[dict[str, Any]] = []
    if isinstance(node, dict):
        if "properties" in node:
            found.append(node)  # type: ignore[arg-type]
        for value in node.values():  # type: ignore[misc]
            found += _objects(value)
    elif isinstance(node, list):
        for value in node:  # type: ignore[misc]
            found += _objects(value)
    return found


@pytest.mark.parametrize("name", sorted(SCHEMAS))
def test_every_object_forbids_unknown_fields(name: str) -> None:
    schema = json.loads((CONTRACTS / name).read_text(encoding="utf-8"))
    objects = _objects(schema)
    assert objects
    assert all(o.get("additionalProperties") is False for o in objects)


def test_export_writes_only_stale_files(tmp_path: Path) -> None:
    assert sorted(export(tmp_path)) == sorted(SCHEMAS)
    assert export(tmp_path) == []
    (tmp_path / "registry.schema.json").write_text("{}", encoding="utf-8")
    assert export(tmp_path) == ["registry.schema.json"]


# --- The command line ---


def test_cli_validates_the_examples(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["validate", "manifest", str(MANIFEST)]) == 0
    assert main(["validate", "registry", str(REGISTRY), "--manifest", str(MANIFEST)]) == 0
    out = capsys.readouterr().out
    assert "OK" in out and "WARN" not in out


def test_cli_reports_every_problem(
    manifest_data: dict[str, Any], write_yaml: WriteYaml, capsys: pytest.CaptureFixture[str]
) -> None:
    del manifest_data["owner"]
    manifest_data["colour"] = "blue"
    assert main(["validate", "manifest", str(write_yaml(manifest_data))]) == 1
    err = capsys.readouterr().err
    assert "INVALID" in err
    assert "owner: Field required" in err
    assert "colour: Extra inputs are not permitted" in err


def test_cli_warns_about_a_wider_grant(
    registry_data: dict[str, Any], write_yaml: WriteYaml, capsys: pytest.CaptureFixture[str]
) -> None:
    registry_data["agents"][0]["budget"]["max_cost_usd_per_day"] = 50.0
    registry = write_yaml(registry_data)
    assert main(["validate", "registry", str(registry), "--manifest", str(MANIFEST)]) == 0
    assert "WARN sre-agent: budget: max_cost_usd_per_day" in capsys.readouterr().out


def test_cli_notes_unmatched_agents(
    manifest_data: dict[str, Any],
    registry_data: dict[str, Any],
    write_yaml: WriteYaml,
    capsys: pytest.CaptureFixture[str],
) -> None:
    manifest_data["agent_id"] = "new-agent"
    args = ["validate", "registry", str(write_yaml(registry_data))]
    assert main([*args, "--manifest", str(write_yaml(manifest_data))]) == 0
    out = capsys.readouterr().out
    assert "WARN new-agent: has a manifest but no registry entry" in out
    assert "NOTE sre-agent: no manifest given" in out


def test_cli_export_check(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["contracts", "export", "--check", "--dir", str(tmp_path)]) == 1
    assert "STALE" in capsys.readouterr().err
    assert main(["contracts", "export", "--dir", str(tmp_path)]) == 0
    assert main(["contracts", "export", "--check", "--dir", str(tmp_path)]) == 0


def test_cli_needs_a_command() -> None:
    with pytest.raises(SystemExit) as caught:
        main([])
    assert caught.value.code == 2
