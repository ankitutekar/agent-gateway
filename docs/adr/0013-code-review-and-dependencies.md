# 13. Code review and dependencies

- **Status:** Accepted
- **Date:** 2026-12-12

## Context

Until now, review meant CI (lint, types, tests, Terraform validate, secret scan) and the maintainer reading each PR. Three gaps showed up during step 2.1:

- Nothing checked the dependencies we lock for known vulnerabilities.
- Two Dependabot PRs sat unreviewed for five weeks, and sre-agent had no Dependabot at all.
- The maintainer can't judge Python packages alone.

The goal is controls that are **proportionate for a portfolio project**: each one closes a real gap cheaply, and each one has someone to maintain it. A first, broader plan (six CI tools, inventories with Scorecard data) was trimmed for that reason (D42, D43).

## Decision

**Three review layers:** deterministic checks in CI, AI review (the code-review plugin), and the maintainer.

**Added to CI, in both repos:**

- `uv audit --locked`: every locked package is checked against the OSV vulnerability database, and yanked or archived packages are flagged. The command is experimental in uv 0.12, which is acceptable because CI pins uv.
- zizmor, run with `uvx` at a pinned version, so no third-party Action is involved. It checks the workflows and `dependabot.yml` for security mistakes.
- `require-checksums: true` on setup-uv, so the uv binary is checked against a known checksum.

**CodeQL:** GitHub's default setup for Python and Actions, switched on by the maintainer in Settings. There is no workflow file to maintain.

**AI review lenses:** a "Review rules" section in each repo's `CLAUDE.md` holds ten rules a diff can break. The plugin's compliance pass checks them.

**Dependencies:**

- **Admission checklist** before any new direct dependency (need, adoption, maintenance, security posture, wheels, licence, size). It is shown in the PR. `docs/dependencies.md` lists each direct dependency with its reason.
- **Wheels only** (`no-build = true`): building a dependency from source runs its code at install time. Our own project is still built. This changes nothing today; it blocks future source-only packages.
- **Dependabot in both repos**, with a **7-day cooldown** for version updates. Most malicious releases are caught within days. Security updates skip the cooldown.
- **Weekly triage of Dependabot PRs:**
  1. Read the release notes.
  2. Update the branch if its CI is stale.
  3. Keep the two repos in step.
  4. Merge, or close with a reason.

```mermaid
flowchart LR
    A["New dependency"] --> C["Checklist<br/>(maintainer decides)"]
    C --> L["uv.lock<br/>exact versions + hashes"]
    L --> U["uv audit in CI"]
    D["Dependabot<br/>7-day cooldown"] --> L
```

## Alternatives considered

- **A uv-side cooldown (`exclude-newer = "7 days"`).** A relative date can change the lockfile from day to day and break `uv sync --locked`. The Dependabot cooldown plus the human-gated `uv add` already cover it.
- **pip-audit instead of uv audit.** It is stable, but it would be one more tool. Revisit if uv's command changes.
- **actionlint, hadolint, tflint, Trivy config, image scanning, Docker base images in Dependabot, identical tool pins across repos.** Useful, but they add pins to maintain now. Deferred to step 3.5 (backlog B15), when Terraform and the images grow.

## Consequences

- A known vulnerability in a locked package fails CI.
- A workflow mistake fails CI.
- Dependabot PRs arrive in sre-agent too, and need the weekly triage.
- Adding a dependency takes a few minutes more, and leaves a written reason.

## Revisit if

- `uv audit` changes or leaves preview when uv is upgraded.
- Dependabot PRs pile up again. If so, group more, or update less often.
- Step 3.5 arrives (B15).
