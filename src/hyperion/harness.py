import json
from dataclasses import dataclass, field
from pathlib import Path
from statistics import fmean
from typing import Any, Literal

from hyperion import healthy
from hyperion.audit import AuditLog
from hyperion.backend import Backend
from hyperion.budget import Governor, Limits
from hyperion.catalog import Catalog, apply_order
from hyperion.guard import baseline_means, harm_pct, watches_for
from hyperion.llm import LlmError
from hyperion.models import Task, Verdict, WindowMetrics, metric_value
from hyperion.runner import INTERLEAVED, MIRRORED, ExperimentRunner
from hyperion.skip import DEFAULT_SKIP_WINDOWS, skip_post_reset, start_fresh
from hyperion.state import EpisodeState, Experiment
from hyperion.testbeds import resolve_task, testbed_id_of
from hyperion.verdictstats import (
    Calibration,
    Segment,
    VerdictRule,
    add_window,
    describe,
    judge,
    judge_rank,
)

SUMMARY_METRICS = (
    "p50_us",
    "p99_us",
    "p999_us",
    "rps",
    "throughput",
    "steal_pct",
    "cpu_pct",
    "runq",
    "ipc",
    "net_gbps",
    "vnet_mbps",
    "batch_ops_s",
    "wr_mbps",
    "wr_p50_us",
    "wr_p99_us",
    "wr_p999_us",
)


@dataclass
class EpisodeConfig:
    baseline_windows: int = 12
    skip_windows: int = DEFAULT_SKIP_WINDOWS
    skip_source: str = "default"
    block_windows: int = 3
    stable_windows: int = 20
    settle_windows: int = 12
    max_tokens: int = 16000
    max_nudges: int = 2
    restore_on_exit: bool = True
    screening: bool = True
    screen_seed: int = 0
    final: bool = False
    limits: Limits = field(default_factory=Limits)
    calibration: Calibration | None = None
    verdict_rule: VerdictRule = "interval"


class HeldOutRefused(ValueError):
    pass


def heldout_refusal(scenario_id: str, split: str, final: bool) -> str | None:
    if split == "heldout" and not final:
        return f"refusing to run held-out scenario {scenario_id} without --final: held-out scenarios are off limits until the Gate 2 freeze"
    return None


def refuse_heldout(task: Task, backend: Backend, config: EpisodeConfig) -> None:
    message = heldout_refusal(task.scenario_id, task.split, config.final)
    if message:
        raise HeldOutRefused(message)
    if hasattr(backend, "scenario_id") and backend.scenario_id is None:
        raise HeldOutRefused(
            "refusing to replay a recording whose scenario can't be determined: it has no scenario_id in its meta line and no audit.jsonl beside it. "
            "Declare the scenario it belongs to with --recording-scenario <ID>"
        )
    recorded = getattr(backend, "scenario_id", None)
    if recorded is not None and recorded != task.scenario_id:
        raise HeldOutRefused(f"refusing to replay a recording of scenario {recorded} as scenario {task.scenario_id}: an LLM tuner must replay the scenario the recording belongs to")


class CommitRefused(Exception):
    pass


class Harness:
    tuner_name = "harness"
    uses_llm = False

    def __init__(
        self,
        task: Task,
        backend: Backend,
        catalog: Catalog,
        config: EpisodeConfig | None = None,
        out_dir: Path | None = None,
        episode_id: str | None = None,
    ):
        if self.uses_llm:
            refuse_heldout(task, backend, config or EpisodeConfig())
        self.testbed_id = testbed_id_of(backend)
        task = resolve_task(task, self.testbed_id)
        self.task = task
        self.healthy = healthy.load(self.testbed_id, list(task.workloads))
        self.backend = backend
        self.catalog = catalog
        self.config = config or EpisodeConfig()
        self.episode_id = episode_id or task.scenario_id
        self.out_dir = out_dir
        self.audit = AuditLog(out_dir / "audit.jsonl" if out_dir else None, self.episode_id)
        self.governor = Governor(limits=self.config.limits)
        self.state = EpisodeState(task)
        self.history: list[WindowMetrics] = []
        self.baseline: list[WindowMetrics] = []
        self.watches = []
        self.runner: ExperimentRunner | None = None
        self.status = "running"
        self.error: str | None = None
        self.llm_failure: dict[str, bool] = {}

    def healthy_flags(self) -> list[dict[str, Any]] | str:
        if not self.healthy:
            return "no healthy reference for this testbed and workload"
        return healthy.outside(self.baseline_summary(), self.healthy, self.task.goal.tenant)

    def baseline_summary(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for name in [*sorted(self.task.tenants), "host"]:
            row = {}
            for metric in SUMMARY_METRICS:
                vals = [metric_value(w, name, metric) for w in self.baseline]
                vals = [v for v in vals if v is not None]
                if vals:
                    row[metric] = round(fmean(vals), 2)
            out[name] = row
        return out

    def setup(self) -> None:
        if self.config.skip_windows < 0:
            raise ValueError(f"skip_windows must be 0 or more, got {self.config.skip_windows}")
        for i in range(self.config.baseline_windows):
            w = skip_post_reset(self.backend, self.config.skip_windows) if i == 0 else self.backend.measure_window()
            self.baseline.append(w)
            self.history.append(w)
        self.watches = watches_for(self.task, self.baseline)
        self.runner = ExperimentRunner(
            self.backend,
            self.catalog,
            self.state,
            self.audit,
            self.history,
            self.watches,
            self.config.block_windows,
            self.config.settle_windows,
            baseline=self.baseline,
            calibration=self.config.calibration,
            scenario_id=self.task.scenario_id,
            verdict_rule=self.config.verdict_rule,
        )
        self.audit.write(
            "baseline",
            means=self.baseline_summary(),
            healthy_reference=self.healthy,
            watches=[vars(w) for w in self.watches],
            skip_windows=self.config.skip_windows,
            skip_source=self.config.skip_source,
            verdict_rule=self.config.verdict_rule,
        )

    def commit(self, exp: Experiment) -> None:
        if exp.status != "measured" or exp.verdict is None:
            raise CommitRefused(f"{exp.id} has status {exp.status}; only measured experiments can be committed")
        if exp.verdict.outcome != "improved":
            raise CommitRefused(f"{exp.id} did not improve the goal (verdict {exp.verdict.outcome})")
        if not exp.verdict.fairness_ok:
            raise CommitRefused(f"{exp.id} harmed other tenants beyond the fairness limit: {exp.verdict.harmed_tenants}")
        for cid in exp.change_ids:
            ch = self.state.changes[cid]
            if self.state.current.get((ch.knob, ch.target)) != ch.old:
                raise CommitRefused(f"{ch.knob} on {ch.target} changed since {exp.id} was measured; test it again")
        by_key = {(self.state.changes[cid].knob, self.state.changes[cid].target): cid for cid in exp.change_ids}
        for key, cid in apply_order(by_key):
            ch = self.state.changes[cid]
            self.backend.write_knob(self.catalog.get(ch.knob), ch.target, ch.new)
            ch.committed = True
            self.state.current[key] = ch.new
        if exp.verdict.design == "before_after":
            self.runner.restart_targets(exp)
        exp.status = "committed"
        self.audit.write("commit", experiment=exp.id)

    def apply_static(self, values: dict[tuple[str, str], Any]) -> list[str]:
        applied = []
        restarts: dict[str, str] = {}
        for (knob, target), value in apply_order(values):
            spec = self.catalog.get(knob)
            try:
                old = self.runner.current_value(knob, target)
            except KeyError:
                continue
            if old == value:
                continue
            cid = self.state.record_change(knob, target, old, value)
            self.state.changes[cid].committed = True
            self.backend.write_knob(spec, target, value)
            applied.append(f"{knob}@{target}={value}")
            if spec.restart != "none":
                restarts[target] = spec.restart
        for target, kind in sorted(restarts.items()):
            self.backend.restart(target, kind)
        self.audit.write("apply_static", applied=applied)
        return applied

    def score(self) -> dict[str, Any]:
        goal = self.task.goal
        dropped, discarded = start_fresh(self.backend)
        self.audit.write("fresh_windows", owner="score", dropped=dropped, discarded=discarded)
        end = [self.backend.measure_window() for _ in range(self.config.stable_windows)]
        self.history.extend(end)
        end_verdict = describe(self.baseline, end, goal, "before_after")
        end_watched = self._watched(self.baseline, end)
        committed = [c for c in self.state.changes.values() if c.committed and not c.reverted]
        if not committed:
            verdict = Verdict(
                outcome="no_change", effect_pct=0.0, ci_low_pct=0.0, ci_high_pct=0.0,
                windows_per_arm=0, fairness_ok=True, design="no_changes",
            )
            means = baseline_means(end, self.watches)
            watched = {f"{w.tenant}.{w.metric}": {"before": round(m, 2), "after": round(m, 2)} for w, m in means.items()}
        else:
            segments, control, treatment = self._alternate(committed)
            watched = self._watched(control, treatment)
            try:
                if self.config.verdict_rule == "rank" and len(segments) > 2:
                    verdict = judge_rank(segments, goal, self.task.noise_floor_pct, mirrored=True)
                else:
                    verdict = judge(segments, goal, self.task.noise_floor_pct, self.baseline, design="before_after" if len(segments) == 2 else "interleaved")
            except ValueError:
                verdict = None
            if verdict is not None:
                losers = [k for k, row in watched.items() if k != f"{goal.tenant}.{goal.metric}" and row["loss_pct"] > self.task.fairness_max_loss_pct]
                verdict.fairness_ok = not losers
                verdict.harmed_tenants = losers
        return {
            "goal_vs_baseline": verdict.model_dump() if verdict else None,
            "watched": watched,
            "end_state": end_verdict.model_dump() if end_verdict else None,
            "end_watched": end_watched,
        }

    def _alternate(self, committed) -> tuple[list[Segment], list[WindowMetrics], list[WindowMetrics]]:
        old = {(c.knob, c.target): c.old for c in committed}
        new = {(c.knob, c.target): c.new for c in committed}
        restarts = {c.target: self.catalog.get(c.knob).restart for c in committed if self.catalog.get(c.knob).restart != "none"}
        arms: tuple[Literal["old", "new"], ...] = ("new", "old") if restarts else ("new", "old", "old", "new")
        per_block = max(2, self.config.stable_windows // len(arms))
        if self.config.verdict_rule == "rank" and not restarts:
            arms = (*MIRRORED, *INTERLEAVED)
            per_block = self.config.block_windows
        samples: dict[str, list[WindowMetrics]] = {"old": [], "new": []}
        segments: list[Segment] = []
        applied = "new"
        fresh = {"dropped": 0, "discarded": 0}
        try:
            for arm in arms:
                if arm != applied:
                    self._write_all(old if arm == "old" else new, restarts)
                    applied = arm
                    dropped, discarded = start_fresh(self.backend)
                    fresh["dropped"] += dropped
                    fresh["discarded"] += discarded
                for _ in range(per_block):
                    w = self.backend.measure_window()
                    self.history.append(w)
                    samples[arm].append(w)
                    add_window(segments, arm, w)
        finally:
            if applied != "new":
                self._write_all(new, restarts)
        self.audit.write("score_alternated", arms=list(arms), windows_per_block=per_block, changes=[f"{k}@{t}" for k, t in sorted(new)])
        self.audit.write("fresh_windows", owner="score_alternated", **fresh)
        return segments, samples["old"], samples["new"]

    def _write_all(self, values, restarts: dict[str, str]) -> None:
        for (knob, target), value in apply_order(values):
            self.backend.write_knob(self.catalog.get(knob), target, value)
        for target, kind in sorted(restarts.items()):
            self.backend.restart(target, kind)

    def _watched(self, control: list[WindowMetrics], treatment: list[WindowMetrics]) -> dict[str, dict[str, float]]:
        means_before = baseline_means(control, self.watches)
        means_after = baseline_means(treatment, self.watches)
        watched = {}
        for w in means_before:
            if w in means_after:
                watched[f"{w.tenant}.{w.metric}"] = {
                    "before": round(means_before[w], 2),
                    "after": round(means_after[w], 2),
                    "loss_pct": round(max(0.0, harm_pct(means_after[w], means_before[w], w.direction)), 2),
                }
        return watched

    def restore(self) -> list[str]:
        restored = []
        failed = []
        restarts: dict[str, str] = {}
        touched = {(c.knob, c.target) for c in self.state.changes.values()}
        for (knob, target), value in apply_order(self.state.baseline):
            if (knob, target) in touched or self.state.current.get((knob, target)) != value:
                spec = self.catalog.get(knob)
                try:
                    self.backend.write_knob(spec, target, value)
                except Exception as exc:
                    failed.append(f"{knob}@{target}: {type(exc).__name__}: {exc}")
                    continue
                self.state.current[(knob, target)] = value
                restored.append(f"{knob}@{target}")
                if spec.restart != "none":
                    restarts[target] = spec.restart
        for target, kind in sorted(restarts.items()):
            try:
                self.backend.restart(target, kind)
            except Exception as exc:
                failed.append(f"restart {target}: {type(exc).__name__}: {exc}")
        if failed:
            raise RuntimeError("; ".join(failed))
        return restored

    def finalize(self, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        score = None
        restored: list[str] = []
        if self.runner is not None:
            try:
                score = self.score()
            except Exception as exc:
                self._add_error(f"scoring failed: {type(exc).__name__}: {exc}")
                self.audit.write("score_error", error=self.error)
            if self.config.restore_on_exit:
                try:
                    restored = self.restore()
                except Exception as exc:
                    self.status = "restore_failed"
                    self._add_error(f"restore failed: {type(exc).__name__}: {exc}")
                    self.audit.write("restore_error", error=self.error)
        result = {
            "episode_id": self.episode_id,
            "scenario_id": self.task.scenario_id,
            "testbed_id": self.testbed_id,
            "tuner": self.tuner_name,
            "workloads": list(self.task.workloads),
            "verdict_rule": self.config.verdict_rule,
            "status": self.status,
            "error": self.error,
            "report": self.state.report.model_dump() if self.state.report else None,
            "hypotheses": [h.model_dump() for h in self.state.hypotheses.values()],
            "experiments": self.state.view()["experiments"],
            "screens": self.state.screens_view(),
            "committed_changes": [c.model_dump() for c in self.state.changes.values() if c.committed and not c.reverted],
            "score": score,
            "restored_on_exit": restored,
            "budget": self.governor.summary(),
        }
        result.update(self.llm_failure)
        if extra:
            result.update(extra)
        self.audit.write("episode_end", status=self.status, budget=result["budget"])
        if self.out_dir:
            (self.out_dir / "result.json").write_text(json.dumps(result, indent=1, default=str), encoding="utf-8")
        return result

    def _llm_failed(self, exc: LlmError) -> None:
        self.status = "llm_error"
        self._add_error(str(exc))
        self.llm_failure = {"llm_error_retryable": exc.retryable, "llm_error_auth": exc.auth}

    def _add_error(self, message: str) -> None:
        self.error = f"{self.error}; {message}" if self.error else message
