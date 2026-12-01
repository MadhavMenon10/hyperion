import argparse
import csv
import itertools
import json
import math
import random
import sys
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from hyperion.guard import baseline_means, check_window, watches_for
from hyperion.models import TenantMetrics, WindowMetrics
from hyperion.scenario import load_scenario

SEG = 3
EXPERIMENTS = 6
ALPHA = 0.05
SCREEN_ALPHA = 0.20
GUARD_MAX_HARM_PCT = 20.0
GUARD_MODES = ("today", "two", "off", "real1", "real2")
GUARD_LABELS = {"today": "today_1_window", "two": "2_in_a_row", "off": "off", "real1": "real_1_window", "real2": "real_2_in_a_row"}
DESIGNS = {
    3: (3, []),
    4: (3, ["0*1*2"]),
    5: (4, ["0*1*2*3"]),
    6: (4, ["0*1*2", "1*2*3"]),
    8: (4, ["1*2*3", "0*2*3", "0*1*2", "0*1*3"]),
}
COLUMNS = [
    "state", "L", "guard", "k", "ranking", "scenario", "strategy", "useful_commit", "false_commit",
    "mean_gain_pct", "best_gain_pct", "windows", "harm_windows", "guard_trips",
]

CONFIG = {"L": 24, "guard": "today", "task": None, "watches": None, "goal": None}


def configure(windows, guard, task=None, watches=None):
    CONFIG["L"] = windows
    CONFIG["guard"] = guard
    CONFIG["task"] = task
    CONFIG["watches"] = watches
    CONFIG["goal"] = task.goal if task is not None else None


def budget():
    return EXPERIMENTS * CONFIG["L"]


def one_window_guard():
    return math.log(1.20) if CONFIG["guard"] in ("today", "two") else float("inf")


def load(state, data_dir):
    ys, wins = [], []
    with open(Path(data_dir) / f"{state}.jsonl") as fh:
        for line in fh:
            if '"op": "window"' not in line:
                continue
            data = json.loads(line)["data"]
            v = data["tenants"]["t1"].get("p99_us")
            if v:
                ys.append(math.log(v))
                wins.append(WindowMetrics.model_validate(data))
    h = len(ys) // 2
    return (np.array(ys[:h]), wins[:h]), (np.array(ys[h:]), wins[h:])


@dataclass
class Truth:
    main: list
    pairs: dict = field(default_factory=dict)

    def effect(self, on):
        on = set(on)
        e = sum(self.main[i] for i in on)
        for (i, j), v in self.pairs.items():
            if i in on and j in on:
                e += v
        return e


def scenarios(k):
    z = [0.0] * k
    lg = math.log
    out = {}
    out["none"] = Truth(list(z))
    t = list(z)
    t[0] = lg(0.53)
    out["fix47"] = Truth(t)
    t = list(z)
    t[0] = lg(0.80)
    out["fix20"] = Truth(t)
    t = list(z)
    t[0] = lg(0.53)
    t[1] = lg(1.40)
    out["fix47+harm40"] = Truth(t)
    t = list(z)
    t[0] = lg(0.53)
    t[1] = -lg(0.53)
    out["fix47+harm_cancel"] = Truth(t)
    out["synergy_pair"] = Truth(list(z), {(0, 1): lg(0.53)})
    t = list(z)
    t[0] = lg(0.53)
    t[1] = lg(0.53)
    out["redundant_pair"] = Truth(t, {(0, 1): -lg(0.53)})
    t = list(z)
    t[0] = t[1] = t[2] = lg(0.90)
    out["three_small10"] = Truth(t)
    return out


def best_effect(truth, k):
    best = 0.0
    for r in (1, 2, 3):
        for s in itertools.combinations(range(k), r):
            best = min(best, truth.effect(s))
    return best


class Trace:
    def __init__(self, ys, start, wins=None):
        self.ys, self.pos, self.wins = ys, start, wins
        self.last = None

    def take(self):
        v = self.ys[self.pos]
        self.last = self.wins[self.pos] if self.wins is not None else None
        self.pos += 1
        return v


def shifted(win, eff):
    goal = CONFIG["goal"]
    if eff == 0.0:
        return win
    tenant = win.tenants[goal.tenant]
    fields = dict(tenant.__dict__)
    fields[goal.metric] = fields[goal.metric] * math.exp(eff)
    tenants = {**win.tenants, goal.tenant: TenantMetrics.model_construct(**fields)}
    return WindowMetrics.model_construct(window=win.window, tenants=tenants, host=win.host, latency_hist=None)


def run_segments(trace, segs, truth, base_on, guard_ref=None):
    rows, used, harm_exp = [], 0, 0
    prev = None
    ref = guard_ref
    real = CONFIG["guard"] in ("real1", "real2")
    in_a_row = 2 if CONFIG["guard"] == "real2" else 1
    two = CONFIG["guard"] == "two"
    guard = one_window_guard()
    harmed_before = set()
    for idx, (on, label) in enumerate(segs):
        cfg = frozenset(base_on) | on
        eff = truth.effect(cfg)
        base_eff = truth.effect(base_on)
        seg_all = []
        seg_wins = []
        prev_over = False
        if not on:
            harmed_before = set()
        for w in range(SEG):
            v = trace.take() + eff
            used += 1
            seg_all.append(v)
            if real:
                seg_wins.append(trace.last)
            if eff - base_eff > 0.03:
                harm_exp += 1
            if real:
                if ref is not None and on:
                    harmed = set(check_window(shifted(trace.last, eff), ref, GUARD_MAX_HARM_PCT))
                    streak_hit = harmed if in_a_row == 1 else harmed & harmed_before
                    harmed_before = harmed
                    if streak_hit:
                        return rows, used, True, harm_exp, ref
            else:
                over = ref is not None and on and v > ref + guard
                if over and (not two or prev_over):
                    return rows, used, True, harm_exp, ref
                prev_over = over
            if not (w == 0 and cfg != prev):
                rows.append((v, label, idx))
        prev = cfg
        if ref is None and not on:
            if real:
                ref = baseline_means(seg_wins, CONFIG["watches"])
            else:
                ref = math.log(np.mean(np.exp(seg_all)))
    return rows, used, False, harm_exp, ref


def ols_z(rows, cols):
    y = np.array([r[0] for r in rows])
    t = np.array([r[2] for r in rows], dtype=float)
    X = np.column_stack([np.ones(len(y)), (t - t.mean()) / (t.std() + 1e-9)] + [np.array([r[1][c] for r in rows], dtype=float) for c in range(cols)])
    beta, *_ = np.linalg.lstsq(X, y, rcond=None)
    resid = y - X @ beta
    dof = len(y) - X.shape[1]
    if dof < 1:
        return None, None
    s2 = resid @ resid / dof
    cov = s2 * np.linalg.pinv(X.T @ X)
    se = np.sqrt(np.clip(np.diag(cov), 0, None))[2:]
    b = beta[2:]
    z = b / np.where(se > 0, se, np.inf)
    return np.where(np.isfinite(z), z, np.inf), b


ABBA = [False, True, True, False]


def ab_experiment(trace, truth, base_on, test_on):
    L = CONFIG["L"]
    segs = []
    for _ in range(L // (SEG * 4)):
        segs += [(frozenset(test_on) if t else frozenset(), "new" if t else "old") for t in ABBA]
    rows, used, tripped, harm, _ = run_segments(trace, segs, truth, base_on)
    if tripped:
        return "worse", used, True, harm, None
    data = [(v, [1.0 if lab == "new" else 0.0], idx) for v, lab, idx in rows]
    z, b = ols_z(data, 1)
    return z[0], used, False, harm, b[0]


def design_matrix(k):
    nb, gens = DESIGNS[k]
    runs = []
    for bits in itertools.product([0, 1], repeat=nb):
        row = list(bits)
        for g in gens:
            idx = [int(c) for c in g.split("*")]
            row.append(1 - sum(1 - bits[i] for i in idx) % 2)
        runs.append(row)
    reps = max(1, (2 * CONFIG["L"]) // (SEG * len(runs)))
    return runs * reps


def screen(trace, truth, k, rng, members=None):
    members = list(range(k)) if members is None else members
    runs = design_matrix(len(members))
    order = runs[:]
    rng.shuffle(order)
    segs = [(frozenset(), "base")] + [(frozenset(members[i] for i, b in enumerate(r) if b), tuple(r)) for r in order]
    rows, used, harm, trips = [], 0, 0, 0
    first = run_segments(trace, segs[:1], truth, frozenset())
    rows += first[0]
    used += first[1]
    harm += first[3]
    ref = first[4]
    for idx, seg in enumerate(segs[1:], start=1):
        r, u, tripped, h, _ = run_segments(trace, [seg], truth, frozenset(), guard_ref=ref)
        used += u
        harm += h
        trips += tripped
        rows += [(v, lab, idx) for v, lab, _ in r]
    width = len(members)
    data = [(v, [0.0] * width if lab == "base" else [float(x) for x in lab], i) for v, lab, i in rows]
    z, _ = ols_z(data, width)
    return z, used, trips, harm


def calibrate(ys, k, rng, reps=3000, wins=None):
    zero = Truth([0.0] * k)
    zab, zs = [], []
    n = len(ys)
    L = CONFIG["L"]
    for _ in range(reps):
        start = rng.randrange(0, n - L - 1)
        tr = Trace(ys, start, wins)
        z, *_ = ab_experiment(tr, zero, frozenset(), {0})
        if z != "worse":
            zab.append(z)
    need = SEG * (len(design_matrix(k)) + 1)
    for _ in range(reps // 3):
        start = rng.randrange(0, n - need - 1)
        tr = Trace(ys, start, wins)
        z, *_ = screen(tr, zero, k, rng)
        if z is not None:
            zs.extend(z.tolist())
    return float(np.quantile(zab, ALPHA)), float(np.quantile(zs, SCREEN_ALPHA)), float(np.quantile(zs, 1 - SCREEN_ALPHA))


def ofat(trace, truth, order, th, rng, k, total):
    used = harm = trips = 0
    L = CONFIG["L"]
    for c in order:
        if total - used < L:
            break
        z, u, t, h, _ = ab_experiment(trace, truth, frozenset(), {c})
        used += u
        harm += h
        trips += t
        if z != "worse" and z < th[0]:
            return frozenset({c}), used, harm, trips
    return frozenset(), used, harm, trips


def pool(trace, truth, order, th, rng, k, total, fallback=False):
    used = harm = trips = 0
    L = CONFIG["L"]

    def test(s):
        nonlocal used, harm, trips
        z, u, t, h, _ = ab_experiment(trace, truth, frozenset(), set(s))
        used += u
        harm += h
        trips += t
        return z != "worse" and z < th[0]

    cand = list(order)
    if total - used >= L and test(cand):
        tested_alone = len(cand) == 1
        while len(cand) > 1 and total - used >= L:
            a, b = cand[: len(cand) // 2], cand[len(cand) // 2:]
            if test(a):
                cand, tested_alone = a, len(a) == 1
            else:
                cand, tested_alone = b, False
        if len(cand) == 1 and (tested_alone or (total - used >= L and test(cand))):
            return frozenset(cand), used, harm, trips
        return frozenset(), used, harm, trips
    if fallback:
        rest = total - used
        got, u, h, t = ofat(trace, truth, order, th, rng, k, rest)
        return got, used + u, harm + h, trips + t
    return frozenset(), used, harm, trips


def screen_confirm(trace, truth, order, th, rng, k, total, pairs=False):
    z, used, trips, harm = screen(trace, truth, k, rng)
    if z is None:
        return frozenset(), used, harm, trips
    cands = [int(i) for i in np.argsort(z) if z[i] < th[1]]
    return confirm(trace, truth, cands, th, total, used, harm, trips, pairs)


def confirm(trace, truth, cands, th, total, used, harm, trips, pairs):
    L = CONFIG["L"]

    def test(s):
        nonlocal used, harm, trips
        zz, u, t, h, _ = ab_experiment(trace, truth, frozenset(), set(s))
        used += u
        harm += h
        trips += t
        return zz != "worse" and zz < th[0]

    tried_pair = False
    for n, c in enumerate(cands):
        if total - used < L:
            break
        if test({c}):
            return frozenset({c}), used, harm, trips
        if pairs and not tried_pair and len(cands) > n + 1 and total - used >= L:
            tried_pair = True
            p = {c, cands[n + 1]}
            if test(p):
                return frozenset(p), used, harm, trips
    return frozenset(), used, harm, trips


def screen_windows(k):
    return SEG * (len(design_matrix(k)) + 1)


def screen_rescreen_confirm(trace, truth, order, th, rng, k, total, thresholds=None):
    L = CONFIG["L"]
    z, used, trips, harm = screen(trace, truth, k, rng)
    if z is None:
        return frozenset(), used, harm, trips
    helpful = [int(i) for i in np.argsort(z) if z[i] < th[1]]
    unclear = [int(i) for i in np.argsort(z) if th[1] <= z[i] <= th[2]]
    extra = []
    if unclear and len(unclear) >= 3 and total - used >= screen_windows(len(unclear)) + L:
        z2, u, t, h = screen(trace, truth, k, rng, members=unclear)
        used += u
        harm += h
        trips += t
        if z2 is not None:
            th2 = thresholds[len(unclear)] if thresholds else th
            extra = [unclear[i] for i in np.argsort(z2) if z2[i] < th2[1]]
            unclear = [c for c in unclear if c not in extra]
    elif unclear:
        extra = []
    ranked = helpful + extra + (unclear if len(unclear) < 3 or not extra else [])
    seen = []
    for c in ranked:
        if c not in seen:
            seen.append(c)
    return confirm(trace, truth, seen, th, total, used, harm, trips, True)


def strategies():
    total = budget()
    return {
        "one_at_a_time": lambda *a: ofat(*a, total),
        "pool_split": lambda *a: pool(*a, total),
        "pool_then_one": lambda *a: pool(*a, total, fallback=True),
        "screen_confirm": lambda *a: screen_confirm(*a, total),
        "screen_confirm_pairs": lambda *a: screen_confirm(*a, total, pairs=True),
        "screen_rescreen_confirm": lambda *a: screen_rescreen_confirm(*a, total, thresholds=CONFIG.get("sub_thresholds")),
    }


def ranking(k, truth, rng, good):
    order = list(range(k))
    rng.shuffle(order)
    if good:
        helpful = [i for i in range(k) if truth.main[i] < 0 or any(i in p for p in truth.pairs)]
        if helpful and rng.random() < 0.6:
            h = helpful[0]
            order.remove(h)
            order.insert(0, h)
    return order


def run(state, data_dir, windows, reps, guard, ks, scenarios_dir, out_path=None):
    task = None
    watches = None
    (cal, cal_wins), (ev, ev_wins) = load(state, data_dir)
    if guard in ("real1", "real2"):
        task = load_scenario(Path(scenarios_dir) / f"{state}.yaml").task
        watches = watches_for(task, cal_wins[:12])
    configure(windows, guard, task, watches)
    use_wins = guard in ("real1", "real2")
    rng = random.Random(sum(map(ord, state)) * 1000 + windows + {"today": 0, "two": 13, "off": 7, "real1": 21, "real2": 34}[guard])
    rows = []
    need = budget() + SEG
    sub = {}
    for sk in (3, 4, 5, 6):
        sub[sk] = calibrate(cal, sk, rng, wins=cal_wins if use_wins else None)
    CONFIG["sub_thresholds"] = sub
    for k in ks:
        th = sub[k] if k in sub else calibrate(cal, k, rng, wins=cal_wins if use_wins else None)
        for sname, truth in scenarios(k).items():
            best = best_effect(truth, k)
            for good in (True, False):
                for strat, fn in strategies().items():
                    useful = false = 0
                    eff_sum = used_sum = harm_sum = trip_sum = 0.0
                    for _ in range(reps):
                        start = rng.randrange(0, len(ev) - need)
                        tr = Trace(ev, start, ev_wins if use_wins else None)
                        order = ranking(k, truth, rng, good)
                        got, used, harm, trips = fn(tr, truth, order, th, rng, k)
                        e = truth.effect(got) if got else 0.0
                        eff_sum += e
                        used_sum += used
                        harm_sum += harm
                        trip_sum += trips
                        if got and e <= math.log(0.905):
                            useful += 1
                        if got and e > math.log(0.97):
                            false += 1
                    row = {
                        "state": state, "L": windows, "guard": GUARD_LABELS[guard], "k": k, "scenario": sname,
                        "ranking": "good" if good else "random", "strategy": strat,
                        "useful_commit": useful / reps, "false_commit": false / reps,
                        "mean_gain_pct": round((1 - math.exp(eff_sum / reps)) * 100, 1),
                        "best_gain_pct": round((1 - math.exp(best)) * 100, 1),
                        "windows": round(used_sum / reps, 1), "harm_windows": round(harm_sum / reps, 1),
                        "guard_trips": round(trip_sum / reps, 2),
                    }
                    rows.append(row)
                    print(json.dumps({**row, "thresholds": th}), flush=True)
    if out_path:
        new = not Path(out_path).exists()
        with open(out_path, "a", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=COLUMNS)
            if new:
                writer.writeheader()
            writer.writerows(rows)
    return rows


def main():
    p = argparse.ArgumentParser()
    p.add_argument("state", choices=["n1", "d2", "d4"])
    p.add_argument("--data", type=Path, required=True, help="folder with n1.jsonl, d2.jsonl and d4.jsonl calibration recordings")
    p.add_argument("--windows", type=int, default=24)
    p.add_argument("--reps", type=int, default=600)
    p.add_argument("--guard", choices=GUARD_MODES, default="today")
    p.add_argument("--ks", type=int, nargs="+", default=[4, 6, 8], choices=sorted(DESIGNS))
    p.add_argument("--scenarios", type=Path, default=Path("scenarios"), help="folder with n1.yaml, d2.yaml and d4.yaml, used by the real guard modes")
    p.add_argument("--csv", type=Path)
    args = p.parse_args()
    run(args.state, args.data, args.windows, args.reps, args.guard, args.ks, args.scenarios, args.csv)


if __name__ == "__main__":
    sys.exit(main())
