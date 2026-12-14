#!/usr/bin/env python3
"""Validate the verdict rule on real recordings (design note, revision 4, section 14).

Run from the repo root:
  uv run python scripts/verdict_validate.py --recording calib-d2.jsonl --faulted run1.jsonl run2.jsonl --fixed fix1.jsonl fix2.jsonl

Inputs. --recording is a `hyperion record-calibration` file (RecordingBackend .jsonl with its summary .json beside it) or a
plain metrics.jsonl. --faulted and --fixed are one file per run, in either format. The first --skip-windows windows (default
20) after each reset are dropped from the recording and from these raw runs, by window number.

--qualify-json is a `hyperion qualify` output (PR 14), whose "runs" each carry "condition" (faulted, fixed or clean) and
"windows" (WindowMetrics dicts). Those windows are already past the reset spike: qualify drops windows numbered
design.skip_windows or below and then design.dropped_windows more, and saves only the measured ones, design.measured_window_numbers.
The script reads those three fields, reports them, and does not filter the saved windows again. If --skip-windows disagrees
with design.skip_windows it says so and uses the file's value. Analysis 1 cannot be computed from a qualify file, because
windows 1 to skip + dropped are not saved. A run's first 12 saved windows serve as its baseline, as a raw run's do.
A run whose window numbers have a gap is cut to its longest consecutive stretch, and the script says so.

What it reports, for the recording's state:
  1. The post-reset spike: the largest p99 in windows 17 to 20 against the median of windows 6 to 16, per input.
  2. Calibration pieces from the idle stretch (hyperion.verdictstats.piece_ratios, 12 preceding baseline windows each).
  3. Empirical false positives from rotated folds: each fold of contiguous pieces is tested against the maximum of the
     pieces outside it, leaving out the neighbours that share windows with the fold. Also first half against second half
     and the reverse, which shows drift. The target is 1/(m + 1).
  4. The baseline timing gap: the real early and late A/A pieces (same-value writes), each scored with the 12 baseline
     windows recorded at the start of the recording, as a live experiment is, and with its 12 preceding windows, as the
     calibration pieces are. Both are compared with the maximum of the idle pieces.
  5. Empirical power: pseudo experiments whose old arm is cut from real faulted windows and whose new arm is cut from real
     fixed windows, scored against the calibration; and the same with both arms from faulted windows, which should give
     about 1/(m + 1). Pseudo experiments reuse windows, so the number of distinct windows is reported next to every rate.
"""

import argparse
import json
import math
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from hyperion import verdictstats as vs
from hyperion.models import Goal, WindowMetrics, metric_value


def read_rows(path):
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]


def all_windows(path):
    rows = read_rows(path)
    if rows and "op" in rows[0]:
        return [WindowMetrics.model_validate(r["data"]) for r in rows if r.get("op") == "window"]
    return [WindowMetrics.model_validate(r) for r in rows]


def load_summary(path):
    summary = Path(path).with_suffix(".json")
    return json.loads(summary.read_text(encoding="utf-8")) if summary.exists() else None


def load_run(path, skip):
    return [w for w in all_windows(path) if w.window > skip]


def load_qualify(path):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    out = {"faulted": [], "fixed": [], "clean": []}
    for r in data.get("runs", []):
        windows = [WindowMetrics.model_validate(w) for w in r.get("windows", [])]
        if windows:
            out.setdefault(r["condition"], []).append(windows)
    return out, data.get("design") or {}


def longest_stretch(run):
    stretches = vs.contiguous_runs(run)
    return max(stretches, key=len), len(stretches) > 1


def qualify_notes(design, runs, explicit_skip, effective_skip):
    notes = []
    skip, dropped, span = design.get("skip_windows"), design.get("dropped_windows"), design.get("measured_window_numbers")
    if skip is None or dropped is None or span is None:
        notes.append("the qualify file has no design.skip_windows, dropped_windows and measured_window_numbers; its windows are used as saved")
        return notes
    if skip != effective_skip:
        which = "--skip-windows" if explicit_skip else "the default skip"
        notes.append(f"{which} is {effective_skip} but the qualify file was made with design.skip_windows {skip}; the file's value is used and its saved windows are not filtered again")
    lo, hi = span
    outside = sum(1 for r in runs if any(not lo <= w.window <= hi for w in r))
    if outside:
        notes.append(f"{outside} qualify runs hold windows outside design.measured_window_numbers [{lo}, {hi}]")
    return notes


def by_number(windows):
    return {w.window: w for w in windows}


def spike_line(label, windows, goal):
    p99 = {w.window: metric_value(w, goal.tenant, goal.metric) for w in windows}
    early = [p for n, p in p99.items() if 6 <= n <= 16 and p is not None]
    peak = [(n, p) for n, p in p99.items() if 17 <= n <= 20 and p is not None]
    if not early or not peak:
        return f"{label}: windows 6 to 20 not present"
    n, p = max(peak, key=lambda x: x[1])
    return f"{label}: largest p99 in windows 17 to 20 is {p / float(np.median(early)):.2f}x the median of windows 6 to 16 (window {n})"


def rank_stats(test, cal):
    thr = max(cal)
    return float(np.mean([t > thr for t in test])), len(test), len(cal)


def rotated_fp(ratios, folds, gap=1):
    """Each fold of contiguous pieces against the maximum of the others, leaving out the gap pieces on each side of the
    fold because they share windows with it (1 at stride T; more at a shorter stride)."""
    n = len(ratios)
    edges = np.linspace(0, n, folds + 1).astype(int)
    hits = tests = 0
    cal_sizes = []
    for f in range(folds):
        lo, hi = edges[f], edges[f + 1]
        cal = [r for j, r in enumerate(ratios) if j < lo - gap or j > hi - 1 + gap]
        if len(cal) < 5 or hi == lo:
            continue
        hits += sum(ratios[j] > max(cal) for j in range(lo, hi))
        tests += hi - lo
        cal_sizes.append(len(cal))
    return (float(hits / tests) if tests else None), int(tests), (float(np.mean(cal_sizes)) if cal_sizes else 0.0)


def half_split(ratios, gap=0):
    h = len(ratios) // 2
    first, second = ratios[:h], ratios[h + gap:]
    out = {}
    if len(first) >= 5 and len(second) >= 5:
        out["first half calibrates, second half tests"] = rank_stats(second, first)
        out["second half calibrates, first half tests"] = rank_stats(first, second)
    return out


def aa_ratios(summary, windows, goal, layout_b, statistic, baseline_numbers):
    """Real A/A pieces from the summary, scored with the recorded start baseline and with the 12 preceding windows."""
    numbered = by_number(windows)
    out = []
    for piece in summary.get("aa_pieces", []):
        numbers = sorted(piece["windows"]["old"] + piece["windows"]["new"])
        if not all(n in numbered for n in numbers) or len(numbers) != 4 * layout_b:
            continue
        exp = [numbered[n] for n in numbers]
        segs = vs.split_layout(exp, vs.layout_for(f"interleaved_b{layout_b}"))
        arms = vs.kept(segs)
        old, new = vs.arm_value(arms["old"], goal, statistic), vs.arm_value(arms["new"], goal, statistic)
        if old is None or new is None:
            continue
        effect = vs.relative_effect(old, new, goal.direction)
        start_base = [numbered[n] for n in baseline_numbers if n in numbered]
        preceding = [numbered[n] for n in range(numbers[0] - 12, numbers[0]) if n in numbered]
        row = {"piece": piece["piece"], "when": piece["when"], "effect_pct": round(effect, 2)}
        for name, base in (("start baseline", start_base), ("preceding windows", preceding)):
            spread = vs.baseline_spread_pct(base, goal) if len(base) >= 2 else None
            row[name] = None if not spread else effect / spread
        out.append(row)
    return out


def chunk(rng, windows, n):
    start = int(rng.integers(0, len(windows) - n + 1))
    return windows[start : start + n]


def pseudo_power(rng, runs_old, runs_new, baselines, b, goal, statistic, thr, n):
    layout = vs.layout_for(f"interleaved_b{b}")
    hits = 0
    used = set()
    for _ in range(n):
        old_run = runs_old[int(rng.integers(len(runs_old)))]
        new_run = runs_new[int(rng.integers(len(runs_new)))]
        o1, o2 = chunk(rng, old_run, b), chunk(rng, old_run, b)
        nw = chunk(rng, new_run, 2 * b)
        base = baselines[int(rng.integers(len(baselines)))]
        used.update(w.window for w in nw)
        segs = vs.split_layout(o1 + nw + o2, layout)
        arms = vs.kept(segs)
        old, new = vs.arm_value(arms["old"], goal, statistic), vs.arm_value(arms["new"], goal, statistic)
        spread = vs.baseline_spread_pct(base, goal)
        if old is None or new is None or not spread:
            continue
        hits += (vs.relative_effect(old, new, goal.direction) / spread) > thr
    return hits / n, len(used)


def se(p, n):
    return math.sqrt(max(p * (1 - p), 0.0) / n) if n else float("nan")


def validate(args):
    goal = Goal(tenant=args.tenant, metric=args.metric, direction=args.direction)
    report = {"inputs": {}, "notes": []}
    layout = vs.layout_for(f"interleaved_b{args.block_windows}")
    raw = all_windows(args.recording)
    summary = load_summary(args.recording)
    report["inputs"]["recording"] = {"path": str(args.recording), "windows": len(raw), "has_summary": summary is not None}
    explicit_skip = args.skip_windows is not None
    skip = args.skip_windows if explicit_skip else vs.SKIP_WINDOWS
    qualify_runs, design = {}, {}
    if args.qualify_json:
        qualify_runs, design = load_qualify(args.qualify_json)
    print("spike diagnostics (before the skip):")
    print("  " + spike_line(Path(args.recording).name, raw, goal))
    for path in (args.faulted or []) + (args.fixed or []):
        print("  " + spike_line(Path(path).name, all_windows(path), goal))
    if args.qualify_json:
        saved_from = (design.get("skip_windows") or 0) + (design.get("dropped_windows") or 0)
        unavailable = f"not available from qualify input (windows 1-{saved_from} not saved)" if design else "not available from qualify input (the windows before its measured range are not saved)"
        report["spike_qualify"] = unavailable
        print(f"  {Path(args.qualify_json).name}: {unavailable}")
        report["inputs"]["qualify"] = {
            "path": str(args.qualify_json),
            "skip_windows": design.get("skip_windows"),
            "dropped_windows": design.get("dropped_windows"),
            "measured_window_numbers": design.get("measured_window_numbers"),
            "runs": {k: len(v) for k, v in qualify_runs.items()},
        }
        for note in qualify_notes(design, [r for v in qualify_runs.values() for r in v], explicit_skip, skip):
            print(f"  note: {note}")
            report["notes"].append(note)

    idle = vs.load_recording(Path(args.recording), skip)
    statistic = vs.stretch_statistic(idle, goal) if idle else "window_mean"
    report["statistic"] = statistic
    ratios = vs.piece_ratios(idle, goal, layout, statistic, stride_divisor=args.stride_divisor)
    gap = vs.overlap_gap(layout, args.stride_divisor)
    report["pieces"] = len(ratios)
    report["stride_divisor"] = args.stride_divisor
    stride_note = "" if args.stride_divisor == 1 else f", stride T/{args.stride_divisor} ({gap} neighbouring pieces left out on each side of a test fold)"
    print(f"\nidle stretch: {len(idle)} windows after the skip, statistic {statistic}, {len(ratios)} calibration pieces{stride_note}")
    if len(ratios) < 6:
        need = vs.BASELINE_WINDOWS + sum(n for _, n in layout)
        msg = f"too few windows for calibration pieces: a piece needs {need} contiguous windows after the skip, and a useful calibration needs at least 19 pieces"
        print(msg)
        report["notes"].append(msg)
        return report
    fp, tests, cal = rotated_fp(ratios, args.folds, gap)
    report["rotated_fp"] = {"rate": fp, "tests": tests, "mean_calibration_pieces": cal, "target": 1 / (cal + 1) if cal else None}
    print(f"rotated folds: false positive rate {100 * fp:.1f}% over {tests} test pieces with about {cal:.0f} calibration pieces each (target {100 / (cal + 1):.1f}%, SE {100 * se(fp, tests):.1f})")
    for name, (rate, n_test, n_cal) in half_split(ratios, gap - 1).items():
        report.setdefault("half_splits", {})[name] = {"rate": rate, "tests": n_test, "calibration_pieces": n_cal}
        print(f"{name}: {100 * rate:.1f}% of {n_test} tests against {n_cal} calibration pieces (target {100 / (n_cal + 1):.1f}%)")

    thr = max(ratios)
    if summary and summary.get("aa_pieces"):
        base_nums = []
        b = summary.get("baseline_windows") or {}
        if b.get("first") is not None:
            base_nums = list(range(b["first"], b["last"] + 1))
        rows = aa_ratios(summary, raw, goal, args.block_windows, statistic, base_nums)
        report["aa"] = rows
        print(f"\nreal A/A pieces ({len(rows)}), ratio against the idle maximum {thr:.2f}:")
        for r in rows:
            sb, pw = r["start baseline"], r["preceding windows"]
            print(f"  piece {r['piece']} ({r['when']}): effect {r['effect_pct']:+.1f}%, ratio with the start baseline {sb if sb is None else round(sb, 2)}, with the preceding windows {pw if pw is None else round(pw, 2)}")
        for key in ("start baseline", "preceding windows"):
            vals = [r[key] for r in rows if r[key] is not None]
            if vals:
                print(f"  improved by the idle maximum with the {key}: {sum(v > thr for v in vals)} of {len(vals)}")

    faulted = list(qualify_runs.get("faulted", [])) + [load_run(p, skip) for p in args.faulted or []]
    fixed = list(qualify_runs.get("fixed", [])) + [load_run(p, skip) for p in args.fixed or []]
    cut = 0
    for runs in (faulted, fixed):
        for i, r in enumerate(runs):
            if r:
                runs[i], was_cut = longest_stretch(r)
                cut += was_cut
    if cut:
        msg = f"{cut} runs have a gap in their window numbers and were cut to their longest consecutive stretch"
        print(f"\nnote: {msg}")
        report["notes"].append(msg)
    need = 4 * args.block_windows
    faulted = [r for r in faulted if len(r) >= need]
    fixed = [r for r in fixed if len(r) >= 2 * args.block_windows]
    if faulted and fixed:
        rng = np.random.default_rng(args.seed)
        baselines = [r[: vs.BASELINE_WINDOWS] for r in faulted if len(r) >= vs.BASELINE_WINDOWS]
        power, distinct = pseudo_power(rng, faulted, fixed, baselines, args.block_windows, goal, statistic, thr, args.pseudo)
        null, distinct0 = pseudo_power(rng, faulted, faulted, baselines, args.block_windows, goal, statistic, thr, args.pseudo)
        report["power"] = {"rate": power, "pseudo_experiments": args.pseudo, "distinct_new_windows": distinct}
        report["faulted_vs_faulted"] = {"rate": null, "distinct_new_windows": distinct0}
        print(f"\npseudo experiments from real windows ({len(faulted)} faulted runs, {len(fixed)} fixed runs):")
        print(f"  power, new arm from fixed windows: {100 * power:.1f}% (SE {100 * se(power, distinct):.1f} if only the {distinct} distinct windows count)")
        print(f"  faulted against faulted: {100 * null:.1f}% (target about {100 / (len(ratios) + 1):.1f}%, {distinct0} distinct windows)")
    else:
        msg = f"no pseudo experiments: need faulted runs of at least {need} windows and fixed runs of at least {2 * args.block_windows} after the skip"
        print("\n" + msg)
        report["notes"].append(msg)
    return report


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--recording", type=Path, required=True)
    ap.add_argument("--faulted", type=Path, nargs="*")
    ap.add_argument("--fixed", type=Path, nargs="*")
    ap.add_argument("--qualify-json", type=Path)
    ap.add_argument("--tenant", default="t1")
    ap.add_argument("--metric", default="p99_us")
    ap.add_argument("--direction", choices=["minimize", "maximize"], default="minimize")
    ap.add_argument("--block-windows", type=int, default=3)
    ap.add_argument("--skip-windows", type=int, default=None, help=f"default {vs.SKIP_WINDOWS}; applies to the recording and raw runs, not to saved qualify windows")
    ap.add_argument("--folds", type=int, default=5)
    ap.add_argument("--stride-divisor", type=int, default=1, help="pieces advance by T divided by this (1: stride T; 3: stride T/3, allowed by section 14.6 when the recording is too short)")
    ap.add_argument("--pseudo", type=int, default=2000)
    ap.add_argument("--seed", type=int, default=20261129)
    ap.add_argument("--out", type=Path)
    args = ap.parse_args(argv)
    report = validate(args)
    if args.out:
        args.out.write_text(json.dumps(report, indent=1, default=str), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
