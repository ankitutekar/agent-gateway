# 11. Pass-through gateway: placement, proxies and tracing

- **Status:** Accepted; results added 2026-12-06 (see [Results](#results-of-the-compose-run-2026-12-06))
- **Date:** 2026-12-04

## Context

Step 1.5 puts the gateway between the SRE agent and everything it uses: the model provider (OpenRouter, [ADR 0008](0008-agent-harness-and-model-path.md)) and its tools (MCP). It enforces nothing yet. It forwards traffic, records it as traces, and makes itself the only path. Phase 3 adds authentication and policy on top, so the choices here decide what that later work can see and control.

## Decision

### Placement: everything goes through the gateway, and the gateway holds the key (D10)

- The agent sends model calls and tool calls only to the gateway. It doesn't know the model provider's address.
- **Key isolation:** the gateway holds the OpenRouter API key and adds it on the way out. The agent holds no key, so a hijacked agent has none to steal or misuse. Budgets (Phase 6) also need this: the gateway can count only the tokens it sees.
- In Docker Compose, the agent sits on an **internal network** (no internet) shared only with the gateway.

```mermaid
flowchart LR
    subgraph agentnet["agent network (internal: no internet)"]
        A["SRE agent<br/><small>no key</small>"]
    end
    G["Gateway<br/><small>holds the OpenRouter key</small>"]
    subgraph toolsnet["tools network (internal)"]
        T["sre-tools<br/><small>MCP server</small>"]
    end
    OR["OpenRouter"]
    A -- "model and MCP calls<br/>+ X-Agent-Id, traceparent" --> G
    G -- "same bytes + the key" --> OR
    G -- "same MCP bytes<br/>no agent credentials" --> T
```

*The gateway is on both internal networks and on one with internet access; the agent and the tool server can reach only the gateway. Exact Compose networks: slice F.*

### Proxy model: thin reverse proxy, bytes unchanged (D11)

Both proxies, model and MCP, work the same way:

- The **request body is forwarded byte for byte.** Claude's API rejects edited history (ADR 0008), and an unchanged body is the simplest thing to reason about.
- The gateway **parses a copy** to read what it needs (model, token usage, tool name, arguments) and hashes both bodies.
- **Headers are rebuilt, not copied.** Only an allow-list goes upstream: content type and accept, plus the MCP headers and trace context to our own tool servers. Trace context does **not** go to the model provider: an outside party has no use for our trace IDs. Everything else stays at the gateway, including the agent's own `Authorization` and `X-Agent-Id`. The MCP specification forbids passing a client's token through to a server ("token passthrough"): the server could reuse it, and wouldn't know who really called. The same allow-list rule applies to response headers on the way back.
- **Default deny on paths.** The model proxy forwards only the two endpoints the harness uses, OpenRouter's `chat/completions` and `messages`. Other OpenRouter endpoints, such as key management or account credits, are not reachable through the gateway.
- **MCP uses streamable HTTP**, which is MCP over ordinary HTTP POSTs, so the same proxy pattern applies. A thin proxy can still filter `tools/list` and refuse `tools/call` in Phase 3. We rejected the alternative of terminating MCP with the SDK (the gateway as an MCP server to the agent and a client to the tool server): more code and SDK behaviour to understand, for no gain while nothing is enforced.
- **What MCP looks like today** (captured with MCP SDK 2.3.0, 2026-12-05). MCP's 2026-07-28 revision replaced the `initialize` handshake and sessions with self-contained requests: `server/discover`, `tools/list`, `tools/call`, each one POST.
  - Each request repeats its method and tool name in headers (`Mcp-Method`, `Mcp-Name`, and `Mcp-Param-*` for arguments), so proxies can route without reading the body.
  - The gateway records from the **body**, which is what the tool server acts on, and marks requests whose headers disagree. Deciding on headers while the server acts on the body would let a mismatched request slip past. The 2026 server also refuses a mismatch itself (error `-32020`), which gives two independent checks.
  - Older servers (legacy sessions with `Mcp-Session-Id` and a closing `DELETE`) also pass through. A `GET` (a long-lived server-to-client stream) is refused for now.
  - SDK servers protect against **DNS rebinding**: they accept only the host names they are configured for, by default `localhost` with a port. The real tool server must therefore allow the name the gateway calls it by (slice F).
  - Tool replies are read in full, up to 8 MiB, and returned unchanged, whether JSON or a short event stream. A larger reply is not forwarded (502).
- **Non-streaming only.** A model request asking for a streamed response (`"stream": true`) is refused with a clear error rather than half-supported.
- **Limits:** a request body over 4 MiB is refused. Upstream timeouts and connection failures become gateway errors (504, 502) in OpenRouter's error format, so the harness reports them like any model error.

### Who is calling: a label until Phase 3

- The agent sends `X-Agent-Id`. **It is a label for traces, never a basis for any decision**: anyone can send any header. Values that aren't a valid agent name become `unknown`.
- When Entra tokens arrive (Phase 3), the header is removed, and there's no fallback to it. A fallback would let an attacker leave the token out and claim a stronger agent's name: a downgrade attack.

### Tracing: OpenTelemetry, metadata only (D34)

- Every model call and tool call becomes a span, following the OpenTelemetry GenAI and MCP semantic conventions at schema 1.45.0: `chat {model}` and `execute_tool {tool}` spans with `gen_ai.*` attributes (operation, provider, request and response model, token usage, finish reason, tool name, agent ID) and `mcp.method.name`. Our own attributes use a `gateway.` prefix: body hashes, tool server, header mismatch, and `gateway.agent.verified: false`.
- **The GenAI attribute names are pinned in our code**, not imported. The GenAI conventions are still experimental and are moving to their own repository; the copies in the Python package are deprecated. One file holds the names, so a rename is a one-line change.
- Spans are written from each record when the call finishes, back-dated to when it started, as children of the caller's `traceparent`. Provider names map to the conventions' standard ones (`anthropic`, `aws.bedrock`). Failures (HTTP 4xx/5xx, gateway refusals, JSON-RPC errors, tool errors) set the span status to error with an `error.type`.
- Tracing is on when OpenTelemetry's standard `OTEL_EXPORTER_OTLP_ENDPOINT` is set (OTLP over HTTP), off otherwise.
- The agent starts a root span per run and passes `traceparent`, so one run is one trace.
- **Spans hold metadata, not content**: models, token counts, tool names, why the model stopped, timings, and a SHA-256 hash of each request and response body. Message content is not recorded. The gateway sees prompts, logs and tool output, and traces must not become a second copy of them. Capturing content is opt-in, as the conventions recommend.
- Locally, traces go to the **Aspire Dashboard** (one container that receives OpenTelemetry data and has a GenAI view).

### Failing closed, decided per control

| What fails | 1.5 (pass-through) | Phase 3 onward (enforcing) |
|---|---|---|
| The gateway itself | The agent's calls fail; it has no other route | Same |
| Trace export | Forward anyway | Forward anyway |
| Parsing the body copy | Forward, mark the span "unparsed" | Refuse |
| Writing the audit record | (no audit yet) | Refuse |

The rule: anything that enforces or proves something fails closed. In 1.5 nothing enforces, so problems are marked rather than hidden.

### Framework (D34)

FastAPI, with the proxy routes reading raw bytes so no validation layer touches the body. Later endpoints, such as approvals in step 5.3, benefit from its request models. The service listens on `127.0.0.1` by default; Compose sets `0.0.0.0` inside the container network.

## Results of the Compose run (2026-12-06)

Run by the maintainer on Docker Desktop (Engine 29.10.1, Compose v5.8.1), with the toy agent on Claude Sonnet 5.5 (route R1, Chat Completions).

| Check | Result |
|---|---|
| What the agent can reach (probe from a fresh agent container) | gateway: HTTP 200. `sre-tools`, `openrouter.ai` and `host.docker.internal`: **name not found**. Trace viewer: reached (the accepted telemetry path) |
| Control: the same probe from the gateway | `sre-tools`: HTTP 406 (an answer, and not 421: the allowed-hosts setting matches). `openrouter.ai`: HTTP 403 (an answer; most likely bot protection on the web page) |
| A full agent run through the gateway | Completed in 2 turns, 1,851 tokens, $0.0053, correct answer. The agent held no key |
| One trace per run | One trace, two services (`sre-agent`, `agent-gateway`), six spans under `invoke_agent sre-agent`: `server/discover`, `tools/list`, `chat`, `execute_tool get_service_status`, `execute_tool get_owner`, `chat`. No prompt or answer text in any span |
| A failed run | An expired key gave HTTP 401, passed back unchanged; the run stopped with `model_error` after one turn and its trace shows as an error |
| Gateway stopped | The agent exited with code 1 ("request failed (ConnectError)") before its run started. The tool server's log shows no request; the same log shows all six requests of the earlier runs, every one from the gateway's address (the control) |
| Latency (50 MCP `server/discover` requests each) | Direct: median 1.7 ms. Through the gateway: median 3.6 ms. About +2 ms a request, against seconds for a model call |

Two things the run taught:

- **Rotating the key touched one container.** The expired key was replaced by recreating the gateway only; the agent, the tool server and the trace viewer never held it.
- **A convenience can invalidate a test.** The agent `depends_on` a healthy gateway, so the fail-closed check needs `docker compose run --no-deps`: otherwise Compose restarts the gateway first and the check proves nothing.

Follow-ups: pin the Python and `uv` base images by digest before images leave the laptop (Phase 3); the dashboard keeps traces only until it stops.

## Alternatives considered

- **Models called directly by the agent; only tools through the gateway.** Less latency, but the agent would hold the key, and budgets couldn't be enforced.
- **Copying headers through except a deny-list.** Simpler, but a header nobody thought of would leak upstream. An allow-list fails safe.
- **Jaeger as the trace viewer.** Simpler, but without a GenAI view.

## Consequences

- One extra network hop on every call; slice F measures it.
- The gateway becomes the most sensitive component: it holds the key and sees all traffic. Phase 3 protects it (identity, Key Vault).
- Error bodies from OpenRouter pass back to the agent unchanged, including any account identifiers they contain (seen in 1.3). Acceptable while the agent is ours; revisit in Phase 3.

## Revisit if

- streaming is needed (a long-running agent or a UI);
- the thin MCP proxy can't express a Phase 3 policy without the SDK.
