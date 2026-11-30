from statistics import fmean
from typing import Literal

from hyperion.audit import AuditLog
from hyperion.backend import Backend
from hyperion.catalog import Catalog
from hyperion.guard import Watch, baseline_means, check_window, harm_pct
from hyperion.models import KnobValue, Verdict, WindowMetrics, metric_value
from hyperion.state import EpisodeState, Experiment
from hyperion.verdictstats import (
    BASELINE_WINDOWS,
    Calibration,
    Segment,
    add_window,
    guard_verdict,
    judge,
)

INTERLEAVED: tuple[Literal["old", "new"], ...] = ("old", "new", "new", "old")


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

    def current_value(self, knob: str, target: str) -> KnobValue:
        key = (knob, target)
        if key not in self.state.current:
            value = self.backend.read_knob(self.catalog.get(knob), target)
            self.state.record_baseline(knob, target, value)
        return self.state.current[key]

    def _apply(self, values: dict[tuple[str, str], KnobValue]) -> None:
        for (knob, target), value in values.items():
            self.backend.write_knob(self.catalog.get(knob), target, value)

    def _measure(self) -> WindowMetrics:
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
        try:
            return self._run(exp, restart)
        except Exception as exc:
            restored = self._restore_after_failure(exp)
            self.audit.write("experiment_error", experiment=exp.id, error=f"{type(exc).__name__}: {exc}", restored=restored)
            raise RunnerError(f"{exp.id} failed and was rolled back: {type(exc).__name__}: {exc}") from exc

    def _restore_after_failure(self, exp: Experiment) -> bool:
        ok = True
        for cid in exp.change_ids:
            ch = self.state.changes[cid]
            try:
                self.backend.write_knob(self.catalog.get(ch.knob), ch.target, ch.old)
            except Exception:
                ok = False
            self.state.current[(ch.knob, ch.target)] = ch.old
        return ok

    def _run(self, exp: Experiment, restart: bool) -> Verdict:
        old = {(c.knob, c.target): self.current_value(c.knob, c.target) for c in exp.change_set.changes}
        new = {(c.knob, c.target): c.value for c in exp.change_set.changes}
        for (knob, target), value in new.items():
            exp.change_ids.append(self.state.record_change(knob, target, old[(knob, target)], value))
            self.state.current[(knob, target)] = old[(knob, target)]
        arms: tuple[Literal["old", "new"], ...] = ("old", "new") if restart else INTERLEAVED
        windows = self.block_windows * (2 if restart else 1)
        goal = self.state.task.goal
        samples: dict[str, list[WindowMetrics]] = {"old": [], "new": []}
        segments: list[Segment] = []
        means = None
        applied = "old"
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
                harmed = check_window(w, means, self.state.task.guard_max_harm_pct)
                if harmed:
                    self._apply(old)
                    if restart:
                        self.restart_targets(exp)
                    self.audit.write("guard_revert", experiment=exp.id, harmed=harmed, window=w.window)
                    verdict = self._guard_verdict(samples, goal, harmed)
                    self._settle(exp, verdict, samples["old"], [])
                    return verdict
            if arm == "old" and means is None:
                means = baseline_means(samples["old"], self.watches)
        tail: list[WindowMetrics] = samples["old"][-windows:] if arms[-1] == "old" else []
        if applied != "old":
            self._apply(old)
            if restart:
                self.restart_targets(exp)
        verdict = self._verdict(segments, samples, goal, restart)
        self._settle(exp, verdict, samples["old"][:windows], tail)
        return verdict

    def _settle(self, exp: Experiment, verdict: Verdict, reference: list[WindowMetrics], recent: list[WindowMetrics]) -> None:
        goal = self.state.task.goal
        limit = self.state.task.guard_max_harm_pct
        ref = self._series(reference, goal.tenant, goal.metric)
        if not ref:
            return
        base = fmean(ref)
        seen = list(recent)
        extra = 0
        residue = None
        while True:
            vals = self._series(seen[-self.block_windows:], goal.tenant, goal.metric)
            if len(vals) >= self.block_windows:
                residue = round(harm_pct(fmean(vals), base, goal.direction), 2)
                if residue <= limit:
                    verdict.residue_pct = residue
                    verdict.settled = True
                    if extra:
                        self.audit.write("settled", experiment=exp.id, residue_pct=residue, extra_windows=extra)
                    return
            if extra >= self.settle_windows:
                verdict.residue_pct = residue
                verdict.settled = False
                self.audit.write("residue", experiment=exp.id, residue_pct=residue, extra_windows=extra)
                return
            seen.append(self._measure())
            extra += 1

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

    def _guard_verdict(self, samples, goal, harmed: list[str]) -> Verdict:
        return guard_verdict(samples["old"], samples["new"], goal, harmed)
