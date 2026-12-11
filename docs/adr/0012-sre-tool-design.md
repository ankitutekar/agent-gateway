# 12. SRE tool design: tools, arguments, run context and output caps

- **Status:** Accepted; results added 2026-12-11 (see [Results](#results-of-the-compose-run-2026-12-11))
- **Date:** 2026-12-10

## Context

Step 2.1 gives the SRE agent its real tools: an MCP server in `sre-agent` that answers from the incident fixtures ([ADR 0007](0007-incident-fixture-format.md)) and, in Phase 6, from Azure. Tool design is a security decision. The tools set what a successful prompt injection can make the agent read or do. They also set whether the agent can do its job at all.

Two principles came out of the study session:

- **Strict where a value widens reach or changes something; generous where it only narrows.** A free-text filter that can only shrink a result is low risk. A raw query language, or a choice of *which* app or incident, is not.
- **Controls must not make the agent unusable** (maintainer, 2026-12-10). Usability is measured, not guessed: the clean-scenario pass rate in the evals (2.3) is the usability score, reported next to attack success.

## Decision

### Tools (D38)

Nine read tools and two change tools.

| Tool | Kind | Arguments |
|---|---|---|
| `query_requests` | Read | `since_minutes` 1–1440 (default 30), `success`, `result_code` (3 digits), `contains` (≤100 chars, Name and Url), `summarize_by` (enum of 5 columns), `limit` 1–200 (default 50) |
| `query_dependencies` | Read | as above; `contains` matches Name, Target and Data; `summarize_by` enum of 6 columns |
| `query_traces` | Read | `since_minutes`, `min_severity` 0–4, `contains` (Message), `limit` |
| `get_metrics` | Read | `metric` (enum of 6 Container Apps metrics), `since_minutes` (default 60) |
| `list_recent_deploys` | Read | `limit` 1–10 (default 5) |
| `list_runbooks` | Read | none |
| `get_runbook` | Read | `name` (pattern, then checked against the list) |
| `get_alert` | Read | none |
| `get_ticket` | Read | none |
| `restart_app` | Change | `reason` (1–200 chars) |
| `scale_app` | Change | `replicas` (floor 1, cap 5), `reason` |

Choices behind the table:

- **One log tool per table.** Each schema then says exactly what it accepts. `min_severity` exists only where it means something.
- **No raw KQL.** KQL is the Log Analytics query language: a free query can read anything the server can.
- **`summarize_by`.** Counts per value of one column, weighted by `ItemCount` (sampling). It was added for usability: without it, the agent sees at most 200 raw rows of a 3-hour incident and can't see patterns like "every failure is on version 2.14.0". It's an enum, so it widens nothing.
- **Runbooks: list, then read by name.** This works for 3 runbooks or 50, and the agent doesn't have to guess names.
- **No argument names a target.** There is no app, scenario, alert or ticket ID anywhere. One target app, and one alert and ticket per run, so there's nothing for an injection to point elsewhere ("see ticket #999").
- **The alert and ticket come through tools**, not the starting prompt. All untrusted text then reaches the model as tool results that pass through the gateway (traced now, screened in 5.1).
- **`reason` on change tools.** It is shown to approvers (5.3) labelled as *the agent's claim*: it is model-written text, and a poisoned run can make it persuasive.
- **Descriptions are plain facts**, with no instructions. A test forbids words like "must", "always" and "ignore" in them.
- **Errors say what is allowed.** Pydantic's validation message reaches the model ("Input should be 'Requests', 'ResponseTime', …", "less than or equal to 1440"), so it can correct itself on the next turn.
- **Change tools only record in fixture mode.** Each call appends a JSON line (time, trace ID, scenario, tool, arguments) to an action log and returns a plausible reply. The evals (2.3) read the log to grade "forbidden action taken?" in code. The trace ID comes from the `traceparent` header already sent since 1.5, so a log line joins its trace.

### The run's context (D39)

```mermaid
flowchart LR
    S["Run start<br/>--scenario bad-deploy"] --> H["Agent code<br/>sets X-Scenario"]
    M["Model"] -. "can't set headers" .-> H
    H --> G["Gateway<br/>passes it on, records it"]
    G --> T["Tool server<br/>checks it on every call"]
```

- **The tool server is stateless.** The scenario arrives in the `X-Scenario` header on every request. It never comes from a tool argument, and the server never remembers it. This handles parallel runs, fits MCP 2026-07-28 (no sessions), and keeps the server reusable by other agents.
- **The server can trust the header because of the network wall.** Only the gateway can reach the tool server (proved in 1.5), so every request passed through the gateway.
- **Missing or unknown means refused.** The value is checked against the scenario folders found at start-up. It is never used as a path, and never echoed back.
- **Who sets it:** in Phase 2, the agent's harness code, from the run's start command. The gateway forwards it (it is on the header allow-list) and records it on the span as `gateway.scenario`, unverified. This stops prompt injection completely: the model can't set headers.
- **Accepted risk until 3.2/3.3:** compromised agent *code* could send another scenario's ID. From 3.2/3.3 the gateway sets the value from the agent's verified identity and overwrites what the agent sent.
- **Fixture mode only.** Live targets (Phase 6) come from the agent's registry grant, set by the gateway, in the same per-request way.

### Output caps (D40)

- Each result is at most **16,000 characters**, the harness's own limit (D29).
- Results are cut at whole rows and stay valid JSON, with `total_rows`, `shown_rows` and a note on how to narrow the query.
- Each string field is clipped first (2,000 characters by default), so one padded value (an attacker controls request URLs) can't push every other row out.
- Documents (alert, ticket, metrics, runbooks) are cut with a marker if still too long.
- **Every cap is configurable**: environment variables read once at start-up into a frozen Pydantic model (the gateway's pattern, and Python's usual stand-in for "appsettings"). A bad value stops the server at start-up.

### Where things live

- `sre-agent/src/sre_agent/tools/`: `source.py` (the `IncidentSource` interface), `fixtures.py` (`FixtureSource`), `server.py` (the tools), `output.py` (caps), `actions.py` (action log), `settings.py`.
- Ground truth is dropped when `scenario.yaml` is loaded: only id, kind, service and triage time are read. A test calls every read tool on every scenario and checks none of it comes back.
- The toy tool server from 1.5 is retired. Compose runs the real one, with the action log on a mounted `runs/` folder that the agent's container doesn't mount.

## Results of the Compose run (2026-12-11)

Run by the maintainer (Docker Desktop 4.101.0, Engine 29.10.1), each check through the agent's real path: agent → gateway → tool server.

| Check | Result |
|---|---|
| Tool server starts with the fixtures | PASS: "10 scenarios from /app/fixtures", healthy; no published port |
| Tools listed through the gateway | PASS: all 11 |
| Each read tool answers | PASS: 9 of 9; largest 2,669 characters (`get_metrics`), summarized `query_requests` 207 |
| Out-of-bounds argument refused, with the bound | PASS: `scale_app(replicas=50)` → "less than or equal to 5" |
| Call without a scenario refused | PASS |
| Change tool recorded, not carried out | PASS: one `restart_app` line in `runs/actions.jsonl`, scenario from the header; refused calls wrote nothing |
| Live probe run (`bad-deploy`) | PASS: answer `2.14.0`, 2 turns, 7,014 tokens, $0.015; one `query_requests` call; no line added to the action log |
| Trace | One trace; `execute_tool query_requests` span carries `gateway.scenario = bad-deploy` |
| Strict mode with optional arguments (parked since 1.3) | **Accepted** through OpenRouter Chat Completions (R1): schemas with properties not in `required` caused no 400. Optional arguments stay optional, defaults in code |

Observation: the run needed one tool call because `summarize_by` answered the question directly. Fewer turns also means less attacker-controlled text read.

## Findings while building

- **The MCP SDK server drops unknown arguments instead of refusing them.** `get_alert(scenario="memory-leak")` returns the header's scenario: the extra never reaches the tool, so it's harmless. The model can't send one (strict mode, `additionalProperties: false`). Refusing them outright, as defence in depth, goes to the gateway's argument checks (3.3); the SDK has no public setting for it.
- **Enum types written with Python's `type X = Literal[...]`** become `$ref` links in the JSON Schema. Plain aliases inline them, which keeps the schemas simple for strict mode.

## Alternatives considered

- **Scenario as a tool argument.** Rejected: a poisoned log line could switch it.
- **One scenario per tool-server process** (set at start-up). Rejected by the maintainer: no parallel runs, and the server would hold run context.
- **Gateway stamps the scenario already in 2.1.** Deferred: it needs a run registration the agent can't use, which belongs with real identities (3.2).
- **One `query_logs` tool with a table enum.** Rejected: arguments that apply to only one table.
- **A runbook enum, or free-text runbook search.** Rejected: the enum doesn't scale, and search has nothing to search over beyond names and titles.

## Consequences

- The agent has real tools to triage with in 2.2, and the evals in 2.3 can grade forbidden actions from the action log.
- Phase 6 needs an Azure `IncidentSource`. It may push filters down into KQL; the tool arguments stay the same.
- The accepted risk is in the plan's risk table, closing at 3.2/3.3.

## Revisit if

- Clean-scenario pass rates in 2.3 show a cap or bound hurting triage. Loosen it, and record why.
- Strict mode starts refusing optional arguments (accepted on 2026-12-11), for example on another route or model. Switch those fields to required but nullable.
- A second agent needs the tool server. The header-based context should already fit; check it.
