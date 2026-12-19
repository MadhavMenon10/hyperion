import json
from pathlib import Path
from typing import Any

from hyperion.backend import Backend
from hyperion.backend.system import BackendError
from hyperion.budget import BudgetExceeded, estimate_tokens
from hyperion.catalog import Catalog
from hyperion.harness import EpisodeConfig, Harness
from hyperion.llm import LlmClient, LlmError
from hyperion.models import Task
from hyperion.prompts import ENGINEER_NUDGE, engineer_system
from hyperion.reviewer import Reviewer
from hyperion.tools import Toolbox
from hyperion.untrusted import clean_text

__all__ = ["Episode", "EpisodeConfig"]

LOW_EXPERIMENTS_LEFT = 1
LOW_MODEL_CALLS_LEFT = 8


class Episode(Harness):
    tuner_name = "hyperion"
    uses_llm = True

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
        super().__init__(task, backend, catalog, config, out_dir, episode_id)
        self.engineer = engineer
        self.reviewer = Reviewer(reviewer, catalog, self.governor, self.audit, screening=self.config.screening)
        self.toolbox = Toolbox(self)
        self.messages: list[dict[str, Any]] = []
        self.system = engineer_system(self.config.screening)

    def _current_config(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        runner = self.runner
        if runner is None:
            return out
        for spec in self.catalog.all():
            if spec.restart != "none" or spec.layer not in self.task.allowed_layers:
                continue
            for target in ["host"] if spec.target == "host" else sorted(self.task.tenants):
                try:
                    out[f"{spec.name}@{target}"] = runner.current_value(spec.name, target)
                except KeyError:
                    continue
                except (BackendError, OSError, ValueError) as exc:
                    out[f"{spec.name}@{target}"] = f"unavailable: {clean_text(str(exc))}"
        return out

    def _opening(self) -> str:
        brief = {
            "task": self.task.description,
            "goal": self.task.goal.model_dump(),
            "tenants": {k: v.model_dump() for k, v in self.task.tenants.items()},
            "host_cpus": self.task.host_cpus,
            "reserved_host_cpus": self.task.reserved_cpus,
            "allowed_layers": self.task.allowed_layers,
            "limits": {
                "experiments": self.config.limits.max_experiments,
                "model_calls": self.config.limits.max_llm_calls,
                "tool_calls": self.config.limits.max_tool_calls,
                "time_seconds": int(self.config.limits.max_seconds),
                "fairness_max_loss_pct": self.task.fairness_max_loss_pct,
                "noise_floor_pct": self.task.noise_floor_pct,
            },
            "baseline_means": self.baseline_summary(),
            "healthy_reference": self.healthy or "none for this testbed and workload",
            "outside_healthy_range": self.healthy_flags(),
            "current_config": self._current_config(),
        }
        return "New episode.\n" + json.dumps(brief, indent=1)

    def _call(self, max_tokens: int):
        tools = self.toolbox.definitions()
        self.governor.before_llm_call(self.engineer.model, max_tokens, estimate_tokens(self.system, tools, self.messages), self.engineer.endpoint)
        resp = self.engineer.create(self.system, self.messages, tools, max_tokens)
        self.governor.after_llm_call(resp.model, resp.usage, self.engineer.endpoint)
        texts = [b["text"] for b in resp.blocks if b["type"] == "text"]
        uses = [{"name": b["name"], "input": b["input"]} for b in resp.blocks if b["type"] == "tool_use"]
        self.audit.write(
            "engineer_call", stop_reason=resp.stop_reason, usage=vars(resp.usage), text=texts, tool_uses=uses, notes=resp.notes
        )
        return resp

    def _budget_status(self) -> str:
        g = self.governor
        limits = self.config.limits
        text = (
            f"Budget used: experiments {g.experiments} of {limits.max_experiments}, "
            f"model calls {g.llm_calls} of {limits.max_llm_calls}, "
            f"tool calls {g.tool_calls} of {limits.max_tool_calls}, "
            f"time {int(g.elapsed())} of {int(limits.max_seconds)} s."
        )
        if g.experiments_left() <= LOW_EXPERIMENTS_LEFT or limits.max_llm_calls - g.llm_calls <= LOW_MODEL_CALLS_LEFT:
            text += " Running low: finish your current step, then call submit_report."
        return text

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
            status = self._budget_status()
            results.append({"type": "text", "text": status})
            self.audit.write("budget_status", text=status)
            self.messages.append({"role": "user", "content": results})
            if self.state.report is not None:
                self.status = "reported"
                return

    def run(self) -> dict[str, Any]:
        self.governor.start()
        self.audit.write(
            "episode_start",
            scenario=self.task.scenario_id,
            testbed_id=self.testbed_id,
            tuner=self.tuner_name,
            model=self.engineer.model,
            engineer_endpoint=self.engineer.endpoint,
            screening=self.config.screening,
            reviewer_model=self.reviewer.llm.model,
            reviewer_endpoint=self.reviewer.llm.endpoint,
        )
        try:
            self.setup()
            self._loop()
        except BudgetExceeded as exc:
            self.status = "budget_exhausted"
            self.error = str(exc)
        except LlmError as exc:
            self._llm_failed(exc)
        except Exception as exc:
            self.status = "error"
            self.error = f"{type(exc).__name__}: {exc}"
            self.audit.write("episode_error", error=self.error)
        return self.finalize(
            {
                "engineer_model": self.engineer.model,
                "engineer_endpoint": self.engineer.endpoint,
                "reviewer_model": self.reviewer.llm.model,
                "reviewer_endpoint": self.reviewer.llm.endpoint,
            }
        )
