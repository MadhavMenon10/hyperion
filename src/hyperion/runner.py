from collections.abc import Callable
from dataclasses import dataclass
from statistics import fmean
from typing import Literal, TypeVar

from hyperion.audit import AuditLog
from hyperion.backend import Backend
from hyperion.catalog import Catalog, apply_order
from hyperion.guard import (
    WINDOWS_IN_A_ROW,
    Watch,
    baseline_means,
    check_window,
    harm_pct,
    miss_floor,
)
from hyperion.models import (
    Goal,
    KnobValue,
    ScreenDesign,
    ScreenResult,
    ScreenRun,
    Verdict,
    WindowMetrics,
    metric_value,
)
from hyperion.screening import analyse
from hyperion.skip import start_fresh
from hyperion.state import EpisodeState, Experiment, Screen
from hyperion.verdictstats import (
    BASELINE_WINDOWS,
    Calibration,
    Segment,
    VerdictRule,
    add_window,
    guard_verdict,
    judge,
    judge_rank,
    worth_mirrored_round,
)

T = TypeVar("T")
INTERLEAVED: tuple[Literal["old", "new"], ...] = ("old", "new", "new", "old")
MIRRORED: tuple[Literal["old", "new"], ...] = ("new", "old", "old", "new")
SCREEN_RUN_WINDOWS = 3
SCREEN_BASELINE_WINDOWS = 3


def experiment_windows(block_windows: int) -> int:
    return len(INTERLEAVED) * block_windows


def screen_windows(runs: int, block_windows: int) -> int:
    return SCREEN_BASELINE_WINDOWS + runs * SCREEN_RUN_WINDOWS + block_windows


def screen_cost(runs: int, block_windows: int) -> int:
    return -(-screen_windows(runs, block_windows) // experiment_windows(block_windows))


@dataclass
class ScreenOutcome:
    status: str
    result: ScreenResult
    windows_used: int
    guard_trips: int
    residue_pct: float | None
    settled: bool | None


class RunnerError(Exception):
    pass


class ExperimentRunner:
    def __init__(
        self,
        backend: Backend,
        catalog: Catalog,
        state: EpisodeState,
        audit: AuditLog,
        history: list[WindowMetrics],
        watches: list[Watch],
        block_windows: int = 3,
        settle_windows: int = 12,
        baseline: list[WindowMetrics] | None = None,
        calibration: Calibration | None = None,
        scenario_id: str | None = None,
        verdict_rule: VerdictRule = "interval",
    ):
        self.backend = backend
        self.catalog = catalog
        self.state = state
        self.audit = audit
        self.history = history
        self.watches = watches
        self.block_windows = block_windows
        self.settle_windows = settle_windows
        self.baseline = baseline
        self.calibration = calibration
        self.scenario_id = scenario_id
        self.verdict_rule = verdict_rule
        self.restart_measuring = False
        self.dropped = 0
        self.discarded = 0

    def current_value(self, knob: str, target: str) -> KnobValue:
        key = (knob, target)
        if key not in self.state.current:
            value = self.backend.read_knob(self.catalog.get(knob), target)
            self.state.record_baseline(knob, target, value)
        return self.state.current[key]

    def _apply(self, values: dict[tuple[str, str], KnobValue]) -> None:
        for (knob, target), value in apply_order(values):
            self.backend.write_knob(self.catalog.get(knob), target, value)
        if values:
            self.restart_measuring = True

    def _begin(self) -> None:
        self.restart_measuring = True
        self.dropped = 0
        self.discarded = 0

    def _fresh_windows(self, owner: str) -> None:
        self.audit.write("fresh_windows", owner=owner, dropped=self.dropped, discarded=self.discarded)

    def _measure(self) -> WindowMetrics:
        if self.restart_measuring:
            self.restart_measuring = False
            dropped, discarded = start_fresh(self.backend)
            self.dropped += dropped
            self.discarded += discarded
        w = self.backend.measure_window()
        self.history.append(w)
        return w

    def restart_targets(self, exp: Experiment) -> None:
        kinds = {}
        for ch in exp.change_set.changes:
            spec = self.catalog.get(ch.knob)
            if spec.restart != "none":
                kinds[ch.target] = spec.restart
        for target, kind in sorted(kinds.items()):
            self.backend.restart(target, kind)

    def run(self, exp: Experiment, restart: bool = False) -> Verdict:
        return self._guarded("experiment_error", {"experiment": exp.id}, exp.id, lambda: self._restore_after_failure(exp), lambda: self._run(exp, restart))

    def _guarded(self, event: str, fields: dict[str, str], owner: str, restore: Callable[[], bool], body: Callable[[], T]) -> T:
        try:
            return body()
        except Exception as exc:
            restored = restore()
            self.audit.write(event, error=f"{type(exc).__name__}: {exc}", restored=restored, **fields)
            outcome = "and was rolled back" if restored else "and the rollback also failed, so some settings may not be back to their old values; read_config before relying on them"
            raise RunnerError(f"{owner} failed {outcome}: {type(exc).__name__}: {exc}") from exc

    def _write_back(self, values: dict[tuple[str, str], KnobValue]) -> bool:
        ok = True
        for (knob, target), value in apply_order(values):
            try:
                self.backend.write_knob(self.catalog.get(knob), target, value)
            except Exception:
                ok = False
        return ok

    def _restore_after_failure(self, exp: Experiment) -> bool:
        values = {}
        for cid in exp.change_ids:
            ch = self.state.changes[cid]
            values[(ch.knob, ch.target)] = ch.old
            self.state.current[(ch.knob, ch.target)] = ch.old
        return self._write_back(values)

    def _run(self, exp: Experiment, restart: bool) -> Verdict:
        self._begin()
        old = {(c.knob, c.target): self.current_value(c.knob, c.target) for c in exp.change_set.changes}
        new = {(c.knob, c.target): c.value for c in exp.change_set.changes}
        for (knob, target), value in new.items():
            exp.change_ids.append(self.state.record_change(knob, target, old[(knob, target)], value))
            self.state.current[(knob, target)] = old[(knob, target)]
        rank = self.verdict_rule == "rank" and not restart
        rounds: list[tuple[Literal["old", "new"], ...]] = [("old", "new")] if restart else [INTERLEAVED, MIRRORED] if rank else [INTERLEAVED]
        windows = self.block_windows * (2 if restart else 1)
        goal = self.state.task.goal
        samples: dict[str, list[WindowMetrics]] = {"old": [], "new": []}
        segments: list[Segment] = []
        means = None
        applied = "old"
        done = 0
        streak: dict[Watch, tuple[int, int]] = {}
        for arms in rounds:
            if done and not worth_mirrored_round(segments, goal, self.state.task.noise_floor_pct):
                self.audit.write("stopped_after_first_round", experiment=exp.id)
                break
            for arm in arms:
                if arm != applied:
                    self._apply(new if arm == "new" else old)
                    if restart:
                        self.restart_targets(exp)
                    applied = arm
                for _ in range(windows):
                    w = self._measure()
                    samples[arm].append(w)
                    add_window(segments, arm, w)
                    if arm == "old" or means is None:
                        continue
                    harmed = check_window(w, means, self.state.task.guard_max_harm_pct, streak, WINDOWS_IN_A_ROW, miss_floor(samples["old"]))
                    if harmed:
                        self._apply(old)
                        if restart:
                            self.restart_targets(exp)
                        self.audit.write("guard_revert", experiment=exp.id, harmed=harmed, window=w.window)
                        verdict = self._guard_verdict(samples, goal, harmed)
                        self._settle(exp, verdict, samples["old"], [])
                        self._fresh_windows(exp.id)
                        return verdict
                if arm == "old" and means is None:
                    means = baseline_means(samples["old"], self.watches)
            done += 1
        tail: list[WindowMetrics] = samples["old"][-windows:] if applied == "old" else []
        if applied != "old":
            self._apply(old)
            if restart:
                self.restart_targets(exp)
        verdict = self._rank_verdict(segments, samples, goal, done == len(rounds)) if rank else self._verdict(segments, samples, goal, restart)
        self._settle(exp, verdict, samples["old"][:windows], tail)
        self._fresh_windows(exp.id)
        return verdict

    def _settle(self, exp: Experiment, verdict: Verdict, reference: list[WindowMetrics], recent: list[WindowMetrics]) -> None:
        outcome = self._settle_to(exp.id, reference, recent)
        if outcome is not None:
            verdict.residue_pct, verdict.settled = outcome

    def _settle_to(self, owner: str, reference: list[WindowMetrics], recent: list[WindowMetrics]) -> tuple[float | None, bool] | None:
        goal = self.state.task.goal
        limit = self.state.task.guard_max_harm_pct
        ref = self._series(reference, goal.tenant, goal.metric)
        if not ref:
            return None
        base = fmean(ref)
        seen = list(recent)
        extra = 0
        residue = None
        while True:
            vals = self._series(seen[-self.block_windows:], goal.tenant, goal.metric)
            if len(vals) >= self.block_windows:
                residue = round(harm_pct(fmean(vals), base, goal.direction), 2)
                if residue <= limit:
                    if extra:
                        self.audit.write("settled", experiment=owner, residue_pct=residue, extra_windows=extra)
                    return residue, True
            if extra >= self.settle_windows:
                self.audit.write("residue", experiment=owner, residue_pct=residue, extra_windows=extra)
                return residue, False
            seen.append(self._measure())
            extra += 1

    def run_screen(self, screen: Screen, design: ScreenDesign) -> ScreenOutcome:
        old = {(c.knob, c.target): self.current_value(c.knob, c.target) for c in screen.candidates}
        return self._guarded("screen_error", {"screen": screen.id}, screen.id, lambda: self._write_back(old), lambda: self._run_screen(screen, design, old))

    def _run_screen(self, screen: Screen, design: ScreenDesign, old: dict[tuple[str, str], KnobValue]) -> ScreenOutcome:
        self._begin()
        keys = list(old)
        new = {(c.knob, c.target): c.value for c in screen.candidates}
        limit = self.state.task.guard_max_harm_pct
        baseline = [self._measure() for _ in range(SCREEN_BASELINE_WINDOWS)]
        means = baseline_means(baseline, self.watches)
        history_start = len(self.history) - len(baseline)
        runs: list[ScreenRun] = []
        applied = dict(old)
        trips = 0
        status = "measured"
        for index, row in enumerate(design.rows):
            wanted = {key: (new[key] if flag else old[key]) for key, flag in zip(keys, row, strict=True)}
            changed = {key: value for key, value in wanted.items() if applied[key] != value}
            self._apply(changed)
            applied.update(changed)
            streak: dict[Watch, tuple[int, int]] = {}
            measured: list[WindowMetrics] = []
            censored = False
            for _ in range(SCREEN_RUN_WINDOWS):
                w = self._measure()
                measured.append(w)
                harmed = check_window(w, means, limit, streak, WINDOWS_IN_A_ROW, miss_floor(baseline))
                if harmed:
                    censored = True
                    trips += 1
                    back = {key: value for key, value in old.items() if applied[key] != value}
                    self._apply(back)
                    applied.update(back)
                    self.audit.write("guard_revert", screen=screen.id, run=index, harmed=harmed, window=w.window)
                    break
            runs.append(ScreenRun(row=row, windows=measured, censored=censored))
            self.audit.write("screen_run", screen=screen.id, run=index, row=row, windows=[w.window for w in measured], censored=censored)
            if trips * 2 > len(design.rows):
                status = "stopped_by_guard"
                break
        back = {key: value for key, value in old.items() if applied[key] != value}
        self._apply(back)
        goal = self.state.task.goal
        result = analyse(baseline, runs, goal, self.watches, self.state.task.fairness_max_loss_pct)
        settled = self._settle_to(screen.id, baseline, [])
        self._fresh_windows(screen.id)
        return ScreenOutcome(
            status=status,
            result=result,
            windows_used=len(self.history) - history_start,
            guard_trips=trips,
            residue_pct=settled[0] if settled else None,
            settled=settled[1] if settled else None,
        )

    def _series(self, windows: list[WindowMetrics], tenant: str, metric: str) -> list[float]:
        values = [metric_value(w, tenant, metric) for w in windows]
        return [v for v in values if v is not None]

    def _fairness(self, samples: dict[str, list[WindowMetrics]]) -> tuple[bool, list[str]]:
        goal = self.state.task.goal
        losers = []
        for w in self.watches:
            if (w.tenant, w.metric) == (goal.tenant, goal.metric):
                continue
            before = self._series(samples["old"], w.tenant, w.metric)
            after = self._series(samples["new"], w.tenant, w.metric)
            if before and after and harm_pct(fmean(after), fmean(before), w.direction) > self.state.task.fairness_max_loss_pct:
                losers.append(f"{w.tenant}.{w.metric}")
        return not losers, losers

    def _verdict(self, segments: list[Segment], samples, goal, restart: bool) -> Verdict:
        fair, losers = self._fairness(samples)
        baseline = self.baseline if self.baseline is not None else self.history[:BASELINE_WINDOWS]
        return judge(
            segments,
            goal,
            self.state.task.noise_floor_pct,
            baseline,
            fair,
            losers,
            design="before_after" if restart else "interleaved",
            calibration=self.calibration,
            scenario_id=self.scenario_id,
        )

    def _rank_verdict(self, segments: list[Segment], samples: dict[str, list[WindowMetrics]], goal: Goal, mirrored: bool) -> Verdict:
        fair, losers = self._fairness(samples)
        return judge_rank(segments, goal, self.state.task.noise_floor_pct, mirrored, fair, losers)

    def _guard_verdict(self, samples, goal, harmed: list[str]) -> Verdict:
        return guard_verdict(samples["old"], samples["new"], goal, harmed)
