import argparse
import json
import sys
import time
from collections.abc import Sequence
from pathlib import Path

import yaml

from hyperion import testbeds
from hyperion.analysis import MixedTestbeds, analyze, load_grades, to_markdown
from hyperion.backend.kvm import KvmBackend, NullMetrics, load_testbed
from hyperion.backend.replay import RecordingBackend, ReplayBackend, recorded_skip
from hyperion.bench import (
    BenchPlan,
    build_tuner,
    refuse_heldout_plan,
    refuse_unusable_plan,
    run_bench,
)
from hyperion.budget import Limits
from hyperion.capture import capture_profile
from hyperion.catalog import load_catalog
from hyperion.checks import check_backend, restart_test
from hyperion.collector import HOST_TAIL_MAX_AGE_S, Collector, GuestTail, LoadgenTail
from hyperion.endpoints import ENDPOINTS, build_llm, check_endpoint
from hyperion.grader import grade
from hyperion.harness import EpisodeConfig, HeldOutRefused
from hyperion.llm import RecordingLlm, ScriptedLlm
from hyperion.models import Change, Goal, WindowMetrics, metric_value
from hyperion.noise import noise_study
from hyperion.qualify import (
    DEFAULT_RESETS,
    DEFAULT_SETTLE_WINDOWS,
    qualify,
    qualify_within_reset,
    scripted_within_reset,
)
from hyperion.record_calibration import record_calibration
from hyperion.scenario import load_scenario, scripted_backend
from hyperion.skip import DEFAULT_SKIP_WINDOWS
from hyperion.snapshot import snapshot_evidence
from hyperion.space import load_profile, resolve_profile
from hyperion.testbed import begin_reset, prepare, run_injector, run_undo
from hyperion.tuners import TUNERS
from hyperion.verdictstats import (
    DEFAULT_TESTBED_ID,
    SKIP_WINDOWS,
    STATES,
    Calibration,
    assign_state,
    build_calibration,
    experiment_shapes,
    final_problems,
    load_recording,
    stall_index,
)


def _common(p: argparse.ArgumentParser) -> None:
    p.add_argument("--backend", choices=["scripted", "kvm", "replay"], default="scripted")
    p.add_argument("--calibration", type=Path, help="per-testbed verdict calibration file built by `hyperion calibrate`; without it verdicts use the default rule")
    p.add_argument("--testbed", type=Path, help="testbed config for --backend kvm")
    p.add_argument("--replay-file", type=Path, help="backend.jsonl recorded by --record-backend, for --backend replay")
    p.add_argument("--recording-scenario", metavar="ID", help="the scenario id the replayed recording belongs to; needed for an LLM tuner when the recording has no scenario_id in its meta line and no audit.jsonl beside it")
    p.add_argument("--record-backend", action="store_true", help="record every metrics window, probe and knob access to backend.jsonl")
    p.add_argument("--llm", choices=["scripted", "anthropic"], default="scripted")
    p.add_argument("--script-dir", type=Path, help="scripted LLM transcripts named <scenario>_<role>.jsonl")
    p.add_argument("--endpoint", choices=sorted(ENDPOINTS), default="anthropic", help="where the engineer's model runs; lumen forces fallbacks and strict tools off")
    p.add_argument("--reviewer-endpoint", choices=sorted(ENDPOINTS), default=None, help="where the reviewer's model runs; default is --endpoint")
    p.add_argument("--model", default="claude-opus-5-5")
    p.add_argument("--reviewer-model", default="claude-opus-5-5")
    p.add_argument("--effort", default="high", choices=["low", "medium", "high", "xhigh", "max"])
    p.add_argument("--no-fallbacks", action="store_true")
    p.add_argument("--no-strict-tools", action="store_true")
    p.add_argument("--no-screening", action="store_true", help="do not offer screen_changes and leave step 5 out of the engineer prompt")
    p.add_argument("--record", action="store_true", help="record LLM responses so runs can be replayed")
    p.add_argument("--budget", type=int, default=6, help="experiments per episode")
    p.add_argument("--max-usd", type=float, default=3.0, help="spend limit per episode")
    p.add_argument("--max-coins", type=float, default=2.0, help="coin limit per episode, counted for calls on the lumen endpoint")
    p.add_argument("--max-llm-calls", type=int, default=80)
    p.add_argument("--max-seconds", type=float, default=1800.0)
    p.add_argument("--baseline-windows", type=int, default=12)
    p.add_argument(
        "--skip-windows",
        type=int,
        default=None,
        help="windows numbered this or below after the reset are measured and dropped before the baseline, the post-reset spike; default 20 on kvm, 0 on scripted, "
        "and for replay the skip the recording or its audit.jsonl records, else 0 with a warning",
    )
    p.add_argument("--block-windows", type=int, default=3)
    p.add_argument("--verdict-rule", choices=["interval", "rank"], default="interval", help="how an interleaved experiment is judged: the calibrated interval (default), or the mirrored-round rank rule in docs/verdict-rank-rule.md. It applies to every tuner")
    p.add_argument("--stable-windows", type=int, default=20)
    p.add_argument("--out", type=Path, default=Path("runs"))
    _testbeds_dir(p)


def _testbeds_dir(p: argparse.ArgumentParser) -> None:
    p.add_argument("--testbeds-dir", type=Path, default=None, help="per-testbed stock profiles and noise floors, testbeds/<id>/ (default testbeds in the working directory, the repo checkout)")


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="hyperion", description="LLM performance-engineering agent for multi-tenant KVM hosts")
    sub = p.add_subparsers(dest="command", required=True)
    names = ["hyperion", *TUNERS]

    run = sub.add_parser("run", help="run one tuner on one scenario")
    run.add_argument("--scenario", type=Path, required=True)
    run.add_argument("--tuner", choices=names, default="hyperion")
    run.add_argument("--final", action="store_true", help="a final run of a held-out scenario: without it, held-out scenarios are refused for LLM tuners; with it, a complete calibration for this testbed is required")
    _common(run)

    bench = sub.add_parser("bench", help="run tuners x scenarios x repeats, rotating tuner order")
    bench.add_argument("--scenarios", type=Path, nargs="+", required=True)
    bench.add_argument("--tuners", nargs="+", choices=names, required=True)
    bench.add_argument("--repeats", type=int, default=3)
    bench.add_argument("--max-total-usd", type=float, default=10.0, help="spend limit for the whole benchmark")
    bench.add_argument("--final", action="store_true", help="a final run: without it, held-out scenarios are refused for LLM tuners; with it (and for any held-out scenario), a complete calibration for this testbed is required")
    _common(bench)

    qual = sub.add_parser("qualify", help="check that a scenario's fault shows above noise and its reference fix recovers it")
    qual.add_argument("--scenario", type=Path, required=True)
    qual.add_argument("--clean", type=Path, required=True, help="the healthy scenario used for the noise floor")
    qual.add_argument("--design", choices=["within", "across"], default="within", help="within (default): every reset measures clean, faulted, fixed and clean again, and the verdict pools per-reset differences; across: the old design of decision 7, one condition per reset")
    qual.add_argument("--resets", type=int, default=DEFAULT_RESETS, help="within design: number of resets, at least 4")
    qual.add_argument("--settle-windows", type=int, default=DEFAULT_SETTLE_WINDOWS, help="within design: windows measured and not scored after each change inside a reset (injection, fix, restore)")
    qual.add_argument("--runs", type=int, default=6, help="across design: number of blocks, at least 6; each block runs one clean, one faulted and one fixed run in random order (3 x runs in all)")
    qual.add_argument("--attempt", type=int, default=1, help="attempt number for this scenario on this testbed; it sets the default seed and is recorded")
    qual.add_argument("--seed", type=int, help="across design: seed for the block orders; default is derived from the scenario id and --attempt")
    qual.add_argument("--windows", type=int, default=24, help="windows measured per run (across) or per scored segment (within); 24 matches the session 3 references")
    qual.add_argument("--skip-windows", type=int, default=20, help="windows numbered this or below after the reset are measured and dropped, the post-reset spike (default 20)")
    qual.add_argument("--backend", choices=["scripted", "kvm"], default="scripted")
    qual.add_argument("--testbed", type=Path)
    _testbeds_dir(qual)

    cal = sub.add_parser("calibrate", help="build the per-testbed verdict calibration from no-change recordings (metrics.jsonl stretches)")
    cal.add_argument("--out", type=Path, required=True)
    cal.add_argument("--testbed", type=Path, help="testbed config; its extra.testbed_id names the testbed")
    cal.add_argument("--testbed-id", help=f"testbed ID (default: testbed_id in --testbed, else the placeholder {DEFAULT_TESTBED_ID!r})")
    cal.add_argument("--tenant", default="t1")
    cal.add_argument("--metric", default="p99_us")
    cal.add_argument("--direction", choices=["minimize", "maximize"], default="minimize")
    cal.add_argument("--state", action="append", default=[], metavar="NAME=FILE", help=f"a no-change recording for one state, NAME in {', '.join(STATES)}; repeat for each state")
    cal.add_argument("--assign", action="append", default=[], metavar="SCENARIO=FILE[,FILE]", help="the scenario's qualification windows (one metrics file per faulted run); its state comes from the stall index")
    cal.add_argument("--block-windows", type=int, default=3, help="the design's block length, which fixes the default shapes interleaved_b<N> and before_after_w<2N>")
    cal.add_argument("--shape", action="append", default=[], help="design shape, for example interleaved_b3 or before_after_w6 (default: the interleaved and the restart-only shape for --block-windows)")
    cal.add_argument("--skip-windows", type=int, default=SKIP_WINDOWS, help="drop windows numbered this or below in each --state recording, the spike after a reset (default 20)")
    cal.add_argument("--stride-divisor", type=int, default=1, help="pieces advance by T divided by this (1: stride T; 3: stride T/3, which section 14.6 allows when a recording is too short)")

    noi = sub.add_parser("noise", help="repeat identical runs of a healthy scenario and report run-to-run variation per metric")
    noi.add_argument("--scenario", type=Path, required=True)
    noi.add_argument("--runs", type=int, default=10)
    noi.add_argument("--windows", type=int, default=24, help="windows averaged per run (24 matches the session 3 references)")
    noi.add_argument("--skip-windows", type=int, default=None, help=f"windows numbered this or below after each reset are measured and dropped, the post-reset spike (default {DEFAULT_SKIP_WINDOWS})")
    noi.add_argument("--backend", choices=["scripted", "kvm"], default="scripted")
    noi.add_argument("--testbed", type=Path)
    noi.add_argument("--out", type=Path)

    col = sub.add_parser("collect", help="write one metrics window every 5 s for the KVM backend")
    col.add_argument("--testbed", type=Path, required=True)
    col.add_argument("--loadgen-file", type=Path)
    col.add_argument("--tail", action="append", default=[], metavar="tenant=path", help="tail a host JSONL metrics file for a tenant (repeatable); lines need a unix `ts` and count only while it is under 12 s old")
    col.add_argument("--guest-tail", action="append", default=[], metavar="tenant=path", help="tail a guest JSONL metrics file inside the tenant VM (repeatable)")
    col.add_argument("--latency-tenant", default="t1")
    col.add_argument("--windows", type=int)

    cap = sub.add_parser("capture-stock", help="read every live catalog knob on the testbed and print it as a profile")
    cap.add_argument("--testbed", type=Path, required=True)
    cap.add_argument("--out", type=Path, help="write the profile YAML here instead of stdout")

    chk = sub.add_parser("check-backend", help="read, rewrite unchanged and re-read every knob, and run every probe, on the testbed")
    chk.add_argument("--testbed", type=Path, required=True)
    chk.add_argument("--probe-vm", default="t1")
    chk.add_argument("--out", type=Path, help="write the full JSON report here")
    chk.add_argument("--restart-test", action="append", default=[], metavar="KNOB=VALUE", help="also write a restart-only knob on --probe-vm, restart the service, verify it, then restore it")

    ana = sub.add_parser("analyze", help="evaluate the four success criteria from benchmark results")
    ana.add_argument("--results", type=Path, nargs="+", required=True, help="results.jsonl files written by bench")
    ana.add_argument("--scenarios", type=Path, default=Path("scenarios"))
    ana.add_argument("--out", type=Path, help="write a markdown report here; JSON goes next to it")
    ana.add_argument("--rate-rule", choices=["point", "lower_bound"], default="point", help="criteria 1 and 3 pass on the point estimate (decision 6, default) or on the Wilson lower bound")
    ana.add_argument("--testbed-id", metavar="ID", help="keep only the records from this testbed (e.g. madhav-1 or najam-1)")
    _testbeds_dir(ana)
    ana.add_argument("--one-shot-rule", choices=["interval", "point"], default="interval", help="criterion 1 beats the one-shot LLM only if the difference interval excludes zero (default), or on the point estimate")

    snap = sub.add_parser("snapshot-evidence", help="reset, inject a scenario, then record metrics, every probe and every knob for offline replay")
    snap.add_argument("--scenario", type=Path, required=True)
    snap.add_argument("--windows", type=int, default=12)
    snap.add_argument("--skip-windows", type=int, default=None, help=f"windows numbered this or below after the reset are recorded but not counted, the post-reset spike (default {DEFAULT_SKIP_WINDOWS}); written to the recording's meta header")
    snap.add_argument("--backend", choices=["scripted", "kvm"], default="scripted")
    snap.add_argument("--testbed", type=Path)
    snap.add_argument("--out", type=Path, required=True)

    cal = sub.add_parser("record-calibration", help="reset and inject a scenario, skip the first windows, then record A/A pieces around a long idle stretch")
    cal.add_argument("--scenario", type=Path, required=True)
    cal.add_argument("--skip-windows", type=int, default=20, help="windows measured but not recorded right after reset and inject, to leave out the post-reset spike")
    cal.add_argument("--baseline-windows", type=int, default=12, help="windows recorded after the skip and before the first A/A piece, so early pieces have a baseline in front of them")
    cal.add_argument("--idle-windows", type=int, default=500, help="windows recorded with nothing changed (500 = about 42 minutes)")
    cal.add_argument("--aa-pieces", type=int, default=6, help="old/new/new/old pieces where 'new' is the same value as 'old'; half before the idle stretch, half after")
    cal.add_argument("--block-windows", type=int, default=3)
    cal.add_argument("--backend", choices=["scripted", "kvm"], default="scripted")
    cal.add_argument("--testbed", type=Path)
    cal.add_argument("--out", type=Path, required=True, help="recording file (.jsonl); a summary is written next to it as .json")
    _testbeds_dir(cal)

    knobs = sub.add_parser("knobs", help="list the knob catalog")
    knobs.add_argument("--layer", choices=["host", "guest", "app"])
    return p


def _skip_windows(args) -> tuple[int, str]:
    if args.skip_windows is not None:
        return args.skip_windows, "flag"
    if args.backend == "kvm":
        return DEFAULT_SKIP_WINDOWS, "default"
    if args.backend == "scripted":
        return 0, "default"
    if args.replay_file is None:
        raise SystemExit("--backend replay needs --replay-file")
    found = recorded_skip(args.replay_file)
    if found is not None:
        return found
    print(
        f"warning: {args.replay_file} records no skip (no meta header, and no baseline event with skip_windows in an audit.jsonl beside it), "
        "so it predates the post-reset skip; using --skip-windows 0",
        file=sys.stderr,
    )
    return 0, "legacy"


def _config(args) -> EpisodeConfig:
    skip, source = _skip_windows(args)
    limits = Limits(
        max_experiments=args.budget,
        max_llm_calls=args.max_llm_calls,
        max_usd=args.max_usd,
        max_coins=args.max_coins,
        max_seconds=args.max_seconds,
    )
    return EpisodeConfig(
        baseline_windows=args.baseline_windows,
        skip_windows=skip,
        skip_source=source,
        block_windows=args.block_windows,
        stable_windows=args.stable_windows,
        screening=not args.no_screening,
        final=args.final,
        limits=limits,
        calibration=_load_calibration(args),
        verdict_rule=args.verdict_rule,
    )


def _load_calibration(args) -> Calibration | None:
    path = getattr(args, "calibration", None)
    return Calibration.load(path) if path else None


def _testbed_id(args) -> str:
    testbed = getattr(args, "testbed", None)
    if testbed is not None and testbed.exists():
        return load_testbed(testbed).testbed_id
    print(f"warning: no testbed config given, using the placeholder testbed id {DEFAULT_TESTBED_ID!r}", file=sys.stderr)
    return DEFAULT_TESTBED_ID


def _check_endpoints(args) -> None:
    roles = [(args.endpoint, args.model)]
    if "hyperion" in (getattr(args, "tuners", None) or [getattr(args, "tuner", None)]):
        roles.append((args.reviewer_endpoint or args.endpoint, args.reviewer_model))
    try:
        for endpoint, model in roles:
            check_endpoint(endpoint, model)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc


def _llm_factory(args):
    if args.llm == "anthropic":
        _check_endpoints(args)

    def make(role: str, scenario_id: str, run_dir: Path):
        if args.llm == "scripted":
            if args.script_dir is None:
                raise SystemExit("--llm scripted needs --script-dir")
            path = args.script_dir / f"{scenario_id.lower()}_{role}.jsonl"
            if not path.exists():
                raise SystemExit(f"missing scripted transcript {path}")
            return ScriptedLlm.from_jsonl(path)
        endpoint = (args.reviewer_endpoint or args.endpoint) if role == "reviewer" else args.endpoint
        model = args.reviewer_model if role == "reviewer" else args.model
        llm = build_llm(endpoint, model, args.effort, not args.no_fallbacks, not args.no_strict_tools)
        if args.record:
            return RecordingLlm(llm, run_dir / f"{role}_transcript.jsonl")
        return llm

    return make


def _backend_factory(args):
    if args.backend == "scripted":
        return scripted_backend
    if args.backend == "replay":
        if args.replay_file is None:
            raise SystemExit("--backend replay needs --replay-file")
        return lambda scenario: ReplayBackend(args.replay_file, skip_windows=args.skip_windows, scenario_id=args.recording_scenario)
    if args.testbed is None:
        raise SystemExit("--backend kvm needs --testbed")
    testbed = load_testbed(args.testbed)

    def make(scenario):
        prepare(testbed, scenario)
        return KvmBackend(testbed)

    return make


def _plan_testbed_id(args) -> str:
    if args.backend == "kvm":
        if args.testbed is None:
            raise SystemExit("--backend kvm needs --testbed")
        return load_testbed(args.testbed).testbed_id
    if args.backend == "replay":
        return testbeds.REPLAY
    return testbeds.SCRIPTED


def cmd_run(args) -> int:
    scenario = load_scenario(args.scenario)
    refuse_heldout_plan([scenario], [args.tuner], _config(args))
    if args.final:
        refusal = _final_refusal(args, [scenario])
        if refusal:
            print(refusal, file=sys.stderr)
            return 2
    run_id = f"{scenario.task.scenario_id}-{args.tuner}-{time.strftime('%Y%m%d-%H%M%S')}"
    out_dir = args.out / run_id
    refuse_unusable_plan(_plan_testbed_id(args), [args.tuner], out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    plan = BenchPlan([scenario], [args.tuner], 1, out_dir, _config(args), _backend_factory(args), _llm_factory(args))
    backend = plan.backend_factory(scenario)
    if args.record_backend:
        backend = RecordingBackend(backend, out_dir / "backend.jsonl")
    tuner = build_tuner(args.tuner, scenario, backend, load_catalog(), plan, out_dir, run_id, 0)
    result = tuner.run()
    g = grade(result, scenario)
    print(json.dumps({"run": run_id, "out_dir": str(out_dir), **g}, indent=1))
    return 0 if result["status"] == "reported" else 1


def _final_refusal(args, scenarios) -> str | None:
    problems = final_problems(
        _load_calibration(args),
        [(sc.task.scenario_id, sc.task.goal) for sc in scenarios],
        experiment_shapes(args.block_windows),
        _testbed_id(args),
    )
    return "refusing a final run:\n  " + "\n  ".join(problems) if problems else None


def cmd_bench(args) -> int:
    scenarios = [load_scenario(p) for p in args.scenarios]
    refuse_heldout_plan(scenarios, list(args.tuners), _config(args))
    if args.final:
        refusal = _final_refusal(args, scenarios)
        if refusal:
            print(refusal, file=sys.stderr)
            return 2
    out_dir = args.out / f"bench-{time.strftime('%Y%m%d-%H%M%S')}"
    plan = BenchPlan(
        scenarios, list(args.tuners), args.repeats, out_dir, _config(args), _backend_factory(args), _llm_factory(args), args.max_total_usd,
        args.record_backend, _plan_testbed_id(args),
    )
    outcome = run_bench(plan, load_catalog())
    print(json.dumps({"out_dir": str(out_dir), "total_usd": round(outcome["total_usd"], 4), "skipped": outcome["skipped"], "summary": outcome["summary"]}, indent=1))
    return 0


def cmd_calibrate(args) -> int:
    goal = Goal(tenant=args.tenant, metric=args.metric, direction=args.direction)
    stretches: dict[str, Sequence[WindowMetrics]] = {}
    for item in args.state:
        name, _, path = item.partition("=")
        if name not in STATES or not path:
            raise SystemExit(f"--state needs NAME=FILE with NAME one of {', '.join(STATES)}, got {item!r}")
        stretches[name] = load_recording(Path(path), args.skip_windows)
    if not stretches:
        raise SystemExit("give at least one --state NAME=FILE")
    assigned: dict[str, str] = {}
    indices: dict[str, float] = {}
    for item in args.assign:
        scenario_id, _, paths = item.partition("=")
        if not scenario_id or not paths:
            raise SystemExit(f"--assign needs SCENARIO=FILE[,FILE], got {item!r}")
        runs = [[v for v in (metric_value(w, goal.tenant, goal.metric) for w in load_recording(Path(p), 0)) if v is not None] for p in paths.split(",")]
        indices[scenario_id] = round(stall_index(runs), 4)
        assigned[scenario_id] = assign_state(indices[scenario_id])
    testbed_id = args.testbed_id or (_testbed_id(args) if args.testbed else DEFAULT_TESTBED_ID)
    shapes = args.shape or experiment_shapes(args.block_windows)
    try:
        calibration = build_calibration(testbed_id, goal, stretches, shapes, assigned, created=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), skip_windows=args.skip_windows, stride_divisor=args.stride_divisor)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    calibration.data["stall_indices"] = indices
    calibration.save(args.out)
    summary = {
        "out": str(args.out),
        "testbed_id": testbed_id,
        "shapes": {s: {st: {"ratios": e["pieces"], "windows": e["windows"], "false_positive_per_side": round(1 / (e["pieces"] + 1), 3)} for st, e in v["states"].items()} for s, v in calibration.data["shapes"].items()},
        "scenario_states": assigned,
        "stall_indices": indices,
    }
    print(json.dumps(summary, indent=1))
    return 0


def _drop_backlog(backend) -> int:
    return backend.metrics.drop_backlog()


def _qualify_within(args, scenario, clean) -> dict:
    catalog = load_catalog()
    if args.backend == "scripted":
        start_reset, inject = scripted_within_reset(scenario, catalog, scripted_backend)
        drop = lambda backend: 0
        undo = lambda backend: True
    else:
        if args.testbed is None:
            raise SystemExit("--backend kvm needs --testbed")
        testbed = load_testbed(args.testbed)

        def start_reset():
            begin_reset(testbed, scenario, clean)
            return KvmBackend(testbed)

        def inject(backend):
            run_injector(testbed, scenario)

        def undo(backend):
            return bool(run_undo(testbed, scenario))

        drop = _drop_backlog
    improve_fix = _expert_changes(scenario, catalog) if scenario.kind == "improve" and not scenario.reference_fix else None
    return qualify_within_reset(
        scenario, catalog, start_reset, inject, drop, undo, args.resets, args.windows, args.settle_windows, args.attempt, args.skip_windows,
        improve_fix=improve_fix,
    )


def _expert_changes(scenario, catalog) -> list[Change]:
    values = resolve_profile(load_profile("expert")["values"], catalog, scenario.task)
    return [Change(knob=knob, target=target, value=value) for (knob, target), value in sorted(values.items())]


def cmd_qualify(args) -> int:
    scenario = load_scenario(args.scenario)
    clean = load_scenario(args.clean)
    if args.design == "within":
        try:
            outcome = _qualify_within(args, scenario, clean)
        except ValueError as exc:
            raise SystemExit(str(exc)) from exc
        print(json.dumps(outcome, indent=1))
        return 0 if outcome["qualified"] is not False else 1
    settle = lambda: None
    if args.backend == "kvm":
        if args.testbed is None:
            raise SystemExit("--backend kvm needs --testbed")
        testbed = load_testbed(args.testbed)
        settle = lambda: time.sleep(testbed.warmup_s)
    try:
        outcome = qualify(scenario, clean, load_catalog(), _backend_factory(args), args.runs, args.windows, settle, args.attempt, args.seed, args.skip_windows)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    print(json.dumps(outcome, indent=1))
    return 0 if outcome["qualified"] is not False else 1


def cmd_noise(args) -> int:
    skip, _ = _skip_windows(args)
    try:
        outcome = noise_study(load_scenario(args.scenario), _backend_factory(args), args.runs, args.windows, skip)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    text = json.dumps(outcome, indent=1)
    if args.out:
        args.out.write_text(text, encoding="utf-8")
    print(text)
    return 0


def cmd_collect(args) -> int:
    testbed = load_testbed(args.testbed)
    backend = KvmBackend(testbed, metrics=NullMetrics())
    tails: dict[str, list] = {}

    def add(tenant: str, reader) -> None:
        tails.setdefault(tenant, []).append(reader)

    if args.loadgen_file is not None:
        add(args.latency_tenant, LoadgenTail(args.loadgen_file))
    for spec in args.tail:
        tenant, sep, path = spec.partition("=")
        if not sep:
            raise SystemExit(f"--tail expects tenant=path, got {spec!r}")
        add(tenant, LoadgenTail(Path(path), max_age_s=HOST_TAIL_MAX_AGE_S))
    for spec in args.guest_tail:
        tenant, sep, path = spec.partition("=")
        if not sep or tenant not in testbed.domains:
            raise SystemExit(f"--guest-tail expects tenant=path for a known tenant, got {spec!r}")
        add(tenant, GuestTail(backend.agent, testbed.domains[tenant], path))
    Collector(backend, tails, args.latency_tenant).run(testbed.metrics_file, args.windows)
    return 0


def cmd_capture_stock(args) -> int:
    testbed = load_testbed(args.testbed)
    values, skipped = capture_profile(KvmBackend(testbed, metrics=NullMetrics()), load_catalog(), sorted(testbed.domains))
    text = yaml.safe_dump(
        {
            "stock": {
                "source": f"Captured from the testbed on {time.strftime('%Y-%m-%d')} after make_vms.sh, before any injector.",
                "testbed_id": testbed.testbed_id,
                "values": values,
            }
        },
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
    backend = KvmBackend(testbed, metrics=NullMetrics())
    catalog = load_catalog()
    tests = []
    for item in args.restart_test:
        knob, _, value = item.partition("=")
        if not value.isdigit():
            print(f"--restart-test needs KNOB=INTEGER, got {item!r}", file=sys.stderr)
            return 2
        tests.append((knob, int(value)))
    report = check_backend(backend, catalog, sorted(testbed.domains), args.probe_vm)
    report["testbed_id"] = backend.testbed_id
    report["restart_tests"] = [restart_test(backend, catalog, args.probe_vm, k, v) for k, v in tests]
    for row in report["restart_tests"]:
        key = f"restart_test {row['status']}"
        report["summary"][key] = report["summary"].get(key, 0) + 1
    if args.out:
        args.out.write_text(json.dumps(report, indent=1, default=str), encoding="utf-8")
    print(json.dumps(report["summary"], indent=1))
    for row in report["knobs"] + report["probes"] + report["restart_tests"]:
        if row["status"] not in ("ok", "read_ok_not_written"):
            name = row.get("knob") or row.get("probe")
            print(f"{row['status']:<12} {name}@{row['target']}: {row.get('detail', '')}")
    bad = [r for r in report["knobs"] + report["probes"] + report["restart_tests"] if r["status"] in ("read_error", "write_error", "mismatch", "error", "failed")]
    return 1 if bad else 0


def cmd_analyze(args) -> int:
    scenarios = {}
    for path in sorted(args.scenarios.glob("*.yaml")):
        sc = load_scenario(path)
        scenarios[sc.task.scenario_id] = sc
    try:
        report = analyze(load_grades(args.results, args.testbeds_dir), scenarios, args.rate_rule, args.one_shot_rule, args.testbed_id)
    except MixedTestbeds as exc:
        print(exc, file=sys.stderr)
        return 2
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    if args.out:
        args.out.write_text(to_markdown(report), encoding="utf-8")
        args.out.with_suffix(".json").write_text(json.dumps(report, indent=1, default=str), encoding="utf-8")
    print(to_markdown(report))
    return 0


def cmd_snapshot_evidence(args) -> int:
    scenario = load_scenario(args.scenario)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    skip, source = (DEFAULT_SKIP_WINDOWS, "default") if args.skip_windows is None else (args.skip_windows, "flag")
    try:
        summary = snapshot_evidence(_backend_factory(args)(scenario), load_catalog(), scenario, args.out, args.windows, skip, source)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    print(json.dumps(summary, indent=1))
    return 0


def cmd_record_calibration(args) -> int:
    scenario = load_scenario(args.scenario)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    try:
        summary = record_calibration(
            _backend_factory(args)(scenario), load_catalog(), scenario, args.out, args.idle_windows, args.aa_pieces, args.block_windows, args.skip_windows,
            args.baseline_windows,
        )
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    args.out.with_suffix(".json").write_text(json.dumps(summary, indent=1, default=str), encoding="utf-8")
    print(json.dumps({k: v for k, v in summary.items() if k != "aa_pieces"}, indent=1, default=str))
    return 0


def cmd_knobs(args) -> int:
    for spec in load_catalog().all():
        if args.layer and spec.layer != args.layer:
            continue
        rng = spec.choices if spec.kind == "enum" else ([spec.minimum, spec.maximum] if spec.kind == "int" else "cpuset")
        print(f"{spec.name:30} {spec.layer:6} {spec.target:5} {spec.risk:7} {rng}")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        return _dispatch(args)
    except (HeldOutRefused, testbeds.Refused) as exc:
        print(exc, file=sys.stderr)
        return 2


def _dispatch(args) -> int:
    testbeds.use_dir(getattr(args, "testbeds_dir", None))
    if args.command == "run":
        return cmd_run(args)
    if args.command == "bench":
        return cmd_bench(args)
    if args.command == "qualify":
        return cmd_qualify(args)
    if args.command == "collect":
        return cmd_collect(args)
    if args.command == "noise":
        return cmd_noise(args)
    if args.command == "analyze":
        return cmd_analyze(args)
    if args.command == "snapshot-evidence":
        return cmd_snapshot_evidence(args)
    if args.command == "calibrate":
        return cmd_calibrate(args)
    if args.command == "record-calibration":
        return cmd_record_calibration(args)
    if args.command == "capture-stock":
        return cmd_capture_stock(args)
    if args.command == "check-backend":
        return cmd_check_backend(args)
    return cmd_knobs(args)


if __name__ == "__main__":
    sys.exit(main())
