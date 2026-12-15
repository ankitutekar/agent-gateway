"""The MCP proxy: forwards the agent's tool traffic to its tool servers (ADR 0011).

MCP over streamable HTTP is JSON-RPC in ordinary HTTP POSTs, so this is the same thin
proxy as the model one:

- ``/mcp/{server}`` forwards to the URL configured for that server name. A name that isn't
  configured is 404 (default deny), and the agent never learns the servers' addresses.
- POST (requests) and DELETE (ending a legacy session) are forwarded; GET, which opens a
  long-lived server-to-client stream, isn't supported in 1.5 (405).
- The request body goes upstream byte for byte; a copy is parsed for the record.
- Headers are rebuilt from an allow-list: the MCP ones, trace context and the run's
  scenario (``X-Scenario``, step 2.1). The agent's Authorization never goes to a tool
  server (the MCP spec forbids "token passthrough").
- ``X-Scenario`` tells the SRE tool server which fixture incident a run is about. In
  Phase 2 the agent's own code sets it and the gateway passes it on and records it,
  unverified, like the agent label. From step 3.2/3.3 the gateway sets it from the
  agent's verified identity instead (ADR 0012).
- The response is read in full, with a size cap, and returned unchanged. It may be JSON
  or a short server-sent-events stream; either way the bytes are the same. The one
  exception is tools/list, below.
- Tools are allow-listed per server (``TOOL_ALLOW``, ADR 0014). tools/list replies are
  filtered so the agent never sees a tool it may not use, and a tools/call for one is
  refused before it reaches the tool server. Both checks fail closed: a request body that
  isn't one JSON object (including a JSON-RPC batch) or repeats a key is refused, and so
  is a tools/list reply the gateway can't read. Step 3.3 swaps the static list for the
  agent's grant.

In MCP's 2026-07-28 revision each request also carries its method and tool name in
headers (Mcp-Method, Mcp-Name) so proxies can route without reading the body. The
gateway reads the *body*, which is what the tool server acts on, and records whether the
headers agree. A gateway that decided on headers while the server acted on the body could
be fooled by a request where the two disagree.
"""

import json
import re
import time
from typing import Any, Literal

import httpx
from fastapi import APIRouter, Request, Response
from pydantic import JsonValue

from agent_gateway.observe import Observer, ToolExchange, sha256
from agent_gateway.proxy_common import (
    JsonObject,
    TooLarge,
    agent_label,
    allowed_headers,
    as_int,
    as_object,
    as_str,
    canonical_hash,
    json_object,
    read_limited,
    read_request,
    trace_context,
)
from agent_gateway.settings import Settings

SCENARIO_HEADER = "x-scenario"
_SCENARIO = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
MAX_REQUEST_BYTES = 4 * 1024 * 1024
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
REQUEST_HEADERS = frozenset(
    {
        "content-type",
        "accept",
        "mcp-protocol-version",
        "mcp-session-id",  # legacy (pre-2026) sessions
        "mcp-method",
        "mcp-name",
        "last-event-id",
        "traceparent",
        "tracestate",
        SCENARIO_HEADER,  # the run's scenario (step 2.1, ADR 0012)
    }
)
REQUEST_HEADER_PREFIXES = ("mcp-param-",)  # 2026-07-28: arguments mirrored into headers
RESPONSE_HEADERS = frozenset({"content-type", "mcp-session-id"})


def _error(status: int, message: str, rpc_id: JsonValue = None) -> Response:
    """An error the gateway itself answers, as a JSON-RPC error so MCP clients understand it."""
    body = {
        "jsonrpc": "2.0",
        "id": rpc_id,
        "error": {"code": -32000, "message": f"gateway: {message}"},
    }
    return Response(content=json.dumps(body), status_code=status, media_type="application/json")


def _sse_messages(body: bytes) -> list[JsonObject]:
    """The JSON messages in a server-sent-events body ("data:" lines, events split by a
    blank line)."""
    messages: list[JsonObject] = []
    data: list[str] = []
    for line in [*body.decode("utf-8", errors="replace").splitlines(), ""]:
        if line.startswith("data:"):
            data.append(line[5:].lstrip())
        elif not line and data:
            message = json_object("\n".join(data).encode())
            if message is not None:
                messages.append(message)
            data = []
    return messages


def _reply_message(content_type: str, body: bytes) -> JsonObject | None:
    """The JSON-RPC response in the reply (the message carrying a result or an error)."""
    if content_type.startswith("text/event-stream"):
        candidates = _sse_messages(body)
    else:
        message = json_object(body)
        candidates = [message] if message is not None else []
    return next((m for m in candidates if "result" in m or "error" in m), None)


def _request_fields(request: Request, body: JsonObject) -> dict[str, Any]:
    method = as_str(body.get("method"))
    params = as_object(body.get("params"))
    tool = as_str(params.get("name")) if method == "tools/call" else None
    fields: dict[str, Any] = {"rpc_method": method, "tool": tool}
    if method == "tools/call" and "arguments" in params:
        fields["arguments_sha256"] = canonical_hash(params["arguments"])
    header_method = request.headers.get("mcp-method")
    header_name = request.headers.get("mcp-name")
    fields["header_mismatch"] = (header_method is not None and header_method != method) or (
        header_name is not None and header_name != tool
    )
    return fields


def scenario_label(request: Request) -> str | None:
    """The run's scenario as the agent's code declared it, for the record: None if absent,
    "invalid" if it isn't a plain scenario name. Unverified; forwarded as sent, and the
    tool server decides whether it knows it."""
    value = request.headers.get(SCENARIO_HEADER)
    if value is None:
        return None
    return value if _SCENARIO.fullmatch(value) else "invalid"


class _DuplicateKey(ValueError):
    pass


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    keys = [key for key, _ in pairs]
    if len(set(keys)) != len(keys):
        raise _DuplicateKey
    return dict(pairs)


def has_duplicate_keys(body: bytes) -> bool:
    """Whether any JSON object in the body repeats a key. JSON allows it, and parsers
    disagree on which value wins: if the gateway read one tool name and the tool server
    another, the allow-list could be bypassed. So such a body is refused outright."""
    try:
        json.loads(body, object_pairs_hook=_no_duplicates)
    except _DuplicateKey:
        return True
    except ValueError:
        # The gateway's own parser accepted the body but this one didn't: the two disagree,
        # which is exactly the risk. Refuse rather than assume (fail closed by construction).
        return True
    return False


def _filtered_tool_list(message: JsonObject, allowed: frozenset[str]) -> tuple[bytes, int] | None:
    """The tools/list reply with only the allowed tools, as JSON, and how many were hidden.
    None if the reply isn't the expected shape: the caller refuses it rather than pass on
    a listing it couldn't filter."""
    result = message.get("result")
    if not isinstance(result, dict):
        return None
    tools = result.get("tools")
    if not isinstance(tools, list):
        return None
    kept = [t for t in tools if isinstance(t, dict) and as_str(t.get("name")) in allowed]
    filtered = {**message, "result": {**result, "tools": kept}}
    return json.dumps(filtered).encode(), len(tools) - len(kept)


def _reply_fields(message: JsonObject) -> dict[str, Any]:
    if "error" in message:
        return {"rpc_error_code": as_int(as_object(message["error"]).get("code"))}
    is_error = as_object(message.get("result")).get("isError")
    return {"is_error": is_error if isinstance(is_error, bool) else None}


def mcp_router(settings: Settings, http: httpx.AsyncClient, observer: Observer) -> APIRouter:
    router = APIRouter()

    async def forward(
        server: str, request: Request, http_method: Literal["POST", "DELETE"]
    ) -> Response:
        url = settings.tool_servers.get(server)
        if url is None:
            return _error(404, f"unknown tool server: {server}")
        started = time.perf_counter()
        record: dict[str, Any] = {
            "agent": agent_label(request),
            "server": server,
            "scenario": scenario_label(request),
            "http_method": http_method,
            "started_ns": time.time_ns(),
            **trace_context(request),
        }

        def finish(status: int, response_body: bytes | None, **fields: Any) -> None:
            exchange = ToolExchange(
                **record,
                status=status,
                duration_s=time.perf_counter() - started,
                response_sha256=None if response_body is None else sha256(response_body),
                **fields,
            )
            observer.tool_exchange(exchange)

        try:
            body = await read_request(request, MAX_REQUEST_BYTES)
        except TooLarge:
            record |= {"request_sha256": "", "parsed": False}
            finish(413, None, error="request too large")
            return _error(413, f"request body over {MAX_REQUEST_BYTES} bytes")

        parsed = json_object(body) if body else None
        rpc_id = parsed.get("id") if parsed else None
        record |= {"request_sha256": sha256(body), "parsed": parsed is not None or not body}
        if parsed is not None:
            record |= _request_fields(request, parsed)
        elif body:
            # Not one JSON object: malformed, or a batch (an array) that could hide a
            # tools/call among other requests. The allow-list can't be checked, so refuse.
            finish(400, None, error="request is not one JSON object")
            return _error(400, "request must be a single JSON-RPC object")
        if parsed is not None and has_duplicate_keys(body):
            finish(400, None, error="request repeats a JSON key")
            return _error(400, "request must not repeat a JSON key", rpc_id)

        allowed = settings.allowed_tools(server)
        if record.get("rpc_method") == "tools/call" and record.get("tool") not in allowed:
            # The name isn't echoed back: it is the caller's own text (review rule 4).
            finish(403, None, error="tool not allowed")
            return _error(403, "tool not allowed", rpc_id)

        headers = allowed_headers(request.headers.items(), REQUEST_HEADERS, REQUEST_HEADER_PREFIXES)
        upstream_request = http.build_request(http_method, url, content=body, headers=headers)
        try:
            upstream = await http.send(upstream_request, stream=True)
        except httpx.TimeoutException:
            finish(504, None, error="upstream timeout")
            return _error(504, "tool server timed out", rpc_id)
        except httpx.TransportError as exc:
            finish(502, None, error=f"upstream unreachable ({type(exc).__name__})")
            return _error(502, "tool server unreachable", rpc_id)

        try:
            reply = await read_limited(upstream.aiter_bytes(), MAX_RESPONSE_BYTES)
        except TooLarge:
            finish(502, None, error="tool response too large")
            return _error(502, f"tool response over {MAX_RESPONSE_BYTES} bytes", rpc_id)
        except httpx.TimeoutException:
            finish(504, None, error="upstream timeout")
            return _error(504, "tool server timed out", rpc_id)
        finally:
            await upstream.aclose()

        content_type = upstream.headers.get("content-type", "")
        message = _reply_message(content_type, reply)
        kept = allowed_headers(upstream.headers.items(), RESPONSE_HEADERS)
        is_listing = record.get("rpc_method") == "tools/list" and upstream.status_code == 200
        if is_listing and not (message is not None and "error" in message):  # errors pass as-is
            filtered = _filtered_tool_list(message, allowed) if message is not None else None
            if filtered is None:
                finish(502, reply, error="unreadable tools/list reply")
                return _error(502, "tool list could not be checked", rpc_id)
            content, hidden = filtered
            finish(200, reply, tools_hidden=hidden)
            # Re-encoded as plain JSON (also valid for a client that accepts SSE); any
            # notifications in an event stream are dropped along with the original bytes.
            kept["content-type"] = "application/json"
            return Response(content=content, status_code=200, headers=kept)
        finish(upstream.status_code, reply, **(_reply_fields(message) if message else {}))
        return Response(content=reply, status_code=upstream.status_code, headers=kept)

    @router.post("/mcp/{server}")
    async def post(server: str, request: Request) -> Response:  # pyright: ignore[reportUnusedFunction]
        return await forward(server, request, "POST")

    @router.delete("/mcp/{server}")
    async def delete(server: str, request: Request) -> Response:  # pyright: ignore[reportUnusedFunction]
        return await forward(server, request, "DELETE")

    return router
