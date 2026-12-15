from pathlib import Path

import pytest

from hyperion import verdictstats as vs
from hyperion.models import Goal

ROOT = Path(__file__).resolve().parents[1]
P99 = Goal(tenant="t1", metric="p99_us", direction="minimize")
COVERED = {"najam-1": ["D2", "TR1", "D9", "N4"], "madhav-1": ["X1", "N1", "N3", "D7"]}


@pytest.mark.parametrize("testbed", sorted(COVERED))
def test_each_testbeds_p99_calibration_covers_its_qualified_p99_scenarios_for_a_final_run(testbed):
    cal = vs.Calibration.load(ROOT / "testbeds" / testbed / "calibration-p99.json")
    assert cal is not None and cal.testbed_id == testbed
    assert vs.final_problems(cal, [(s, P99) for s in COVERED[testbed]], vs.experiment_shapes(3), testbed) == []


def test_the_known_gaps_are_still_refused():
    cal = vs.Calibration.load(ROOT / "testbeds" / "najam-1" / "calibration-p99.json")
    problems = vs.final_problems(cal, [("N2", P99)], vs.experiment_shapes(3), "najam-1")
    assert problems and all("rare_spike" in p for p in problems)
