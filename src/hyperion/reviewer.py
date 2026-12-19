import json
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from hyperion.audit import AuditLog
from hyperion.budget import Governor, estimate_tokens
from hyperion.catalog import Catalog
from hyperion.llm import LlmClient
from hyperion.models import ChangeSet
from hyperion.prompts import reviewer_system
from hyperion.state import EpisodeState, Screen


def available_probes() -> dict[str, str]:
    from hyperion.tools import PROBES

    return {name: f"({scope}) {text}" for name, (scope, text) in sorted(PROBES.items())}

REVIEW_TOOL = {
    "name": "submit_review",
    "description": "Submit your decision on the proposed experiment.",
    "input_schema": {
        "type": "object",
        "properties": {
            "decision": {"type": "string", "enum": ["approve", "reject", "need_evidence"]},
            "reasons": {"type": "string", "description": "Why, in two to four sentences."},
            "requested_probe": {"type": "string", "description": "The one probe that would settle the question, or an empty string."},
        },
        "required": ["decision", "reasons", "requested_probe"],
        "additionalProperties": False,
    },
}


class Review(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Literal["approve", "reject", "need_evidence"]
    reasons: str
    requested_probe: str


class Reviewer:
    def __init__(self, llm: LlmClient, catalog: Catalog, governor: Governor, audit: AuditLog, max_tokens: int = 8000, screening: bool = True):
        self.system = reviewer_system(screening)
        self.llm = llm
        self.catalog = catalog
        self.governor = governor
        self.audit = audit
        self.max_tokens = max_tokens

    def packet(self, change_set: ChangeSet, state: EpisodeState) -> dict[str, Any]:
        hyp = state.hypotheses.get(change_set.hypothesis_id)
        return {
            "goal": state.task.goal.model_dump(),
            "tenants": {k: v.model_dump() for k, v in state.task.tenants.items()},
            "reserved_host_cpus": state.task.reserved_cpus,
            "hypothesis": {"statement": hyp.statement, "cause_class": hyp.cause_class} if hyp else None,
            "prediction": change_set.prediction.model_dump(),
            "changes": [
                {
                    "knob": c.knob,
                    "target": c.target,
                    "current": state.current.get((c.knob, c.target)),
                    "proposed": c.value,
                }
                for c in change_set.changes
            ],
            "catalog": [self.catalog.get(c.knob).model_dump() for c in change_set.changes if self.catalog.get(c.knob)],
            "evidence": state.evidence_view(change_set.evidence_ids),
            "available_probes": available_probes(),
        }

    def screen_packet(self, screen: Screen, state: EpisodeState) -> dict[str, Any]:
        hypotheses = {}
        for hid in dict.fromkeys(screen.hypothesis_ids):
            hyp = state.hypotheses.get(hid)
            if hyp is not None:
                hypotheses[hid] = {"statement": hyp.statement, "cause_class": hyp.cause_class}
        return {
            "goal": state.task.goal.model_dump(),
            "tenants": {k: v.model_dump() for k, v in state.task.tenants.items()},
            "reserved_host_cpus": state.task.reserved_cpus,
            "candidates": [
                {
                    "knob": c.knob,
                    "target": c.target,
                    "current": state.current.get((c.knob, c.target)),
                    "proposed": c.value,
                    "hypothesis_id": hid,
                }
                for c, hid in zip(screen.candidates, screen.hypothesis_ids, strict=True)
            ],
            "hypotheses": hypotheses,
            "runs": len(screen.rows),
            "most_changes_in_one_run": max((sum(row) for row in screen.rows), default=0),
            "catalog": [spec.model_dump() for c in screen.candidates if (spec := self.catalog.get(c.knob))],
            "available_probes": available_probes(),
            "evidence": state.evidence_view(screen.evidence_ids),
        }

    def review_screen(self, screen: Screen, state: EpisodeState) -> Review:
        return self._review("Proposed screen:\n", self.screen_packet(screen, state))

    def review(self, change_set: ChangeSet, state: EpisodeState) -> Review:
        return self._review("Proposed experiment:\n", self.packet(change_set, state))

    def _review(self, heading: str, packet: dict[str, Any]) -> Review:
        messages = [{"role": "user", "content": heading + json.dumps(packet, indent=1, default=str)}]
        self.governor.before_llm_call(self.llm.model, self.max_tokens, estimate_tokens(self.system, REVIEW_TOOL, messages), self.llm.endpoint)
        resp = self.llm.create(self.system, messages, [REVIEW_TOOL], self.max_tokens)
        self.governor.after_llm_call(resp.model, resp.usage, self.llm.endpoint)
        self.audit.write("reviewer_call", stop_reason=resp.stop_reason, usage=vars(resp.usage), blocks=resp.blocks)
        if resp.stop_reason in ("refusal", "max_tokens"):
            return Review(decision="reject", reasons=f"reviewer stopped with {resp.stop_reason}", requested_probe="")
        for b in resp.blocks:
            if b["type"] == "tool_use" and b["name"] == "submit_review":
                try:
                    return Review.model_validate(b["input"])
                except ValidationError as exc:
                    return Review(decision="reject", reasons=f"invalid review: {exc.error_count()} errors", requested_probe="")
        return Review(decision="reject", reasons="reviewer gave no decision", requested_probe="")
