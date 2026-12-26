from pathlib import Path

import pytest

from hyperion.backend.scripted import ScriptedBackend
from hyperion.catalog import load_catalog
from hyperion.episode import Episode, EpisodeConfig
from hyperion.llm import ScriptedLlm
from hyperion.models import CAUSE_CLASSES
from hyperion.prompts import REVIEWER_SYSTEM
from hyperion.scenario import load_scenario

ROOT = Path(__file__).resolve().parents[1]
SCENARIOS = sorted((ROOT / "scenarios").glob("*.yaml"))


def report(cause, culprit="", decision="cannot_fix"):
    return {"decision": decision, "cause_class": cause, "summary": "s", "evidence_ids": ["E1"], "culprit_knob": culprit}


@pytest.fixture
def toolbox(tmp_path):
    scenario = load_scenario(ROOT / "examples" / "scenarios" / "d2_pin_collision.yaml")
    ep = Episode(scenario.task, ScriptedBackend(scenario.system), load_catalog(), ScriptedLlm([]), ScriptedLlm([]), EpisodeConfig(baseline_windows=6), tmp_path)
    ep.toolbox.dispatch("snapshot_metrics", {})
    return ep.toolbox


def test_every_knob_belongs_to_a_cause_class_that_a_setting_can_have():
    assert {k.cause_class for k in load_catalog().all()} == set(CAUSE_CLASSES) - {"none", "outside_tuning"}


@pytest.mark.parametrize("path", SCENARIOS, ids=lambda p: p.stem)
def test_the_reference_fix_uses_a_knob_of_the_true_cause(path):
    scenario = load_scenario(path)
    if scenario.reference_fix:
        catalog = load_catalog()
        assert scenario.true_cause in {catalog.get(c["knob"]).cause_class for c in scenario.reference_fix}


def test_a_report_whose_class_contradicts_its_culprit_is_questioned_once(toolbox):
    out, is_error = toolbox.dispatch("submit_report", report("cpu", "vhost_pin"))
    assert is_error and "vhost_pin belongs to cause class network" in out["error"] and toolbox.ep.state.report is None
    out, is_error = toolbox.dispatch("submit_report", report("cpu", "vhost_pin"))
    assert not is_error and toolbox.ep.state.report.cause_class == "cpu"


def test_a_consistent_report_is_accepted_at_once(toolbox):
    _, is_error = toolbox.dispatch("submit_report", report("network", "vhost_pin"))
    assert not is_error and toolbox.ep.state.report.culprit_knob == "vhost_pin"


def test_an_unknown_culprit_is_refused(toolbox):
    out, is_error = toolbox.dispatch("submit_report", report("cpu", "made_up"))
    assert is_error and "unknown knob" in out["error"]


def test_the_reviewer_knows_experiments_are_guarded_and_rolled_back():
    assert "always rolls it back" in REVIEWER_SYSTEM and "not evidence against its hypothesis" in REVIEWER_SYSTEM
