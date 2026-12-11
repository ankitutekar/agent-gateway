# agent-gateway

> **Status: work in progress.** Nothing here is usable yet.

A framework-agnostic governance gateway for AI agents on Azure. Agents hold no credentials and reach their tools (over MCP) and models only through the gateway, which authenticates each agent, enforces per-agent allowlists, screens tool output for prompt injection, checks intent, requires bound human approvals for risky actions, applies budgets and a kill switch, and audits every decision. A red-team suite running in CI shows which layer stopped each attack.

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
