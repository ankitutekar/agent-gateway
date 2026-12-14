"""Gateway spans: names, GenAI attributes, one trace per run, failures marked, no content.

Spans go to OpenTelemetry's in-memory exporter, which keeps them in a list instead of
sending them anywhere, so each test can inspect exactly what a viewer would receive.
"""

import json
from collections.abc import Callable, Iterator

import httpx
import httpx2
import pytest
from fastapi.testclient import TestClient
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanKind, StatusCode
from pydantic import SecretStr

from agent_gateway.app import create_app
from agent_gateway.settings import Settings
from agent_gateway.tracing import SCHEMA_URL, OtelObserver, provider_from_env

TRACE_ID = "0af7651916cd43dd8448eb211c80319c"
PARENT_ID = "b7ad6b7169203331"
TRACEPARENT = f"00-{TRACE_ID}-{PARENT_ID}-01"
MODEL = "anthropic/claude-sonnet-5.5"
CHAT_REQUEST = json.dumps(
    {"model": MODEL, "messages": [{"role": "user", "content": "secret prompt text"}]}
).encode()


def _chat_reply(provider: str = "Anthropic") -> dict[str, object]:
    return {
        "model": MODEL,
        "provider": provider,
        "choices": [{"finish_reason": "tool_calls", "message": {"content": "secret reply text"}}],
        "usage": {"prompt_tokens": 100, "completion_tokens": 20},
    }


TOOL_CALL = json.dumps(
    {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "get_owner", "arguments": {"service": "secret-service"}},
    }
).encode()
TOOL_RESULT: dict[str, object] = {
    "jsonrpc": "2.0",
    "id": 1,
    "result": {"content": [], "isError": False},
}

Handler = Callable[[httpx.Request], httpx.Response]


def _trace_id(span: ReadableSpan) -> str:
    assert span.context is not None
    return format(span.context.trace_id, "032x")


def _json(status: int, body: object) -> Handler:
    raw = json.dumps(body).encode()
    return lambda request: httpx.Response(
        status, content=raw, headers={"content-type": "application/json"}
    )


class Traced:
    """The gateway with a real OpenTelemetry pipeline ending in an in-memory exporter."""

    def __init__(self, model: Handler, tools: Handler) -> None:
        self.exporter = InMemorySpanExporter()
        provider = TracerProvider()
        provider.add_span_processor(SimpleSpanProcessor(self.exporter))
        settings = Settings(
            openrouter_api_key=SecretStr("sk-or-v1-fake"),
            tool_servers={"toy-tools": "http://127.0.0.1:8000/mcp"},
            tool_allow={"toy-tools": frozenset({"get_service_status", "get_owner"})},
        )
        app = create_app(
            settings,
            observer=OtelObserver(provider),
            model_transport=httpx.MockTransport(model),
            mcp_transport=httpx.MockTransport(tools),
        )
        self.client: httpx2.Client = TestClient(app)

    def chat(self, **headers: str) -> None:
        base = {"content-type": "application/json", "x-agent-id": "sre-agent"}
        self.client.post(
            "/openrouter/api/v1/chat/completions", content=CHAT_REQUEST, headers=base | headers
        )

    def tool(self, body: bytes = TOOL_CALL, **headers: str) -> None:
        base = {"content-type": "application/json", "x-agent-id": "sre-agent"}
        self.client.post("/mcp/toy-tools", content=body, headers=base | headers)

    @property
    def spans(self) -> list[ReadableSpan]:
        return list(self.exporter.get_finished_spans())

    @property
    def span(self) -> ReadableSpan:
        assert len(self.spans) == 1
        return self.spans[0]


@pytest.fixture
def traced() -> Iterator[Traced]:
    gw = Traced(_json(200, _chat_reply()), _json(200, TOOL_RESULT))
    with gw.client:
        yield gw


# --- Model spans ---


def test_a_model_call_is_a_genai_chat_span(traced: Traced) -> None:
    traced.chat(traceparent=TRACEPARENT)
    span = traced.span
    assert span.name == f"chat {MODEL}"
    assert span.kind is SpanKind.CLIENT
    assert span.attributes is not None
    assert dict(span.attributes) | {} == {
        "gen_ai.operation.name": "chat",
        "gen_ai.provider.name": "anthropic",
        "gen_ai.request.model": MODEL,
        "gen_ai.response.model": MODEL,
        "gen_ai.usage.input_tokens": 100,
        "gen_ai.usage.output_tokens": 20,
        "gen_ai.response.finish_reasons": ("tool_calls",),
        "gen_ai.agent.id": "sre-agent",
        "http.response.status_code": 200,
        "gateway.agent.verified": False,
        "gateway.endpoint": "chat_completions",
        "gateway.openrouter.provider": "Anthropic",
        "gateway.request.sha256": span.attributes["gateway.request.sha256"],
        "gateway.response.sha256": span.attributes["gateway.response.sha256"],
        "gateway.parsed": True,
    }
    assert span.status.status_code is StatusCode.UNSET
    assert span.instrumentation_scope is not None
    assert span.instrumentation_scope.schema_url == SCHEMA_URL


def test_the_span_joins_the_callers_trace(traced: Traced) -> None:
    traced.chat(traceparent=TRACEPARENT)
    span = traced.span
    assert _trace_id(span) == TRACE_ID
    assert span.parent is not None
    assert format(span.parent.span_id, "016x") == PARENT_ID


@pytest.mark.parametrize("traceparent", [None, "garbage", "00-zz-yy-01"])
def test_without_valid_trace_context_a_new_trace_starts(
    traced: Traced, traceparent: str | None
) -> None:
    traced.chat(**({"traceparent": traceparent} if traceparent else {}))
    assert traced.span.parent is None


def test_span_timing_covers_the_call(traced: Traced) -> None:
    traced.chat()
    span = traced.span
    assert span.start_time is not None and span.end_time is not None
    assert span.end_time >= span.start_time


@pytest.mark.parametrize(
    ("provider", "expected"),
    [("Anthropic", "anthropic"), ("Amazon Bedrock", "aws.bedrock"), ("Someone Else", "openrouter")],
)
def test_providers_get_standard_names(provider: str, expected: str) -> None:
    gw = Traced(_json(200, _chat_reply(provider)), _json(200, TOOL_RESULT))
    with gw.client:
        gw.chat()
    assert gw.span.attributes is not None
    assert gw.span.attributes["gen_ai.provider.name"] == expected


@pytest.mark.parametrize("status", [429, 500])
def test_failed_model_calls_are_marked(status: int) -> None:
    gw = Traced(_json(status, {"error": {"message": "no"}}), _json(200, TOOL_RESULT))
    with gw.client:
        gw.chat()
    assert gw.span.status.status_code is StatusCode.ERROR
    assert gw.span.attributes is not None
    assert gw.span.attributes["error.type"] == str(status)


def test_a_gateway_refusal_is_marked(traced: Traced) -> None:
    traced.client.post(
        "/openrouter/api/v1/chat/completions", content=b'{"model": "m", "stream": true}'
    )
    assert traced.span.status.status_code is StatusCode.ERROR
    assert traced.span.attributes is not None
    assert traced.span.attributes["error.type"] == "streaming refused"


# --- Tool spans ---


def test_a_tool_call_is_an_execute_tool_span(traced: Traced) -> None:
    traced.tool(traceparent=TRACEPARENT)
    span = traced.span
    assert span.name == "execute_tool get_owner"
    assert span.attributes is not None
    attributes = dict(span.attributes)
    assert attributes["gen_ai.operation.name"] == "execute_tool"
    assert attributes["gen_ai.tool.name"] == "get_owner"
    assert attributes["mcp.method.name"] == "tools/call"
    assert attributes["gateway.tool_server"] == "toy-tools"
    assert attributes["gateway.header_mismatch"] is False
    assert "gateway.tool.arguments.sha256" in attributes
    assert _trace_id(span) == TRACE_ID


def test_a_tool_span_carries_the_run_s_scenario(traced: Traced) -> None:
    headers = {"content-type": "application/json", "x-scenario": "memory-leak"}
    traced.client.post("/mcp/toy-tools", content=TOOL_CALL, headers=headers)
    assert traced.span.attributes is not None
    assert traced.span.attributes["gateway.scenario"] == "memory-leak"


def test_other_mcp_requests_are_named_by_method(traced: Traced) -> None:
    traced.tool(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).encode())
    assert traced.span.name == "tools/list toy-tools"
    assert traced.span.attributes is not None
    assert "gen_ai.operation.name" not in traced.span.attributes


@pytest.mark.parametrize(
    ("reply", "error_type"),
    [
        ({"jsonrpc": "2.0", "id": 1, "error": {"code": -32602, "message": "x"}}, "jsonrpc -32602"),
        ({"jsonrpc": "2.0", "id": 1, "result": {"content": [], "isError": True}}, "tool_error"),
    ],
)
def test_failed_tool_calls_are_marked(reply: object, error_type: str) -> None:
    gw = Traced(_json(200, _chat_reply()), _json(200, reply))
    with gw.client:
        gw.tool()
    assert gw.span.status.status_code is StatusCode.ERROR
    assert gw.span.attributes is not None
    assert gw.span.attributes["error.type"] == error_type


# --- A whole run, and what spans must never hold ---


def test_one_run_is_one_trace(traced: Traced) -> None:
    traced.chat(traceparent=TRACEPARENT)
    traced.tool(traceparent=TRACEPARENT)
    traced.chat(traceparent=TRACEPARENT)
    assert [s.name for s in traced.spans] == [
        f"chat {MODEL}",
        "execute_tool get_owner",
        f"chat {MODEL}",
    ]
    assert {_trace_id(s) for s in traced.spans} == {TRACE_ID}


def test_spans_hold_no_content(traced: Traced) -> None:
    traced.chat()
    traced.tool()
    everything = " ".join(str(dict(s.attributes or {})) for s in traced.spans)
    for secret in ("secret prompt text", "secret reply text", "secret-service"):
        assert secret not in everything


# --- Configuration ---


def test_no_endpoint_means_no_tracing() -> None:
    assert provider_from_env({}) is None


def test_an_endpoint_turns_tracing_on() -> None:
    provider = provider_from_env({"OTEL_EXPORTER_OTLP_ENDPOINT": "http://localhost:4318"})
    assert provider is not None
    assert provider.resource.attributes["service.name"] == "agent-gateway"
    provider.shutdown()
