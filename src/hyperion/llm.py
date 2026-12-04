import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from hyperion.budget import Usage

FALLBACK_BETA = "server-side-fallback-2026-07-01"


class LlmError(Exception):
    def __init__(self, message: str, retryable: bool, auth: bool = False):
        super().__init__(message)
        self.retryable = retryable
        self.auth = auth


@dataclass
class LlmResponse:
    content: list[Any]
    blocks: list[dict[str, Any]]
    stop_reason: str
    usage: Usage
    model: str
    request_id: str | None = None
    notes: list[str] = field(default_factory=list)


class LlmClient(Protocol):
    model: str
    endpoint: str

    def create(self, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]], max_tokens: int) -> LlmResponse: ...


def _normalize(block: Any) -> dict[str, Any] | None:
    kind = getattr(block, "type", None) if not isinstance(block, dict) else block.get("type")
    get = (lambda k: block.get(k)) if isinstance(block, dict) else (lambda k: getattr(block, k, None))
    if kind == "text":
        return {"type": "text", "text": get("text") or ""}
    if kind == "tool_use":
        return {"type": "tool_use", "id": get("id"), "name": get("name"), "input": get("input") or {}}
    return None


NON_STRICT_TOOLS = frozenset({"screen_changes"})


class AnthropicLlm:
    def __init__(
        self,
        model: str = "claude-opus-5-5",
        effort: str = "high",
        fallbacks: bool = True,
        strict_tools: bool = True,
        timeout: float = 600.0,
        client: Any = None,
        base_url: str | None = None,
        api_key: str | None = None,
        endpoint: str = "anthropic",
        key_env: str = "ANTHROPIC_API_KEY",
    ):
        import anthropic

        self._anthropic = anthropic
        self.model = model
        self.endpoint = endpoint
        self.key_env = key_env
        self.base_url = base_url
        self.effort = effort
        self.fallbacks = fallbacks
        self.strict_tools = strict_tools
        self.client = client or anthropic.Anthropic(timeout=timeout, max_retries=3, base_url=base_url, api_key=api_key)

    def create(self, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]], max_tokens: int) -> LlmResponse:
        a = self._anthropic
        params: dict[str, Any] = {
            "model": self.model,
            "max_tokens": max_tokens,
            "system": system,
            "messages": messages,
            "output_config": {"effort": self.effort},
            "cache_control": {"type": "ephemeral"},
        }
        if tools:
            params["tools"] = [dict(t, strict=True) if self.strict_tools and t["name"] not in NON_STRICT_TOOLS else t for t in tools]
        try:
            if self.fallbacks:
                resp = self.client.beta.messages.create(betas=[FALLBACK_BETA], fallbacks="default", **params)
            else:
                resp = self.client.messages.create(**params)
        except a.RateLimitError as exc:
            raise LlmError(f"rate limited: {exc.message}", retryable=True) from exc
        except a.BadRequestError as exc:
            raise LlmError(f"bad request: {exc.message}", retryable=False) from exc
        except a.AuthenticationError as exc:
            raise LlmError(f"authentication failed: check {self.key_env}", retryable=False, auth=True) from exc
        except a.APIStatusError as exc:
            raise LlmError(f"API error {exc.status_code}", retryable=exc.status_code >= 500) from exc
        except a.APIConnectionError as exc:
            raise LlmError("connection error", retryable=True) from exc
        notes = []
        blocks = []
        for b in resp.content:
            if getattr(b, "type", None) == "fallback":
                notes.append("server-side fallback model continued this turn")
            norm = _normalize(b)
            if norm is not None:
                blocks.append(norm)
        u = resp.usage
        usage = Usage(
            input_tokens=u.input_tokens or 0,
            output_tokens=u.output_tokens or 0,
            cache_read_input_tokens=getattr(u, "cache_read_input_tokens", 0) or 0,
            cache_creation_input_tokens=getattr(u, "cache_creation_input_tokens", 0) or 0,
        )
        return LlmResponse(
            content=list(resp.content),
            blocks=blocks,
            stop_reason=resp.stop_reason or "end_turn",
            usage=usage,
            model=self.model if self.endpoint == "lumen" else (resp.model or self.model),
            request_id=getattr(resp, "_request_id", None),
            notes=notes,
        )


class ScriptedLlm:
    def __init__(self, turns: list[dict[str, Any]], model: str = "scripted"):
        self.turns = list(turns)
        self.model = model
        self.endpoint = "scripted"
        self.calls: list[dict[str, Any]] = []

    @classmethod
    def from_jsonl(cls, path: Path, model: str = "scripted") -> "ScriptedLlm":
        turns = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        return cls(turns, model=model)

    def create(self, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]], max_tokens: int) -> LlmResponse:
        self.calls.append({"messages": len(messages), "tools": [t["name"] for t in tools]})
        if not self.turns:
            turn = {"content": [{"type": "text", "text": "script exhausted"}], "stop_reason": "end_turn"}
        else:
            turn = self.turns.pop(0)
        content = turn["content"]
        blocks = [b for b in (_normalize(c) for c in content) if b is not None]
        usage = Usage(**turn.get("usage", {}))
        return LlmResponse(content=content, blocks=blocks, stop_reason=turn.get("stop_reason", "end_turn"), usage=usage, model=self.model)


class RecordingLlm:
    def __init__(self, inner: LlmClient, path: Path):
        self.inner = inner
        self.model = inner.model
        self.endpoint = inner.endpoint
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)

    def create(self, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]], max_tokens: int) -> LlmResponse:
        resp = self.inner.create(system, messages, tools, max_tokens)
        record = {
            "content": resp.blocks,
            "stop_reason": resp.stop_reason,
            "usage": vars(resp.usage),
        }
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record) + "\n")
        return resp
