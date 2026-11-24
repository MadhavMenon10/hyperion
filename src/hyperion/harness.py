import json
from dataclasses import dataclass, field
from pathlib import Path
from statistics import fmean
from typing import Any

from hyperion.audit import AuditLog
from hyperion.backend import Backend
from hyperion.budget import Governor, Limits
from hyperion.catalog import Catalog
from hyperion.guard import baseline_means, watches_for
from hyperion.models import Task, WindowMetrics, metric_value
from hyperion.runner import ExperimentRunner
from hyperion.state import EpisodeState, Experiment
from hyperion.stats import judge

SUMMARY_METRICS = ("p50_us", "p99_us", "p999_us", "rps", "throughput", "steal_pct", "cpu_pct", "runq", "ipc")


@dataclass
class EpisodeConfig:
    baseline_windows: int = 12
    block_windows: int = 3
    stable_windows: int = 20
    max_tokens: int = 16000
    max_nudges: int = 2
    restore_on_exit: bool = True
    limits: Limits = field(default_factory=Limits)


class CommitRefused(Exception):
    pass


class Harness:
    tuner_name = "harness"

    def __init__(
        self,
        task: Task,
        backend: Backend,
        catalog: Catalog,
        config: EpisodeConfig | None = None,
        out_dir: Path | None = None,
        episode_id: str | None = None,
    ):
        self.task = task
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
        for _ in range(self.config.baseline_windows):
            w = self.backend.measure_window()
            self.baseline.append(w)
            self.history.append(w)
        self.watches = watches_for(self.task, self.baseline)
        self.runner = ExperimentRunner(
            self.backend, self.catalog, self.state, self.audit, self.history, self.watches, self.config.block_windows
        )
        self.audit.write("baseline", means=self.baseline_summary(), watches=[vars(w) for w in self.watches])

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
        for cid in exp.change_ids:
            ch = self.state.changes[cid]
            self.backend.write_knob(self.catalog.get(ch.knob), ch.target, ch.new)
            ch.committed = True
            self.state.current[(ch.knob, ch.target)] = ch.new
        if exp.verdict.design == "before_after":
            self.runner.restart_targets(exp)
        exp.status = "committed"
        self.audit.write("commit", experiment=exp.id)

    def apply_static(self, values: dict[tuple[str, str], Any]) -> list[str]:
        applied = []
        restarts: dict[str, str] = {}
        for (knob, target), value in sorted(values.items()):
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
        stable = [self.backend.measure_window() for _ in range(self.config.stable_windows)]
        self.history.extend(stable)
        goal = self.task.goal
        before = [v for v in (metric_value(w, goal.tenant, goal.metric) for w in self.baseline) if v is not None]
        after = [v for v in (metric_value(w, goal.tenant, goal.metric) for w in stable) if v is not None]
        means_before = baseline_means(self.baseline, self.watches)
        means_after = baseline_means(stable, self.watches)
        watched = {
            f"{w.tenant}.{w.metric}": {"before": round(means_before[w], 2), "after": round(means_after[w], 2)}
            for w in means_before
            if w in means_after
        }
        verdict = None
        if len(before) > 1 and len(after) > 1:
            verdict = judge(before, after, goal.direction, self.task.noise_floor_pct)
            verdict.design = "before_after"
        return {"goal_vs_baseline": verdict.model_dump() if verdict else None, "watched": watched}

    def restore(self) -> list[str]:
        restored = []
        failed = []
        restarts: dict[str, str] = {}
        touched = {(c.knob, c.target) for c in self.state.changes.values()}
        for (knob, target), value in self.state.baseline.items():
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
            "tuner": self.tuner_name,
            "status": self.status,
            "error": self.error,
            "report": self.state.report.model_dump() if self.state.report else None,
            "hypotheses": [h.model_dump() for h in self.state.hypotheses.values()],
            "experiments": self.state.view()["experiments"],
            "committed_changes": [c.model_dump() for c in self.state.changes.values() if c.committed and not c.reverted],
            "score": score,
            "restored_on_exit": restored,
            "budget": self.governor.summary(),
        }
        if extra:
            result.update(extra)
        self.audit.write("episode_end", status=self.status, budget=result["budget"])
        if self.out_dir:
            (self.out_dir / "result.json").write_text(json.dumps(result, indent=1, default=str), encoding="utf-8")
        return result

    def _add_error(self, message: str) -> None:
        self.error = f"{self.error}; {message}" if self.error else message
