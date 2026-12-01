import json
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from hyperion.audit import AuditLog
from hyperion.budget import Governor, estimate_tokens
from hyperion.catalog import Catalog
from hyperion.llm import LlmClient
from hyperion.models import ChangeSet
from hyperion.prompts import REVIEWER_SYSTEM
from hyperion.state import EpisodeState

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
    def __init__(self, llm: LlmClient, catalog: Catalog, governor: Governor, audit: AuditLog, max_tokens: int = 8000):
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
            "evidence": {i: state.evidence[i].model_dump() for i in change_set.evidence_ids if i in state.evidence},
        }

    def review(self, change_set: ChangeSet, state: EpisodeState) -> Review:
        packet = self.packet(change_set, state)
        messages = [{"role": "user", "content": "Proposed experiment:\n" + json.dumps(packet, indent=1, default=str)}]
        self.governor.before_llm_call(self.llm.model, self.max_tokens, estimate_tokens(REVIEWER_SYSTEM, REVIEW_TOOL, messages), self.llm.endpoint)
        resp = self.llm.create(REVIEWER_SYSTEM, messages, [REVIEW_TOOL], self.max_tokens)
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
