import argparse
import math
import random
from pathlib import Path

import numpy as np
import sim


def rules():
    lg = math.log
    return {
        "today: 1 window >20%": lambda v, ref: next((i for i in range(len(v)) if v[i] > ref + lg(1.2)), None),
        "2 in a row >20%": lambda v, ref: next((i for i in range(1, len(v)) if v[i] > ref + lg(1.2) and v[i - 1] > ref + lg(1.2)), None),
        "3-window mean >20%": lambda v, ref: next((i for i in range(2, len(v)) if math.log(np.mean(np.exp(v[i - 2:i + 1]))) > ref + lg(1.2)), None),
        "2 in a row >20% or 1 >100%": lambda v, ref: next((i for i in range(len(v)) if v[i] > ref + lg(2.0) or (i and v[i] > ref + lg(1.2) and v[i - 1] > ref + lg(1.2))), None),
    }


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--data", type=Path, required=True, help="folder with n1.jsonl, d2.jsonl and d4.jsonl calibration recordings")
    args = p.parse_args()
    L = 24
    rng = random.Random(5)
    R = rules()
    for state in ("n1", "d2", "d4"):
        sim.configure(L, "today")
        (_, _), (ev, _) = sim.load(state, args.data)
        print(f"\n{state}: per 24-window experiment (ABBA x2: guard watches the 12 'new' windows against the first 3 'old' windows)")
        print("rule".ljust(30) + "no change: trips".rjust(18) + "harm +40%: caught".rjust(19) + " (median window)" + "harm +89%: caught".rjust(19) + " (median window)")
        for name, f in R.items():
            res = {}
            for harm in (0.0, math.log(1.4), math.log(1.89)):
                hits, when = 0, []
                for _ in range(4000):
                    s = rng.randrange(0, len(ev) - L - 1)
                    w = ev[s:s + L]
                    ref = math.log(np.mean(np.exp(w[0:3])))
                    new = np.concatenate([w[3:9], w[15:21]]) + harm
                    i = f(new, ref)
                    if i is not None:
                        hits += 1
                        when.append(i + 1)
                res[harm] = (hits / 4000, (np.median(when) if when else float("nan")))
            a, b, c = res.values()
            print(name.ljust(30) + f"{a[0]:18.1%}" + f"{b[0]:19.1%}" + f"{b[1]:16.0f}" + f"{c[0]:19.1%}" + f"{c[1]:16.0f}")


if __name__ == "__main__":
    main()
