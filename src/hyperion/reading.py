from hyperion.models import Goal, Verdict


def verdict_reading(verdict: Verdict, goal: Goal) -> str:
    name = f"{goal.tenant}.{goal.metric}"
    size = abs(verdict.effect_pct)
    moved = "did not move" if size == 0 else f"got {'better' if verdict.effect_pct > 0 else 'worse'} by {size:g}%"
    if verdict.design == "guard_stopped":
        harmed = ", ".join(verdict.harmed_tenants)
        if any(h.split(".", 1)[0] == goal.tenant for h in verdict.harmed_tenants):
            return f"The guard stopped this change because it harmed {harmed}. Until then {name} {moved}. It cannot be committed."
        return (
            f"The guard stopped this change because it harmed {harmed}. Until then {name} {moved}. It cannot be committed as it is. "
            "This is harm to another tenant, not evidence against the hypothesis: a version that is fairer to them may still work."
        )
    if verdict.outcome == "no_change":
        return f"{name} {moved}, which this experiment could not tell apart from noise. It cannot be committed."
    if not verdict.fairness_ok:
        return f"{name} {moved}, but {', '.join(verdict.harmed_tenants)} lost more than the fairness limit. It cannot be committed as it is."
    return f"{name} {moved}." + (" It can be committed." if verdict.outcome == "improved" else " It cannot be committed.")
