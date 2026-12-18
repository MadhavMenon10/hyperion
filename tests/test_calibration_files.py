from pathlib import Path

import pytest

from hyperion import verdictstats as vs
from hyperion.models import Goal

ROOT = Path(__file__).resolve().parents[1]
P99 = Goal(tenant="t1", metric="p99_us", direction="minimize")
COVERED = {"najam-1": ["D2", "TR1", "D9", "N4", "N2", "D5", "D6"], "madhav-1": ["X1", "N1", "N3", "D7", "D1"]}


@pytest.mark.parametrize("testbed", sorted(COVERED))
def test_each_testbeds_p99_calibration_covers_its_qualified_p99_scenarios_for_a_final_run(testbed):
    cal = vs.Calibration.load(ROOT / "testbeds" / testbed / "calibration-p99.json")
    assert cal is not None and cal.testbed_id == testbed
    assert vs.final_problems(cal, [(s, P99) for s in COVERED[testbed]], vs.experiment_shapes(3), testbed) == []


def test_najam_1_fio_calibration_covers_d10_for_a_final_run():
    cal = vs.Calibration.load(ROOT / "testbeds" / "najam-1" / "calibration-wr_p999_us.json")
    goal = Goal(tenant="t1", metric="wr_p999_us", direction="minimize")
    assert cal is not None and cal.testbed_id == "najam-1"
    assert vs.final_problems(cal, [("D10", goal)], vs.experiment_shapes(3), "najam-1") == []


def test_a_scenario_with_no_assigned_state_is_still_refused():
    cal = vs.Calibration.load(ROOT / "testbeds" / "najam-1" / "calibration-p99.json")
    assert vs.final_problems(cal, [("D12", P99)], vs.experiment_shapes(3), "najam-1")
