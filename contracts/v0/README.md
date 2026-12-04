# Contracts, version 0

The files agents and the gateway share ([ADR 0010](../../docs/adr/0010-agent-manifest-and-registry.md)).

| File | Written by | Says |
|---|---|---|
| `agent.yaml` (manifest) | The agent's team | What the agent **asks for**: tools, model routes, budget |
| `agents.yaml` (registry) | The platform | What each agent **gets**, bound to its Entra identity, with a sponsor and a status |

The gateway enforces only the registry. Anything it doesn't list is refused.

- `agent-manifest.schema.json`, `registry.schema.json`: JSON Schema (draft 2020-12), generated from the Python models in `src/agent_gateway/contracts/models.py`. Don't edit them by hand: run `uv run agent-gateway contracts export`.
- `examples/`: the SRE agent's manifest and a registry that grants it.

Check files with:

```sh
uv run agent-gateway validate manifest contracts/v0/examples/sre-agent/agent.yaml
uv run agent-gateway validate registry contracts/v0/examples/agents.yaml \
    --manifest contracts/v0/examples/sre-agent/agent.yaml
```

Every file starts with `apiVersion: agent-gateway/v0` and a `kind`. Unknown fields are errors. A breaking change gets a new folder (`v1/`).
