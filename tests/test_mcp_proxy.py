"""The MCP proxy: unit tests against a fake tool server, and end-to-end tests with the real
MCP SDK on both sides (client as the agent, server as the tool server), all in-process.
"""

import json
from collections.abc import Callable, Iterator
from typing import Any

import httpx
import httpx2
import pytest
from fastapi.testclient import TestClient
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.types import TextContent
from pydantic import SecretStr

from agent_gateway.app import create_app
from agent_gateway.mcp_proxy import MAX_RESPONSE_BYTES, has_duplicate_keys
from agent_gateway.observe import RecordingObserver, ToolExchange
from agent_gateway.proxy_common import canonical_hash
from agent_gateway.settings import Settings, parse_tool_allow, parse_tool_servers
from mcp_toy import toy_server

KEY = "sk-or-v1-test-gateway-key-not-real-0123"  # fake
AGENT_CREDENTIAL = "agent-credential-must-not-travel"  # fake
TOY_URL = "http://127.0.0.1:8000/mcp"  # the address the toy server accepts (see below)
CALL = {
    "jsonrpc": "2.0",
    "id": 3,
    "method": "tools/call",
    "params": {"name": "get_owner", "arguments": {"service": "payments-api"}},
}
RESULT = {
    "jsonrpc": "2.0",
    "id": 3,
    "result": {"content": [{"type": "text", "text": "team-payments"}], "isError": False},
}

TOY_TOOLS = frozenset({"get_service_status", "get_owner"})  # both of the toy server's tools

Handler = Callable[[httpx.Request], httpx.Response]


def _settings(url: str = TOY_URL, allow: frozenset[str] | None = TOY_TOOLS) -> Settings:
    return Settings(
        openrouter_api_key=SecretStr(KEY),
        tool_servers={"toy-tools": url},
        tool_allow={} if allow is None else {"toy-tools": allow},
    )


# --- Unit tests: a fake tool server ---


class Gateway:
    def __init__(self, handler: Handler, allow: frozenset[str] | None = TOY_TOOLS) -> None:
        self.upstream: list[httpx.Request] = []
        self.observer = RecordingObserver()

        def capture(request: httpx.Request) -> httpx.Response:
            request.read()
            self.upstream.append(request)
            return handler(request)

        app = create_app(
            _settings(allow=allow),
            observer=self.observer,
            mcp_transport=httpx.MockTransport(capture),
        )
        self.client: httpx2.Client = TestClient(app)

    def post(
        self, body: object = CALL, headers: dict[str, str] | None = None, server: str = "toy-tools"
    ) -> httpx2.Response:
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        base = {"content-type": "application/json", "x-agent-id": "sre-agent"}
        return self.client.post(f"/mcp/{server}", content=raw, headers=base | (headers or {}))

    @property
    def exchange(self) -> ToolExchange:
        assert len(self.observer.tool_exchanges) == 1
        return self.observer.tool_exchanges[0]


def _reply(status: int, body: bytes, content_type: str = "application/json") -> Handler:
    return lambda request: httpx.Response(
        status, content=body, headers={"content-type": content_type}
    )


@pytest.fixture
def gateway() -> Iterator[Gateway]:
    gw = Gateway(_reply(200, json.dumps(RESULT).encode()))
    with gw.client:
        yield gw


def test_body_and_reply_pass_unchanged(gateway: Gateway) -> None:
    raw = b'{"jsonrpc":"2.0",  "id":3,"method":"tools/call","params":{"name":"get_owner"}}'
    response = gateway.post(raw)
    assert gateway.upstream[0].content == raw
    assert str(gateway.upstream[0].url) == TOY_URL
    assert response.content == json.dumps(RESULT).encode()


def test_unknown_servers_are_not_forwarded(gateway: Gateway) -> None:
    response = gateway.post(server="other-tools")
    assert response.status_code == 404
    assert response.json()["error"]["message"] == "gateway: unknown tool server: other-tools"
    assert gateway.upstream == []


def test_get_streams_are_not_supported(gateway: Gateway) -> None:
    assert gateway.client.get("/mcp/toy-tools").status_code == 405


def test_no_token_passthrough(gateway: Gateway) -> None:
    gateway.post(headers={"authorization": f"Bearer {AGENT_CREDENTIAL}", "cookie": "s=1"})
    sent = gateway.upstream[0].headers
    assert "authorization" not in sent
    assert AGENT_CREDENTIAL not in str(sent)
    assert "cookie" not in sent and "x-agent-id" not in sent


def test_mcp_headers_are_forwarded(gateway: Gateway) -> None:
    mcp_headers = {
        "mcp-protocol-version": "2026-07-28",
        "mcp-method": "tools/call",
        "mcp-name": "get_owner",
        "mcp-param-service": "payments-api",
        "mcp-session-id": "abc",
    }
    gateway.post(headers=mcp_headers | {"x-other": "1"})
    sent = gateway.upstream[0].headers
    for name, value in mcp_headers.items():
        assert sent[name] == value
    assert "x-other" not in sent


def test_the_scenario_header_is_forwarded_and_recorded_unverified(gateway: Gateway) -> None:
    # Step 2.1: the run's scenario for the SRE tool server. Passed on as sent; the tool
    # server decides whether it knows it. Recorded for the trace, marked unverified.
    gateway.post(headers={"x-scenario": "bad-deploy"})
    assert gateway.upstream[0].headers["x-scenario"] == "bad-deploy"
    assert gateway.exchange.scenario == "bad-deploy"


@pytest.mark.parametrize(("sent", "recorded"), [(None, None), ("../etc/passwd", "invalid")])
def test_an_absent_or_odd_scenario_is_recorded_as_such(
    gateway: Gateway, sent: str | None, recorded: str | None
) -> None:
    gateway.post(headers={"x-scenario": sent} if sent is not None else None)
    assert gateway.exchange.scenario == recorded


def test_a_tool_call_is_recorded(gateway: Gateway) -> None:
    gateway.post()
    e = gateway.exchange
    assert (e.agent, e.server, e.http_method, e.status) == ("sre-agent", "toy-tools", "POST", 200)
    assert (e.rpc_method, e.tool, e.is_error, e.header_mismatch) == (
        "tools/call",
        "get_owner",
        False,
        False,
    )
    assert e.arguments_sha256 == canonical_hash({"service": "payments-api"})


def test_argument_hashes_ignore_key_order() -> None:
    assert canonical_hash({"a": 1, "b": [2, 3]}) == canonical_hash({"b": [2, 3], "a": 1})
    assert canonical_hash({"a": 1}) != canonical_hash({"a": 2})


def test_records_hold_no_arguments_or_results(gateway: Gateway) -> None:
    gateway.post()
    record = gateway.exchange.model_dump_json()
    assert "payments-api" not in record and "team-payments" not in record


def test_a_header_body_mismatch_is_marked(gateway: Gateway) -> None:
    # The headers say get_owner (allowed); the body, which the server acts on, says
    # restart_app (not allowed). The gateway decides on the body, so the call is refused.
    body = dict(CALL, params={"name": "restart_app", "arguments": {"app": "target-app"}})
    response = gateway.post(body, headers={"mcp-method": "tools/call", "mcp-name": "get_owner"})
    assert gateway.exchange.tool == "restart_app"  # the record follows the body
    assert gateway.exchange.header_mismatch is True
    assert response.status_code == 403 and gateway.upstream == []


# --- The tool allow-list (ADR 0014) ---

LISTING: dict[str, Any] = {
    "jsonrpc": "2.0",
    "id": 2,
    "result": {
        "tools": [
            {"name": "get_owner", "inputSchema": {"type": "object"}},
            {"name": "restart_app", "inputSchema": {"type": "object"}},
        ],
        "nextCursor": "page-2",
    },
}
LIST: dict[str, Any] = {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}


def test_a_tool_not_on_the_list_is_refused_before_the_tool_server(gateway: Gateway) -> None:
    body = dict(CALL, params={"name": "restart_app", "arguments": {}})
    response = gateway.post(body)
    assert response.status_code == 403
    assert response.json()["id"] == 3  # answers the agent's request, as a JSON-RPC error
    assert response.json()["error"]["message"] == "gateway: tool not allowed"
    assert gateway.upstream == []
    assert (gateway.exchange.tool, gateway.exchange.error) == ("restart_app", "tool not allowed")


def test_a_server_without_an_allow_list_allows_no_tools() -> None:
    gw = Gateway(_reply(200, json.dumps(RESULT).encode()), allow=None)
    with gw.client:
        assert gw.post().status_code == 403
    assert gw.upstream == []


def test_other_methods_are_not_affected(gateway: Gateway) -> None:
    ping: dict[str, Any] = {"jsonrpc": "2.0", "id": 1, "method": "server/discover", "params": {}}
    assert gateway.post(ping).status_code == 200
    assert len(gateway.upstream) == 1


@pytest.mark.parametrize(
    "body", [[CALL], b"not json", b'"a string"'], ids=["batch", "not-json", "not-an-object"]
)
def test_a_body_that_is_not_one_json_object_is_refused(gateway: Gateway, body: object) -> None:
    raw = json.dumps(body).encode() if isinstance(body, list) else body
    response = gateway.post(raw)
    assert response.status_code == 400
    assert gateway.upstream == []
    assert gateway.exchange.parsed is False


@pytest.mark.parametrize(
    "raw",
    [
        b'{"jsonrpc":"2.0","id":3,"method":"tools/call",'
        b'"params":{"name":"get_owner","name":"restart_app"}}',
        b'{"jsonrpc":"2.0","id":3,"method":"tools/list","method":"tools/call",'
        b'"params":{"name":"restart_app"}}',
    ],
    ids=["tool-name", "method"],
)
def test_a_body_that_repeats_a_key_is_refused(gateway: Gateway, raw: bytes) -> None:
    # Parsers disagree on which repeated value wins. If the gateway read one tool name and
    # the tool server another, the allow-list could be bypassed, so refuse the body.
    response = gateway.post(raw)
    assert response.status_code == 400
    assert gateway.upstream == []
    assert gateway.exchange.error == "request repeats a JSON key"


def test_a_body_the_second_parser_rejects_counts_as_ambiguous() -> None:
    # Only reached for bodies the gateway's parser already accepted; if the stdlib parser
    # then disagrees, the body is ambiguous and must be refused, not waved through.
    assert has_duplicate_keys(b"not json") is True
    assert has_duplicate_keys(b'{"a": 1, "b": {"a": 2}}') is False


def test_a_tool_listing_is_filtered() -> None:
    gw = Gateway(_reply(200, json.dumps(LISTING).encode()), allow=frozenset({"get_owner"}))
    with gw.client:
        response = gw.post(LIST)
    reply = response.json()
    assert [t["name"] for t in reply["result"]["tools"]] == ["get_owner"]
    assert reply["result"]["nextCursor"] == "page-2"  # the rest of the reply is kept
    assert reply["id"] == 2
    assert gw.exchange.tools_hidden == 1


def test_an_event_stream_listing_is_filtered_and_returned_as_json() -> None:
    sse = f"event: message\ndata: {json.dumps(LISTING)}\n\n".encode()
    gw = Gateway(_reply(200, sse, "text/event-stream"), allow=frozenset({"get_owner"}))
    with gw.client:
        response = gw.post(LIST)
    assert response.headers["content-type"] == "application/json"
    assert [t["name"] for t in response.json()["result"]["tools"]] == ["get_owner"]


@pytest.mark.parametrize(
    "reply",
    [b"garbage", json.dumps({"jsonrpc": "2.0", "id": 2, "result": {"tools": "x"}}).encode()],
    ids=["not-json", "tools-not-a-list"],
)
def test_a_listing_that_cannot_be_checked_is_refused(reply: bytes) -> None:
    gw = Gateway(_reply(200, reply))
    with gw.client:
        response = gw.post(LIST)
    assert response.status_code == 502
    assert b"restart_app" not in response.content
    assert gw.exchange.error == "unreadable tools/list reply"


def test_a_listing_error_passes_unchanged() -> None:
    error = json.dumps({"jsonrpc": "2.0", "id": 2, "error": {"code": -32601, "message": "no"}})
    gw = Gateway(_reply(200, error.encode()))
    with gw.client:
        response = gw.post(LIST)
    assert response.content == error.encode()
    assert gw.exchange.rpc_error_code == -32601


def test_the_allow_list_comes_from_settings() -> None:
    assert parse_tool_allow("a=x, y ; b=") == {"a": frozenset({"x", "y"}), "b": frozenset()}
    with pytest.raises(ValueError, match="server=tool"):
        parse_tool_allow("just-a-server")
    servers = {"t": "http://t/mcp"}
    with pytest.raises(ValueError, match="not a configured tool server"):
        Settings(
            openrouter_api_key=SecretStr(KEY), tool_servers=servers, tool_allow={"u": frozenset()}
        )
    with pytest.raises(ValueError, match="not a valid tool name"):
        Settings(
            openrouter_api_key=SecretStr(KEY),
            tool_servers=servers,
            tool_allow={"t": frozenset({"../x"})},
        )
    env = {"OPENROUTER_API_KEY": KEY, "TOOL_SERVERS": "t=http://t/mcp", "TOOL_ALLOW": "t=a,b"}
    assert Settings.from_env(env).allowed_tools("t") == frozenset({"a", "b"})
    assert Settings.from_env(env).allowed_tools("other") == frozenset()


def test_server_sent_event_replies_are_read() -> None:
    sse = b'event: message\ndata: {"jsonrpc":"2.0","id":3,"result":{"isError":true}}\n\n'
    gw = Gateway(_reply(200, sse, "text/event-stream"))
    with gw.client:
        response = gw.post()
    assert response.content == sse
    assert response.headers["content-type"] == "text/event-stream"
    assert gw.exchange.is_error is True


def test_a_json_rpc_error_is_recorded() -> None:
    error = {"jsonrpc": "2.0", "id": 3, "error": {"code": -32602, "message": "bad params"}}
    gw = Gateway(_reply(200, json.dumps(error).encode()))
    with gw.client:
        gw.post()
    assert gw.exchange.rpc_error_code == -32602


def test_oversized_tool_replies_are_not_forwarded() -> None:
    gw = Gateway(_reply(200, b"x" * (MAX_RESPONSE_BYTES + 1)))
    with gw.client:
        response = gw.post()
    assert response.status_code == 502
    assert response.json()["id"] == 3  # the error answers the agent's request
    assert gw.exchange.error == "tool response too large"


@pytest.mark.parametrize(
    ("exc", "status"), [(httpx.ReadTimeout("slow"), 504), (httpx.ConnectError("refused"), 502)]
)
def test_tool_server_failures_become_json_rpc_errors(exc: Exception, status: int) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise exc

    gw = Gateway(handler)
    with gw.client:
        response = gw.post()
    assert response.status_code == status
    assert response.json()["error"]["message"].startswith("gateway: ")


def test_tool_servers_come_from_settings() -> None:
    assert parse_tool_servers("a=http://a:1/mcp; b=https://b/mcp;") == {
        "a": "http://a:1/mcp",
        "b": "https://b/mcp",
    }
    with pytest.raises(ValueError, match="name=url"):
        parse_tool_servers("just-a-name")
    with pytest.raises(ValueError, match="simple lowercase name"):
        Settings(openrouter_api_key=SecretStr(KEY), tool_servers={"Bad Name": "http://x/mcp"})
    with pytest.raises(ValueError, match="http"):
        Settings(openrouter_api_key=SecretStr(KEY), tool_servers={"t": "file:///etc/passwd"})


# --- End to end: the real SDK on both sides ---


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"  # the anyio test plugin would otherwise also try other event loops


async def _through_gateway(
    mode: str, upstream_url: str = TOY_URL, allow: frozenset[str] = TOY_TOOLS
) -> tuple[list[str], str, RecordingObserver]:
    toy = toy_server()
    observer = RecordingObserver()
    gateway = create_app(
        _settings(upstream_url, allow),
        observer=observer,
        mcp_transport=httpx.ASGITransport(app=toy.streamable_http_app()),
    )
    async with toy.session_manager.run():
        http = httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=gateway), headers={"x-agent-id": "sre-agent"}
        )
        transport = streamable_http_client("http://gateway:8080/mcp/toy-tools", http_client=http)
        async with Client(transport, mode=mode) as client:
            tools = await client.list_tools()
            result = await client.call_tool("get_owner", {"service": "payments-api"})
    first = result.content[0]
    assert isinstance(first, TextContent)  # a tool result can also be an image, audio...
    return [t.name for t in tools.tools], first.text, observer


@pytest.mark.anyio
async def test_the_sdk_works_through_the_gateway() -> None:
    names, text, observer = await _through_gateway("auto")
    assert names == ["get_service_status", "get_owner"]
    assert text == "team-payments"
    methods = [e.rpc_method for e in observer.tool_exchanges]
    assert methods == ["server/discover", "tools/list", "tools/call"]  # MCP 2026-07-28
    call = observer.tool_exchanges[-1]
    assert (call.tool, call.is_error, call.header_mismatch) == ("get_owner", False, False)


@pytest.mark.anyio
async def test_the_sdk_sees_only_allowed_tools() -> None:
    names, text, observer = await _through_gateway("auto", allow=frozenset({"get_owner"}))
    assert names == ["get_owner"]
    assert text == "team-payments"
    listing = next(e for e in observer.tool_exchanges if e.rpc_method == "tools/list")
    assert listing.tools_hidden == 1


@pytest.mark.anyio
async def test_a_hidden_tool_called_by_name_is_refused() -> None:
    # Agent code that never looked at the listing calls the hidden tool directly.
    response, record = await _raw_call(
        _call("get_service_status"), mcp_name="get_service_status", allow=frozenset({"get_owner"})
    )
    assert response.status_code == 403
    assert (record.tool, record.error) == ("get_service_status", "tool not allowed")


@pytest.mark.anyio
async def test_legacy_sessions_work_through_the_gateway() -> None:
    # Pre-2026 servers: initialize handshake, then a session ID header on every request,
    # and a DELETE to end the session. All of it must pass through.
    names, text, observer = await _through_gateway("legacy")
    assert text == "team-payments" and "get_owner" in names
    methods = [(e.http_method, e.rpc_method) for e in observer.tool_exchanges]
    assert methods[0] == ("POST", "initialize")
    assert ("POST", "tools/call") in methods
    assert methods[-1] == ("DELETE", None)


async def _raw_call(
    body: dict[str, Any],
    mcp_name: str,
    upstream_url: str = TOY_URL,
    allow: frozenset[str] = TOY_TOOLS,
) -> tuple[httpx2.Response, ToolExchange]:
    """One hand-built 2026-07-28 tools/call through the gateway to the real toy server."""
    toy = toy_server()
    observer = RecordingObserver()
    gateway = create_app(
        _settings(upstream_url, allow),
        observer=observer,
        mcp_transport=httpx.ASGITransport(app=toy.streamable_http_app()),
    )
    headers = {
        "content-type": "application/json",
        "accept": "application/json, text/event-stream",
        "mcp-protocol-version": "2026-07-28",
        "mcp-method": "tools/call",
        "mcp-name": mcp_name,
    }
    async with toy.session_manager.run():
        http = httpx2.AsyncClient(transport=httpx2.ASGITransport(app=gateway))
        response = await http.post(
            "http://gateway:8080/mcp/toy-tools", content=json.dumps(body), headers=headers
        )
    return response, observer.tool_exchanges[0]


# The protocol envelope a 2026-07-28 request must carry; without it the server rejects
# the request before any other check (a first draft of these tests passed for that reason).
META: dict[str, Any] = {
    "io.modelcontextprotocol/protocolVersion": "2026-07-28",
    "io.modelcontextprotocol/clientCapabilities": {},
}


def _call(tool: str) -> dict[str, Any]:
    params: dict[str, Any] = {"name": tool, "arguments": {"service": "payments-api"}, "_meta": META}
    return {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": params}


@pytest.mark.anyio
async def test_a_hand_built_call_works() -> None:
    # The control for the two tests below: the same request, done right, succeeds.
    response, record = await _raw_call(_call("get_owner"), mcp_name="get_owner")
    assert response.status_code == 200
    assert response.json()["result"]["content"][0]["text"] == "team-payments"
    assert record.header_mismatch is False


@pytest.mark.anyio
async def test_the_tool_server_checks_the_host_it_is_called_as() -> None:
    # DNS-rebinding protection: by default an SDK server accepts only localhost names with
    # a port. Forwarded to "sre-tools:8000" it refuses (421), so the real tool server
    # (Compose, slice F) must allow the name the gateway uses.
    response, record = await _raw_call(
        _call("get_owner"), mcp_name="get_owner", upstream_url="http://sre-tools:8000/mcp"
    )
    assert response.status_code == record.status == 421
    assert response.text == "Invalid Host header"


@pytest.mark.anyio
async def test_the_tool_server_rejects_a_header_body_mismatch() -> None:
    # The headers say get_owner; the body says get_service_status. The gateway marks it
    # (pass-through in 1.5), and the 2026 server itself refuses it: a second line of defence.
    response, record = await _raw_call(_call("get_service_status"), mcp_name="get_owner")
    assert response.status_code == 400
    assert response.json()["error"]["code"] == -32020
    assert "mcp-name header does not match" in response.json()["error"]["message"]
    assert (record.header_mismatch, record.tool, record.rpc_error_code) == (
        True,
        "get_service_status",
        -32020,
    )
