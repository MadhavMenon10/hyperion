import json
from pathlib import Path
from statistics import fmean
from typing import Any

from hyperion.testbeds import current_dir

SKIP = {"misses", "window"}
PROFILE_FOR: dict[tuple[str, ...], str] = {(): "default", ("fio",): "fio", ("kvlarge",): "kvlarge", ("kvhigh",): "kvhigh"}
BLOCK = 12
NOTE = (
    "This testbed with no fault, stock settings and the same workload on the goal tenant, measured over "
    "{windows} five-second windows. 'mean' is the long-run mean. 'range_of_12_window_means' is the lowest "
    "to highest mean of 12 consecutive windows, the same size as baseline_means, so a baseline mean "
    "outside it is unusual for this testbed. 'single_window_range' is the 10th to 90th percentile of "
    "single windows, for comparing one snapshot. The other tenants were idle in this reference, so a "
    "busy neighbor differs from it by design and is not a fault by itself; judge whether something is "
    "wrong by the goal tenant's metrics."
)


def profile_for(workloads: list[str] | tuple[str, ...]) -> str | None:
    return PROFILE_FOR.get(tuple(sorted(workloads)))


def _quantile(sorted_vals: list[float], q: float) -> float:
    i = min(len(sorted_vals) - 1, max(0, round(q * (len(sorted_vals) - 1))))
    return sorted_vals[i]


def summarize(windows: list[dict[str, Any]], block: int = BLOCK) -> dict[str, Any]:
    values: dict[str, dict[str, list[float]]] = {}
    for w in windows:
        rows = dict(w.get("tenants", {}))
        rows["host"] = w.get("host", {})
        for name, row in rows.items():
            for metric, v in row.items():
                if metric not in SKIP and isinstance(v, (int, float)) and not isinstance(v, bool):
                    values.setdefault(name, {}).setdefault(metric, []).append(float(v))
    out: dict[str, Any] = {}
    for name in sorted(values):
        out[name] = {}
        for metric in sorted(values[name]):
            series = values[name][metric]
            if len(series) != len(windows):
                continue
            means = [fmean(series[i:i + block]) for i in range(0, len(series) - block + 1, block)] or [fmean(series)]
            vals = sorted(series)
            out[name][metric] = {
                "mean": round(fmean(series), 2),
                f"range_of_{BLOCK}_window_means": [round(min(means), 2), round(max(means), 2)],
                "single_window_range": [round(_quantile(vals, 0.1), 2), round(_quantile(vals, 0.9), 2)],
            }
    return out


def build_profile(recording: Path) -> dict[str, Any]:
    meta = json.loads(recording.with_suffix(".json").read_text())
    first, last = meta["idle_windows"]["first"], meta["idle_windows"]["last"]
    windows = []
    for line in recording.read_text().splitlines():
        row = json.loads(line)
        if row.get("op") == "window" and first <= row["data"]["window"] <= last:
            windows.append(row["data"])
    if len(windows) != meta["idle_windows"]["count"]:
        raise ValueError(f"{recording}: found {len(windows)} measured windows, summary says {meta['idle_windows']['count']}")
    return {"windows": len(windows), "scenario_id": meta.get("scenario_id"), "metrics": summarize(windows)}


def load(testbed_id: str | None, workloads: list[str] | tuple[str, ...], directory: Path | None = None) -> dict[str, Any] | None:
    profile = profile_for(workloads)
    if testbed_id is None or profile is None:
        return None
    path = (directory or current_dir()) / testbed_id / "healthy.json"
    if not path.exists():
        return None
    data = json.loads(path.read_text())
    prof = data.get("profiles", {}).get(profile)
    if prof is None:
        return None
    return {"note": NOTE.format(windows=prof["windows"]), **prof["metrics"]}


def outside(means: dict[str, Any], reference: dict[str, Any] | None, goal_tenant: str | None = None) -> list[dict[str, Any]]:
    if not reference:
        return []
    flags = []
    for name, row in means.items():
        ref_row = reference.get(name)
        if not isinstance(ref_row, dict):
            continue
        for metric, value in row.items():
            ref = ref_row.get(metric)
            if not isinstance(ref, dict) or not isinstance(value, int | float):
                continue
            lo, hi = ref[f"range_of_{BLOCK}_window_means"]
            if lo <= value <= hi:
                continue
            flags.append({
                "metric": f"{name}.{metric}",
                "baseline_mean": value,
                "healthy_mean": ref["mean"],
                f"healthy_range_of_{BLOCK}_window_means": [lo, hi],
                "times_healthy_mean": round(value / ref["mean"], 2) if ref["mean"] else None,
            })
    return sorted(flags, key=lambda f: (f["metric"].split(".")[0] != goal_tenant, f["metric"]))
