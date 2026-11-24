import argparse
import json
import sys
import time
from pathlib import Path

from hyperion.budget import Limits
from hyperion.catalog import load_catalog
from hyperion.episode import Episode, EpisodeConfig
from hyperion.llm import AnthropicLlm, RecordingLlm, ScriptedLlm
from hyperion.scenario import load_scenario, scripted_backend


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="hyperion", description="LLM performance-engineering agent for multi-tenant KVM hosts")
    sub = p.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="run one episode on one scenario")
    run.add_argument("--scenario", type=Path, required=True)
    run.add_argument("--backend", choices=["scripted"], default="scripted")
    run.add_argument("--llm", choices=["scripted", "anthropic"], default="scripted")
    run.add_argument("--engineer-script", type=Path)
    run.add_argument("--reviewer-script", type=Path)
    run.add_argument("--model", default="claude-opus-5-5")
    run.add_argument("--reviewer-model", default="claude-opus-5-5")
    run.add_argument("--effort", default="high", choices=["low", "medium", "high", "xhigh", "max"])
    run.add_argument("--no-fallbacks", action="store_true")
    run.add_argument("--no-strict-tools", action="store_true")
    run.add_argument("--record", action="store_true", help="record LLM responses so the episode can be replayed")
    run.add_argument("--budget", type=int, default=6, help="experiments per episode")
    run.add_argument("--max-usd", type=float, default=3.0)
    run.add_argument("--max-llm-calls", type=int, default=80)
    run.add_argument("--max-seconds", type=float, default=1800.0)
    run.add_argument("--baseline-windows", type=int, default=12)
    run.add_argument("--block-windows", type=int, default=3)
    run.add_argument("--stable-windows", type=int, default=20)
    run.add_argument("--out", type=Path, default=Path("runs"))

    knobs = sub.add_parser("knobs", help="list the knob catalog")
    knobs.add_argument("--layer", choices=["host", "guest", "app"])
    return p


def _llms(args, out_dir: Path):
    if args.llm == "scripted":
        if not args.engineer_script or not args.reviewer_script:
            raise SystemExit("--llm scripted needs --engineer-script and --reviewer-script")
        return ScriptedLlm.from_jsonl(args.engineer_script), ScriptedLlm.from_jsonl(args.reviewer_script)
    common = {"effort": args.effort, "fallbacks": not args.no_fallbacks, "strict_tools": not args.no_strict_tools}
    engineer = AnthropicLlm(model=args.model, **common)
    reviewer = AnthropicLlm(model=args.reviewer_model, **common)
    if args.record:
        engineer = RecordingLlm(engineer, out_dir / "engineer_transcript.jsonl")
        reviewer = RecordingLlm(reviewer, out_dir / "reviewer_transcript.jsonl")
    return engineer, reviewer


def cmd_run(args) -> int:
    scenario = load_scenario(args.scenario)
    episode_id = f"{scenario.task.scenario_id}-{time.strftime('%Y%m%d-%H%M%S')}"
    out_dir = args.out / episode_id
    out_dir.mkdir(parents=True, exist_ok=True)
    engineer, reviewer = _llms(args, out_dir)
    limits = Limits(
        max_experiments=args.budget,
        max_llm_calls=args.max_llm_calls,
        max_usd=args.max_usd,
        max_seconds=args.max_seconds,
    )
    config = EpisodeConfig(
        baseline_windows=args.baseline_windows,
        block_windows=args.block_windows,
        stable_windows=args.stable_windows,
        limits=limits,
    )
    episode = Episode(
        scenario.task, scripted_backend(scenario), load_catalog(), engineer, reviewer, config, out_dir, episode_id
    )
    result = episode.run()
    report = result["report"] or {}
    score = (result["score"] or {}).get("goal_vs_baseline") or {}
    print(json.dumps({
        "episode": episode_id,
        "status": result["status"],
        "decision": report.get("decision"),
        "cause_class": report.get("cause_class"),
        "true_cause": scenario.true_cause,
        "goal_effect_pct": score.get("effect_pct"),
        "goal_outcome": score.get("outcome"),
        "budget": result["budget"],
        "out_dir": str(out_dir),
    }, indent=1))
    return 0 if result["status"] == "reported" else 1


def cmd_knobs(args) -> int:
    for spec in load_catalog().all():
        if args.layer and spec.layer != args.layer:
            continue
        rng = spec.choices if spec.kind == "enum" else ([spec.minimum, spec.maximum] if spec.kind == "int" else "cpuset")
        print(f"{spec.name:30} {spec.layer:6} {spec.target:5} {spec.risk:7} {rng}")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.command == "run":
        return cmd_run(args)
    return cmd_knobs(args)


if __name__ == "__main__":
    sys.exit(main())
