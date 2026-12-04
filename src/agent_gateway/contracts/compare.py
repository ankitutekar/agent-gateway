"""Compare a grant (registry entry) with its request (manifest).

The gateway enforces the registry whatever the manifest says, so a grant that exceeds the
request still *works*. That is exactly why it deserves a second look: either the platform
granted more than anyone asked for, or the manifest is out of date. Each finding names
what to check. They are warnings for a human reviewer, not errors.
"""

from agent_gateway.contracts.models import AgentManifest, RegistryEntry


def grant_exceeds_request(manifest: AgentManifest, entry: RegistryEntry) -> list[str]:
    """Everything the entry grants beyond what the manifest asked for. Empty if nothing."""
    if manifest.agent_id != entry.agent_id:
        return [f"manifest is for {manifest.agent_id!r}, registry entry is for {entry.agent_id!r}"]

    findings: list[str] = []
    requested_tools = {t.key: t for t in manifest.tools}
    for tool in entry.tools:
        asked = requested_tools.get(tool.key)
        if asked is None:
            findings.append(f"tool {tool.key}: granted but not requested")
            continue
        if asked.approval == "required" and tool.approval == "none":
            findings.append(f"tool {tool.key}: request needs approval, grant does not")
        for arg, wanted in asked.args.items():
            given = tool.args.get(arg)
            if given is None:
                findings.append(f"tool {tool.key}: argument {arg!r} unconstrained in the grant")
            elif extra := sorted(set(given.one_of) - set(wanted.one_of)):
                findings.append(f"tool {tool.key}: argument {arg!r} also allows {extra}")

    requested_models = {m.key: m for m in manifest.models}
    for route in entry.models:
        asked_route = requested_models.get(route.key)
        if asked_route is None:
            findings.append(f"model {route.key}: granted but not requested")
        elif asked_route.zdr and not route.zdr:
            findings.append(f"model {route.key}: request needs zero data retention, grant does not")

    if entry.budget.max_tokens_per_run > manifest.budget.max_tokens_per_run:
        findings.append("budget: max_tokens_per_run is higher than requested")
    if entry.budget.max_cost_usd_per_day > manifest.budget.max_cost_usd_per_day:
        findings.append("budget: max_cost_usd_per_day is higher than requested")
    return findings
