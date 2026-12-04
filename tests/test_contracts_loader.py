"""Reading contract files: only plain data, no duplicate keys, no aliases, no echoed values."""

from pathlib import Path

import pytest

from agent_gateway.contracts import ContractError, load_manifest, load_yaml
from agent_gateway.contracts.loader import MAX_FILE_BYTES


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "agent.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def test_plain_yaml_loads(tmp_path: Path) -> None:
    assert load_yaml(_write(tmp_path, "a: 1\nb: [x, y]\n")) == {"a": 1, "b": ["x", "y"]}


def test_python_tags_are_refused(tmp_path: Path) -> None:
    # With an unsafe loader this line would run a shell command while reading the file.
    path = _write(tmp_path, 'owner: !!python/object/apply:os.system ["echo pwned"]\n')
    with pytest.raises(ContractError, match="invalid YAML"):
        load_yaml(path)


def test_duplicate_keys_are_refused(tmp_path: Path) -> None:
    # A plain YAML reader keeps the last one: this would silently mean "none".
    path = _write(tmp_path, "approval: required\nname: restart_app\napproval: none\n")
    with pytest.raises(ContractError, match="duplicate key 'approval'"):
        load_yaml(path)


def test_duplicate_keys_are_refused_when_nested(tmp_path: Path) -> None:
    path = _write(tmp_path, "budget:\n  max_tokens_per_run: 1\n  max_tokens_per_run: 9\n")
    with pytest.raises(ContractError, match="duplicate key"):
        load_yaml(path)


def test_aliases_are_refused(tmp_path: Path) -> None:
    # The start of a "billion laughs": each line repeats the one before it ten times.
    text = 'a: &a ["x","x","x","x","x","x","x","x","x","x"]\nb: &b [*a,*a,*a,*a,*a,*a]\n'
    with pytest.raises(ContractError, match="aliases"):
        load_yaml(_write(tmp_path, text))


def test_large_files_are_refused(tmp_path: Path) -> None:
    path = _write(tmp_path, "a: " + "x" * MAX_FILE_BYTES + "\n")
    with pytest.raises(ContractError, match="larger than"):
        load_yaml(path)


def test_a_missing_file_is_a_contract_error(tmp_path: Path) -> None:
    with pytest.raises(ContractError, match="cannot read file"):
        load_yaml(tmp_path / "nope.yaml")


def test_broken_yaml_is_a_contract_error(tmp_path: Path) -> None:
    with pytest.raises(ContractError, match="invalid YAML"):
        load_yaml(_write(tmp_path, "tools: [unclosed\n"))


def test_a_list_at_the_top_is_invalid(tmp_path: Path) -> None:
    with pytest.raises(ContractError):
        load_manifest(_write(tmp_path, "- a\n- b\n"))


def test_errors_do_not_echo_values(tmp_path: Path) -> None:
    # Someone pastes a key into the wrong field: the error must not print it back.
    pasted = "sk-or-v1-test-not-a-real-key-0123456789"  # fake, shaped like a real key
    path = _write(
        tmp_path, f"apiVersion: agent-gateway/v0\nkind: AgentManifest\nowner: [{pasted}]\n"
    )
    with pytest.raises(ContractError) as caught:
        load_manifest(path)
    assert pasted not in str(caught.value)
    assert any(p.startswith("owner:") for p in caught.value.problems)
