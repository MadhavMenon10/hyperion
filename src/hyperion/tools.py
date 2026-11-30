import json
import re
from typing import TYPE_CHECKING, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    ValidationInfo,
    field_validator,
)
from pydantic_core import PydanticCustomError

from hyperion.gate import check_change_set
from hyperion.harness import CommitRefused
from hyperion.models import (
    CAUSE_CLASSES,
    HOST_METRICS,
    TENANT_METRICS,
    CauseClass,
    Change,
    ChangeSet,
    Prediction,
    Report,
    metric_value,
)
from hyperion.runner import RunnerError
from hyperion.untrusted import wrap_untrusted

if TYPE_CHECKING:
    from hyperion.episode import Episode

PROBES = {
    "perf_counters": ("both", "Cycles, instructions and IPC for the host or a VM's vCPU threads."),
    "runqueue_delay": ("both", "Time runnable threads waited for a CPU, per CPU."),
    "interrupts_per_cpu": ("both", "Interrupt counts per CPU and per source over the last window."),
    "memory_stats": ("both", "Free memory, huge pages, compaction stalls, KSM counters."),
    "swap_stats": ("both", "Swap use and swap-in and swap-out rates."),
    "cgroup_cpu_stats": ("host", "Per-VM cgroup CPU usage and throttling counts."),
    "thread_placement": ("host", "Which host CPUs each VM's vCPU, emulator and vhost threads ran on, with CPU sibling pairs."),
    "network_stats": ("both", "Packets, drops, socket backlog overflows and retransmits."),
    "disk_stats": ("both", "IO throughput, latency, queue depth and dirty page counts."),
    "process_list": ("vm", "Top processes inside a guest by CPU use."),
    "app_stats": ("vm", "Statistics reported by the application in the guest, such as memcached stats."),
    "kernel_log": ("both", "Recent kernel log lines."),
}
TRUSTED_HOST_PROBES = {"perf_counters", "runqueue_delay", "interrupts_per_cpu", "memory_stats", "swap_stats", "cgroup_cpu_stats", "thread_placement", "network_stats", "disk_stats"}
ALL_METRICS = sorted(set(TENANT_METRICS) | set(HOST_METRICS))
MAX_SERIES = 60
MAX_RESULT_CHARS = 20000


def _obj(props: dict[str, Any], description: str = "") -> dict[str, Any]:
    out = {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}
    if description:
        out["description"] = description
    return out


_STR = {"type": "string"}
_CHANGES = {
    "type": "array",
    "description": "1 to 3 knob changes.",
    "items": _obj({
        "knob": {"type": "string", "description": "Catalog knob name."},
        "target": {"type": "string", "description": "'host' for host-wide knobs, otherwise the VM name."},
        "value": {"type": "string", "description": "New value as a string, e.g. '2-3', '50000', 'never'."},
    }),
}
_EXPERIMENT = _obj({
    "changes": _CHANGES,
    "hypothesis_id": {"type": "string", "description": "The hypothesis this experiment tests, e.g. H1."},
    "evidence_ids": {"type": "array", "items": _STR, "description": "Evidence ids that support the hypothesis."},
    "prediction": _obj({
        "tenant": _STR,
        "metric": {"type": "string", "enum": ALL_METRICS},
        "expected": {"type": "string", "enum": ["improve", "no_change", "worsen"]},
    }),
    "rationale": {"type": "string", "description": "One or two sentences on why this tests the hypothesis."},
})

TOOL_DEFS: list[dict[str, Any]] = [
    {
        "name": "snapshot_metrics",
        "description": "Measure one 5-second window now and return every tenant's and the host's metrics, with the episode baseline means.",
        "input_schema": _obj({}),
    },
    {
        "name": "query_timeseries",
        "description": "Return one metric's values over the most recent measured windows.",
        "input_schema": _obj({
            "tenant": {"type": "string", "description": "VM name, or 'host'."},
            "metric": {"type": "string", "enum": ALL_METRICS},
            "last_n": {"type": "integer", "description": f"How many recent windows, at most {MAX_SERIES}."},
        }),
    },
    {
        "name": "run_probe",
        "description": "Run one fixed read-only measurement. Probes: " + "; ".join(f"{k} ({v[0]}): {v[1]}" for k, v in PROBES.items()),
        "input_schema": _obj({
            "probe": {"type": "string", "enum": sorted(PROBES)},
            "target": {"type": "string", "description": "'host' or a VM name."},
        }),
    },
    {
        "name": "read_config",
        "description": "Read current values of catalog knobs for one target, and optionally the CPU topology and pinning.",
        "input_schema": _obj({
            "knobs": {"type": "array", "items": _STR},
            "target": {"type": "string", "description": "'host' or a VM name."},
            "include_topology": {"type": "boolean"},
        }),
    },
    {
        "name": "search_knobs",
        "description": "Search the knob catalog by keywords. Returns each knob's layer, type, range or choices, unit, restart need, risk and description.",
        "input_schema": _obj({
            "query": _STR,
            "layer": {"type": "string", "enum": ["host", "guest", "app", "any"]},
        }),
    },
    {
        "name": "record_hypothesis",
        "description": "Add a hypothesis by passing an empty hypothesis_id (its id is returned), or update an existing one by passing its id.",
        "input_schema": _obj({
            "hypothesis_id": _STR,
            "statement": _STR,
            "cause_class": {"type": "string", "enum": list(CAUSE_CLASSES)},
            "status": {"type": "string", "enum": ["open", "supported", "refuted"]},
            "evidence_ids": {"type": "array", "items": _STR},
        }),
    },
    {
        "name": "propose_experiment",
        "description": "Test 1 to 3 live knob changes. The change is checked, reviewed, measured against an interleaved control, then rolled back. Returns the verdict. Uses one experiment from the budget if it is measured.",
        "input_schema": _EXPERIMENT,
    },
    {
        "name": "schedule_restart",
        "description": "Like propose_experiment, for knobs that need a VM or service restart. Measured before and after, so the verdict is lower confidence.",
        "input_schema": _EXPERIMENT,
    },
    {
        "name": "commit",
        "description": "Keep the changes of a measured experiment whose verdict improved the goal and was fair to other tenants.",
        "input_schema": _obj({"experiment_id": _STR}),
    },
    {
        "name": "revert",
        "description": "Undo the changes of a committed experiment.",
        "input_schema": _obj({"experiment_id": _STR}),
    },
    {
        "name": "submit_report",
        "description": "End the episode with your conclusion.",
        "input_schema": _obj({
            "decision": {"type": "string", "enum": ["fixed", "improved", "no_action", "cannot_fix"]},
            "cause_class": {"type": "string", "enum": list(CAUSE_CLASSES)},
            "summary": {"type": "string", "description": "Three to six sentences: the cause, the evidence, what you changed."},
            "evidence_ids": {"type": "array", "items": _STR},
        }),
    },
]


class ToolError(Exception):
    pass


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NoArgs(_In):
    pass


def _metric_fits_tenant(metric: str, info: ValidationInfo) -> str:
    tenant = info.data.get("tenant")
    if tenant is None:
        return metric
    allowed = HOST_METRICS if tenant == "host" else TENANT_METRICS
    if metric not in allowed:
        raise PydanticCustomError(
            "metric_not_for_tenant",
            "metric {metric} is not a {kind} metric; use one of: {allowed}",
            {"metric": metric, "kind": "host" if tenant == "host" else "tenant", "allowed": ", ".join(allowed)},
        )
    return metric


class TimeseriesIn(_In):
    tenant: str
    metric: str
    last_n: int = Field(ge=1)

    @field_validator("metric")
    @classmethod
    def _metric_exists_for_the_tenant(cls, metric: str, info: ValidationInfo) -> str:
        return _metric_fits_tenant(metric, info)


class ProbeIn(_In):
    probe: str
    target: str


class ReadConfigIn(_In):
    knobs: list[str]
    target: str
    include_topology: bool


class SearchIn(_In):
    query: str
    layer: Literal["host", "guest", "app", "any"]


class HypothesisIn(_In):
    hypothesis_id: str
    statement: str = Field(min_length=1, max_length=1000)
    cause_class: CauseClass
    status: Literal["open", "supported", "refuted"]
    evidence_ids: list[str]


class ChangeIn(_In):
    knob: str
    target: str
    value: str


class PredictionIn(_In):
    tenant: str
    metric: str
    expected: Literal["improve", "no_change", "worsen"]

    @field_validator("metric")
    @classmethod
    def _metric_exists_for_the_tenant(cls, metric: str, info: ValidationInfo) -> str:
        return _metric_fits_tenant(metric, info)


class ExperimentIn(_In):
    changes: list[ChangeIn]
    hypothesis_id: str
    evidence_ids: list[str]
    prediction: PredictionIn
    rationale: str = Field(max_length=2000)


class ExperimentRef(_In):
    experiment_id: str


class ReportIn(_In):
    decision: Literal["fixed", "improved", "no_action", "cannot_fix"]
    cause_class: CauseClass
    summary: str = Field(min_length=1, max_length=4000)
    evidence_ids: list[str]


INPUTS = {
    "snapshot_metrics": NoArgs,
    "query_timeseries": TimeseriesIn,
    "run_probe": ProbeIn,
    "read_config": ReadConfigIn,
    "search_knobs": SearchIn,
    "record_hypothesis": HypothesisIn,
    "propose_experiment": ExperimentIn,
    "schedule_restart": ExperimentIn,
    "commit": ExperimentRef,
    "revert": ExperimentRef,
    "submit_report": ReportIn,
}
EVIDENCE_TOOLS = {"snapshot_metrics", "query_timeseries", "run_probe", "read_config"}
_INT = re.compile(r"^-?\d+$")


def _cap(result: dict[str, Any]) -> dict[str, Any]:
    text = json.dumps(result, default=str)
    if len(text) <= MAX_RESULT_CHARS:
        return result
    return {"truncated": True, "original_chars": len(text), "head": text[:MAX_RESULT_CHARS]}


class Toolbox:
    def __init__(self, episode: "Episode"):
        self.ep = episode

    def definitions(self) -> list[dict[str, Any]]:
        return TOOL_DEFS

    def dispatch(self, name: str, raw: Any) -> tuple[dict[str, Any], bool]:
        model = INPUTS.get(name)
        if model is None:
            return {"error": f"unknown tool {name!r}"}, True
        try:
            args = model.model_validate(raw)
        except ValidationError as exc:
            return {"error": "invalid input", "details": exc.errors(include_url=False, include_input=False)}, True
        try:
            result = getattr(self, f"_t_{name}")(args)
        except ToolError as exc:
            return {"error": str(exc)}, True
        result = _cap(result)
        if name in EVIDENCE_TOOLS:
            eid = self.ep.state.add_evidence(name, args.model_dump(), result)
            return {"evidence_id": eid, "result": result}, False
        return result, False

    def _target(self, target: str, allow_host: bool = True, allow_vm: bool = True) -> None:
        if target == "host" and allow_host:
            return
        if target in self.ep.state.task.tenants and allow_vm:
            return
        raise ToolError(f"invalid target {target!r}")

    def _t_snapshot_metrics(self, args: NoArgs) -> dict[str, Any]:
        w = self.ep.backend.measure_window()
        self.ep.history.append(w)
        return {"window": w.model_dump(exclude_none=True, exclude={"latency_hist"}), "baseline_means": self.ep.baseline_summary()}

    def _t_query_timeseries(self, args: TimeseriesIn) -> dict[str, Any]:
        self._target(args.tenant)
        n = min(args.last_n, MAX_SERIES)
        rows = [(w.window, metric_value(w, args.tenant, args.metric)) for w in self.ep.history[-n:]]
        return {"tenant": args.tenant, "metric": args.metric, "series": [[i, v] for i, v in rows if v is not None]}

    def _t_run_probe(self, args: ProbeIn) -> dict[str, Any]:
        spec = PROBES.get(args.probe)
        if spec is None:
            raise ToolError(f"unknown probe {args.probe!r}")
        self._target(args.target, allow_host=spec[0] in ("host", "both"), allow_vm=spec[0] in ("vm", "both"))
        data = self.ep.backend.run_probe(args.probe, args.target)
        if args.target == "host" and args.probe in TRUSTED_HOST_PROBES:
            return {"probe": args.probe, "target": args.target, "data": data}
        return {"probe": args.probe, "target": args.target, "data": wrap_untrusted(data, f"{args.target}:{args.probe}")}

    def _t_read_config(self, args: ReadConfigIn) -> dict[str, Any]:
        self._target(args.target)
        if len(args.knobs) > 20:
            raise ToolError("read at most 20 knobs at a time")
        values = {}
        for name in args.knobs:
            spec = self.ep.catalog.get(name)
            if spec is None:
                values[name] = "unknown knob"
                continue
            if (spec.target == "host") != (args.target == "host"):
                values[name] = f"this knob applies to target type {spec.target}"
                continue
            try:
                values[name] = self.ep.runner.current_value(name, args.target)
            except KeyError as exc:
                values[name] = f"unavailable: {exc}"
        out: dict[str, Any] = {"target": args.target, "values": values}
        if args.include_topology:
            out["topology"] = self.ep.backend.topology()
        return out

    def _t_search_knobs(self, args: SearchIn) -> dict[str, Any]:
        layer = None if args.layer == "any" else args.layer
        found = self.ep.catalog.search(args.query[:200], layer=layer)
        return {"knobs": [s.model_dump(exclude_none=True, exclude={"allow_reserved_cpu", "guest_cpus"}) for s in found]}

    def _t_record_hypothesis(self, args: HypothesisIn) -> dict[str, Any]:
        try:
            hid = self.ep.state.upsert_hypothesis(
                args.statement,
                args.cause_class,
                args.status,
                args.evidence_ids,
                hypothesis_id=args.hypothesis_id or None,
            )
        except ValueError as exc:
            raise ToolError(str(exc)) from exc
        self.ep.audit.write("hypothesis", id=hid, **args.model_dump())
        return {"hypothesis_id": hid}

    def _change_set(self, args: ExperimentIn) -> ChangeSet:
        changes = []
        for c in args.changes:
            spec = self.ep.catalog.get(c.knob)
            value: int | str = c.value.strip()
            if spec is not None and spec.kind == "int" and _INT.match(value):
                value = int(value)
            changes.append(Change(knob=c.knob, target=c.target, value=value))
        return ChangeSet(
            changes=changes,
            hypothesis_id=args.hypothesis_id,
            evidence_ids=args.evidence_ids,
            prediction=Prediction(**args.prediction.model_dump()),
            rationale=args.rationale,
        )

    def _prefetch(self, cs: ChangeSet) -> None:
        for c in cs.changes:
            spec = self.ep.catalog.get(c.knob)
            if spec is None:
                continue
            if spec.target == "host" and c.target != "host":
                continue
            if spec.target == "vm" and c.target not in self.ep.state.task.tenants:
                continue
            try:
                self.ep.runner.current_value(c.knob, c.target)
            except KeyError:
                continue
            if c.knob == "vhost_pin":
                try:
                    self.ep.runner.current_value("emulator_pin", c.target)
                except KeyError:
                    pass

    def _experiment(self, args: ExperimentIn, restart: bool) -> dict[str, Any]:
        cs = self._change_set(args)
        self._prefetch(cs)
        st = self.ep.state
        exp = st.new_experiment(cs)
        gate = check_change_set(cs, self.ep.catalog, st, st.current, allow_restart=restart)
        if not gate.ok:
            exp.gate_reasons = gate.reasons
            self.ep.audit.write("gate_reject", experiment=exp.id, reasons=gate.reasons)
            return {"experiment_id": exp.id, "status": "rejected_by_safety_gate", "reasons": gate.reasons}
        if self.ep.governor.experiments_left() <= 0:
            raise ToolError("no experiments left in the budget; call submit_report")
        review = self.ep.reviewer.review(cs, st)
        exp.review = review.model_dump()
        self.ep.audit.write("review", experiment=exp.id, **exp.review)
        if review.decision != "approve":
            return {"experiment_id": exp.id, "status": "rejected_by_reviewer", "review": exp.review}
        self.ep.governor.take_experiment()
        try:
            verdict = self.ep.runner.run(exp, restart=restart)
        except RunnerError as exc:
            exp.gate_reasons = [str(exc)]
            raise ToolError(f"{exc}. The system is back on its previous settings.") from exc
        exp.verdict = verdict
        exp.status = "guard_reverted" if verdict.design == "guard_stopped" else "measured"
        self.ep.audit.write("verdict", experiment=exp.id, verdict=verdict.model_dump())
        return {
            "experiment_id": exp.id,
            "status": exp.status,
            "verdict": verdict.model_dump(),
            "prediction": cs.prediction.model_dump(),
            "note": "The system has been rolled back. Call commit to keep these changes.",
            "experiments_left": self.ep.governor.experiments_left(),
        }

    def _t_propose_experiment(self, args: ExperimentIn) -> dict[str, Any]:
        return self._experiment(args, restart=False)

    def _t_schedule_restart(self, args: ExperimentIn) -> dict[str, Any]:
        return self._experiment(args, restart=True)

    def _t_commit(self, args: ExperimentRef) -> dict[str, Any]:
        exp = self.ep.state.experiments.get(args.experiment_id)
        if exp is None:
            raise ToolError(f"unknown experiment {args.experiment_id!r}")
        try:
            self.ep.commit(exp)
        except CommitRefused as exc:
            raise ToolError(str(exc)) from exc
        return {"experiment_id": exp.id, "status": "committed"}

    def _t_revert(self, args: ExperimentRef) -> dict[str, Any]:
        exp = self.ep.state.experiments.get(args.experiment_id)
        if exp is None or exp.status != "committed":
            raise ToolError(f"{args.experiment_id} is not a committed experiment")
        for cid in exp.change_ids:
            ch = self.ep.state.changes[cid]
            if self.ep.state.current.get((ch.knob, ch.target)) != ch.new:
                raise ToolError(f"{ch.knob} on {ch.target} was changed again after {exp.id}; revert that first")
        for cid in reversed(exp.change_ids):
            ch = self.ep.state.mark_reverted(cid)
            self.ep.backend.write_knob(self.ep.catalog.get(ch.knob), ch.target, ch.old)
        if exp.verdict and exp.verdict.design == "before_after":
            self.ep.runner.restart_targets(exp)
        exp.status = "reverted"
        self.ep.audit.write("revert", experiment=exp.id)
        return {"experiment_id": exp.id, "status": "reverted"}

    def _t_submit_report(self, args: ReportIn) -> dict[str, Any]:
        missing = self.ep.state.missing_evidence(args.evidence_ids)
        if missing:
            raise ToolError(f"unknown evidence ids: {missing}")
        if not args.evidence_ids:
            raise ToolError("cite at least one evidence id")
        self.ep.state.report = Report(**args.model_dump())
        self.ep.audit.write("report", **args.model_dump())
        return {"status": "report accepted; the episode will now end"}
