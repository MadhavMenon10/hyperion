import argparse
import json
import logging
import random
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from statistics import fmean, median

from hyperion import verdictstats as vs
from hyperion.models import WindowMetrics
from hyperion.scenario import load_scenario

ROUNDS = [("old", 3), ("new", 6), ("old", 3), ("new", 3), ("old", 6), ("new", 3)]
SCORE = [("new", 3), ("old", 6), ("new", 3), ("old", 3), ("new", 6), ("old", 3)]
SKIP = 20


def episode_windows(path: Path) -> list[WindowMetrics]:
    out = []
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            if '"op": "window"' in line:
                w = WindowMetrics.model_validate(json.loads(line)["data"])
                if w.window > SKIP:
                    out.append(w)
    return out


def fixed_segments(path: Path) -> list[list[WindowMetrics]]:
    doc = json.loads(path.read_text(encoding="utf-8"))
    return [[WindowMetrics.model_validate(w) for w in r["windows"]] for r in doc["runs"] if r["condition"] == "fixed"]


def judge_two_rounds(segments, goal, floor):
    if not vs.worth_mirrored_round(segments[:3], goal, floor):
        return vs.judge_rank(segments[:3], goal, floor, mirrored=False), 12
    return vs.judge_rank(segments, goal, floor, mirrored=True), 24


def with_fix(segments, fixed, rng):
    total = sum(len(s.windows) for s in segments if s.arm == "new")
    source = rng.choice(fixed)
    start = rng.randrange(0, len(source) - total + 1)
    cursor = start
    out = []
    for s in segments:
        if s.arm == "old":
            out.append(s)
            continue
        out.append(vs.Segment("new", source[cursor : cursor + len(s.windows)]))
        cursor += len(s.windows)
    return out


def share(outcomes, wanted):
    return round(fmean(o == wanted for o in outcomes), 3) if outcomes else None


def check(job):
    logging.disable(logging.WARNING)
    scenario_path, episodes, qualify, calibration_path, draws, seed = job
    sc = load_scenario(scenario_path)
    goal, floor, sid = sc.task.goal, sc.task.noise_floor_pct, sc.task.scenario_id
    calibration = vs.Calibration.load(calibration_path) if calibration_path else None
    rng = random.Random(f"{seed}:{sid}")
    base = vs.BASELINE_WINDOWS
    length = base + vs.span(ROUNDS)
    fixed = fixed_segments(qualify) if qualify else []
    null: dict[str, list[str]] = {"rank": [], "interval": [], "score": []}
    power: dict[str, list[str]] = {"rank": [], "interval": []}
    used, effects = [], []

    def interval(segments, baseline):
        return vs.judge(segments, goal, floor, baseline, calibration=calibration, scenario_id=sid).outcome

    for path in episodes:
        for run in vs.contiguous_runs(episode_windows(path)):
            for start in range(len(run) - length + 1):
                baseline, rest = run[start : start + base], run[start + base :]
                segments = vs.split_layout(rest, ROUNDS, vs.SWITCH_GAP)
                verdict, windows = judge_two_rounds(segments, goal, floor)
                null["rank"].append(verdict.outcome)
                used.append(windows)
                null["interval"].append(interval(segments[:3], baseline))
                score = vs.split_layout(rest, SCORE, vs.SWITCH_GAP)
                null["score"].append(vs.judge_rank(score, goal, floor, mirrored=True).outcome)
                for _ in range(draws if fixed else 0):
                    treated = with_fix(segments, fixed, rng)
                    verdict, _ = judge_two_rounds(treated, goal, floor)
                    power["rank"].append(verdict.outcome)
                    power["interval"].append(interval(treated[:3], baseline))
                    effects.append(verdict.effect_pct)
    return {
        "scenario": sid,
        "split": sc.task.split,
        "testbed_calibration": bool(calibration),
        "pieces": len(null["rank"]),
        "false_improved": {k: share(v, "improved") for k, v in null.items()},
        "false_worse": {k: share(v, "worse") for k, v in null.items()},
        "mean_windows_no_change": round(fmean(used), 1) if used else None,
        "detects_reference_fix": {k: share(v, "improved") for k, v in power.items()} if fixed else None,
        "median_effect_pct": round(median(effects), 1) if effects else None,
    }


def main():
    p = argparse.ArgumentParser(description="False positives and power of the rank verdict rule against the interval rule, on recorded windows")
    p.add_argument("--results", type=Path, nargs="+", required=True, help="unpacked results folders holding episodes/")
    p.add_argument("--qualify", type=Path, nargs="*", default=[], help="qualification JSON files; the fixed windows supply the real fixes")
    p.add_argument("--calibration", type=Path, help="calibration file for the interval rule")
    p.add_argument("--scenarios", type=Path, default=Path("scenarios"))
    p.add_argument("--draws", type=int, default=2)
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--workers", type=int, default=3)
    args = p.parse_args()
    fixes = {json.loads(q.read_text(encoding="utf-8"))["scenario_id"]: q for q in args.qualify}
    found: dict[str, list[Path]] = {}
    for root in args.results:
        for path in sorted((root / "episodes").glob("**/backend.jsonl")):
            name = path.parent.name
            if "-do_nothing-" in name:
                found.setdefault(name.split("-")[0], []).append(path)
    jobs = [(args.scenarios / f"{sid.lower()}.yaml", paths, fixes.get(sid), args.calibration, args.draws, args.seed) for sid, paths in sorted(found.items())]
    with ProcessPoolExecutor(args.workers) as pool:
        for row in pool.map(check, jobs):
            print(json.dumps(row))


if __name__ == "__main__":
    main()
