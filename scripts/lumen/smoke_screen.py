import json
import os
import statistics
import sys
import time
from pathlib import Path

import anthropic
from pydantic import ValidationError

from hyperion.backend.scripted import ScriptedBackend
from hyperion.catalog import load_catalog
from hyperion.episode import Episode, EpisodeConfig
from hyperion.gate import check_screen
from hyperion.llm import AnthropicLlm, LlmError, ScriptedLlm
from hyperion.models import Change
from hyperion.prompts import engineer_system
from hyperion.scenario import load_scenario
from hyperion.screening import design
from hyperion.tools import INPUTS

BASE_URL = "https://lumen.computes.illinois.edu"
MODEL = sys.argv[1] if len(sys.argv) > 1 else "nemotron-3-super-120b-a12b"
TRIALS = int(sys.argv[2]) if len(sys.argv) > 2 else 10
SCENARIO = Path(__file__).resolve().parents[2] / "examples" / "scenarios" / "d2_pin_collision.yaml"

HYPOTHESES = [
    ("t2's vCPU shares host CPU 2 with t1's vCPU, so t2 steals CPU time from t1.", "cpu", ["E1", "E2"]),
    ("t1 stalls on guest writeback bursts because vm.dirty_ratio is high.", "memory", ["E1", "E3"]),
    ("t2's cgroup CPU weight is as high as t1's, so it wins CPU time under contention.", "cpu", ["E1", "E2"]),
    ("Host halt polling adds wake-up latency for t1's vCPUs.", "virtualization", ["E1", "E4"]),
]
READS = [
    {"knobs": ["vcpu_pin", "cgroup_cpu_weight"], "target": "t2", "include_topology": True},
    {"knobs": ["vm_dirty_ratio", "net_busy_poll"], "target": "t1", "include_topology": False},
    {"knobs": ["halt_poll_ns"], "target": "host", "include_topology": False},
]


def prepared():
    scenario = load_scenario(SCENARIO)
    config = EpisodeConfig(baseline_windows=6, block_windows=3, stable_windows=6)
    ep = Episode(scenario.task, ScriptedBackend(scenario.system), load_catalog(), ScriptedLlm([]), ScriptedLlm([]), config)
    ep.governor.start()
    ep.setup()
    calls = [("snapshot_metrics", {})] + [("read_config", r) for r in READS]
    calls += [
        ("record_hypothesis", {"hypothesis_id": "", "statement": s, "cause_class": c, "status": "open", "evidence_ids": e})
        for s, c, e in HYPOTHESES
    ]
    messages = [{"role": "user", "content": ep._opening()}]
    for i, (name, args) in enumerate(calls):
        out, is_error = ep.toolbox.dispatch(name, args)
        use = {"type": "tool_use", "id": f"toolu_prep{i}", "name": name, "input": args}
        result = {"type": "tool_result", "tool_use_id": f"toolu_prep{i}", "content": json.dumps(out, default=str)}
        if is_error:
            result["is_error"] = True
        messages.append({"role": "assistant", "content": [use]})
        messages.append({"role": "user", "content": [result]})
    messages.append({"role": "user", "content": "Continue."})
    return ep, messages


def judge(ep, args):
    try:
        parsed = INPUTS["screen_changes"].model_validate(args)
    except ValidationError as exc:
        return "INVALID", str(exc).splitlines()[0]
    candidates = []
    for c in parsed.candidates:
        spec = ep.catalog.get(c.knob)
        text = c.value.strip()
        candidates.append(Change(knob=c.knob, target=c.target, value=int(text) if spec is not None and spec.kind == "int" and text.lstrip("-").isdigit() else text))
        if spec is not None:
            try:
                ep.runner.current_value(c.knob, c.target)
            except KeyError:
                pass
    if not 3 <= len(candidates) <= 6:
        return "COUNT", f"{len(candidates)} candidates"
    rows = design(len(candidates), 1).rows
    gate = check_screen(candidates, [c.hypothesis_id for c in parsed.candidates], parsed.evidence_ids, rows, ep.catalog, ep.state, ep.state.current)
    if not gate.ok:
        return "GATE", "; ".join(gate.reasons)
    return "PASS", ""


def main():
    key = os.environ.get("LUMEN_API_KEY")
    if not key:
        sys.exit("endpoint lumen needs the environment variable LUMEN_API_KEY, which is not set")
    client = anthropic.Anthropic(base_url=BASE_URL, api_key=key, timeout=600.0, max_retries=3)
    rows = []
    for i in range(TRIALS):
        ep, messages = prepared()
        llm = AnthropicLlm(model=MODEL, fallbacks=False, strict_tools=False, client=client)
        t0 = time.monotonic()
        try:
            resp = llm.create(engineer_system(True), messages, ep.toolbox.definitions(), 8192)
        except LlmError as exc:
            rows.append({"res": "ERROR", "why": str(exc)})
            print(f"#{i + 1}: ERROR {exc}", flush=True)
            continue
        secs = time.monotonic() - t0
        calls = [b for b in resp.blocks if b["type"] == "tool_use"]
        args = calls[0]["input"] if calls else None
        if not calls:
            res, why = "FAIL", f"no tool call (stop_reason={resp.stop_reason})"
        elif calls[0]["name"] != "screen_changes":
            res, why = "OTHER", f"called {calls[0]['name']}"
        else:
            res, why = judge(ep, args)
        rows.append({"res": res, "why": why, "secs": secs, "in": resp.usage.input_tokens, "out": resp.usage.output_tokens, "args": args})
        print(f"#{i + 1}: {res} {secs:5.1f}s in={resp.usage.input_tokens} out={resp.usage.output_tokens} {why}", flush=True)
        print(f"     input={json.dumps(args)}", flush=True)
        time.sleep(2)
    print("\n=== summary for", MODEL, "===")
    for res in ("PASS", "GATE", "COUNT", "INVALID", "OTHER", "FAIL", "ERROR"):
        print(f"{res:8} {sum(r['res'] == res for r in rows)}/{len(rows)}")
    done = [r for r in rows if "secs" in r]
    if done:
        print(f"median latency {statistics.median(r['secs'] for r in done):.1f}s, max {max(r['secs'] for r in done):.1f}s")
        print(f"mean tokens per call: in {statistics.mean(r['in'] for r in done):.0f}, out {statistics.mean(r['out'] for r in done):.0f}")


if __name__ == "__main__":
    main()
