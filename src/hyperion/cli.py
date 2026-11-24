import argparse
import json
import sys
import time
from pathlib import Path

import yaml

from hyperion.backend.kvm import KvmBackend, NullMetrics, load_testbed
from hyperion.bench import BenchPlan, build_tuner, run_bench
from hyperion.budget import Limits
from hyperion.capture import capture_profile
from hyperion.catalog import load_catalog
from hyperion.checks import check_backend
from hyperion.collector import Collector, LoadgenTail
from hyperion.grader import grade
from hyperion.harness import EpisodeConfig
from hyperion.llm import AnthropicLlm, RecordingLlm, ScriptedLlm
from hyperion.qualify import qualify
from hyperion.scenario import load_scenario, scripted_backend
from hyperion.testbed import prepare
from hyperion.tuners import TUNERS


def _common(p: argparse.ArgumentParser) -> None:
    p.add_argument("--backend", choices=["scripted", "kvm"], default="scripted")
    p.add_argument("--testbed", type=Path, help="testbed config for --backend kvm")
    p.add_argument("--llm", choices=["scripted", "anthropic"], default="scripted")
    p.add_argument("--script-dir", type=Path, help="scripted LLM transcripts named <scenario>_<role>.jsonl")
    p.add_argument("--model", default="claude-opus-5-5")
    p.add_argument("--reviewer-model", default="claude-opus-5-5")
    p.add_argument("--effort", default="high", choices=["low", "medium", "high", "xhigh", "max"])
    p.add_argument("--no-fallbacks", action="store_true")
    p.add_argument("--no-strict-tools", action="store_true")
    p.add_argument("--record", action="store_true", help="record LLM responses so runs can be replayed")
    p.add_argument("--budget", type=int, default=6, help="experiments per episode")
    p.add_argument("--max-usd", type=float, default=3.0, help="spend limit per episode")
    p.add_argument("--max-llm-calls", type=int, default=80)
    p.add_argument("--max-seconds", type=float, default=1800.0)
    p.add_argument("--baseline-windows", type=int, default=12)
    p.add_argument("--block-windows", type=int, default=3)
    p.add_argument("--stable-windows", type=int, default=20)
    p.add_argument("--out", type=Path, default=Path("runs"))


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="hyperion", description="LLM performance-engineering agent for multi-tenant KVM hosts")
    sub = p.add_subparsers(dest="command", required=True)
    names = ["hyperion", *TUNERS]

    run = sub.add_parser("run", help="run one tuner on one scenario")
    run.add_argument("--scenario", type=Path, required=True)
    run.add_argument("--tuner", choices=names, default="hyperion")
    _common(run)

    bench = sub.add_parser("bench", help="run tuners x scenarios x repeats, rotating tuner order")
    bench.add_argument("--scenarios", type=Path, nargs="+", required=True)
    bench.add_argument("--tuners", nargs="+", choices=names, required=True)
    bench.add_argument("--repeats", type=int, default=3)
    bench.add_argument("--max-total-usd", type=float, default=10.0, help="spend limit for the whole benchmark")
    _common(bench)

    qual = sub.add_parser("qualify", help="check that a scenario's fault shows above noise and its reference fix recovers it")
    qual.add_argument("--scenario", type=Path, required=True)
    qual.add_argument("--clean", type=Path, required=True, help="the healthy scenario used for the noise floor")
    qual.add_argument("--runs", type=int, default=3)
    qual.add_argument("--windows", type=int, default=12)
    qual.add_argument("--backend", choices=["scripted", "kvm"], default="scripted")
    qual.add_argument("--testbed", type=Path)

    col = sub.add_parser("collect", help="write one metrics window every 5 s for the KVM backend")
    col.add_argument("--testbed", type=Path, required=True)
    col.add_argument("--loadgen-file", type=Path, required=True)
    col.add_argument("--latency-tenant", default="t1")
    col.add_argument("--windows", type=int)

    cap = sub.add_parser("capture-stock", help="read every live catalog knob on the testbed and print it as a profile")
    cap.add_argument("--testbed", type=Path, required=True)
    cap.add_argument("--out", type=Path, help="write the profile YAML here instead of stdout")

    chk = sub.add_parser("check-backend", help="read, rewrite unchanged and re-read every knob, and run every probe, on the testbed")
    chk.add_argument("--testbed", type=Path, required=True)
    chk.add_argument("--probe-vm", default="t1")
    chk.add_argument("--out", type=Path, help="write the full JSON report here")

    knobs = sub.add_parser("knobs", help="list the knob catalog")
    knobs.add_argument("--layer", choices=["host", "guest", "app"])
    return p


def _config(args) -> EpisodeConfig:
    limits = Limits(
        max_experiments=args.budget,
        max_llm_calls=args.max_llm_calls,
        max_usd=args.max_usd,
        max_seconds=args.max_seconds,
    )
    return EpisodeConfig(
        baseline_windows=args.baseline_windows,
        block_windows=args.block_windows,
        stable_windows=args.stable_windows,
        limits=limits,
    )


def _llm_factory(args):
    def make(role: str, scenario_id: str, run_dir: Path):
        if args.llm == "scripted":
            if args.script_dir is None:
                raise SystemExit("--llm scripted needs --script-dir")
            path = args.script_dir / f"{scenario_id.lower()}_{role}.jsonl"
            if not path.exists():
                raise SystemExit(f"missing scripted transcript {path}")
            return ScriptedLlm.from_jsonl(path)
        model = args.reviewer_model if role == "reviewer" else args.model
        llm = AnthropicLlm(model=model, effort=args.effort, fallbacks=not args.no_fallbacks, strict_tools=not args.no_strict_tools)
        if args.record:
            return RecordingLlm(llm, run_dir / f"{role}_transcript.jsonl")
        return llm

    return make


def _backend_factory(args):
    if args.backend == "scripted":
        return scripted_backend
    if args.testbed is None:
        raise SystemExit("--backend kvm needs --testbed")
    testbed = load_testbed(args.testbed)

    def make(scenario):
        prepare(testbed, scenario)
        return KvmBackend(testbed)

    return make


def cmd_run(args) -> int:
    scenario = load_scenario(args.scenario)
    run_id = f"{scenario.task.scenario_id}-{args.tuner}-{time.strftime('%Y%m%d-%H%M%S')}"
    out_dir = args.out / run_id
    out_dir.mkdir(parents=True, exist_ok=True)
    plan = BenchPlan([scenario], [args.tuner], 1, out_dir, _config(args), _backend_factory(args), _llm_factory(args))
    tuner = build_tuner(args.tuner, scenario, plan.backend_factory(scenario), load_catalog(), plan, out_dir, run_id, 0)
    result = tuner.run()
    g = grade(result, scenario)
    print(json.dumps({"run": run_id, "out_dir": str(out_dir), **g}, indent=1))
    return 0 if result["status"] == "reported" else 1


def cmd_bench(args) -> int:
    scenarios = [load_scenario(p) for p in args.scenarios]
    out_dir = args.out / f"bench-{time.strftime('%Y%m%d-%H%M%S')}"
    plan = BenchPlan(
        scenarios, list(args.tuners), args.repeats, out_dir, _config(args), _backend_factory(args), _llm_factory(args), args.max_total_usd
    )
    outcome = run_bench(plan, load_catalog())
    print(json.dumps({"out_dir": str(out_dir), "total_usd": round(outcome["total_usd"], 4), "skipped": outcome["skipped"], "summary": outcome["summary"]}, indent=1))
    return 0


def cmd_qualify(args) -> int:
    scenario = load_scenario(args.scenario)
    clean = load_scenario(args.clean)
    settle = lambda: None
    if args.backend == "kvm":
        if args.testbed is None:
            raise SystemExit("--backend kvm needs --testbed")
        testbed = load_testbed(args.testbed)
        settle = lambda: time.sleep(testbed.warmup_s)
    outcome = qualify(scenario, clean, load_catalog(), _backend_factory(args), args.runs, args.windows, settle)
    print(json.dumps(outcome, indent=1))
    return 0 if outcome["qualified"] is not False else 1


def cmd_collect(args) -> int:
    testbed = load_testbed(args.testbed)
    backend = KvmBackend(testbed, metrics=NullMetrics())
    Collector(backend, LoadgenTail(args.loadgen_file), args.latency_tenant).run(testbed.metrics_file, args.windows)
    return 0


def cmd_capture_stock(args) -> int:
    testbed = load_testbed(args.testbed)
    values, skipped = capture_profile(KvmBackend(testbed, metrics=NullMetrics()), load_catalog(), sorted(testbed.domains))
    text = yaml.safe_dump(
        {"stock": {"source": f"Captured from the testbed on {time.strftime('%Y-%m-%d')} after make_vms.sh, before any injector.", "values": values}},
        sort_keys=False,
    )
    if args.out:
        args.out.write_text(text, encoding="utf-8")
    else:
        print(text)
    for line in skipped:
        print(f"skipped {line}", file=sys.stderr)
    return 0


def cmd_check_backend(args) -> int:
    testbed = load_testbed(args.testbed)
    report = check_backend(KvmBackend(testbed, metrics=NullMetrics()), load_catalog(), sorted(testbed.domains), args.probe_vm)
    if args.out:
        args.out.write_text(json.dumps(report, indent=1, default=str), encoding="utf-8")
    print(json.dumps(report["summary"], indent=1))
    for row in report["knobs"] + report["probes"]:
        if row["status"] not in ("ok", "read_ok_not_written"):
            name = row.get("knob") or row.get("probe")
            print(f"{row['status']:<12} {name}@{row['target']}: {row.get('detail', '')}")
    bad = [r for r in report["knobs"] + report["probes"] if r["status"] in ("read_error", "write_error", "mismatch", "error")]
    return 1 if bad else 0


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
    if args.command == "bench":
        return cmd_bench(args)
    if args.command == "qualify":
        return cmd_qualify(args)
    if args.command == "collect":
        return cmd_collect(args)
    if args.command == "capture-stock":
        return cmd_capture_stock(args)
    if args.command == "check-backend":
        return cmd_check_backend(args)
    return cmd_knobs(args)


if __name__ == "__main__":
    sys.exit(main())
