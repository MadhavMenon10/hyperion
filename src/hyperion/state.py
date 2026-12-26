from typing import Any, Literal

from pydantic import BaseModel, Field

from hyperion.models import (
    CauseClass,
    Change,
    ChangeSet,
    KnobValue,
    Report,
    ScreenResult,
    Task,
    Verdict,
)
from hyperion.reading import verdict_reading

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


class Screen(BaseModel):
    id: str
    candidates: list[Change]
    hypothesis_ids: list[str]
    evidence_ids: list[str]
    rationale: str = ""
    seed: int = 0
    rows: list[list[int]] = Field(default_factory=list)
    gate_reasons: list[str] = Field(default_factory=list)
    review: dict[str, Any] | None = None
    status: Literal["rejected", "measured", "stopped_by_guard"] = "rejected"
    result: ScreenResult | None = None
    windows_used: int = 0
    guard_trips: int = 0
    residue_pct: float | None = None
    settled: bool | None = None


class EpisodeState:
    def __init__(self, task: Task):
        self.task = task
        self.evidence: dict[str, Evidence] = {}
        self.hypotheses: dict[str, Hypothesis] = {}
        self.experiments: dict[str, Experiment] = {}
        self.screens: dict[str, Screen] = {}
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

    def citable_ids(self) -> list[str]:
        measured = [x.id for x in self.experiments.values() if x.verdict is not None]
        screened = [s.id for s in self.screens.values() if s.result is not None]
        return [*self.evidence, *measured, *screened]

    def missing_evidence(self, ids: list[str]) -> list[str]:
        known = set(self.citable_ids())
        return [i for i in ids if i not in known]

    def unknown_evidence_message(self, missing: list[str]) -> str:
        valid = self.citable_ids()
        return f"unknown evidence ids: {missing}. Valid ids: {', '.join(valid) if valid else 'none yet'}"

    def evidence_view(self, ids: list[str]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for i in ids:
            if i in self.evidence:
                out[i] = self.evidence[i].model_dump()
            elif i in self.experiments and self.experiments[i].verdict is not None:
                x = self.experiments[i]
                out[i] = {
                    "kind": "experiment",
                    "changes": [c.model_dump() for c in x.change_set.changes],
                    "prediction": x.change_set.prediction.model_dump(),
                    "verdict": x.verdict.model_dump() if x.verdict else None,
                    "reading": verdict_reading(x.verdict, self.task.goal) if x.verdict else None,
                }
            elif i in self.screens and self.screens[i].result is not None:
                s = self.screens[i]
                out[i] = {
                    "kind": "screen",
                    "candidates": [c.model_dump() for c in s.candidates],
                    "result": s.result.model_dump() if s.result else None,
                }
        return out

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
            raise ValueError(self.unknown_evidence_message(missing))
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

    def new_screen(self, candidates: list[Change], hypothesis_ids: list[str], evidence_ids: list[str], rationale: str, seed: int) -> Screen:
        sid = self._next("S", self.screens)
        screen = Screen(id=sid, candidates=candidates, hypothesis_ids=hypothesis_ids, evidence_ids=evidence_ids, rationale=rationale, seed=seed)
        self.screens[sid] = screen
        return screen

    def screens_view(self) -> dict[str, Any]:
        return {
            "count": sum(1 for s in self.screens.values() if s.status != "rejected"),
            "windows": sum(s.windows_used for s in self.screens.values()),
            "items": [
                {
                    "id": s.id,
                    "status": s.status,
                    "candidates": [c.model_dump() for c in s.candidates],
                    "windows_used": s.windows_used,
                    "guard_trips": s.guard_trips,
                    "residue_pct": s.residue_pct,
                    "settled": s.settled,
                    "gate_reasons": s.gate_reasons,
                    "ranking": s.result.ranking if s.result else None,
                    "labels": [c.label for c in s.result.candidates] if s.result else None,
                }
                for s in self.screens.values()
            ],
        }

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
