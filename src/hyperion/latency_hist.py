"""Helpers for the per-window latency histograms written by tools/loadgen.

Bucket i covers [base_us * growth^i, base_us * growth^(i+1)) microseconds, with growth 1.01 (1% wide) from 1 us to 60 s.
Values at or below base_us land in bucket 0 and values at or above 60 s land in the last bucket. Histograms with the
same parameters merge by adding counts, so a percentile over several windows is the percentile over all their requests.
"""

import math
from collections.abc import Iterable

from hyperion.models import LatencyHist

BASE_US = 1.0
GROWTH = 1.01
MAX_US = 60e6
BUCKETS = math.ceil(math.log(MAX_US / BASE_US) / math.log(GROWTH))


def bucket_index(us: float, base_us: float = BASE_US, growth: float = GROWTH) -> int:
    if not us > base_us:
        return 0
    return min(int(math.log(us / base_us) / math.log(growth)), BUCKETS - 1)


def from_values(values_us: Iterable[float]) -> LatencyHist:
    counts: dict[int, int] = {}
    for v in values_us:
        i = bucket_index(v)
        counts[i] = counts.get(i, 0) + 1
    return LatencyHist(counts=counts)


def total(hist: LatencyHist) -> int:
    return sum(hist.counts.values())


def merge(hists: Iterable[LatencyHist]) -> LatencyHist:
    out = LatencyHist(counts={})
    first = True
    for h in hists:
        if first:
            out = LatencyHist(v=h.v, base_us=h.base_us, growth=h.growth, counts={})
            first = False
        elif (h.v, h.base_us, h.growth) != (out.v, out.base_us, out.growth):
            raise ValueError("cannot merge histograms with different bucket parameters")
        for i, c in h.counts.items():
            out.counts[i] = out.counts.get(i, 0) + c
    return out


def percentile(hist: LatencyHist, q: float) -> float | None:
    """The q-th percentile of the requests in the histogram, or None if it is empty.

    Definition: take the ceil(q * n)-th smallest request (the same rank rule as the load generator's own
    percentile) and report the geometric midpoint of its bucket, base * growth^(i + 0.5). The midpoint is within
    sqrt(growth) - 1, about 0.5%, of any value in the bucket, where the upper edge would be up to 1% high and
    always biased upward. Buckets 0 and the last hold clamped values, so their midpoints are only nominal.
    """
    n = total(hist)
    if n == 0:
        return None
    rank = max(math.ceil(q * n), 1)
    seen = 0
    for i in sorted(hist.counts):
        seen += hist.counts[i]
        if seen >= rank:
            return hist.base_us * hist.growth ** (i + 0.5)
    return None
