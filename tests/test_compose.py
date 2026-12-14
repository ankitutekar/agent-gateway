"""The network walls in compose.yaml, checked as rules (step 1.5, ADR 0011).

The live checks (probing from inside the containers) run by hand with Docker. These run in
CI on every change, so a careless edit to compose.yaml, like giving the agent a route to
the tool server, fails a test before anyone runs anything.
"""

from pathlib import Path
from typing import Any

import pytest
import yaml

from agent_gateway.settings import parse_tool_allow

COMPOSE = Path(__file__).parent.parent / "compose.yaml"


@pytest.fixture(scope="module")
def compose() -> dict[str, Any]:
    data = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data  # type: ignore[return-value]


def _service(compose: dict[str, Any], name: str) -> dict[str, Any]:
    return compose["services"][name]


def _env(service: dict[str, Any]) -> dict[str, str | None]:
    """Compose's list form: "NAME=value", or "NAME" alone to pass a value through."""
    pairs = [item.split("=", 1) for item in service.get("environment", [])]
    return {pair[0]: pair[1] if len(pair) == 2 else None for pair in pairs}


def test_the_agent_reaches_only_the_gateway_and_the_trace_viewer(compose: dict[str, Any]) -> None:
    assert set(_service(compose, "agent")["networks"]) == {"agent-net", "telemetry-net"}


def test_the_tool_server_reaches_only_the_gateway(compose: dict[str, Any]) -> None:
    assert _service(compose, "sre-tools")["networks"] == ["tools-net"]


def test_only_the_gateway_has_internet_access(compose: dict[str, Any]) -> None:
    on_egress = [n for n, s in compose["services"].items() if "egress" in s["networks"]]
    assert on_egress == ["gateway"]


@pytest.mark.parametrize("network", ["agent-net", "tools-net", "telemetry-net"])
def test_inner_networks_are_internal(compose: dict[str, Any], network: str) -> None:
    assert compose["networks"][network] == {"internal": True}


def test_the_key_goes_to_the_gateway_only(compose: dict[str, Any]) -> None:
    for name, service in compose["services"].items():
        has_key = "OPENROUTER_API_KEY" in _env(service)
        assert has_key == (name == "gateway"), name
    # And it is passed through from the terminal, never written into the file.
    assert _env(_service(compose, "gateway"))["OPENROUTER_API_KEY"] is None
    assert "sk-or-" not in COMPOSE.read_text(encoding="utf-8")


def test_the_gateway_knows_the_tool_server_by_its_service_name(compose: dict[str, Any]) -> None:
    servers = _env(_service(compose, "gateway"))["TOOL_SERVERS"]
    assert servers == "sre-tools=http://sre-tools:8000/mcp"
    allowed = _env(_service(compose, "sre-tools"))["TOOL_SERVER_ALLOWED_HOSTS"]
    assert allowed == "sre-tools:*"  # the name the gateway uses, and only that


def test_the_agent_gets_no_change_tools(compose: dict[str, Any]) -> None:
    # ADR 0014: propose now, act with approval from 5.3. The read tools only.
    allow = parse_tool_allow(_env(_service(compose, "gateway"))["TOOL_ALLOW"] or "")
    assert set(allow) == {"sre-tools"}
    assert len(allow["sre-tools"]) == 9
    assert not allow["sre-tools"] & {"restart_app", "scale_app"}


def test_published_ports_are_local_only(compose: dict[str, Any]) -> None:
    for name, service in compose["services"].items():
        for port in service.get("ports", []):
            assert str(port).startswith("127.0.0.1:"), (name, port)


def test_images_are_pinned(compose: dict[str, Any]) -> None:
    for name, service in compose["services"].items():
        image = service.get("image", "")
        if "build" not in service:  # images we pull rather than build
            assert ":" in image and not image.endswith(":latest"), (name, image)


def test_the_agent_is_a_one_off_job(compose: dict[str, Any]) -> None:
    # Started only by `docker compose run`, so `up` never runs it by surprise.
    assert _service(compose, "agent")["profiles"] == ["run"]


def test_the_tool_server_is_the_real_one_and_keeps_its_action_log(
    compose: dict[str, Any],
) -> None:
    tools = _service(compose, "sre-tools")
    assert tools["command"][:3] == ["python", "-m", "sre_agent.tools"]
    assert _env(tools)["ACTION_LOG_PATH"] == "/runs/actions.jsonl"
    assert "./runs:/runs" in tools["volumes"]


def test_the_agent_cannot_reach_the_action_log(compose: dict[str, Any]) -> None:
    # The record of what the agent did must be out of the agent's reach (step 2.1).
    for volume in _service(compose, "agent").get("volumes", []):
        assert "runs" not in volume.split(":")[0], volume


def test_the_run_s_scenario_is_set_by_whoever_starts_it(compose: dict[str, Any]) -> None:
    command = _service(compose, "agent")["command"]
    assert command[command.index("--scenario") + 1] == "bad-deploy"
