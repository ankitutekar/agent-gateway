"""The model proxy: forwards the agent's model calls to OpenRouter (ADR 0011).

What it does to each call:

- Only two paths are forwarded, the two the harness uses. Everything else is 404
  (default deny: OpenRouter's key-management and account endpoints stay out of reach).
- The request body goes upstream byte for byte. A *copy* is parsed for the record.
- Headers are rebuilt from an allow-list. The agent's own Authorization and X-Agent-Id
  never leave the gateway; the gateway adds its own key instead (key isolation).
- The response comes back unchanged (status and body), with only an allow-listed header.
- What the gateway refuses or fails on itself (too large, streaming, upstream down) gets an
  error in OpenRouter's format, so the agent handles it like any model error.
"""

import json
import time
from typing import Any

import httpx
from fastapi import APIRouter, Request, Response

from agent_gateway.observe import Endpoint, ModelExchange, Observer, sha256
from agent_gateway.proxy_common import (
    JsonObject,
    TooLarge,
    agent_label,
    allowed_headers,
    as_int,
    as_object,
    as_str,
    json_object,
    read_request,
    trace_context,
)
from agent_gateway.settings import Settings

ENDPOINTS: dict[str, Endpoint] = {"chat/completions": "chat_completions", "messages": "messages"}
MAX_REQUEST_BYTES = 4 * 1024 * 1024
# Lowercase: HTTP header names are case-insensitive, and httpx/Starlette give them lowercased.
# No trace context: our trace IDs stay inside; the model provider has no use for them.
REQUEST_HEADERS = frozenset({"content-type", "accept"})
RESPONSE_HEADERS = frozenset({"content-type"})


def _error(status: int, message: str) -> Response:
    """An error the gateway itself answers, in OpenRouter's format."""
    body = json.dumps({"error": {"code": status, "message": f"gateway: {message}"}})
    return Response(content=body, status_code=status, media_type="application/json")


def _response_fields(endpoint: Endpoint, body: JsonObject) -> dict[str, str | int | None]:
    """Model, provider, token counts and stop reason, from either API format."""
    usage = as_object(body.get("usage"))
    fields: dict[str, str | int | None] = {
        "response_model": as_str(body.get("model")),
        "provider": as_str(body.get("provider")),
    }
    if endpoint == "chat_completions":
        choices = body.get("choices")
        first = as_object(choices[0]) if isinstance(choices, list) and choices else {}
        fields |= {
            "input_tokens": as_int(usage.get("prompt_tokens")),
            "output_tokens": as_int(usage.get("completion_tokens")),
            "finish_reason": as_str(first.get("finish_reason")),
        }
    else:
        fields |= {
            "input_tokens": as_int(usage.get("input_tokens")),
            "output_tokens": as_int(usage.get("output_tokens")),
            "finish_reason": as_str(body.get("stop_reason")),
        }
    return fields


def model_router(settings: Settings, http: httpx.AsyncClient, observer: Observer) -> APIRouter:
    router = APIRouter()

    @router.post("/openrouter/api/v1/{path:path}")
    async def forward(path: str, request: Request) -> Response:  # pyright: ignore[reportUnusedFunction]
        endpoint = ENDPOINTS.get(path)
        if endpoint is None:
            return _error(404, f"path not forwarded: {path}")
        started = time.perf_counter()
        record: dict[str, Any] = {
            "agent": agent_label(request),
            "endpoint": endpoint,
            "started_ns": time.time_ns(),
            **trace_context(request),
        }

        def finish(status: int, response_body: bytes | None, **fields: Any) -> None:
            exchange = ModelExchange(
                **record,
                status=status,
                duration_s=time.perf_counter() - started,
                response_sha256=None if response_body is None else sha256(response_body),
                **fields,
            )
            observer.model_exchange(exchange)

        try:
            body = await read_request(request, MAX_REQUEST_BYTES)
        except TooLarge:
            record |= {"request_sha256": "", "parsed": False}
            finish(413, None, error="request too large")
            return _error(413, f"request body over {MAX_REQUEST_BYTES} bytes")

        parsed = json_object(body)
        record |= {
            "request_sha256": sha256(body),
            "parsed": parsed is not None,
            "request_model": as_str(parsed.get("model")) if parsed else None,
        }
        if parsed is not None and parsed.get("stream") is True:
            finish(400, None, error="streaming refused")
            return _error(400, "streaming is not supported (send stream: false)")

        headers = allowed_headers(request.headers.items(), REQUEST_HEADERS)
        headers["authorization"] = f"Bearer {settings.openrouter_api_key.get_secret_value()}"
        try:
            upstream = await http.post(
                f"{settings.openrouter_url}/{path}", content=body, headers=headers
            )
        except httpx.TimeoutException:
            finish(504, None, error="upstream timeout")
            return _error(504, "model provider timed out")
        except httpx.TransportError as exc:
            finish(502, None, error=f"upstream unreachable ({type(exc).__name__})")
            return _error(502, "model provider unreachable")

        reply = upstream.content
        reply_json = json_object(reply)
        fields = _response_fields(endpoint, reply_json) if reply_json else {}
        finish(upstream.status_code, reply, **fields)
        kept = allowed_headers(upstream.headers.items(), RESPONSE_HEADERS)
        return Response(content=reply, status_code=upstream.status_code, headers=kept)

    return router
