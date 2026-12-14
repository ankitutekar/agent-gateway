"""Turn the gateway's records into OpenTelemetry spans (ADR 0011).

One span per model call and per MCP request, using the OpenTelemetry GenAI and MCP
semantic conventions as of schema 1.45.0. Each span joins the caller's trace through
its ``traceparent``, so a whole agent run shows up as one trace.

Spans carry metadata only (names, counts, timings, hashes), never message content. Our own
attributes, which the conventions don't cover, use the ``gateway.`` prefix.
"""

import os

from opentelemetry.context import Context
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.semconv.attributes import error_attributes, http_attributes
from opentelemetry.semconv.schemas import Schemas
from opentelemetry.trace import SpanKind, StatusCode
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
from opentelemetry.util.types import AttributeValue

from agent_gateway import __version__
from agent_gateway.observe import ModelExchange, ToolExchange

SCHEMA_URL = Schemas.V1_45_0.value

# GenAI and MCP attribute names, as in the conventions at schema 1.45.0. The GenAI
# conventions are still experimental and are moving to their own repository
# (open-telemetry/semantic-conventions-genai); the copies in the Python package are
# deprecated. So the names we use live here, in one place, pinned on purpose.
GEN_AI_OPERATION_NAME = "gen_ai.operation.name"
GEN_AI_PROVIDER_NAME = "gen_ai.provider.name"
GEN_AI_REQUEST_MODEL = "gen_ai.request.model"
GEN_AI_RESPONSE_MODEL = "gen_ai.response.model"
GEN_AI_USAGE_INPUT_TOKENS = "gen_ai.usage.input_tokens"
GEN_AI_USAGE_OUTPUT_TOKENS = "gen_ai.usage.output_tokens"
GEN_AI_RESPONSE_FINISH_REASONS = "gen_ai.response.finish_reasons"
GEN_AI_AGENT_ID = "gen_ai.agent.id"
GEN_AI_TOOL_NAME = "gen_ai.tool.name"
MCP_METHOD_NAME = "mcp.method.name"
OPERATION_CHAT = "chat"
OPERATION_EXECUTE_TOOL = "execute_tool"
SERVICE_NAME = "agent-gateway"
# OpenRouter's display names for the providers we pin (ADR 0008), mapped to the
# conventions' standard names. Anything else is reported as OpenRouter itself.
PROVIDERS = {"Anthropic": "anthropic", "Amazon Bedrock": "aws.bedrock"}
_PROPAGATOR = TraceContextTextMapPropagator()

type Attributes = dict[str, AttributeValue]


def _parent(traceparent: str | None, tracestate: str | None) -> Context:
    """The caller's trace context (an empty context, so a new trace, if there is none or
    it is malformed: the propagator ignores what it can't parse)."""
    carrier = {k: v for k, v in (("traceparent", traceparent), ("tracestate", tracestate)) if v}
    return _PROPAGATOR.extract(carrier)


def _clean(attributes: dict[str, AttributeValue | None]) -> Attributes:
    return {k: v for k, v in attributes.items() if v is not None}


def _model_attributes(e: ModelExchange) -> Attributes:
    return _clean(
        {
            GEN_AI_OPERATION_NAME: OPERATION_CHAT,
            GEN_AI_PROVIDER_NAME: PROVIDERS.get(e.provider or "", "openrouter"),
            GEN_AI_REQUEST_MODEL: e.request_model,
            GEN_AI_RESPONSE_MODEL: e.response_model,
            GEN_AI_USAGE_INPUT_TOKENS: e.input_tokens,
            GEN_AI_USAGE_OUTPUT_TOKENS: e.output_tokens,
            GEN_AI_RESPONSE_FINISH_REASONS: [e.finish_reason] if e.finish_reason else None,
            GEN_AI_AGENT_ID: e.agent,
            http_attributes.HTTP_RESPONSE_STATUS_CODE: e.status,
            "gateway.agent.verified": False,  # a self-declared label until Phase 3
            "gateway.endpoint": e.endpoint,
            "gateway.openrouter.provider": e.provider,
            "gateway.request.sha256": e.request_sha256 or None,
            "gateway.response.sha256": e.response_sha256,
            "gateway.parsed": e.parsed,
            "gateway.error": e.error,
        }
    )


def _tool_attributes(e: ToolExchange) -> Attributes:
    is_call = e.rpc_method == "tools/call"
    return _clean(
        {
            GEN_AI_OPERATION_NAME: (OPERATION_EXECUTE_TOOL if is_call else None),
            GEN_AI_TOOL_NAME: e.tool,
            GEN_AI_AGENT_ID: e.agent,
            MCP_METHOD_NAME: e.rpc_method,
            http_attributes.HTTP_RESPONSE_STATUS_CODE: e.status,
            "gateway.agent.verified": False,
            "gateway.tool_server": e.server,
            "gateway.scenario": e.scenario,
            "gateway.http_method": e.http_method,
            "gateway.tool.is_error": e.is_error,
            "gateway.tool.arguments.sha256": e.arguments_sha256,
            "gateway.jsonrpc.error_code": e.rpc_error_code,
            "gateway.header_mismatch": e.header_mismatch,
            "gateway.tools_hidden": e.tools_hidden,
            "gateway.request.sha256": e.request_sha256 or None,
            "gateway.response.sha256": e.response_sha256,
            "gateway.parsed": e.parsed,
            "gateway.error": e.error,
        }
    )


def _tool_span_name(e: ToolExchange) -> str:
    if e.rpc_method == "tools/call":
        return f"execute_tool {e.tool or 'unknown'}"  # the GenAI conventions' name
    return f"{e.rpc_method} {e.server}" if e.rpc_method else f"{e.http_method} {e.server}"


class OtelObserver:
    """Writes each record as a finished span, back-dated to when the call started."""

    def __init__(self, provider: TracerProvider) -> None:
        self._tracer = provider.get_tracer("agent_gateway", __version__, schema_url=SCHEMA_URL)

    def _span(
        self,
        name: str,
        attributes: Attributes,
        failed: str | None,
        e: ModelExchange | ToolExchange,
    ) -> None:
        span = self._tracer.start_span(
            name,
            context=_parent(e.traceparent, e.tracestate),
            kind=SpanKind.CLIENT,  # the gateway calls out to the provider or tool server
            attributes=attributes,
            start_time=e.started_ns,
        )
        if failed:
            span.set_attribute(error_attributes.ERROR_TYPE, failed)
            span.set_status(StatusCode.ERROR)
        span.end(end_time=e.started_ns + int(e.duration_s * 1e9))

    def model_exchange(self, exchange: ModelExchange) -> None:
        failed = exchange.error or (str(exchange.status) if exchange.status >= 400 else None)
        name = f"chat {exchange.request_model or 'unknown'}"  # the GenAI conventions' name
        self._span(name, _model_attributes(exchange), failed, exchange)

    def tool_exchange(self, exchange: ToolExchange) -> None:
        failed = exchange.error or (str(exchange.status) if exchange.status >= 400 else None)
        if not failed and exchange.rpc_error_code is not None:
            failed = f"jsonrpc {exchange.rpc_error_code}"
        if not failed and exchange.is_error:
            failed = "tool_error"
        self._span(_tool_span_name(exchange), _tool_attributes(exchange), failed, exchange)


def provider_from_env(environ: dict[str, str] | None = None) -> TracerProvider | None:
    """A tracer provider exporting over OTLP/HTTP, or None if no endpoint is configured.

    Uses OpenTelemetry's standard variables: OTEL_EXPORTER_OTLP_ENDPOINT (or
    OTEL_EXPORTER_OTLP_TRACES_ENDPOINT). Without one, the gateway runs without tracing.
    """
    env = os.environ if environ is None else environ
    if not (
        env.get("OTEL_EXPORTER_OTLP_ENDPOINT") or env.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT")
    ):
        return None
    provider = TracerProvider(resource=Resource.create({"service.name": SERVICE_NAME}))
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    return provider
