import json
import math
import random
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from hyperion import latency_hist as lh
from hyperion.models import HostMetrics, LatencyHist, TenantMetrics, WindowMetrics
from hyperion.tools import Toolbox


def exact_percentile(values, q):
    ordered = sorted(values)
    return ordered[max(math.ceil(q * len(ordered)), 1) - 1]


def synthetic_windows(seed, n_windows=10, requests=12500):
    rng = random.Random(seed)
    windows = []
    for w in range(n_windows):
        lat = [math.exp(math.log(600.0) + 0.4 * rng.gauss(0, 1)) for _ in range(requests)]
        if w == 4:
            lat = [v * 10 if rng.random() < 0.03 else v for v in lat]
        windows.append(lat)
    return windows


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_merged_percentile_is_within_one_percent_of_the_exact_percentile(seed):
    windows = synthetic_windows(seed)
    merged = lh.merge(lh.from_values(w) for w in windows)
    everything = [v for w in windows for v in w]
    assert lh.total(merged) == len(everything)
    for q in (0.5, 0.9, 0.99, 0.999):
        exact = exact_percentile(everything, q)
        assert lh.percentile(merged, q) == pytest.approx(exact, rel=0.01)


def test_the_midpoint_rule_is_within_half_a_percent_of_any_value_in_the_bucket():
    for v in (1.5, 37.0, 640.0, 8024.3, 123456.0):
        h = lh.from_values([v])
        assert lh.percentile(h, 0.5) == pytest.approx(v, rel=0.0051)


def test_merge_adds_counts_and_rejects_different_buckets():
    a = LatencyHist(counts={5: 2, 9: 1})
    b = LatencyHist(counts={5: 1, 7: 4})
    assert lh.merge([a, b]).counts == {5: 3, 7: 4, 9: 1}
    assert lh.merge([]).counts == {}
    other = LatencyHist.model_construct(v=1, base_us=1.0, growth=1.02, counts={1: 1})
    with pytest.raises(ValueError):
        lh.merge([a, other])


def test_empty_histogram_has_no_percentile():
    assert lh.percentile(LatencyHist(counts={}), 0.99) is None
    assert lh.total(LatencyHist(counts={})) == 0


def test_values_outside_the_range_are_clamped_into_the_end_buckets():
    h = lh.from_values([0.2, 0.0, 1e12])
    assert h.counts == {0: 2, lh.BUCKETS - 1: 1}


def test_bucket_count_matches_the_load_generator():
    assert 1700 < lh.BUCKETS < 1900


def test_old_metrics_lines_without_a_histogram_still_load():
    old = {"window": 3, "tenants": {"t1": {"p99_us": 900.0, "rps": 2500.0}}, "host": {"runq": 1.0}}
    w = WindowMetrics.model_validate(old)
    assert w.latency_hist is None


def test_loadgen_json_loads_and_round_trips_through_the_metrics_file():
    go_line = {"window_end": 1795933526, "p50_us": 1709.7, "p99_us": 2442.8, "p999_us": 3902.3, "rps": 2490, "sent": 2494,
               "done": 2490, "errors": 0, "dropped": 0, "hist": {"v": 1, "base_us": 1, "growth": 1.01, "counts": {"747": 1200, "770": 1290}}}
    w = WindowMetrics(window=1, tenants={"t1": TenantMetrics(p99_us=go_line["p99_us"])}, host=HostMetrics(), latency_hist=go_line["hist"])
    again = WindowMetrics.model_validate_json(w.model_dump_json(exclude_none=True))
    assert again.latency_hist.counts == {747: 1200, 770: 1290}
    assert lh.percentile(again.latency_hist, 0.99) == lh.percentile(w.latency_hist, 0.99)
    assert json.loads(w.model_dump_json(exclude_none=True))["latency_hist"]["counts"]["747"] == 1200


def test_snapshot_tool_does_not_show_the_histogram_to_the_model(state):
    hist = lh.from_values([500.0, 600.0, 700.0])
    w = WindowMetrics(window=1, tenants={"t1": TenantMetrics(p99_us=700.0), "t2": TenantMetrics(cpu_pct=5.0)}, host=HostMetrics(), latency_hist=hist)
    ep = SimpleNamespace(backend=SimpleNamespace(measure_window=lambda: w), history=[], baseline_summary=dict, state=state)
    result, is_error = Toolbox(ep).dispatch("snapshot_metrics", {})
    assert not is_error
    assert "latency_hist" not in json.dumps(result)
    assert result["result"]["window"]["tenants"]["t1"]["p99_us"] == 700.0
    assert ep.history[0].latency_hist is not None


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_non_finite_latencies_are_rejected(bad):
    with pytest.raises(ValueError, match="finite"):
        lh.from_values([500.0, bad])
    with pytest.raises(ValueError, match="finite"):
        lh.bucket_index(bad)


def test_negative_and_tiny_latencies_still_clamp_into_bucket_zero():
    assert lh.from_values([-3.0, 0.0, 0.5, 1.0]).counts == {0: 4}


@pytest.mark.parametrize(
    "data,message",
    [
        ({"v": 2, "counts": {}}, "unknown latency histogram parameters"),
        ({"base_us": 2.0, "counts": {}}, "unknown latency histogram parameters"),
        ({"growth": 1.02, "counts": {}}, "unknown latency histogram parameters"),
        ({"counts": {"-1": 3}}, "outside 0 to"),
        ({"counts": {str(lh.BUCKETS): 3}}, "outside 0 to"),
        ({"counts": {"5": -2}}, "negative count"),
        ({"counts": {"5": 1.5}}, "valid integer"),
        ({"counts": {"x": 1}}, "valid integer"),
        ({"counts": {"5": "many"}}, "valid integer"),
    ],
)
def test_a_histogram_it_cannot_read_is_refused_with_a_clear_error(data, message):
    with pytest.raises(ValidationError, match=message):
        LatencyHist.model_validate(data)


def test_a_bad_histogram_in_a_window_is_refused_when_the_window_loads():
    bad = {"window": 1, "tenants": {}, "host": {}, "latency_hist": {"counts": {"3": -1}}}
    with pytest.raises(ValidationError, match="negative count"):
        WindowMetrics.model_validate(bad)
    good = {"window": 1, "tenants": {}, "host": {}, "latency_hist": {"v": 1, "base_us": 1, "growth": 1.01, "counts": {"3": 7, "0": 1}}}
    assert WindowMetrics.model_validate(good).latency_hist.counts == {3: 7, 0: 1}
    assert lh.BUCKETS - 1 in LatencyHist(counts={lh.BUCKETS - 1: 1}).counts
