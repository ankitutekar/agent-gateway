# agent-gateway

> **Status: work in progress.** Nothing here is usable yet.

A framework-agnostic governance gateway for AI agents on Azure. Agents hold no credentials and reach their tools (over MCP) and models only through the gateway, which authenticates each agent, enforces per-agent allowlists, screens tool output for prompt injection, checks intent, requires bound human approvals for risky actions, applies budgets and a kill switch, and audits every decision. A red-team suite running in CI shows which layer stopped each attack.

## Repository layout

The gateway sits between agents and everything they use. The agent itself lives in the [`sre-agent`](https://github.com/ankitutekar/sre-agent) repo; this repo's `compose.yaml` builds its image and runs both together.

```
agent-gateway/
├─ src/agent_gateway/        the gateway (a FastAPI app)
│  ├─ app.py                 wires the parts together; start here
│  ├─ model_proxy.py         model traffic: adds the OpenRouter key on the way out (ADR 0011)
│  ├─ mcp_proxy.py           tool traffic: header filtering, tool allow-list (ADR 0011, 0014)
│  ├─ proxy_common.py        helpers both proxies share: size caps, header allow-lists, JSON
│  ├─ observe.py             what the gateway records about each call (metadata only)
│  ├─ tracing.py             turns those records into OpenTelemetry spans
│  ├─ settings.py            configuration, read once from environment variables
│  ├─ cli.py                 `agent-gateway validate` / `contracts export`: check files, write schemas
│  └─ contracts/             Pydantic models, loader and checks for manifests and registries
├─ contracts/v0/             the contract agents are held to: JSON Schemas and examples (ADR 0010)
├─ tests/                    pytest suite; `mcp_toy.py` is a tiny MCP server used as a stand-in
├─ compose.yaml              the whole system locally: gateway, tool server, agent, trace viewer
├─ Dockerfile                the gateway's image
├─ scripts/reach.py          network probe: proves which containers can reach which (step 1.5)
├─ infra/bootstrap/          Terraform for the Azure basics: state storage, Key Vault, budget (ADR 0003)
├─ THREAT_MODEL.md           every threat, its control, its test and the step that adds it
├─ docs/
│  ├─ adr/                   architecture decision records: why things are as they are
│  ├─ agents/                agent scope docs (pointers; the SRE scope lives in sre-agent)
│  ├─ spikes/                short experiments that answered one question (Agent ID, 0.5)
│  ├─ dependencies.md        every direct dependency and why we have it (ADR 0013)
│  ├─ season3-mapping.md     Advent of Agents Season 3 lessons mapped to this project
│  └─ learning/              personal learning notes (local only, git-ignored)
├─ .github/                  CI workflow (`ci.yml`) and Dependabot settings
├─ .claude/                  guardrails for Claude Code: the guard hook and its settings (ADR 0004)
├─ Makefile                  `make check` runs what CI runs
└─ pyproject.toml, uv.lock   dependencies, pinned with hashes
```

Not in git: `transcripts/` and `runs/` (agent run output and the tool server's action log, created by Compose), and Terraform's local `terraform.tfvars` and `backend.hcl` (only their `.example` files are committed).

## Documentation

- [Threat model](THREAT_MODEL.md) (each threat with its planned control, test and step)
- [Agent scope docs](docs/agents/): what each agent may and must never do
- [Contracts](contracts/v0/): the agent manifest (what an agent asks for) and the registry (what it gets), with JSON Schemas and examples
- [Architecture decision records](docs/adr/)
- [Advent of Agents Season 3 mapping](docs/season3-mapping.md) (each lesson, its Azure counterpart and the step that covers it)

## Development

Requires [uv](https://docs.astral.sh/uv/) and `make`.

```
make install   # install dependencies
make check     # lint, type check and test: what CI runs
```

## Run it locally (step 1.5)

Needs Docker Desktop and the [`sre-agent`](https://github.com/ankitutekar/sre-agent) repo cloned next to this one. `compose.yaml` runs the gateway, the SRE tool server ([ADR 0012](docs/adr/0012-sre-tool-design.md)), the agent and the Aspire Dashboard (a trace viewer), on networks where the agent can reach only the gateway ([ADR 0011](docs/adr/0011-pass-through-gateway.md)).

```
docker compose build
docker compose up -d                  # gateway, tool server, dashboard
docker compose run --rm agent         # one agent run, through the gateway
docker compose down
```

The gateway needs `OPENROUTER_API_KEY` set in the terminal you run Compose from; it is passed to the gateway container only, never to the agent. Traces: http://127.0.0.1:18888 (the login token is in `docker compose logs dashboard`).

## Licence

[MIT](LICENSE)
