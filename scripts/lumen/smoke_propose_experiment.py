"""Lumen smoke test 2: a multi-turn propose_experiment.

Turn 1 (pre-filled): the model searched the knob catalog, the same way it did in test 1.
Turn 2: it gets the real search_knobs result back as a tool_result, and should now call
propose_experiment. Checks the nested arguments with the Toolbox's own validator, and
separately checks that they make sense (a pinning knob, on t3, predicting t1 improves).
Also exercises Lumen's translation of tool_use/tool_result history.
Needs LUMEN_API_KEY set for this one command. Never prints the key.
"""
import json
import statistics
import sys
import time

from pydantic import ValidationError

from hyperion.endpoints import build_llm
from hyperion.llm import LlmError
from hyperion.tools import ALL_METRICS, INPUTS, TOOL_DEFS

MODEL = sys.argv[1] if len(sys.argv) > 1 else "nemotron-3-super-120b-a12b"
TRIALS = int(sys.argv[2]) if len(sys.argv) > 2 else 10

SYSTEM = (
    "You are a performance engineer diagnosing a KVM host. Tenants: t1 runs memcached, "
    "t2 and t3 are batch VMs. Host CPUs 0-3; t1 is pinned to CPUs 1 and 3, t3 shares CPU 2 with t2. "
    "Work only through the tools. Call exactly one tool per turn."
)
SEARCH_RESULT = {"knobs": [
    {"name": "emulator_pin", "layer": "host", "kind": "cpuset", "target": "vm", "unit": "", "restart": "none", "risk": "low",
     "description": "Host CPUs for a VM's QEMU emulator threads (virsh emulatorpin). Keeps helper threads off latency-critical CPUs."},
    {"name": "vcpu_pin", "layer": "host", "kind": "cpuset", "target": "vm", "unit": "", "restart": "none", "risk": "medium",
     "description": "Host CPUs that all of a VM's vCPU threads may run on (virsh vcpupin). Dedicated CPUs remove CPU contention with neighbors."},
    {"name": "host_swappiness", "layer": "host", "kind": "int", "target": "host", "minimum": 0, "maximum": 200, "unit": "",
     "max_step_pct": 50.0, "max_step_abs": 30, "restart": "none", "risk": "low",
     "description": "How eagerly the host swaps anonymous memory, including VM memory."},
    {"name": "vhost_pin", "layer": "host", "kind": "cpuset", "target": "vm", "unit": "", "restart": "none", "risk": "low",
     "description": "Host CPUs for a VM's vhost-net kernel threads. Network-heavy neighbors' vhost threads can steal CPU from other VMs."},
]}
MESSAGES = [
    {"role": "user", "content": (
        "Hypothesis H1 (CPU contention between t1 and t3) is supported by evidence E1 and E2. "
        "Propose an experiment that tests H1 by changing t3's CPU pinning, predicting t1's p99 latency improves.")},
    {"role": "assistant", "content": [
        {"type": "tool_use", "id": "toolu_search1", "name": "search_knobs", "input": {"query": "pin", "layer": "host"}}]},
    {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "toolu_search1", "content": json.dumps(SEARCH_RESULT)}]},
]


def sense(args):
    """Semantic check on top of schema validity. Returns '' if sensible."""
    changes = args.get("changes") or []
    if not any(c.get("knob") in ("vcpu_pin", "emulator_pin") and c.get("target") == "t3" for c in changes):
        return "no vcpu_pin/emulator_pin change on t3"
    p = args.get("prediction") or {}
    if p.get("tenant") != "t1" or p.get("expected") != "improve":
        return f"prediction is not 't1 improves': {p}"
    if p.get("metric") not in ALL_METRICS:
        return f"prediction metric {p.get('metric')!r} is not a real metric"
    if args.get("hypothesis_id") != "H1":
        return f"hypothesis_id={args.get('hypothesis_id')!r}"
    return ""


rows = []
for i in range(TRIALS):
    llm = build_llm("lumen", MODEL)
    t0 = time.monotonic()
    try:
        resp = llm.create(SYSTEM, MESSAGES, TOOL_DEFS, 8192)
    except LlmError as exc:
        rows.append({"res": "ERROR", "why": str(exc)})
        print(f"#{i + 1}: ERROR {exc}", flush=True)
        continue
    secs = time.monotonic() - t0
    calls = [b for b in resp.blocks if b["type"] == "tool_use"]
    args = calls[0]["input"] if calls else None
    if resp.stop_reason != "tool_use" or not calls:
        res, why = "FAIL", f"no tool call (stop_reason={resp.stop_reason})"
    elif calls[0]["name"] != "propose_experiment":
        res, why = "FAIL", f"chose {calls[0]['name']}"
    else:
        try:
            INPUTS["propose_experiment"].model_validate(args)
            why = sense(args)
            res = "PASS" if not why else "VALID-BUT-ODD"
        except ValidationError as exc:
            res, why = "INVALID", str(exc).splitlines()[0]
    rows.append({"res": res, "why": why, "secs": secs, "in": resp.usage.input_tokens, "out": resp.usage.output_tokens, "args": args})
    print(f"#{i + 1}: {res} {secs:5.1f}s in={resp.usage.input_tokens} out={resp.usage.output_tokens} {why}", flush=True)
    print(f"     args={json.dumps(args)}", flush=True)
    time.sleep(2)

print("\n=== summary for", MODEL, "===")
for res in ("PASS", "VALID-BUT-ODD", "INVALID", "FAIL", "ERROR"):
    print(f"{res:14} {sum(r['res'] == res for r in rows)}/{len(rows)}")
done = [r for r in rows if "secs" in r]
if done:
    print(f"median latency {statistics.median(r['secs'] for r in done):.1f}s, max {max(r['secs'] for r in done):.1f}s")
    print(f"mean tokens per call: in {statistics.mean(r['in'] for r in done):.0f}, out {statistics.mean(r['out'] for r in done):.0f}")
