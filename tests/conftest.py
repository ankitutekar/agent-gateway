"""Shared fixtures for the contract tests: the committed examples, as editable dicts."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from agent_gateway.contracts import load_yaml

CONTRACTS = Path(__file__).parent.parent / "contracts" / "v0"
MANIFEST = CONTRACTS / "examples" / "sre-agent" / "agent.yaml"
REGISTRY = CONTRACTS / "examples" / "agents.yaml"

type WriteYaml = Callable[[Any], Path]


def _as_dict(path: Path) -> dict[str, Any]:
    data = load_yaml(path)
    assert isinstance(data, dict)
    return data  # type: ignore[return-value]  # a YAML mapping; keys are strings here


@pytest.fixture
def manifest_data() -> dict[str, Any]:
    """A fresh copy of the example manifest, to break in one way per test."""
    return _as_dict(MANIFEST)


@pytest.fixture
def registry_data() -> dict[str, Any]:
    return _as_dict(REGISTRY)


class _NoAliasDumper(yaml.SafeDumper):
    """PyYAML writes `&id001` / `*id001` when one object appears twice; our loader refuses
    aliases, so write every repeat out in full instead."""

    def ignore_aliases(self, data: Any) -> bool:
        return True


@pytest.fixture
def write_yaml(tmp_path: Path) -> WriteYaml:
    """Write data to a new YAML file and return its path."""
    count = 0

    def write(data: Any) -> Path:
        nonlocal count
        count += 1
        path = tmp_path / f"file{count}.yaml"
        text: str = yaml.dump(data, Dumper=_NoAliasDumper, sort_keys=False)  # pyright: ignore[reportUnknownMemberType]
        path.write_text(text, encoding="utf-8")
        return path

    return write
