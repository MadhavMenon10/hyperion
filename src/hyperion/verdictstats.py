"""Verdict statistics: washout, the arm statistic, and the interval, as designed in docs/verdict-stats-design.md.

An experiment is a list of segments, each a run of consecutive windows in one arm ("old" or "new"). The runner
discards SWITCH_GAP windows when an experiment starts and after every setting change (hyperion.skip.start_fresh), so the
segments hold only windows measured wholly under one setting, and none is dropped here (WASHOUT = 0). The gaps sit at
both ends of each switch, so the old/new/new/old design stays balanced for a linear drift. Calibration pieces leave the
same gaps (piece_ratios), so a piece is cut the way a live experiment is measured. Each arm is summarised by one
statistic, chosen from the goal metric and never mixed within a comparison:

- latency percentile goals (p50_us, p99_us, p999_us): the percentile over all requests in the arm's kept windows,
  from the merged per-window histograms, if every kept window has one;
- everything else, and the fallback when a histogram is missing: the mean of the kept windows ("window_mean").

The interval comes from no-change recordings on the same testbed when a calibration exists for the experiment's shape
and the scenario's state (tier 1, a distribution-free rank rule), and from the baseline spread otherwise (tier 0).
Tier 0 is for development only, and the benchmark runner refuses final runs without a calibration.

Constants: T_975_DF11 is the two-sided 97.5% t quantile for the 12 baseline windows (11 df). A calibration with fewer than
MIN_RATIOS ratios is ignored. Final runs need FINAL_RATIOS ratios per state, which is 1/40 = 2.5% per side.
DEFAULT_TESTBED_ID is a placeholder until T7 adds a testbed ID field.
SKIP_WINDOWS is how many windows after a reset are left out of a recording, because Session 4 found a latency spike at windows
17 to 18 after every reset in 6 of 7 recordings.
"""

import json
import logging
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from statistics import fmean, median, stdev
from typing import Any, Literal

from hyperion import latency_hist
from hyperion.models import Goal, Verdict, WindowMetrics, metric_value
from hyperion.skip import FRESH_DISCARD

log = logging.getLogger(__name__)

Statistic = Literal["request_percentile", "window_mean"]

WASHOUT = 0
SWITCH_GAP = FRESH_DISCARD
STALL_DROP = 1
LATENCY_QUANTILES = {"p50_us": 0.5, "p99_us": 0.99, "p999_us": 0.999}

T_975_DF11 = 2.200985
KAPPA_DEFAULT = 1.5
BASELINE_WINDOWS = 12
SKIP_WINDOWS = 20

MIN_RATIOS = 19
FINAL_RATIOS = 39
CALIBRATION_VERSION = 1

STATES = ("healthy", "rare_spike", "bursty")
STALL_FACTOR = 1.9
HEALTHY_MAX_INDEX = 0.02
BURSTY_MIN_INDEX = 0.15

DEFAULT_TESTBED_ID = "madhav-1"

VerdictRule = Literal["interval", "rank"]
RANK_SHIFT_MIN = 0.65
RANK_SHIFT_CONTINUE = 0.2


@dataclass
class Segment:
    arm: Literal["old", "new"]
    windows: list[WindowMetrics]


def add_window(segments: list[Segment], arm: Literal["old", "new"], window: WindowMetrics) -> None:
    """Append a window, extending the last segment when it is in the same arm."""
    if segments and segments[-1].arm == arm:
        segments[-1].windows.append(window)
    else:
        segments.append(Segment(arm, [window]))


def shape_key(design: str, segments: Sequence[Segment]) -> str:
    """Calibration key: the design and the length of its first segment, for example interleaved_b3 or before_after_w6."""
    return f"{design}_{'b' if design == 'interleaved' else 'w'}{len(segments[0].windows)}"


def kept(segments: Sequence[Segment], washout: int = WASHOUT) -> dict[str, list[WindowMetrics]]:
    out: dict[str, list[WindowMetrics]] = {"old": [], "new": []}
    for seg in segments:
        out[seg.arm].extend(seg.windows[washout:])
    return out


def choose_statistic(arms: dict[str, list[WindowMetrics]], goal: Goal) -> Statistic:
    if goal.metric not in LATENCY_QUANTILES:
        return "window_mean"
    every = [w for windows in arms.values() for w in windows]
    if every and all(w.latency_hist is not None and latency_hist.total(w.latency_hist) > 0 for w in every):
        return "request_percentile"
    return "window_mean"


def arm_value(windows: Sequence[WindowMetrics], goal: Goal, statistic: Statistic) -> float | None:
    if statistic == "request_percentile":
        merged = latency_hist.merge(w.latency_hist for w in windows if w.latency_hist is not None)
        return latency_hist.percentile(merged, LATENCY_QUANTILES[goal.metric])
    values = [metric_value(w, goal.tenant, goal.metric) for w in windows]
    present = [v for v in values if v is not None]
    return fmean(present) if present else None


def relative_effect(old: float, new: float, direction: str) -> float:
    """Percent improvement of new over old: positive is better for both directions."""
    if old == 0:
        return 0.0
    change = (new - old) / abs(old) * 100.0
    return -change if direction == "minimize" else change


def baseline_spread_pct(baseline: Sequence[WindowMetrics], goal: Goal) -> float | None:
    """SD of the baseline windows' own values of the goal metric, as a percent of their mean. The SD, not an
    outlier-resistant spread, so a spike in the baseline makes the rule more cautious."""
    values = [metric_value(w, goal.tenant, goal.metric) for w in baseline]
    present = [v for v in values if v is not None]
    if len(present) < 2:
        return None
    mean = fmean(present)
    return None if mean == 0 else stdev(present) / abs(mean) * 100.0


def rank_interval(effect: float, spread: float, ratios: Sequence[float]) -> tuple[float, float]:
    """With m no-change ratios r = contrast / spread, a new effect is above all of them (improved) with probability
    1/(m + 1) under no change, so the interval is effect minus the largest and smallest ratio times the spread."""
    return effect - max(ratios) * spread, effect - min(ratios) * spread


def default_interval(effect: float, spread: float) -> tuple[float, float]:
    half = T_975_DF11 * KAPPA_DEFAULT * spread
    return effect - half, effect + half


def judge(
    segments: Sequence[Segment],
    goal: Goal,
    floor_pct: float,
    baseline: Sequence[WindowMetrics],
    fairness_ok: bool = True,
    harmed_tenants: list[str] | None = None,
    design: Literal["interleaved", "before_after"] = "interleaved",
    calibration: "Calibration | None" = None,
    scenario_id: str | None = None,
    washout: int = WASHOUT,
) -> Verdict:
    arms = kept(segments, washout)
    if len(arms["old"]) < 2 or len(arms["new"]) < 2:
        raise ValueError("need at least two kept windows per arm")
    statistic = choose_statistic(arms, goal)
    old, new = arm_value(arms["old"], goal, statistic), arm_value(arms["new"], goal, statistic)
    if old is None or new is None:
        raise ValueError(f"no {goal.tenant}.{goal.metric} values in the kept windows")
    effect = relative_effect(old, new, goal.direction)
    spread = baseline_spread_pct(baseline, goal)
    ratios = None
    if calibration is not None and spread is not None and scenario_id is not None:
        ratios = calibration.ratios(shape_key(design, segments), statistic, scenario_id)
    if spread is None:
        low = high = effect
        kind: Literal["testbed", "default"] = "default"
    elif ratios:
        low, high = rank_interval(effect, spread, ratios)
        kind = "testbed"
    else:
        low, high = default_interval(effect, spread)
        kind = "default"
    if low > floor_pct:
        outcome: Literal["improved", "no_change", "worse"] = "improved"
    elif high < -floor_pct:
        outcome = "worse"
    else:
        outcome = "no_change"
    return Verdict(
        outcome=outcome,
        effect_pct=round(effect, 2),
        ci_low_pct=round(low, 2),
        ci_high_pct=round(high, 2),
        windows_per_arm=min(len(arms["old"]), len(arms["new"])),
        fairness_ok=fairness_ok,
        harmed_tenants=harmed_tenants or [],
        design=design,
        statistic=statistic,
        calibration=kind,
    )


def rank_shift(old: Sequence[float], new: Sequence[float], direction: str) -> float:
    """Mean over all (old, new) window pairs of +1 when the new window is better, -1 when it is worse and 0 on a tie.
    +1 means every new window beats every old one. One stalled window moves it by at most 2 / (windows in its arm)."""
    if not old or not new:
        raise ValueError("rank_shift needs at least one window in each arm")
    sign = 1 if direction == "maximize" else -1
    total = sum((n > o) - (n < o) for o in old for n in new)
    return sign * total / (len(old) * len(new))


def _goal_values(windows: Sequence[WindowMetrics], goal: Goal) -> list[float]:
    return [v for w in windows if (v := metric_value(w, goal.tenant, goal.metric)) is not None]


def _effect_and_shift(segments: Sequence[Segment], goal: Goal) -> tuple[float, float, Statistic, dict[str, list[WindowMetrics]]]:
    arms = kept(segments)
    values = {arm: _goal_values(windows, goal) for arm, windows in arms.items()}
    if len(values["old"]) < 2 or len(values["new"]) < 2:
        raise ValueError(f"need at least two windows with {goal.tenant}.{goal.metric} per arm")
    statistic = choose_statistic(arms, goal)
    old, new = arm_value(arms["old"], goal, statistic), arm_value(arms["new"], goal, statistic)
    if old is None or new is None:
        raise ValueError(f"no {goal.tenant}.{goal.metric} values in the kept windows")
    return relative_effect(old, new, goal.direction), rank_shift(values["old"], values["new"], goal.direction), statistic, arms


def worth_mirrored_round(segments: Sequence[Segment], goal: Goal, floor_pct: float) -> bool:
    """After the first old/new/new/old round of the rank rule: False when the round already shows no change, so the
    mirrored round is not run. It can only stop early for no_change, never for improved or worse."""
    effect, shift, _, _ = _effect_and_shift(segments, goal)
    return abs(effect) > floor_pct and effect * shift > 0 and abs(shift) >= RANK_SHIFT_CONTINUE


def leave_one_out_range(segments: Sequence[Segment], goal: Goal, statistic: Statistic) -> tuple[float, float]:
    """Smallest and largest effect when any one segment is left out: how much a single block carries the result.
    It is a sensitivity range, not a confidence interval."""
    effects = []
    for skip in range(len(segments)):
        arms = kept([s for i, s in enumerate(segments) if i != skip])
        if arms["old"] and arms["new"]:
            old, new = arm_value(arms["old"], goal, statistic), arm_value(arms["new"], goal, statistic)
            if old is not None and new is not None:
                effects.append(relative_effect(old, new, goal.direction))
    return min(effects), max(effects)


def judge_rank(
    segments: Sequence[Segment],
    goal: Goal,
    floor_pct: float,
    mirrored: bool,
    fairness_ok: bool = True,
    harmed_tenants: list[str] | None = None,
) -> Verdict:
    """The rank rule (docs/verdict-rank-rule.md): improved or worse needs both rounds, an effect beyond the floor, and
    a rank shift of at least RANK_SHIFT_MIN in the same direction. It uses only the experiment's own windows, so a fault
    that stalls the baseline does not widen it. For this rule the ci fields hold leave_one_out_range."""
    effect, shift, statistic, arms = _effect_and_shift(segments, goal)
    outcome: Literal["improved", "no_change", "worse"] = "no_change"
    if mirrored and abs(effect) > floor_pct and effect * shift > 0 and abs(shift) >= RANK_SHIFT_MIN:
        outcome = "improved" if effect > 0 else "worse"
    low, high = leave_one_out_range(segments, goal, statistic)
    return Verdict(
        outcome=outcome,
        effect_pct=round(effect, 2),
        ci_low_pct=round(low, 2),
        ci_high_pct=round(high, 2),
        windows_per_arm=min(len(arms["old"]), len(arms["new"])),
        fairness_ok=fairness_ok,
        harmed_tenants=harmed_tenants or [],
        design="interleaved",
        statistic=statistic,
        calibration="default",
        rule="rank",
        rank_shift=round(shift, 3),
    )


def describe(
    control: Sequence[WindowMetrics],
    treatment: Sequence[WindowMetrics],
    goal: Goal,
    design: Literal["interleaved", "before_after", "guard_stopped"],
    drop_first_of_treatment: int = 0,
) -> Verdict:
    """An effect with no inference: the outcome is no_change and both interval ends equal the effect. Used for the
    end-of-episode comparison, whose gap is the whole episode and cannot be calibrated, and for guard stops."""
    arms = {"old": list(control), "new": list(treatment)[drop_first_of_treatment:]}
    statistic = choose_statistic(arms, goal)
    old, new = arm_value(arms["old"], goal, statistic), arm_value(arms["new"], goal, statistic)
    effect = 0.0 if old is None or new is None else relative_effect(old, new, goal.direction)
    return Verdict(
        outcome="no_change",
        effect_pct=round(effect, 2),
        ci_low_pct=round(effect, 2),
        ci_high_pct=round(effect, 2),
        windows_per_arm=min(len(arms["old"]), len(arms["new"])),
        fairness_ok=True,
        design=design,
        statistic=statistic,
        calibration="default",
    )


def guard_verdict(control: Sequence[WindowMetrics], treatment: Sequence[WindowMetrics], goal: Goal, harmed: list[str]) -> Verdict:
    """A guard stop is the guard's own rule firing, not an inference, so it carries only the observed effect."""
    values = [metric_value(w, goal.tenant, goal.metric) for w in treatment]
    base = [metric_value(w, goal.tenant, goal.metric) for w in control]
    present_new = [v for v in values if v is not None]
    present_old = [v for v in base if v is not None]
    effect = relative_effect(fmean(present_old), fmean(present_new), goal.direction) if present_old and present_new else 0.0
    return Verdict(
        outcome="worse",
        effect_pct=round(effect, 2),
        ci_low_pct=round(effect, 2),
        ci_high_pct=round(effect, 2),
        windows_per_arm=len(present_new),
        fairness_ok=False,
        harmed_tenants=harmed,
        design="guard_stopped",
        statistic="window_mean",
        calibration="default",
    )


class Calibration:
    """Per-testbed rank-rule calibration: ratios of no-change contrast to baseline spread, per design shape and state,
    and the state each scenario belongs to. See docs/verdict-stats-design.md section 7."""

    def __init__(self, data: dict[str, Any], source: str = ""):
        self.data = data
        self.source = source

    @classmethod
    def load(cls, path: Path) -> "Calibration":
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("version") != CALIBRATION_VERSION:
            raise ValueError(f"{path}: unsupported calibration version {data.get('version')!r}")
        return cls(data, str(path))

    def save(self, path: Path) -> None:
        path.write_text(json.dumps(self.data, indent=1, sort_keys=True), encoding="utf-8")

    @property
    def testbed_id(self) -> str:
        return str(self.data.get("testbed_id", ""))

    def state_of(self, scenario_id: str | None) -> str | None:
        if scenario_id is None:
            return None
        return self.data.get("scenario_states", {}).get(scenario_id)

    def entry(self, shape: str, statistic: str) -> dict[str, Any] | None:
        found = self.data.get("shapes", {}).get(shape)
        if found is None:
            return None
        if found.get("washout") != WASHOUT or found.get("gap", 0) != SWITCH_GAP or found.get("statistic") != statistic:
            log.warning(
                "calibration %s for %s does not match washout %s, gap %s and statistic %s; using the default rule",
                self.source, shape, WASHOUT, SWITCH_GAP, statistic,
            )
            return None
        return found

    def ratios(self, shape: str, statistic: str, scenario_id: str | None) -> list[float] | None:
        state = self.state_of(scenario_id)
        found = self.entry(shape, statistic)
        if state is None or found is None:
            return None
        ratios = found.get("states", {}).get(state, {}).get("ratios")
        return list(ratios) if ratios and len(ratios) >= MIN_RATIOS else None


def piece_ratios(
    windows: Sequence[WindowMetrics],
    goal: Goal,
    layout: Sequence[tuple[Literal["old", "new"], int]],
    statistic: Statistic,
    baseline_windows: int = BASELINE_WINDOWS,
    stride_divisor: int = 1,
    gap: int = SWITCH_GAP,
) -> list[float]:
    """Pseudo A/A pieces cut from one no-change stretch. A piece is built like a live experiment: its own
    baseline_windows preceding windows are the baseline, and the next T windows are labelled by the design's layout
    (the labels are arbitrary because nothing changed), leaving `gap` windows out before the first segment and between
    segments, as the runner discards them (T = span(layout, gap)). Pieces advance by T // stride_divisor (T by default,
    so a piece's baseline overlaps the previous piece's design windows; 3 gives the stride T/3 that section 14.6 allows
    when a stretch is too short, and neighbouring pieces then share more windows)."""
    length = span(layout, gap)
    if stride_divisor < 1 or stride_divisor > length:
        raise ValueError(f"stride_divisor {stride_divisor} must be between 1 and the design length {length}")
    stride = length // stride_divisor
    ratios: list[float] = []
    for run in contiguous_runs(windows):
        start = 0
        while start + baseline_windows + length <= len(run):
            base = run[start : start + baseline_windows]
            experiment = run[start + baseline_windows : start + baseline_windows + length]
            segments = split_layout(experiment, layout, gap)
            arms = kept(segments)
            old, new = arm_value(arms["old"], goal, statistic), arm_value(arms["new"], goal, statistic)
            spread = baseline_spread_pct(base, goal)
            if old is not None and new is not None and spread:
                ratios.append(relative_effect(old, new, goal.direction) / spread)
            start += stride
    return ratios


def span(layout: Sequence[tuple[Literal["old", "new"], int]], gap: int = SWITCH_GAP) -> int:
    """Windows a live experiment of this layout reads after its baseline: the gap at the start, every segment, and the gap
    after each switch."""
    return gap * len(layout) + sum(n for _, n in layout)


def overlap_gap(
    layout: Sequence[tuple[Literal["old", "new"], int]], stride_divisor: int = 1, baseline_windows: int = BASELINE_WINDOWS, gap: int = SWITCH_GAP
) -> int:
    """How many neighbouring pieces on each side share windows with a piece cut by piece_ratios."""
    length = span(layout, gap)
    stride = length // stride_divisor
    return -(-(baseline_windows + length) // stride) - 1


def split_layout(windows: Sequence[WindowMetrics], layout: Sequence[tuple[Literal["old", "new"], int]], gap: int = 0) -> list[Segment]:
    """Cut consecutive windows into segments by a design layout of (arm, length) pairs, skipping `gap` windows before
    each segment (0 for windows that are already the measured ones)."""
    segments: list[Segment] = []
    cursor = 0
    for arm, n in layout:
        cursor += gap
        segments.append(Segment(arm, list(windows[cursor : cursor + n])))
        cursor += n
    return segments


def contiguous_runs(windows: Sequence[WindowMetrics]) -> list[list[WindowMetrics]]:
    """Split a window list wherever the window numbers are not consecutive (a reset restarts the numbering, and
    dropped windows leave a gap), so that no piece spans a gap."""
    runs: list[list[WindowMetrics]] = []
    for w in windows:
        if runs and w.window == runs[-1][-1].window + 1:
            runs[-1].append(w)
        else:
            runs.append([w])
    return runs


def load_recording(path: Path, skip_windows: int = SKIP_WINDOWS) -> list[WindowMetrics]:
    """Windows of a no-change stretch, from either format, minus the first skip_windows windows after a reset.

    Plain metrics.jsonl: one WindowMetrics per line. RecordingBackend .jsonl, as written by `hyperion
    record-calibration`: lines with op "window" (window data in "data"), plus read and write lines, which are ignored.
    If a summary .json sits next to a recording, only its idle_windows range is used, so the A/A pieces, whose same-value
    writes could add a transient, stay out of the calibration. Windows numbered skip_windows or below are dropped, by
    number, so a recorder that already skipped them loses nothing more and every reset in a plain file is handled.
    """
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    if rows and "op" in rows[0]:
        windows = [WindowMetrics.model_validate(r["data"]) for r in rows if r.get("op") == "window"]
        summary = path.with_suffix(".json")
        if summary.exists():
            idle = json.loads(summary.read_text(encoding="utf-8")).get("idle_windows") or {}
            if idle.get("first") is not None and idle.get("last") is not None:
                windows = [w for w in windows if idle["first"] <= w.window <= idle["last"]]
    else:
        windows = [WindowMetrics.model_validate(r) for r in rows]
    return [w for w in windows if w.window > skip_windows]


LAYOUTS: dict[str, Any] = {
    "interleaved": lambda n: [("old", n), ("new", 2 * n), ("old", n)],
    "before_after": lambda n: [("old", n), ("new", n)],
}


def layout_for(shape: str) -> list[tuple[Literal["old", "new"], int]]:
    design, _, size = shape.rpartition("_")
    return LAYOUTS[design](int(size[1:]))


def stretch_statistic(windows: Sequence[WindowMetrics], goal: Goal) -> Statistic:
    return choose_statistic({"all": list(windows)}, goal)


def build_calibration(
    testbed_id: str,
    goal: Goal,
    stretches: dict[str, Sequence[WindowMetrics]],
    shapes: Sequence[str],
    scenario_states: dict[str, str] | None = None,
    created: str = "",
    skip_windows: int = SKIP_WINDOWS,
    stride_divisor: int = 1,
) -> Calibration:
    """Build the calibration from no-change stretches, one per state. Every state in one shape must use the same statistic."""
    out: dict[str, Any] = {}
    for shape in shapes:
        states: dict[str, Any] = {}
        statistics = set()
        for state, windows in stretches.items():
            statistic = stretch_statistic(windows, goal)
            statistics.add(statistic)
            ratios = piece_ratios(windows, goal, layout_for(shape), statistic, stride_divisor=stride_divisor)
            states[state] = {"ratios": [round(r, 4) for r in ratios], "pieces": len(ratios), "windows": len(windows)}
        if len(statistics) != 1:
            raise ValueError("the stretches do not all have histograms; every state must use the same statistic")
        out[shape] = {
            "washout": WASHOUT,
            "gap": SWITCH_GAP,
            "statistic": statistics.pop(),
            "baseline_windows": BASELINE_WINDOWS,
            "stride_divisor": stride_divisor,
            "states": states,
        }
    data = {
        "version": CALIBRATION_VERSION,
        "testbed_id": testbed_id,
        "created": created,
        "skip_windows": skip_windows,
        "goal": {"tenant": goal.tenant, "metric": goal.metric, "direction": goal.direction},
        "shapes": out,
        "scenario_states": dict(scenario_states or {}),
    }
    return Calibration(data)


def stall_index(runs: Iterable[Sequence[float]]) -> float:
    """The pre-registered state-assignment index: over a scenario's qualification runs (the faulted ones, one list of
    goal-metric window values per run), the share of windows above STALL_FACTOR times that run's median. The first
    window of each run is dropped."""
    over = total = 0
    for run in runs:
        values = list(run)[STALL_DROP:]
        if not values:
            continue
        cut = STALL_FACTOR * median(values)
        over += sum(1 for v in values if v > cut)
        total += len(values)
    if total == 0:
        raise ValueError("no windows to compute a stall index from")
    return over / total


def assign_state(index: float) -> str:
    if index < HEALTHY_MAX_INDEX:
        return "healthy"
    return "bursty" if index >= BURSTY_MIN_INDEX else "rare_spike"


def experiment_shapes(block_windows: int) -> list[str]:
    """Every experiment shape a scenario can use: the interleaved design, and the restart-only before/after design (its
    arms are 2 x block_windows long), which any scenario with a restart-only fix can need."""
    return [f"interleaved_b{block_windows}", f"before_after_w{2 * block_windows}"]


def final_problems(calibration: "Calibration | None", scenarios: Iterable[tuple[str, Goal]], shapes: Sequence[str], testbed_id: str) -> list[str]:
    """Reasons a final run must be refused: no calibration for this testbed, a scenario with no state, or too few
    ratios (FINAL_RATIOS) for the scenario's state in any of the experiment shapes."""
    if calibration is None:
        return ["no calibration file: final runs need one for this testbed (build it with `hyperion calibrate`)"]
    problems = []
    if calibration.testbed_id != testbed_id:
        problems.append(f"calibration is for testbed {calibration.testbed_id!r}, this run is on {testbed_id!r}")
    for scenario_id, goal in scenarios:
        state = calibration.state_of(scenario_id)
        if state is None:
            problems.append(f"{scenario_id}: no state assigned in the calibration")
            continue
        statistic = "request_percentile" if goal.metric in LATENCY_QUANTILES else "window_mean"
        for shape in shapes:
            found = calibration.entry(shape, statistic)
            ratios = None if found is None else found.get("states", {}).get(state, {}).get("ratios")
            if not ratios or len(ratios) < FINAL_RATIOS:
                have = 0 if not ratios else len(ratios)
                problems.append(f"{scenario_id}: state {state}, shape {shape}, statistic {statistic} has {have} ratios, final runs need {FINAL_RATIOS}")
    return problems

