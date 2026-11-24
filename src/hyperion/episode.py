import json
from dataclasses import dataclass, field
from pathlib import Path
from statistics import fmean
from typing import Any

from hyperion.audit import AuditLog
from hyperion.backend import Backend
from hyperion.budget import BudgetExceeded, Governor, Limits, estimate_tokens
from hyperion.catalog import Catalog
from hyperion.guard import baseline_means, watches_for
from hyperion.llm import LlmClient, LlmError
from hyperion.models import Task, WindowMetrics, metric_value
from hyperion.prompts import ENGINEER_NUDGE, ENGINEER_SYSTEM
from hyperion.reviewer import Reviewer
from hyperion.runner import ExperimentRunner
from hyperion.state import EpisodeState
from hyperion.stats import judge
from hyperion.tools import Toolbox


@dataclass
class EpisodeConfig:
    baseline_windows: int = 12
    block_windows: int = 3
    stable_windows: int = 20
    max_tokens: int = 16000
    max_nudges: int = 2
    restore_on_exit: bool = True
    limits: Limits = field(default_factory=Limits)


class Episode:
    def __init__(
        self,
        task: Task,
        backend: Backend,
        catalog: Catalog,
        engineer: LlmClient,
        reviewer: LlmClient,
        config: EpisodeConfig | None = None,
        out_dir: Path | None = None,
        episode_id: str | None = None,
    ):
        self.task = task
        self.backend = backend
        self.catalog = catalog
        self.engineer = engineer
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
        self.reviewer = Reviewer(reviewer, catalog, self.governor, self.audit)
        self.toolbox = Toolbox(self)
        self.messages: list[dict[str, Any]] = []
        self.status = "running"
        self.error: str | None = None

    def baseline_summary(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for name in [*sorted(self.task.tenants), "host"]:
            row = {}
            for metric in ("p50_us", "p99_us", "p999_us", "rps", "throughput", "steal_pct", "cpu_pct", "runq", "ipc"):
                vals = [metric_value(w, name, metric) for w in self.baseline]
                vals = [v for v in vals if v is not None]
                if vals:
                    row[metric] = round(fmean(vals), 2)
            out[name] = row
        return out

    def _opening(self) -> str:
        lim = self.config.limits
        brief = {
            "task": self.task.description,
            "goal": self.task.goal.model_dump(),
            "tenants": {k: v.model_dump() for k, v in self.task.tenants.items()},
            "host_cpus": self.task.host_cpus,
            "reserved_host_cpus": self.task.reserved_cpus,
            "allowed_layers": self.task.allowed_layers,
            "limits": {
                "experiments": lim.max_experiments,
                "fairness_max_loss_pct": self.task.fairness_max_loss_pct,
                "noise_floor_pct": self.task.noise_floor_pct,
            },
            "baseline_means": self.baseline_summary(),
        }
        return "New episode.\n" + json.dumps(brief, indent=1)

    def _setup(self) -> None:
        for _ in range(self.config.baseline_windows):
            w = self.backend.measure_window()
            self.baseline.append(w)
            self.history.append(w)
        self.watches = watches_for(self.task, self.baseline)
        self.runner = ExperimentRunner(
            self.backend, self.catalog, self.state, self.audit, self.history, self.watches, self.config.block_windows
        )
        self.audit.write("baseline", means=self.baseline_summary(), watches=[vars(w) for w in self.watches])

    def _call(self, max_tokens: int):
        tools = self.toolbox.definitions()
        self.governor.before_llm_call(self.engineer.model, max_tokens, estimate_tokens(ENGINEER_SYSTEM, tools, self.messages))
        resp = self.engineer.create(ENGINEER_SYSTEM, self.messages, tools, max_tokens)
        self.governor.after_llm_call(resp.model, resp.usage)
        texts = [b["text"] for b in resp.blocks if b["type"] == "text"]
        uses = [{"name": b["name"], "input": b["input"]} for b in resp.blocks if b["type"] == "tool_use"]
        self.audit.write(
            "engineer_call", stop_reason=resp.stop_reason, usage=vars(resp.usage), text=texts, tool_uses=uses, notes=resp.notes
        )
        return resp

    def _loop(self) -> None:
        self.messages.append({"role": "user", "content": self._opening()})
        nudges = 0
        while True:
            resp = self._call(self.config.max_tokens)
            if resp.stop_reason == "refusal":
                self.status = "refused"
                return
            if resp.stop_reason == "max_tokens":
                self.status = "truncated"
                return
            uses = [b for b in resp.blocks if b["type"] == "tool_use"]
            self.messages.append({"role": "assistant", "content": resp.content})
            if resp.stop_reason == "pause_turn":
                continue
            if not uses:
                if nudges >= self.config.max_nudges:
                    self.status = "no_report"
                    return
                nudges += 1
                self.messages.append({"role": "user", "content": ENGINEER_NUDGE})
                continue
            results = []
            for b in uses:
                self.governor.before_tool_call()
                out, is_error = self.toolbox.dispatch(b["name"], b["input"])
                self.audit.write("tool_result", tool=b["name"], input=b["input"], is_error=is_error, output=out)
                item = {"type": "tool_result", "tool_use_id": b["id"], "content": json.dumps(out, default=str)}
                if is_error:
                    item["is_error"] = True
                results.append(item)
            self.messages.append({"role": "user", "content": results})
            if self.state.report is not None:
                self.status = "reported"
                return

    def _score(self) -> dict[str, Any]:
        stable = [self.backend.measure_window() for _ in range(self.config.stable_windows)]
        self.history.extend(stable)
        goal = self.task.goal
        before = [v for v in (metric_value(w, goal.tenant, goal.metric) for w in self.baseline) if v is not None]
        after = [v for v in (metric_value(w, goal.tenant, goal.metric) for w in stable) if v is not None]
        means_before = baseline_means(self.baseline, self.watches)
        means_after = baseline_means(stable, self.watches)
        tenants = {f"{w.tenant}.{w.metric}": {"before": round(means_before[w], 2), "after": round(means_after[w], 2)} for w in means_before if w in means_after}
        verdict = None
        if len(before) > 1 and len(after) > 1:
            verdict = judge(before, after, goal.direction, self.task.noise_floor_pct)
            verdict.design = "before_after"
        return {"goal_vs_baseline": verdict.model_dump() if verdict else None, "watched": tenants}

    def _restore(self) -> list[str]:
        restored = []
        restarts: dict[str, str] = {}
        touched = {(c.knob, c.target) for c in self.state.changes.values()}
        for (knob, target), value in self.state.baseline.items():
            if (knob, target) in touched or self.state.current.get((knob, target)) != value:
                spec = self.catalog.get(knob)
                self.backend.write_knob(spec, target, value)
                self.state.current[(knob, target)] = value
                restored.append(f"{knob}@{target}")
                if spec.restart != "none":
                    restarts[target] = spec.restart
        for target, kind in sorted(restarts.items()):
            self.backend.restart(target, kind)
        return restored

    def run(self) -> dict[str, Any]:
        self.governor.start()
        self.audit.write("episode_start", scenario=self.task.scenario_id, model=self.engineer.model)
        score = None
        restored: list[str] = []
        try:
            self._setup()
            self._loop()
        except BudgetExceeded as exc:
            self.status = "budget_exhausted"
            self.error = str(exc)
        except LlmError as exc:
            self.status = "llm_error"
            self.error = str(exc)
        except Exception as exc:
            self.status = "error"
            self.error = f"{type(exc).__name__}: {exc}"
            self.audit.write("episode_error", error=self.error)
        if self.runner is not None:
            try:
                score = self._score()
            except Exception as exc:
                self.error = f"{self.error + '; ' if self.error else ''}scoring failed: {type(exc).__name__}: {exc}"
                self.audit.write("score_error", error=self.error)
            if self.config.restore_on_exit:
                try:
                    restored = self._restore()
                except Exception as exc:
                    self.status = "restore_failed"
                    self.error = f"{self.error + '; ' if self.error else ''}restore failed: {type(exc).__name__}: {exc}"
                    self.audit.write("restore_error", error=self.error)
        result = {
            "episode_id": self.episode_id,
            "scenario_id": self.task.scenario_id,
            "status": self.status,
            "error": self.error,
            "report": self.state.report.model_dump() if self.state.report else None,
            "hypotheses": [h.model_dump() for h in self.state.hypotheses.values()],
            "experiments": self.state.view()["experiments"],
            "committed_changes": [c.model_dump() for c in self.state.changes.values() if c.committed and not c.reverted],
            "score": score,
            "restored_on_exit": restored,
            "budget": self.governor.summary(),
            "engineer_model": self.engineer.model,
            "reviewer_model": self.reviewer.llm.model,
        }
        self.audit.write("episode_end", status=self.status, budget=result["budget"])
        if self.out_dir:
            (self.out_dir / "result.json").write_text(json.dumps(result, indent=1, default=str), encoding="utf-8")
        return result
