import os
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from hyperion.budget import LUMEN_COINS_PER_MTOK, UnpricedModel
from hyperion.llm import AnthropicLlm


class EndpointError(ValueError):
    pass


@dataclass(frozen=True)
class Endpoint:
    name: str
    base_url: str
    key_env: str
    fallbacks_allowed: bool
    strict_tools_allowed: bool


ENDPOINTS = {
    "anthropic": Endpoint("anthropic", "https://api.anthropic.com", "ANTHROPIC_API_KEY", True, True),
    # No /v1: the SDK appends it, and a /v1 suffix gives 404 on every request.
    "lumen": Endpoint("lumen", "https://lumen.computes.illinois.edu", "LUMEN_API_KEY", False, False),
}


def _stderr(message: str) -> None:
    print(message, file=sys.stderr)


def check_endpoint(name: str, model: str, env: Mapping[str, str] | None = None) -> Endpoint:
    """Fail before any call is made: unknown endpoint, missing key variable, or unpriced Lumen model."""
    env = os.environ if env is None else env
    ep = ENDPOINTS.get(name)
    if ep is None:
        raise EndpointError(f"unknown endpoint {name!r}; choose from {sorted(ENDPOINTS)}")
    if not env.get(ep.key_env):
        raise EndpointError(f"endpoint {name} needs the environment variable {ep.key_env}, which is not set")
    if name == "lumen" and model not in LUMEN_COINS_PER_MTOK:
        raise UnpricedModel(
            f"model {model!r} has no coin price in LUMEN_COINS_PER_MTOK; add its price from lumen.computes.illinois.edu/models before using it"
        )
    return ep


def build_llm(
    name: str,
    model: str,
    effort: str = "high",
    fallbacks: bool = True,
    strict_tools: bool = True,
    env: Mapping[str, str] | None = None,
    client_factory: Callable[..., Any] | None = None,
    log: Callable[[str], None] = _stderr,
) -> AnthropicLlm:
    env = os.environ if env is None else env
    ep = check_endpoint(name, model, env)
    forced = []
    if fallbacks and not ep.fallbacks_allowed:
        fallbacks = False
        forced.append("fallbacks off")
    if strict_tools and not ep.strict_tools_allowed:
        strict_tools = False
        forced.append("strict tools off")
    if forced:
        log(f"endpoint {name} forces {' and '.join(forced)} for model {model}")
    client = None
    if client_factory is not None:
        client = client_factory(base_url=ep.base_url, api_key=env[ep.key_env], timeout=600.0, max_retries=3)
    return AnthropicLlm(
        model=model,
        effort=effort,
        fallbacks=fallbacks,
        strict_tools=strict_tools,
        client=client,
        base_url=ep.base_url,
        api_key=env[ep.key_env],
        endpoint=name,
        key_env=ep.key_env,
    )
