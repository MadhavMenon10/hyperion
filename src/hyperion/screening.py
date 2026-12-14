import math
import random

from hyperion.guard import Watch
from hyperion.models import (
    CandidateResult,
    Goal,
    ScreenDesign,
    ScreenLabel,
    ScreenResult,
    ScreenRun,
    ScreenSideEffect,
    WindowMetrics,
    metric_value,
)

NOTE = (
    "Screen estimates ignore window-to-window correlation, so their intervals are too narrow. "
    "A screen ranks candidates for confirmation and cannot be committed. "
    "With no real effect, about half of screens still show at least one worth_confirming candidate by chance; only a confirmed propose_experiment counts."
)
MIN_CANDIDATES = 3
MAX_CANDIDATES = 6
HELPFUL_Z = 1.0
HARMFUL_Z = -1.0
Z_95 = 1.96
Z_CAP = 1000.0
SINGULAR = 1e-9

BASE_COLUMNS = {3: 3, 4: 3, 5: 4, 6: 4}
GENERATORS: dict[int, list[tuple[int, ...]]] = {3: [], 4: [(0, 1, 2)], 5: [(0, 1, 2, 3)], 6: [(0, 1, 2), (1, 2, 3)]}
REPLICATES = {3: 2, 4: 2, 5: 1, 6: 1}
LABEL_ORDER = {"worth_confirming": 0, "unclear": 1, "looks_harmful": 2, "not_estimable": 3}


def signed_rows(k: int) -> list[list[int]]:
    if k not in BASE_COLUMNS:
        raise ValueError(f"a screen needs {MIN_CANDIDATES} to {MAX_CANDIDATES} candidates, got {k}")
    rows = []
    for index in range(2 ** BASE_COLUMNS[k]):
        base = [1 if (index >> (BASE_COLUMNS[k] - 1 - c)) & 1 else -1 for c in range(BASE_COLUMNS[k])]
        row = list(base)
        for generator in GENERATORS[k]:
            product = 1
            for c in generator:
                product *= base[c]
            row.append(product)
        rows.append(row)
    return rows


def design_runs(k: int) -> int:
    if k not in BASE_COLUMNS:
        raise ValueError(f"a screen needs {MIN_CANDIDATES} to {MAX_CANDIDATES} candidates, got {k}")
    return 2 ** BASE_COLUMNS[k] * REPLICATES[k]


def design(k: int, seed: int) -> ScreenDesign:
    rows = [[(x + 1) // 2 for x in row] for row in signed_rows(k)] * REPLICATES[k]
    random.Random(seed).shuffle(rows)
    return ScreenDesign(seed=seed, rows=rows)


def _solve(a: list[list[float]], b: list[list[float]]) -> list[list[float]] | None:
    n = len(a)
    m = [list(a[i]) + list(b[i]) for i in range(n)]
    scale = max((abs(v) for row in a for v in row), default=1.0) or 1.0
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(m[r][col]))
        if abs(m[pivot][col]) < SINGULAR * scale:
            return None
        m[col], m[pivot] = m[pivot], m[col]
        for r in range(n):
            if r != col:
                factor = m[r][col] / m[col][col]
                if factor:
                    m[r] = [x - factor * y for x, y in zip(m[r], m[col], strict=True)]
    return [[m[i][n + j] / m[i][i] for j in range(len(b[0]))] for i in range(n)]


def _fit(x: list[list[float]], y: list[float]) -> tuple[list[float], list[float]] | None:
    p = len(x[0])
    dof = len(y) - p
    if dof < 1:
        return None
    xtx = [[sum(row[i] * row[j] for row in x) for j in range(p)] for i in range(p)]
    xty = [[sum(row[i] * v for row, v in zip(x, y, strict=True))] for i in range(p)]
    identity = [[1.0 if i == j else 0.0 for j in range(p)] for i in range(p)]
    inverse = _solve(xtx, identity)
    solution = _solve(xtx, xty)
    if inverse is None or solution is None:
        return None
    beta = [s[0] for s in solution]
    rss = sum((v - sum(c * b for c, b in zip(row, beta, strict=True))) ** 2 for row, v in zip(x, y, strict=True))
    s2 = rss / dof
    se = [math.sqrt(max(s2 * inverse[i][i], 0.0)) for i in range(p)]
    return beta, se


def _z(sign: float, beta: float, se: float) -> float:
    if se <= 0:
        return 0.0 if beta == 0 else math.copysign(Z_CAP, sign * beta)
    return max(-Z_CAP, min(Z_CAP, sign * beta / se))


def _effect(sign_minimize: bool, beta: float) -> float:
    return (1.0 - math.exp(beta)) * 100.0 if sign_minimize else (math.exp(beta) - 1.0) * 100.0


def _rows_for(
    baseline: list[WindowMetrics], runs: list[ScreenRun], k: int, tenant: str, metric: str
) -> tuple[list[list[float]], list[float]]:
    windows: list[tuple[WindowMetrics, list[int]]] = [(w, [0] * k) for w in baseline[1:]]
    for run in runs:
        if not run.censored:
            windows += [(w, run.row) for w in run.windows[1:]]
    kept = []
    for w, row in windows:
        v = metric_value(w, tenant, metric)
        if v is not None and v > 0:
            kept.append((w.window, row, math.log(v)))
    t = [float(item[0]) for item in kept]
    if not t:
        return [], []
    mean = sum(t) / len(t)
    sd = math.sqrt(sum((v - mean) ** 2 for v in t) / len(t))
    x = [[1.0, (item[0] - mean) / sd if sd > 0 else 0.0, *[float(c) for c in item[1]]] for item in kept]
    return x, [item[2] for item in kept]


def _estimate(
    baseline: list[WindowMetrics], runs: list[ScreenRun], k: int, estimable: list[int], tenant: str, metric: str
) -> dict[int, tuple[float, float]] | None:
    x, y = _rows_for(baseline, runs, k, tenant, metric)
    if not y:
        return None
    columns = [0, 1, *[2 + c for c in estimable]]
    fit = _fit([[row[c] for c in columns] for row in x], y)
    if fit is None:
        return None
    beta, se = fit
    return {c: (beta[2 + i], se[2 + i]) for i, c in enumerate(estimable)}


def analyse(
    baseline: list[WindowMetrics],
    runs: list[ScreenRun],
    goal: Goal,
    watches: list[Watch],
    fairness_max_loss_pct: float,
) -> ScreenResult:
    k = len(runs[0].row) if runs else 0
    minimize = goal.direction == "minimize"
    sign = -1.0 if minimize else 1.0
    used = [r for r in runs if not r.censored]
    censored_on = [sum(1 for r in runs if r.censored and r.row[c] == 1) for c in range(k)]
    estimable = [c for c in range(k) if any(r.row[c] == 1 for r in used)]
    main = _estimate(baseline, runs, k, estimable, goal.tenant, goal.metric) if estimable else None
    analysed = len(_rows_for(baseline, runs, k, goal.tenant, goal.metric)[1])
    others = [w for w in watches if (w.tenant, w.metric) != (goal.tenant, goal.metric)]
    side = {w: _estimate(baseline, runs, k, estimable, w.tenant, w.metric) for w in others} if main is not None else {}
    results = []
    for c in range(k):
        if c not in estimable:
            reason = "every run with this candidate on was censored by the guard" if censored_on[c] else "this candidate was never on"
            results.append(CandidateResult(index=c, label="not_estimable", reason=reason, censored_runs=censored_on[c]))
            continue
        if main is None:
            results.append(
                CandidateResult(index=c, label="not_estimable", reason="the model could not be fitted: too few windows or confounded columns", censored_runs=censored_on[c])
            )
            continue
        beta, se = main[c]
        z = _z(sign, beta, se)
        lo, hi = _effect(minimize, beta - Z_95 * se), _effect(minimize, beta + Z_95 * se)
        effects = []
        for w, est in side.items():
            if est is None or c not in est:
                continue
            b, s = est[c]
            wz = _z(1.0 if w.direction == "maximize" else -1.0, b, s)
            weffect = _effect(w.direction == "minimize", b)
            effects.append(
                ScreenSideEffect(
                    tenant=w.tenant,
                    metric=w.metric,
                    effect_pct=round(weffect, 3),
                    z=round(wz, 3),
                    flagged=-weffect > fairness_max_loss_pct and wz <= HARMFUL_Z,
                )
            )
        label: ScreenLabel = "worth_confirming" if z >= HELPFUL_Z else "looks_harmful" if z <= HARMFUL_Z else "unclear"
        results.append(
            CandidateResult(
                index=c,
                label=label,
                effect_pct=round(_effect(minimize, beta), 3),
                se_pct=round(math.exp(beta) * se * 100.0, 3),
                ci_low_pct=round(min(lo, hi), 3),
                ci_high_pct=round(max(lo, hi), 3),
                z=round(z, 3),
                censored_runs=censored_on[c],
                side_effects=effects,
                harms_other_tenants=any(e.flagged for e in effects),
            )
        )
    ranking = sorted(range(k), key=lambda c: (LABEL_ORDER[results[c].label], -(results[c].z or 0.0)))
    return ScreenResult(
        candidates=results,
        ranking=ranking,
        runs=len(runs),
        censored_runs=sum(1 for r in runs if r.censored),
        windows_analysed=analysed,
        note=NOTE,
    )
