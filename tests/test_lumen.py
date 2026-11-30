import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from hyperion import cli
from hyperion.backend.scripted import ScriptedBackend
from hyperion.budget import (
    LUMEN_COINS_PER_MTOK,
    BudgetExceeded,
    Governor,
    Limits,
    UnpricedModel,
    Usage,
    lumen_call_cost,
)
from hyperion.catalog import load_catalog
from hyperion.endpoints import ENDPOINTS, EndpointError, build_llm, check_endpoint
from hyperion.episode import Episode, EpisodeConfig
from hyperion.llm import AnthropicLlm, RecordingLlm, ScriptedLlm
from hyperion.scenario import load_scenario
from hyperion.tools import TOOL_DEFS

ROOT = Path(__file__).resolve().parents[1]
SCENARIO = ROOT / "examples" / "scenarios" / "d2_pin_collision.yaml"
SCRIPTS = ROOT / "examples" / "scripts"
MODEL = "nemotron-3-super-120b-a12b"
SECRET = "lumen-test-secret-value"


class FakeMessages:
    def __init__(self):
        self.params = None

    def create(self, **params):
        self.params = params
        return SimpleNamespace(
            content=[SimpleNamespace(type="text", text="ok")],
            stop_reason="end_turn",
            usage=SimpleNamespace(input_tokens=10, output_tokens=5, cache_read_input_tokens=0, cache_creation_input_tokens=0),
            model="some-upstream-name",
        )


def factory(seen):
    def make(**kwargs):
        seen.update(kwargs)
        return SimpleNamespace(messages=FakeMessages(), beta=SimpleNamespace(messages=FakeMessages()))

    return make


def test_lumen_endpoint_wires_base_url_and_key():
    seen = {}
    llm = build_llm("lumen", MODEL, env={"LUMEN_API_KEY": SECRET}, client_factory=factory(seen), log=lambda m: None)
    assert seen["base_url"] == "https://lumen.computes.illinois.edu"
    assert not seen["base_url"].endswith("/v1")
    assert seen["api_key"] == SECRET
    assert llm.endpoint == "lumen" and llm.model == MODEL


def test_anthropic_endpoint_wires_explicit_base_url_and_its_own_key():
    seen = {}
    llm = build_llm(
        "anthropic",
        "claude-opus-5-5",
        env={"ANTHROPIC_API_KEY": "a-key", "LUMEN_API_KEY": SECRET, "ANTHROPIC_BASE_URL": "https://elsewhere.example"},
        client_factory=factory(seen),
    )
    assert seen["base_url"] == "https://api.anthropic.com"
    assert seen["api_key"] == "a-key"
    assert llm.endpoint == "anthropic"
    assert llm.fallbacks is True and llm.strict_tools is True


def test_a_stray_base_url_in_the_environment_cannot_redirect_the_anthropic_endpoint(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://elsewhere.example")
    llm = build_llm("anthropic", "claude-opus-5-5", env={"ANTHROPIC_API_KEY": "a-key"})
    assert str(llm.client.base_url).rstrip("/") == "https://api.anthropic.com"


def test_lumen_forces_fallbacks_and_strict_tools_off_and_says_so():
    logged = []
    llm = build_llm("lumen", MODEL, fallbacks=True, strict_tools=True, env={"LUMEN_API_KEY": SECRET}, client_factory=factory({}), log=logged.append)
    assert llm.fallbacks is False and llm.strict_tools is False
    assert len(logged) == 1 and "fallbacks off" in logged[0] and "strict tools off" in logged[0]
    assert SECRET not in logged[0]
    llm.create("sys", [{"role": "user", "content": "hi"}], TOOL_DEFS[:1], 100)
    params = llm.client.messages.params
    assert "strict" not in params["tools"][0]
    assert llm.client.beta.messages.params is None


def test_lumen_asks_for_nothing_to_force_when_flags_are_already_off():
    logged = []
    build_llm("lumen", MODEL, fallbacks=False, strict_tools=False, env={"LUMEN_API_KEY": SECRET}, client_factory=factory({}), log=logged.append)
    assert logged == []


def test_a_missing_key_names_the_variable_and_never_prints_a_value():
    with pytest.raises(EndpointError) as exc:
        build_llm("lumen", MODEL, env={"ANTHROPIC_API_KEY": SECRET})
    assert "LUMEN_API_KEY" in str(exc.value)
    assert SECRET not in str(exc.value)
    with pytest.raises(EndpointError) as exc:
        check_endpoint("anthropic", "claude-opus-5-5", env={"LUMEN_API_KEY": SECRET})
    assert "ANTHROPIC_API_KEY" in str(exc.value) and SECRET not in str(exc.value)


def test_an_empty_key_counts_as_missing():
    with pytest.raises(EndpointError):
        check_endpoint("lumen", MODEL, env={"LUMEN_API_KEY": ""})


def test_an_unpriced_lumen_model_refuses_to_start():
    with pytest.raises(UnpricedModel) as exc:
        check_endpoint("lumen", "some-new-model", env={"LUMEN_API_KEY": SECRET})
    assert "some-new-model" in str(exc.value) and "LUMEN_COINS_PER_MTOK" in str(exc.value)


def test_the_anthropic_endpoint_keeps_the_fallback_price_for_unknown_models():
    check_endpoint("anthropic", "some-new-model", env={"ANTHROPIC_API_KEY": "k"})
    gov = Governor()
    gov.before_llm_call("some-new-model", 100, 100)
    gov.after_llm_call("some-new-model", Usage(input_tokens=1000, output_tokens=100))
    assert gov.usd > 0 and gov.coins == 0


def test_the_response_model_name_does_not_decide_the_lumen_price():
    llm = build_llm("lumen", MODEL, env={"LUMEN_API_KEY": SECRET}, client_factory=factory({}), log=lambda m: None)
    resp = llm.create("sys", [], [], 100)
    assert resp.model == MODEL


def test_all_listed_prices_are_present_and_positive():
    assert len(LUMEN_COINS_PER_MTOK) == 12
    assert all(i > 0 and o > 0 for i, o in LUMEN_COINS_PER_MTOK.values())
    assert LUMEN_COINS_PER_MTOK[MODEL] == (0.17, 0.76)
    assert set(ENDPOINTS) == {"anthropic", "lumen"}


def test_lumen_bills_cache_reads_at_the_input_rate_and_cache_writes_free():
    plain = lumen_call_cost(MODEL, Usage(input_tokens=1_000_000, output_tokens=1_000_000))
    assert plain == pytest.approx(0.17 + 0.76)
    cached = lumen_call_cost(MODEL, Usage(input_tokens=400_000, cache_read_input_tokens=600_000, cache_creation_input_tokens=900_000, output_tokens=1_000_000))
    assert cached == pytest.approx(plain)


def test_calls_are_charged_to_the_bucket_of_their_endpoint():
    gov = Governor()
    gov.after_llm_call(MODEL, Usage(input_tokens=1_000_000, output_tokens=100_000), "lumen")
    assert gov.coins == pytest.approx(0.17 + 0.076)
    assert gov.usd == 0
    gov.after_llm_call("claude-opus-5-5", Usage(input_tokens=1_000_000), "anthropic")
    assert gov.usd == pytest.approx(4.0)
    assert gov.coins == pytest.approx(0.17 + 0.076)
    summary = gov.summary()
    assert summary["usd"] == 4.0 and summary["coins"] == pytest.approx(0.246, abs=1e-4)


def test_the_coin_limit_stops_a_lumen_call_after_the_limit_is_reached():
    gov = Governor(limits=Limits(max_coins=0.5))
    gov.after_llm_call(MODEL, Usage(input_tokens=3_000_000), "lumen")
    with pytest.raises(BudgetExceeded, match="coin limit"):
        gov.before_llm_call(MODEL, 10, 10, "lumen")


def test_the_coin_limit_uses_the_pre_call_estimate():
    gov = Governor(limits=Limits(max_coins=0.05))
    with pytest.raises(BudgetExceeded, match="would pass the 0.05 coin limit"):
        gov.before_llm_call(MODEL, 100_000, 100_000, "lumen")
    gov.before_llm_call(MODEL, 100, 100, "lumen")


def test_the_default_coin_limit_is_two():
    assert Limits().max_coins == 2.0


def test_a_spent_coin_budget_does_not_block_the_anthropic_endpoint_and_the_reverse():
    gov = Governor(limits=Limits(max_coins=0.1, max_usd=1.0))
    gov.after_llm_call(MODEL, Usage(input_tokens=2_000_000), "lumen")
    gov.before_llm_call("claude-opus-5-5", 100, 100, "anthropic")
    gov.after_llm_call("claude-opus-5-5", Usage(input_tokens=1_000_000), "anthropic")
    with pytest.raises(BudgetExceeded, match="spend limit"):
        gov.before_llm_call("claude-opus-5-5", 100, 100, "anthropic")


def test_the_governor_refuses_an_unpriced_lumen_model():
    with pytest.raises(UnpricedModel):
        Governor().before_llm_call("some-new-model", 100, 100, "lumen")
    with pytest.raises(UnpricedModel):
        Governor().after_llm_call("some-new-model", Usage(input_tokens=1), "lumen")


def run_mixed_episode(tmp_path):
    scenario = load_scenario(SCENARIO)
    engineer = ScriptedLlm.from_jsonl(SCRIPTS / "d2_engineer.jsonl", model=MODEL)
    engineer.endpoint = "lumen"
    reviewer = ScriptedLlm.from_jsonl(SCRIPTS / "d2_reviewer.jsonl", model="claude-opus-5-5")
    reviewer.endpoint = "anthropic"
    for t in engineer.turns + reviewer.turns:
        t["usage"] = {"input_tokens": 2000, "output_tokens": 300}
    ep = Episode(scenario.task, ScriptedBackend(scenario.system), load_catalog(), engineer, reviewer, EpisodeConfig(baseline_windows=6, stable_windows=6), tmp_path)
    return ep.run()


def test_an_episode_with_a_lumen_engineer_and_a_claude_reviewer_splits_the_cost(tmp_path):
    result = run_mixed_episode(tmp_path)
    assert result["status"] == "reported"
    budget = result["budget"]
    assert budget["coins"] > 0 and budget["usd"] > 0


def test_provenance_names_both_endpoints_in_the_audit_and_the_result(tmp_path):
    result = run_mixed_episode(tmp_path)
    assert result["engineer_endpoint"] == "lumen" and result["reviewer_endpoint"] == "anthropic"
    assert result["engineer_model"] == MODEL and result["reviewer_model"] == "claude-opus-5-5"
    record = json.loads((tmp_path / "audit.jsonl").read_text().splitlines()[0])
    assert record["event"] == "episode_start"
    first = record["data"]
    assert first["engineer_endpoint"] == "lumen" and first["reviewer_endpoint"] == "anthropic"
    assert first["model"] == MODEL and first["reviewer_model"] == "claude-opus-5-5"
    saved = json.loads((tmp_path / "result.json").read_text())
    assert saved["engineer_endpoint"] == "lumen"


def test_an_episode_stops_on_its_coin_limit(tmp_path):
    scenario = load_scenario(SCENARIO)
    engineer = ScriptedLlm.from_jsonl(SCRIPTS / "d2_engineer.jsonl", model=MODEL)
    engineer.endpoint = "lumen"
    reviewer = ScriptedLlm.from_jsonl(SCRIPTS / "d2_reviewer.jsonl", model=MODEL)
    reviewer.endpoint = "lumen"
    for t in engineer.turns + reviewer.turns:
        t["usage"] = {"input_tokens": 400_000, "output_tokens": 100_000}
    config = EpisodeConfig(baseline_windows=6, stable_windows=6, limits=Limits(max_coins=0.3))
    result = Episode(scenario.task, ScriptedBackend(scenario.system), load_catalog(), engineer, reviewer, config, tmp_path).run()
    assert result["status"] == "budget_exhausted"
    assert "coin" in result["error"]


def test_scripted_and_recording_clients_report_an_endpoint(tmp_path):
    scripted = ScriptedLlm([])
    assert scripted.endpoint == "scripted"
    assert RecordingLlm(scripted, tmp_path / "rec.jsonl").endpoint == "scripted"
    assert AnthropicLlm(client=SimpleNamespace()).endpoint == "anthropic"


def parse(*extra):
    return cli._parser().parse_args(["run", "--scenario", "x.yaml", *extra])


def test_cli_defaults_and_flags():
    args = parse()
    assert args.endpoint == "anthropic" and args.reviewer_endpoint is None and args.max_coins == 2.0
    args = parse("--endpoint", "lumen", "--reviewer-endpoint", "anthropic", "--max-coins", "1.0")
    assert (args.endpoint, args.reviewer_endpoint, args.max_coins) == ("lumen", "anthropic", 1.0)
    assert cli._config(args).limits.max_coins == 1.0


def test_cli_reviewer_endpoint_defaults_to_the_engineer_endpoint(monkeypatch):
    monkeypatch.setenv("LUMEN_API_KEY", SECRET)
    made = []
    monkeypatch.setattr(cli, "build_llm", lambda endpoint, model, *a, **k: made.append((endpoint, model)) or SimpleNamespace(model=model, endpoint=endpoint))
    args = parse("--llm", "anthropic", "--endpoint", "lumen", "--model", MODEL, "--reviewer-model", MODEL)
    make = cli._llm_factory(args)
    make("engineer", "d2", Path("."))
    make("reviewer", "d2", Path("."))
    assert made == [("lumen", MODEL), ("lumen", MODEL)]
    made.clear()
    args = parse("--llm", "anthropic", "--endpoint", "lumen", "--reviewer-endpoint", "anthropic", "--model", MODEL)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "a-key")
    make = cli._llm_factory(args)
    make("engineer", "d2", Path("."))
    make("reviewer", "d2", Path("."))
    assert made == [("lumen", MODEL), ("anthropic", "claude-opus-5-5")]


def test_cli_stops_at_startup_when_the_key_is_missing(monkeypatch):
    monkeypatch.delenv("LUMEN_API_KEY", raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "a-key")
    args = parse("--llm", "anthropic", "--endpoint", "lumen", "--model", MODEL)
    with pytest.raises(SystemExit, match="LUMEN_API_KEY"):
        cli._llm_factory(args)


def test_cli_stops_at_startup_for_an_unpriced_lumen_model(monkeypatch):
    monkeypatch.setenv("LUMEN_API_KEY", SECRET)
    args = parse("--llm", "anthropic", "--endpoint", "lumen", "--model", "some-new-model", "--tuner", "one_shot_llm")
    with pytest.raises(SystemExit, match="LUMEN_COINS_PER_MTOK"):
        cli._llm_factory(args)


def test_scripted_llm_mode_ignores_both_endpoints(monkeypatch):
    monkeypatch.delenv("LUMEN_API_KEY", raising=False)
    args = parse("--llm", "scripted", "--script-dir", str(SCRIPTS), "--endpoint", "lumen", "--reviewer-endpoint", "lumen")
    llm = cli._llm_factory(args)("engineer", "D2", Path("."))
    assert llm.endpoint == "scripted"
