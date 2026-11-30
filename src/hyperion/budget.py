import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field

PRICES_PER_MTOK = {
    "claude-fable-5-2": (8.00, 40.00),
    "claude-opus-5-5": (4.00, 20.00),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-haiku-5-5": (0.10, 0.50),
}
FALLBACK_PRICE = (10.00, 50.00)
# Coins per million tokens (input, output), read from lumen.computes.illinois.edu/models on 2026-11-29.
# Lumen can change these prices; check the page before a long run.
LUMEN_COINS_PER_MTOK = {
    "nemotron-3-super-120b-a12b": (0.17, 0.76),
    "glm-5.3": (1.32, 4.25),
    "qwen3-coder-next": (0.23, 1.24),
    "deepseek-v4.1-flash-1017": (0.26, 0.93),
    "deepseek-v4-flash": (0.16, 0.37),
    "qwen3.8-27b": (0.36, 2.40),
    "qwen3.8-flash": (0.14, 0.45),
    "qwen3.6-35b-a3b": (0.19, 1.14),
    "gemma-4-31b-it": (0.17, 0.44),
    "beam-1.0": (0.33, 1.10),
    "ornith-1.0-35b": (0.05, 0.10),
    "muse-glimmer-30b": (0.32, 1.35),
}
CHARS_PER_TOKEN_FLOOR = 3
CACHE_WRITE_MULTIPLIER = 1.25
CACHE_READ_MULTIPLIER = 0.05


class BudgetExceeded(Exception):
    pass


class UnpricedModel(ValueError):
    pass


@dataclass
class Limits:
    max_experiments: int = 6
    max_llm_calls: int = 80
    max_usd: float = 3.00
    max_coins: float = 2.00
    max_seconds: float = 1800.0
    max_tool_calls: int = 150


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0


def call_cost(model: str, usage: Usage) -> float:
    price_in, price_out = PRICES_PER_MTOK.get(model, FALLBACK_PRICE)
    total = usage.input_tokens * price_in
    total += usage.cache_creation_input_tokens * price_in * CACHE_WRITE_MULTIPLIER
    total += usage.cache_read_input_tokens * price_in * CACHE_READ_MULTIPLIER
    total += usage.output_tokens * price_out
    return total / 1_000_000


def lumen_call_cost(model: str, usage: Usage) -> float:
    """Coins for one call. Lumen has no prompt caching: cached input bills at the input rate and cache writes are free."""
    price = LUMEN_COINS_PER_MTOK.get(model)
    if price is None:
        raise UnpricedModel(f"model {model!r} has no coin price in LUMEN_COINS_PER_MTOK; add its price before using it")
    price_in, price_out = price
    total = (usage.input_tokens + usage.cache_read_input_tokens) * price_in + usage.output_tokens * price_out
    return total / 1_000_000


@dataclass
class Governor:
    limits: Limits = field(default_factory=Limits)
    clock: Callable[[], float] = time.monotonic
    llm_calls: int = 0
    tool_calls: int = 0
    experiments: int = 0
    usd: float = 0.0
    coins: float = 0.0
    tokens_in: int = 0
    tokens_out: int = 0
    started: float | None = None

    def start(self) -> None:
        self.started = self.clock()

    def elapsed(self) -> float:
        if self.started is None:
            return 0.0
        return self.clock() - self.started

    def before_llm_call(self, model: str | None = None, max_tokens: int = 0, input_estimate: int = 0, endpoint: str = "anthropic") -> None:
        self._check_time()
        if self.llm_calls >= self.limits.max_llm_calls:
            raise BudgetExceeded(f"LLM call limit {self.limits.max_llm_calls} reached")
        if endpoint == "lumen":
            if model is not None and model not in LUMEN_COINS_PER_MTOK:
                raise UnpricedModel(f"model {model!r} has no coin price in LUMEN_COINS_PER_MTOK; add its price before using it")
            if self.coins >= self.limits.max_coins:
                raise BudgetExceeded(f"coin limit {self.limits.max_coins:.2f} reached")
            if model is not None:
                worst = lumen_call_cost(model, Usage(input_tokens=input_estimate, output_tokens=max_tokens))
                if self.coins + worst > self.limits.max_coins:
                    raise BudgetExceeded(
                        f"next call could cost up to {worst:.2f} coins, which would pass the {self.limits.max_coins:.2f} coin limit"
                    )
            return
        if self.usd >= self.limits.max_usd:
            raise BudgetExceeded(f"spend limit ${self.limits.max_usd:.2f} reached")
        if model is not None:
            worst = call_cost(model, Usage(input_tokens=input_estimate, output_tokens=max_tokens))
            if self.usd + worst > self.limits.max_usd:
                raise BudgetExceeded(
                    f"next call could cost up to ${worst:.2f}, which would pass the ${self.limits.max_usd:.2f} limit"
                )

    def after_llm_call(self, model: str, usage: Usage, endpoint: str = "anthropic") -> None:
        self.llm_calls += 1
        self.tokens_in += usage.input_tokens + usage.cache_read_input_tokens + usage.cache_creation_input_tokens
        self.tokens_out += usage.output_tokens
        if endpoint == "lumen":
            self.coins += lumen_call_cost(model, usage)
        else:
            self.usd += call_cost(model, usage)

    def before_tool_call(self) -> None:
        self._check_time()
        if self.tool_calls >= self.limits.max_tool_calls:
            raise BudgetExceeded(f"tool call limit {self.limits.max_tool_calls} reached")
        self.tool_calls += 1

    def experiments_left(self) -> int:
        return self.limits.max_experiments - self.experiments

    def take_experiment(self) -> None:
        if self.experiments >= self.limits.max_experiments:
            raise BudgetExceeded(f"experiment limit {self.limits.max_experiments} reached")
        self.experiments += 1

    def _check_time(self) -> None:
        if self.elapsed() > self.limits.max_seconds:
            raise BudgetExceeded(f"time limit {self.limits.max_seconds:.0f}s reached")

    def summary(self) -> dict:
        return {
            "llm_calls": self.llm_calls,
            "tool_calls": self.tool_calls,
            "experiments": self.experiments,
            "usd": round(self.usd, 4),
            "coins": round(self.coins, 4),
            "tokens_in": self.tokens_in,
            "tokens_out": self.tokens_out,
            "elapsed_s": round(self.elapsed(), 1),
        }


def estimate_tokens(*parts: object) -> int:
    text = "".join(p if isinstance(p, str) else json.dumps(p, default=str) for p in parts)
    return len(text) // CHARS_PER_TOKEN_FLOOR + 1
