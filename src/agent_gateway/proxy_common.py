"""Helpers both proxies share: the agent label, limited reads, header allow-lists, JSON copies."""

import json
import re
from collections.abc import AsyncIterator, Iterable

from fastapi import Request
from pydantic import JsonValue, TypeAdapter, ValidationError

AGENT_HEADER = "x-agent-id"
_AGENT_NAME = re.compile(r"^[a-z][a-z0-9-]{0,62}$")  # the same rule as contract agent IDs

type JsonObject = dict[str, JsonValue]
_JSON: TypeAdapter[JsonValue] = TypeAdapter(JsonValue)


MAX_TRACE_HEADER = 512  # traceparent is 55 characters; tracestate is capped by the spec


def trace_context(request: Request) -> dict[str, str | None]:
    """The caller's W3C trace context headers, for the record (bounded in size)."""
    return {
        name: value
        if (value := request.headers.get(name)) and len(value) <= MAX_TRACE_HEADER
        else None
        for name in ("traceparent", "tracestate")
    }


def agent_label(request: Request) -> str:
    """The agent's self-declared name, for traces only. Anything odd becomes "unknown".

    Unverified: anyone can send any header. Never use it for a decision (ADR 0011).
    """
    value = request.headers.get(AGENT_HEADER, "")
    return value if _AGENT_NAME.fullmatch(value) else "unknown"


class TooLarge(Exception):
    pass


async def read_limited(chunks: AsyncIterator[bytes], limit: int) -> bytes:
    """Join chunks, stopping as soon as the total passes the limit, so a huge body can't
    fill the gateway's memory before the size check runs."""
    parts: list[bytes] = []
    size = 0
    async for chunk in chunks:
        size += len(chunk)
        if size > limit:
            raise TooLarge
        parts.append(chunk)
    return b"".join(parts)


async def read_request(request: Request, limit: int) -> bytes:
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > limit:
        raise TooLarge
    return await read_limited(request.stream(), limit)


def allowed_headers(
    headers: Iterable[tuple[str, str]], names: frozenset[str], prefixes: tuple[str, ...] = ()
) -> dict[str, str]:
    """Only the headers on the allow-list (names compared in lowercase). Everything else,
    including the caller's credentials, stays behind."""
    kept: dict[str, str] = {}
    for name, value in headers:
        lower = name.lower()
        if lower in names or lower.startswith(prefixes):
            kept[lower] = value
    return kept


def json_object(body: bytes) -> JsonObject | None:
    """The body as a JSON object, or None if it isn't one. Only ever a *copy*: the bytes
    forwarded are the original ones."""
    try:
        value = _JSON.validate_json(body)
    except ValidationError:
        return None
    return value if isinstance(value, dict) else None


def as_object(value: JsonValue) -> JsonObject:
    return value if isinstance(value, dict) else {}


def as_str(value: JsonValue) -> str | None:
    return value if isinstance(value, str) else None


def as_int(value: JsonValue) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def canonical_hash(value: JsonValue) -> str:
    """A hash of a JSON value that doesn't depend on key order or spacing, so the same
    arguments always hash the same (useful later for matching a tool call to the model's
    request for it)."""
    from agent_gateway.observe import sha256

    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode())
