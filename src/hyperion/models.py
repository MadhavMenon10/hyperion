import math
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Layer = Literal["host", "guest", "app"]
KnobValue = int | str

CAUSE_CLASSES = (
    "cpu",
    "memory",
    "interrupts",
    "network",
    "disk",
    "virtualization",
    "application",
    "none",
    "outside_tuning",
)
CauseClass = Literal[
    "cpu",
    "memory",
    "interrupts",
    "network",
    "disk",
    "virtualization",
    "application",
    "none",
    "outside_tuning",
]

TENANT_METRICS = (
    "p50_us",
    "p99_us",
    "p999_us",
    "rps",
    "throughput",
    "steal_pct",
    "cpu_pct",
    "net_gbps",
    "batch_ops_s",
    "wr_mbps",
    "wr_p50_us",
    "wr_p99_us",
    "wr_p999_us",
)
HOST_METRICS = ("runq", "ipc", "cpu_pct")


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class KnobSpec(Strict):
    name: str
    cause_class: CauseClass | None = None
    layer: Layer
    kind: Literal["int", "enum", "cpuset"]
    target: Literal["host", "vm"]
    minimum: int | None = None
    maximum: int | None = None
    choices: list[str] | None = None
    unit: str = ""
    max_step_pct: float | None = None
    max_step_abs: int | None = None
    restart: Literal["none", "vm", "service"] = "none"
    allow_reserved_cpu: bool = False
    guest_cpus: bool = False
    risk: Literal["low", "medium", "high"]
    description: str


class TenantSpec(Strict):
    vcpus: int = Field(ge=1)
    role: str
    max_memory_mib: int | None = None


class Goal(Strict):
    tenant: str
    metric: str
    direction: Literal["minimize", "maximize"]
    target: float | None = None


Workload = Literal["fio", "stressng", "iperf3", "kvlarge", "kvhigh"]


class Task(Strict):
    scenario_id: str
    description: str
    goal: Goal
    tenants: dict[str, TenantSpec]
    host_cpus: int = 4
    reserved_cpus: list[int] = Field(default_factory=lambda: [0])
    allowed_layers: list[Layer] = Field(default_factory=lambda: ["host", "guest", "app"])
    fairness_max_loss_pct: float = 10.0
    guard_max_harm_pct: float = 20.0
    noise_floor_pct: float = 3.0
    constraints: list[Goal] = Field(default_factory=list)
    split: Literal["dev", "heldout", "unassigned"] = Field(default="unassigned", exclude=True)
    workloads: list[Workload] = Field(default_factory=list, exclude=True)


class Change(Strict):
    knob: str
    target: str
    value: KnobValue


class Prediction(Strict):
    tenant: str
    metric: str
    expected: Literal["improve", "no_change", "worsen"]


class ChangeSet(Strict):
    changes: list[Change]
    hypothesis_id: str
    evidence_ids: list[str]
    prediction: Prediction
    rationale: str


HIST_VERSION = 1
HIST_BASE_US = 1.0
HIST_GROWTH = 1.01
HIST_MAX_US = 60e6
HIST_BUCKETS = math.ceil(math.log(HIST_MAX_US / HIST_BASE_US) / math.log(HIST_GROWTH))


class LatencyHist(Strict):
    v: int = HIST_VERSION
    base_us: float = HIST_BASE_US
    growth: float = HIST_GROWTH
    counts: dict[int, int]

    @model_validator(mode="after")
    def known_parameters_and_counts(self) -> "LatencyHist":
        if (self.v, self.base_us, self.growth) != (HIST_VERSION, HIST_BASE_US, HIST_GROWTH):
            raise ValueError(
                f"unknown latency histogram parameters (v={self.v}, base_us={self.base_us}, growth={self.growth}); "
                f"this code reads v={HIST_VERSION}, base_us={HIST_BASE_US:g}, growth={HIST_GROWTH}"
            )
        for index, count in self.counts.items():
            if not 0 <= index < HIST_BUCKETS:
                raise ValueError(f"latency histogram bucket index {index} is outside 0 to {HIST_BUCKETS - 1}")
            if count < 0:
                raise ValueError(f"latency histogram bucket {index} has a negative count {count}")
        return self


class TenantMetrics(Strict):
    p50_us: float | None = None
    p99_us: float | None = None
    p999_us: float | None = None
    rps: float | None = None
    throughput: float | None = None
    steal_pct: float | None = None
    cpu_pct: float | None = None
    net_gbps: float | None = None
    vnet_mbps: float | None = None
    batch_ops_s: float | None = None
    wr_mbps: float | None = None
    wr_p50_us: float | None = None
    wr_p99_us: float | None = None
    wr_p999_us: float | None = None
    misses: float | None = None


class HostMetrics(Strict):
    runq: float | None = None
    ipc: float | None = None
    cpu_pct: float | None = None


class WindowMetrics(Strict):
    window: int
    tenants: dict[str, TenantMetrics]
    host: HostMetrics
    latency_hist: LatencyHist | None = None


class Verdict(Strict):
    outcome: Literal["improved", "no_change", "worse"]
    effect_pct: float
    ci_low_pct: float
    ci_high_pct: float
    windows_per_arm: int
    fairness_ok: bool
    harmed_tenants: list[str] = Field(default_factory=list)
    design: Literal["interleaved", "before_after", "guard_stopped", "no_changes"] = "interleaved"
    residue_pct: float | None = None
    settled: bool | None = None
    statistic: Literal["request_percentile", "window_mean"] = "window_mean"
    calibration: Literal["testbed", "default"] = "default"
    rule: Literal["interval", "rank"] = "interval"
    rank_shift: float | None = None


class Report(Strict):
    decision: Literal["fixed", "improved", "no_action", "cannot_fix"]
    cause_class: CauseClass
    summary: str
    evidence_ids: list[str]
    culprit_knob: str = ""


def metric_value(window: WindowMetrics, tenant: str, metric: str) -> float | None:
    if tenant == "host":
        return getattr(window.host, metric, None)
    data = window.tenants.get(tenant)
    if data is None:
        return None
    return getattr(data, metric, None)


ScreenLabel = Literal["worth_confirming", "looks_harmful", "unclear", "not_estimable"]


class ScreenDesign(Strict):
    seed: int
    rows: list[list[int]]


class ScreenRun(Strict):
    row: list[int]
    windows: list[WindowMetrics]
    censored: bool = False


class ScreenSideEffect(Strict):
    tenant: str
    metric: str
    effect_pct: float
    z: float
    flagged: bool


class CandidateResult(Strict):
    index: int
    label: ScreenLabel
    reason: str = ""
    effect_pct: float | None = None
    se_pct: float | None = None
    ci_low_pct: float | None = None
    ci_high_pct: float | None = None
    z: float | None = None
    censored_runs: int = 0
    side_effects: list[ScreenSideEffect] = Field(default_factory=list)
    harms_other_tenants: bool = False


class ScreenResult(Strict):
    candidates: list[CandidateResult]
    ranking: list[int]
    runs: int
    censored_runs: int
    windows_analysed: int
    note: str
