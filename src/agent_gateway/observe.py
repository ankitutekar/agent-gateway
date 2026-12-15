"""What the gateway records about each call it forwards, and the hook that receives it.

The proxies build one record per exchange and hand it to an Observer. In step 1.5 slice D
the observer turns records into OpenTelemetry spans; in tests it just keeps them.

Records hold metadata only: names, counts, timings and SHA-256 hashes of the bodies.
Never the message content itself: the gateway sees prompts, logs and tool output, and
its records must not become a second copy of them (ADR 0011).
"""

import hashlib
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict

type Endpoint = Literal["chat_completions", "messages"]


def sha256(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


class ModelExchange(BaseModel):
    """One model call through the gateway."""

    model_config = ConfigDict(frozen=True)

    agent: str  # the X-Agent-Id label: unverified until Phase 3, never used for decisions
    endpoint: Endpoint
    started_ns: int  # wall-clock start, in nanoseconds since the epoch (for the span)
    traceparent: str | None = None  # the caller's trace context, so the span joins its trace
    tracestate: str | None = None
    status: int  # what the agent received
    duration_s: float
    request_sha256: str
    response_sha256: str | None = None  # None when no response came back
    parsed: bool  # False if the request body copy couldn't be read as JSON
    request_model: str | None = None
    response_model: str | None = None
    provider: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    finish_reason: str | None = None
    error: str | None = None  # set when the gateway itself answered (refusal, upstream failure)


class ToolExchange(BaseModel):
    """One MCP request through the gateway (a tools/call, tools/list, server/discover...)."""

    model_config = ConfigDict(frozen=True)

    agent: str  # unverified label, as above
    server: str  # the tool server's name, as in the registry (e.g. "sre-tools")
    scenario: str | None = None  # X-Scenario as the agent's code sent it: unverified (ADR 0012)
    http_method: Literal["POST", "DELETE"]
    started_ns: int  # wall-clock start, in nanoseconds since the epoch (for the span)
    traceparent: str | None = None  # the caller's trace context, so the span joins its trace
    tracestate: str | None = None
    status: int
    duration_s: float
    request_sha256: str
    response_sha256: str | None = None
    parsed: bool
    rpc_method: str | None = None  # from the body copy, e.g. "tools/call"
    tool: str | None = None  # params.name, for tools/call
    arguments_sha256: str | None = None  # key-order-independent hash of params.arguments
    is_error: bool | None = None  # the tool reported an error (result.isError)
    rpc_error_code: int | None = None  # a JSON-RPC error answered instead of a result
    header_mismatch: bool = False  # Mcp-Method / Mcp-Name headers disagree with the body
    tools_hidden: int | None = None  # tools/list: tools removed by the allow-list (ADR 0014)
    error: str | None = None  # set when the gateway itself answered


class Observer(Protocol):
    def model_exchange(self, exchange: ModelExchange) -> None: ...

    def tool_exchange(self, exchange: ToolExchange) -> None: ...


class NoOpObserver:
    def model_exchange(self, exchange: ModelExchange) -> None:
        pass

    def tool_exchange(self, exchange: ToolExchange) -> None:
        pass


class RecordingObserver:
    """Keeps every record in memory; for tests."""

    def __init__(self) -> None:
        self.exchanges: list[ModelExchange] = []
        self.tool_exchanges: list[ToolExchange] = []

    def model_exchange(self, exchange: ModelExchange) -> None:
        self.exchanges.append(exchange)

    def tool_exchange(self, exchange: ToolExchange) -> None:
        self.tool_exchanges.append(exchange)
