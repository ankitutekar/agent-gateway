"""Read manifest and registry files safely.

YAML is friendlier to write than JSON, but a general YAML reader does more than we want:

- ``yaml.load`` with the default loader can build arbitrary Python objects from tags such as
  ``!!python/object``: a file can run code. We only ever use the *safe* loader, which builds
  plain dicts, lists, strings, numbers and booleans.
- Duplicate keys are silently merged: the *last* one wins. ``approval: required`` followed by
  ``approval: none`` further down would quietly mean "none". We reject duplicates.
- Anchors and aliases (``&x`` / ``*x``) let a tiny file expand into a huge one (the
  "billion laughs" attack). Our files are small and flat, so we reject aliases outright.
"""

from pathlib import Path
from typing import Any, cast

import yaml
from pydantic import BaseModel, ValidationError
from yaml.nodes import MappingNode, Node

from agent_gateway.contracts.models import AgentManifest, Registry

MAX_FILE_BYTES = 256 * 1024


class ContractError(Exception):
    """A contract file could not be read or is invalid. ``problems`` lists every reason."""

    def __init__(self, path: Path, problems: list[str]) -> None:
        super().__init__(f"{path}: " + "; ".join(problems))
        self.path = path
        self.problems = problems


class _StrictLoader(yaml.SafeLoader):
    """The safe loader, plus: no duplicate keys, no aliases."""

    def compose_node(self, parent: Node | None, index: int) -> Node | None:
        if self.check_event(yaml.AliasEvent):
            # PyYAML's type stubs leave peek_event untyped; it returns an Event.
            event = cast(yaml.Event, self.peek_event())  # pyright: ignore[reportUnknownMemberType]
            line = event.start_mark.line + 1 if event.start_mark else "?"
            raise yaml.constructor.ConstructorError(
                problem=f"aliases (*name) are not allowed (line {line})"
            )
        return super().compose_node(parent, index)

    def construct_mapping(self, node: MappingNode, deep: bool = False) -> dict[Any, Any]:
        seen: set[object] = set()
        for key_node, _ in node.value:
            # The stubs leave construct_object's node parameter untyped.
            key: object = self.construct_object(key_node, deep=deep)  # pyright: ignore[reportUnknownMemberType]
            if key in seen:
                raise yaml.constructor.ConstructorError(
                    None, None, f"duplicate key {key!r}", key_node.start_mark
                )
            seen.add(key)
        return super().construct_mapping(node, deep=deep)


def load_yaml(path: Path) -> object:
    """Parse one YAML file with the strict loader. Raises ContractError on any problem."""
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise ContractError(path, [f"cannot read file ({exc.strerror})"]) from exc
    if len(raw) > MAX_FILE_BYTES:
        raise ContractError(path, [f"file is larger than {MAX_FILE_BYTES} bytes"])
    try:
        return yaml.load(raw, Loader=_StrictLoader)  # noqa: S506 (a SafeLoader subclass)
    except yaml.YAMLError as exc:
        raise ContractError(path, [f"invalid YAML: {exc}"]) from exc


def problems(error: ValidationError) -> list[str]:
    """One line per problem, like "tools.0.approval: Field required".

    The rejected values themselves are left out: an error message should never echo
    back whatever was in the file.
    """
    lines: list[str] = []
    for item in error.errors(include_input=False, include_url=False):
        where = ".".join(str(part) for part in item["loc"]) or "(top level)"
        lines.append(f"{where}: {item['msg']}")
    return lines


def _load[M: BaseModel](path: Path, model: type[M]) -> M:
    data = load_yaml(path)
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        raise ContractError(path, problems(exc)) from exc


def load_manifest(path: Path) -> AgentManifest:
    return _load(path, AgentManifest)


def load_registry(path: Path) -> Registry:
    return _load(path, Registry)
