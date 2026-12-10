"""The model proxy against a fake OpenRouter: bytes unchanged, credentials stop at the gateway.

No network: the gateway's outbound client uses httpx.MockTransport, which hands each
request to a function here. FastAPI's TestClient plays the agent.
"""

import json
import logging
from collections.abc import Callable, Iterator

import httpx
import httpx2
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from agent_gateway.app import create_app
from agent_gateway.model_proxy import MAX_REQUEST_BYTES
from agent_gateway.observe import ModelExchange, RecordingObserver, ToolExchange, sha256
from agent_gateway.settings import API_KEY_ENV, MissingAPIKeyError, Settings

GATEWAY_KEY = "sk-or-v1-test-gateway-key-not-real-0123"  # fake
AGENT_CREDENTIAL = "agent-credential-must-not-travel"  # fake
CHAT = "/openrouter/api/v1/chat/completions"
MESSAGES = "/openrouter/api/v1/messages"

# Deliberately odd formatting: key order, spaces and a trailing newline must all survive.
REQUEST = (
    b'{"stream": false,  "model":"anthropic/claude-sonnet-5.5",'
    b' "messages":[{"role":"user","content":"hi"}]}\n'
)
CHAT_REPLY = {
    "id": "gen-1",
    "model": "anthropic/claude-sonnet-5.5",
    "provider": "Anthropic",
    "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": "hello"}}],
    "usage": {"prompt_tokens": 12, "completion_tokens": 3, "cost": 0.0001},
}
MESSAGES_REPLY = {
    "model": "anthropic/claude-sonnet-5.5",
    "provider": "Amazon Bedrock",
    "content": [{"type": "text", "text": "hello"}],
    "stop_reason": "end_turn",
    "usage": {"input_tokens": 20, "output_tokens": 5},
}

Handler = Callable[[httpx.Request], httpx.Response]


class Gateway:
    """The app under test, the requests that reached the fake upstream, and the records."""

    def __init__(self, handler: Handler) -> None:
        self.upstream: list[httpx.Request] = []
        self.observer = RecordingObserver()

        def capture(request: httpx.Request) -> httpx.Response:
            request.read()
            self.upstream.append(request)
            return handler(request)

        settings = Settings(openrouter_api_key=SecretStr(GATEWAY_KEY))
        app = create_app(
            settings, observer=self.observer, model_transport=httpx.MockTransport(capture)
        )
        # With httpx2 installed (the MCP SDK brings it), Starlette's TestClient is an
        # httpx2.Client. The gateway's own outbound client is still httpx.
        self.client: httpx2.Client = TestClient(app)

    def post(
        self, path: str, body: bytes = REQUEST, headers: dict[str, str] | None = None
    ) -> httpx2.Response:
        base = {"content-type": "application/json", "x-agent-id": "sre-agent"}
        return self.client.post(path, content=body, headers=base | (headers or {}))

    @property
    def exchange(self) -> ModelExchange:
        assert len(self.observer.exchanges) == 1
        return self.observer.exchanges[0]


def _reply(status: int, body: object, **headers: str) -> Handler:
    raw = json.dumps(body).encode()
    return lambda request: httpx.Response(status, content=raw, headers=headers)


@pytest.fixture
def gateway() -> Iterator[Gateway]:
    gw = Gateway(_reply(200, CHAT_REPLY, **{"content-type": "application/json"}))
    with gw.client:
        yield gw


# --- Bytes unchanged ---


def test_request_body_reaches_upstream_byte_for_byte(gateway: Gateway) -> None:
    gateway.post(CHAT)
    assert gateway.upstream[0].content == REQUEST
    assert str(gateway.upstream[0].url) == "https://openrouter.ai/api/v1/chat/completions"


@pytest.mark.parametrize("status", [200, 400, 401, 402, 429, 500, 503])
def test_response_status_and_body_come_back_unchanged(status: int) -> None:
    body = (
        {"error": {"code": status, "message": "upstream says no"}} if status != 200 else CHAT_REPLY
    )
    gw = Gateway(_reply(status, body))
    with gw.client:
        response = gw.post(CHAT)
    assert response.status_code == status
    assert response.content == json.dumps(body).encode()


# --- Credentials stop at the gateway ---


def test_the_gateway_key_replaces_the_agents_credentials(gateway: Gateway) -> None:
    gateway.post(CHAT, headers={"authorization": f"Bearer {AGENT_CREDENTIAL}", "cookie": "s=abc"})
    sent = gateway.upstream[0].headers
    assert sent["authorization"] == f"Bearer {GATEWAY_KEY}"
    assert AGENT_CREDENTIAL not in str(sent)
    assert "cookie" not in sent
    assert "x-agent-id" not in sent  # the label stays at the gateway too


def test_only_allow_listed_headers_go_upstream(gateway: Gateway) -> None:
    trace = "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01"
    gateway.post(
        CHAT, headers={"traceparent": trace, "x-forwarded-for": "10.0.0.1", "x-custom": "1"}
    )
    names = set(gateway.upstream[0].headers.keys())
    added_by_httpx = {"host", "content-length", "accept-encoding", "connection", "user-agent"}
    # No trace context to the outside provider (ADR 0011); it is kept in the record instead.
    assert names - added_by_httpx == {"authorization", "content-type", "accept"}
    assert gateway.exchange.traceparent == trace


def test_only_allow_listed_headers_come_back() -> None:
    leaky = {"content-type": "application/json", "set-cookie": "a=b", "x-openrouter-key-id": "k1"}
    gw = Gateway(_reply(200, CHAT_REPLY, **leaky))
    with gw.client:
        response = gw.post(CHAT)
    assert response.headers["content-type"] == "application/json"
    assert "set-cookie" not in response.headers
    assert "x-openrouter-key-id" not in response.headers


def test_the_key_never_reaches_the_agent_or_the_logs(
    gateway: Gateway, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    response = gateway.post(CHAT)
    assert GATEWAY_KEY not in response.text
    assert GATEWAY_KEY not in str(response.headers)
    assert GATEWAY_KEY not in caplog.text
    assert GATEWAY_KEY not in gateway.exchange.model_dump_json()


# --- Default deny on paths and methods ---


@pytest.mark.parametrize("path", ["keys", "credits", "auth/key", "models", "chat/completions/x"])
def test_other_openrouter_paths_are_not_forwarded(gateway: Gateway, path: str) -> None:
    response = gateway.post(f"/openrouter/api/v1/{path}")
    assert response.status_code == 404
    assert gateway.upstream == []


def test_only_post_is_forwarded(gateway: Gateway) -> None:
    assert gateway.client.get(CHAT).status_code == 405
    assert gateway.upstream == []


# --- What the gateway refuses or fails on itself ---


def test_streaming_is_refused(gateway: Gateway) -> None:
    response = gateway.post(CHAT, body=b'{"model": "m", "stream": true}')
    assert response.status_code == 400
    assert "streaming" in response.json()["error"]["message"]
    assert gateway.upstream == []


def test_oversized_bodies_are_refused(gateway: Gateway) -> None:
    response = gateway.post(CHAT, body=b"x" * (MAX_REQUEST_BYTES + 1))
    assert response.status_code == 413
    assert gateway.upstream == []
    assert gateway.exchange.error == "request too large"


def _raises(exc: Exception) -> Handler:
    def handler(request: httpx.Request) -> httpx.Response:
        raise exc

    return handler


@pytest.mark.parametrize(
    ("exc", "status"),
    [
        (httpx.ReadTimeout("slow"), 504),
        (httpx.ConnectError("refused"), 502),
    ],
)
def test_upstream_failures_become_gateway_errors(exc: Exception, status: int) -> None:
    gw = Gateway(_raises(exc))
    with gw.client:
        response = gw.post(CHAT)
    assert response.status_code == status
    # OpenRouter's error shape, so the harness reports it like any model error.
    assert response.json()["error"]["code"] == status
    assert response.json()["error"]["message"].startswith("gateway: ")
    assert gw.exchange.status == status


def test_an_unparseable_body_is_forwarded_and_marked(gateway: Gateway) -> None:
    # 1.5 is pass-through: forward, and mark the record (ADR 0011). Phase 3 refuses instead.
    response = gateway.post(CHAT, body=b"not json")
    assert response.status_code == 200
    assert gateway.upstream[0].content == b"not json"
    assert gateway.exchange.parsed is False


# --- What gets recorded ---


def test_a_chat_completions_exchange_is_recorded(gateway: Gateway) -> None:
    gateway.post(CHAT)
    e = gateway.exchange
    assert (e.agent, e.endpoint, e.status, e.parsed) == ("sre-agent", "chat_completions", 200, True)
    assert e.request_model == e.response_model == "anthropic/claude-sonnet-5.5"
    assert (e.provider, e.input_tokens, e.output_tokens) == ("Anthropic", 12, 3)
    assert e.finish_reason == "stop"
    assert e.request_sha256 == sha256(REQUEST)
    assert e.response_sha256 == sha256(json.dumps(CHAT_REPLY).encode())
    assert e.duration_s >= 0


def test_a_messages_exchange_is_recorded() -> None:
    gw = Gateway(_reply(200, MESSAGES_REPLY))
    with gw.client:
        gw.post(MESSAGES)
    e = gw.exchange
    assert (e.endpoint, e.provider, e.input_tokens, e.output_tokens) == (
        "messages",
        "Amazon Bedrock",
        20,
        5,
    )
    assert e.finish_reason == "end_turn"
    assert str(gw.upstream[0].url) == "https://openrouter.ai/api/v1/messages"


def test_records_hold_no_message_content(gateway: Gateway) -> None:
    gateway.post(CHAT)
    record = gateway.exchange.model_dump_json()
    assert '"hi"' not in record and "hello" not in record


@pytest.mark.parametrize("label", ["", "SRE-Agent", "x" * 80, "sre agent", "a;b"])
def test_odd_agent_labels_become_unknown(gateway: Gateway, label: str) -> None:
    gateway.post(CHAT, headers={"x-agent-id": label})
    assert gateway.exchange.agent == "unknown"


def test_a_failing_observer_does_not_block_the_call(caplog: pytest.LogCaptureFixture) -> None:
    class Broken:
        def model_exchange(self, exchange: ModelExchange) -> None:
            raise RuntimeError("exporter down")

        def tool_exchange(self, exchange: ToolExchange) -> None:
            raise RuntimeError("exporter down")

    settings = Settings(openrouter_api_key=SecretStr(GATEWAY_KEY))
    transport = httpx.MockTransport(_reply(200, CHAT_REPLY))
    app = create_app(settings, observer=Broken(), model_transport=transport)
    client: httpx2.Client = TestClient(app)
    with client:
        response = client.post(CHAT, content=REQUEST)
    assert response.status_code == 200
    assert "observer failed" in caplog.text


# --- Settings ---


def test_the_gateway_needs_its_key() -> None:
    with pytest.raises(MissingAPIKeyError, match=API_KEY_ENV):
        Settings.from_env({})
    with pytest.raises(MissingAPIKeyError):
        Settings.from_env({API_KEY_ENV: "   "})
    settings = Settings.from_env({API_KEY_ENV: GATEWAY_KEY})
    assert GATEWAY_KEY not in repr(settings)


def test_health_check(gateway: Gateway) -> None:
    assert gateway.client.get("/healthz").json() == {"status": "ok"}
