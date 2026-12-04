# 10. Agent manifest and registry, contract v0

- **Status:** Accepted
- **Date:** 2026-12-01

## Context

Everything the gateway will enforce from Phase 3 (which tools an agent may call, on what, with whose approval, with which models and budget) has to be written down somewhere, in a form a program can check. Step 1.4 defines that form. With one agent for now ([ADR 0009](0009-one-agent-for-now.md)), the examples cover the SRE agent only.

## Decision

### Two files: the request and the grant

- **Manifest** (`agent.yaml`, `kind: AgentManifest`). The agent's team writes it: what the agent **asks for**.
- **Registry** (`agents.yaml`, `kind: AgentRegistry`). The platform writes it: what each agent **gets**.

The gateway enforces only the registry. A careless or tampered manifest can ask for more; it can't get more.

Fields only the platform may set exist only in the registry, and a manifest that contains them is invalid:

- `identity`: the Entra agent identity ID and its blueprint ID (ADR 0005). The gateway will pick the registry entry by the identity ID in the caller's token, so an agent can't claim to be another.
- `sponsor`: the human accountable for the agent.
- `status`: `active` or `suspended`; the off switch.

The registry is a list, so more agents can be added later; v0 rejects two entries for one `agent_id` or one identity.

### What both files describe

| Field | Meaning |
|---|---|
| `tools` | Each tool by MCP `server` and `name`, with `approval: required` or `none` (no default: it must be stated), and optional per-argument allow-lists (`args: {app: {one_of: [target-app]}}`) |
| `models` | Model routes: a model `id`, one `provider`, and `zdr` (zero data retention) as in ADR 0008 |
| `budget` | `max_tokens_per_run` and `max_cost_usd_per_day` |

Anything not listed is refused (**default deny**); there are no deny rules. Arguments without an allow-list are unconstrained, so the allow-list is for arguments that pick a target.

### Strict, versioned, checkable

- Every file starts with `apiVersion: agent-gateway/v0` and a `kind`; a different version or kind fails. A breaking change gets a new folder (`contracts/v1/`).
- **Unknown fields are errors**, at every level, and values are not coerced (`"5000"` is not a number). This is the same rule as the harness's tool arguments (ADR 0008): a typo must fail, not silently keep a default.
- Files are read with PyYAML's safe loader, extended to **refuse duplicate keys** (which plain YAML resolves silently, last one wins) and **aliases** (which let a small file expand enormously). Files over 256 KiB are refused.
- Error messages name the field and the rule, never the value, so a secret pasted into the wrong field isn't echoed.

### Python models are the source; JSON Schema is generated

The Pydantic models in `src/agent_gateway/contracts/models.py` are the single source of truth. `agent-gateway contracts export` writes the JSON Schema files (draft 2020-12) into `contracts/v0/`, and a test fails if the committed files drift from the models. Other repos can check their files with the JSON alone.

JSON Schema covers the shape. A few rules live only in Python: no duplicate tools, model routes, agents or identities, and the comparison below.

### Grant compared with request

`agent-gateway validate registry agents.yaml --manifest agent.yaml` reports, as warnings, anything a grant gives beyond its request: a tool not asked for, approval dropped, an allow-list removed or widened, a model route not asked for, ZDR dropped, a higher budget. The gateway would still enforce the wider grant, which is exactly why a reviewer should look. A narrower grant is fine.

## Left out of v0 on purpose

- **Rules that depend on who is asking or on the moment**: ranges, rates, time windows, conditions. They wait for the policy-engine decision (D12, step 3.3).
- **Pinning a tool's schema** (a hash in the registry, to catch a server changing a tool after approval). Considered at 1.5 or Phase 3.
- **Who may approve**, and how: step 5.3.
- **Real identity IDs**: the example registry uses placeholder GUIDs. The real registry arrives with the gateway's deployment (Phase 3).

## Alternatives considered

- **One file per agent with everything in it.** Simpler, but the agent would be writing its own permissions.
- **Hand-written JSON Schema as the source.** More transparent to read, but a second source of truth next to the Python models the gateway needs anyway.
- **Kubernetes-style `metadata`/`spec` nesting.** Familiar, but adds a level of nesting for no gain at this size. We kept only `apiVersion` and `kind`.
- **A default of `approval: required`.** Fails safe, but hides the choice; making it mandatory keeps every tool's approval visible in review.

## Consequences

- Phase 3 reads the registry to enforce allow-lists, approvals, model routes and budgets; this schema is what it reads.
- The SRE agent's real manifest moves to the `sre-agent` repo in Phase 2, when its tools are final (step 2.1).
- YAML generated by tools must be written without aliases (PyYAML: a dumper with `ignore_aliases`).

## Revisit if

- a rule can't be expressed without conditions (move to the policy engine at 3.3);
- a second agent returns with needs v0 can't express.
