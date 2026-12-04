"""The gateway service: one FastAPI app with the model proxy (and, from slice C, MCP).

``create_app`` takes its settings, observer and HTTP transport as arguments, so tests run
it against a fake OpenRouter with no network.
"""

import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI

from agent_gateway.model_proxy import model_router
from agent_gateway.observe import ModelExchange, NoOpObserver, Observer
from agent_gateway.settings import Settings

log = logging.getLogger(__name__)


class _SafeObserver:
    """Recording is best-effort in 1.5: an observer failure is logged, never fatal
    (ADR 0011: trace export doesn't block forwarding)."""

    def __init__(self, inner: Observer) -> None:
        self._inner = inner

    def model_exchange(self, exchange: ModelExchange) -> None:
        try:
            self._inner.model_exchange(exchange)
        except Exception:
            log.exception("observer failed; call forwarded anyway")


def create_app(
    settings: Settings,
    *,
    observer: Observer | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> FastAPI:
    http = httpx.AsyncClient(transport=transport, timeout=settings.upstream_timeout_s)
    safe = _SafeObserver(observer or NoOpObserver())

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
        yield
        await http.aclose()

    app = FastAPI(title="agent-gateway", lifespan=lifespan, docs_url=None, redoc_url=None)
    app.include_router(model_router(settings, http, safe))

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:  # pyright: ignore[reportUnusedFunction]
        return {"status": "ok"}

    return app
