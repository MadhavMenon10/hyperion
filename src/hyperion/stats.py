import random
from statistics import fmean
from typing import Literal

from hyperion import verdictstats
from hyperion.models import Verdict

Direction = Literal["minimize", "maximize"]


def relative_effect(control: list[float], treatment: list[float], direction: Direction) -> float:
    base = fmean(control)
    if base == 0:
        return 0.0
    change = (fmean(treatment) - base) / abs(base) * 100.0
    return -change if direction == "minimize" else change


def bootstrap_ci(
    control: list[float],
    treatment: list[float],
    direction: Direction,
    rounds: int = 2000,
    alpha: float = 0.05,
    seed: int = 0,
) -> tuple[float, float]:
    rng = random.Random(seed)
    nc, nt = len(control), len(treatment)
    effects = []
    for _ in range(rounds):
        c = [control[rng.randrange(nc)] for _ in range(nc)]
        t = [treatment[rng.randrange(nt)] for _ in range(nt)]
        effects.append(relative_effect(c, t, direction))
    effects.sort()
    lo = effects[int(alpha / 2 * rounds)]
    hi = effects[min(rounds - 1, int((1 - alpha / 2) * rounds))]
    return lo, hi


def judge_segments(*args, **kwargs) -> Verdict:
    """The verdict used by the runner and the harness: washout, the statistic for the goal metric, and a calibrated or
    default interval. See hyperion.verdictstats."""
    return verdictstats.judge(*args, **kwargs)


def judge(
    control: list[float],
    treatment: list[float],
    direction: Direction,
    noise_floor_pct: float,
    fairness_ok: bool = True,
    harmed_tenants: list[str] | None = None,
    seed: int = 0,
) -> Verdict:
    """Legacy window-bootstrap judge. It resamples single windows as if independent, so its intervals are too narrow
    ("improved" 13 to 22% of the time with no effect). Kept so tests can show that; nothing in the agent calls it."""
    if len(control) < 2 or len(treatment) < 2:
        raise ValueError("need at least two windows per arm")
    effect = relative_effect(control, treatment, direction)
    lo, hi = bootstrap_ci(control, treatment, direction, seed=seed)
    if lo > noise_floor_pct:
        outcome = "improved"
    elif hi < -noise_floor_pct:
        outcome = "worse"
    else:
        outcome = "no_change"
    return Verdict(
        outcome=outcome,
        effect_pct=round(effect, 2),
        ci_low_pct=round(lo, 2),
        ci_high_pct=round(hi, 2),
        windows_per_arm=min(len(control), len(treatment)),
        fairness_ok=fairness_ok,
        harmed_tenants=harmed_tenants or [],
    )


def loss_pct(control: list[float], treatment: list[float]) -> float:
    base = fmean(control)
    if base == 0:
        return 0.0
    return max(0.0, (base - fmean(treatment)) / abs(base) * 100.0)
