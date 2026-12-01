# 9. One agent for now

- **Status:** Accepted
- **Date:** 2026-12-01
- **Supersedes in part:** [ADR 0006](0006-threat-model-and-repos.md) (the `access-agent` repository), [ADR 0005](0005-agent-identity.md) (the second agent identity is not created)

## Context

The plan had two agents behind one gateway:

- the **SRE agent**, which triages incidents and may restart the target app;
- an **access-request agent**, which would handle group-membership requests on behalf of a signed-in user (Phase 4).

The second agent was there mainly to teach delegated identity: an agent acting with a *user's* rights rather than its own (Entra on-behalf-of, OBO), and the confused-deputy attack that comes with it.

At step 1.4 (the agent manifest and registry schema) it became clear that designing for both agents at once slows down the main goal: one agent working end to end through the gateway, with identity, policy, audit and guardrails. Most of the gateway's lessons (allowlists, approvals, injection screening, budgets, the kill switch) can be learned with one agent.

## Decision

**Build one agent, the SRE agent, and get it working with the gateway first.** The access-request agent is dropped for now. A second agent may come back later, and it might not be an access-request agent. It is not planned or designed for until then.

What this changes:

- **No `access-agent` repository** for now. `sre-agent` is the only agent repo.
- **The manifest and registry (step 1.4)** are designed and exemplified for the SRE agent only. The registry is still a *list* of agents: that costs nothing, and the gateway's job is to govern more than one.
- **Human approvals stay.** The generic approval mechanism planned in step 4.4 moves into step 5.3, where it guards the SRE agent's write actions (`restart_app`). Approval threats T08–T13 stay in scope, applied to those actions.
- **Parked, not deleted:** the access agent's scope document ([`docs/agents/access.md`](../agents/access.md)) and its threats in [`THREAT_MODEL.md`](../../THREAT_MODEL.md) stay as written, marked as parked, so the thinking is not lost if the agent returns.
- **The shared-harness question** (whether both agents should share one harness package) is closed: with one agent there is nothing to share.

## What is not covered while this holds

- **Acting on behalf of a user (OBO)**, Season 3 Day 6, a core topic in the original plan.
- **Offline delegation** (scoped refresh tokens), Season 3 Day 7.
- **Confused-deputy tests**: an agent using its own broad rights for a user who lacks them (threats T04, T05).

The SRE agent acts as itself, so these do not arise naturally. They are recorded as gaps in [`docs/season3-mapping.md`](../season3-mapping.md), not forced into the SRE agent.

## Alternatives considered

- **Keep both agents as planned.** Covers delegated identity, but doubles the design work at every step before the first agent works end to end.
- **Replace the access agent with a different second agent now.** Same cost, and no clear reason yet to pick one.
- **Cover OBO in a small side spike without an agent.** Possible later; not needed to make the decision.

## Consequences

- A shorter path to a working, governed agent; the gateway's design is tested against one real agent rather than two hypothetical ones.
- The project no longer demonstrates delegated identity or the confused deputy. The threat model and the Season 3 mapping say so plainly.
- If a second agent returns, the gateway's registry already holds a list, but some designs (identity checks, approvals, audit fields such as the on-behalf-of user) may need extending.

## Revisit if

- the SRE agent works end to end through the gateway (end of Phase 5 or 6) and there is time for a second agent;
- a portfolio or learning goal specifically needs delegated identity.
