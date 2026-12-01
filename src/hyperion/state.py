from typing import Any, Literal

from pydantic import BaseModel, Field

from hyperion.models import CauseClass, ChangeSet, KnobValue, Report, Task, Verdict

HypothesisStatus = Literal["open", "supported", "refuted"]


class Evidence(BaseModel):
    id: str
    tool: str
    args: dict[str, Any]
    result: Any


class Hypothesis(BaseModel):
    id: str
    statement: str
    cause_class: CauseClass
    status: HypothesisStatus
    evidence_ids: list[str]


class AppliedChange(BaseModel):
    id: str
    knob: str
    target: str
    old: KnobValue
    new: KnobValue
    committed: bool = False
    reverted: bool = False


class Experiment(BaseModel):
    id: str
    change_set: ChangeSet
    change_ids: list[str] = Field(default_factory=list)
    gate_reasons: list[str] = Field(default_factory=list)
    review: dict[str, Any] | None = None
    verdict: Verdict | None = None
    status: Literal["rejected", "measured", "committed", "reverted", "guard_reverted"] = "rejected"


class EpisodeState:
    def __init__(self, task: Task):
        self.task = task
        self.evidence: dict[str, Evidence] = {}
        self.hypotheses: dict[str, Hypothesis] = {}
        self.experiments: dict[str, Experiment] = {}
        self.changes: dict[str, AppliedChange] = {}
        self.baseline: dict[tuple[str, str], KnobValue] = {}
        self.current: dict[tuple[str, str], KnobValue] = {}
        self.report: Report | None = None
        self.notes: list[str] = []

    def _next(self, prefix: str, table: dict) -> str:
        return f"{prefix}{len(table) + 1}"

    def add_evidence(self, tool: str, args: dict[str, Any], result: Any) -> str:
        eid = self._next("E", self.evidence)
        self.evidence[eid] = Evidence(id=eid, tool=tool, args=args, result=result)
        return eid

    def missing_evidence(self, ids: list[str]) -> list[str]:
        return [i for i in ids if i not in self.evidence]

    def upsert_hypothesis(
        self,
        statement: str,
        cause_class: CauseClass,
        status: HypothesisStatus,
        evidence_ids: list[str],
        hypothesis_id: str | None = None,
    ) -> str:
        missing = self.missing_evidence(evidence_ids)
        if missing:
            raise ValueError(f"unknown evidence ids: {missing}")
        if hypothesis_id is not None and hypothesis_id not in self.hypotheses:
            raise ValueError(
                f"unknown hypothesis id: {hypothesis_id}. To add a new hypothesis, pass an empty hypothesis_id; the id is assigned and returned to you."
            )
        hid = hypothesis_id or self._next("H", self.hypotheses)
        self.hypotheses[hid] = Hypothesis(
            id=hid,
            statement=statement,
            cause_class=cause_class,
            status=status,
            evidence_ids=evidence_ids,
        )
        return hid

    def new_experiment(self, change_set: ChangeSet) -> Experiment:
        xid = self._next("X", self.experiments)
        exp = Experiment(id=xid, change_set=change_set)
        self.experiments[xid] = exp
        return exp

    def measured_experiments(self) -> int:
        return sum(1 for e in self.experiments.values() if e.status != "rejected")

    def record_baseline(self, knob: str, target: str, value: KnobValue) -> None:
        self.baseline.setdefault((knob, target), value)
        self.current.setdefault((knob, target), value)

    def record_change(self, knob: str, target: str, old: KnobValue, new: KnobValue) -> str:
        self.record_baseline(knob, target, old)
        cid = self._next("C", self.changes)
        self.changes[cid] = AppliedChange(id=cid, knob=knob, target=target, old=old, new=new)
        self.current[(knob, target)] = new
        return cid

    def mark_reverted(self, change_id: str) -> AppliedChange:
        ch = self.changes[change_id]
        ch.reverted = True
        ch.committed = False
        self.current[(ch.knob, ch.target)] = ch.old
        return ch

    def committed_changes(self) -> list[AppliedChange]:
        return [c for c in self.changes.values() if c.committed and not c.reverted]

    def view(self) -> dict[str, Any]:
        return {
            "hypotheses": [h.model_dump() for h in self.hypotheses.values()],
            "experiments": [
                {
                    "id": e.id,
                    "status": e.status,
                    "changes": [c.model_dump() for c in e.change_set.changes],
                    "prediction": e.change_set.prediction.model_dump(),
                    "verdict": e.verdict.model_dump() if e.verdict else None,
                    "gate_reasons": e.gate_reasons,
                }
                for e in self.experiments.values()
            ],
            "committed_changes": [c.model_dump() for c in self.committed_changes()],
            "evidence_ids": list(self.evidence),
        }
