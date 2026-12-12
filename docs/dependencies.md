# Dependencies

Why each direct dependency is here. Transitive packages (about 60 in `uv.lock`) are not listed; they are covered by the mechanisms below.

## Runtime

| Package | Why we use it |
|---|---|
| fastapi | Web framework for the gateway's proxy routes (D34, ADR 0011) |
| uvicorn | The server that runs the FastAPI app |
| httpx | Async HTTP client for upstream calls to OpenRouter and tool servers |
| pydantic | Settings, records and the manifest/registry contract models (ADR 0010) |
| pyyaml | Reading manifests and the registry, through our safe loader only (ADR 0010) |
| opentelemetry-sdk | Tracing: spans for every model and tool call (ADR 0011) |
| opentelemetry-exporter-otlp-proto-http | Sends those spans to the trace viewer over OTLP/HTTP |

## Development only

| Package | Why we use it |
|---|---|
| pytest | Tests |
| ruff | Formatting and linting, including security rules |
| pyright | Strict type checking |
| jsonschema | Checks the generated contract schemas in tests |
| mcp | The real MCP SDK, for end-to-end proxy tests |
| types-pyyaml | Type information for pyyaml |

## Before adding a dependency

The admission checklist (ADR 0013). It is shown in the PR, or to the maintainer before `uv add`, for every new direct dependency:

1. **Need:** can the standard library or an existing dependency do it?
2. **Adoption:** widely used?
3. **Maintenance:** a release in the last ~6 months; an organisation or several active maintainers?
4. **Security posture:** a security policy; OpenSSF Scorecard; releases published from CI (PyPI Trusted Publishing)?
5. **Install safety:** prebuilt wheels (we refuse source builds: `no-build` in `pyproject.toml`)?
6. **Licence:** compatible with MIT?
7. **Size:** how many new packages does it pull in (`uv tree`)?

Everything else is controlled by mechanisms, not judgement: exact versions and hashes in `uv.lock`, `uv audit` in CI, Dependabot with a 7-day cooldown.
