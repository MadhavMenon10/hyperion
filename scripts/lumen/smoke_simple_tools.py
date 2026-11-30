"""Lumen tool-calling smoke test.

Sends Hyperion's real tool definitions through Hyperion's real AnthropicLlm
client to one Lumen model, and checks every tool call with the same pydantic
validators the Toolbox uses in an episode.

Needs LUMEN_API_KEY set for this one command. Never prints the key.
"""
import json
import statistics
import sys
import time

from pydantic import ValidationError

from hyperion.endpoints import build_llm
from hyperion.llm import LlmError
from hyperion.tools import INPUTS, TOOL_DEFS

MODEL = sys.argv[1] if len(sys.argv) > 1 else "nemotron-3-super-120b-a12b"
TRIALS = int(sys.argv[2]) if len(sys.argv) > 2 else 10

SYSTEM = (
    "You are a performance engineer diagnosing a KVM host. Tenants: t1 runs memcached, "
    "t2 and t3 are batch VMs. Work only through the tools. Call exactly one tool per turn."
)
PROMPTS = {
    "snapshot_metrics": "Start by measuring the current metrics.",
    "query_timeseries": "Show me t1's p99 latency over the last 12 windows.",
    "run_probe": "Check the run queue delay on the host.",
    "propose_experiment": (
        "Hypothesis H1 (CPU contention between t1 and t3) is supported by evidence E1 and E2. "
        "Propose an experiment that tests H1 by changing t3's CPU pinning, predicting t1's p99 latency improves."
    ),
    "submit_report": (
        "The experiment for H1 fixed the problem and was committed. Evidence E1, E2, E3. "
        "End the episode with your report: the cause was CPU contention."
    ),
}

rows = []
for target, prompt in PROMPTS.items():
    for i in range(TRIALS):
        llm = build_llm("lumen", MODEL)
        t0 = time.monotonic()
        try:
            resp = llm.create(SYSTEM, [{"role": "user", "content": prompt}], TOOL_DEFS, 8192)
        except LlmError as exc:
            rows.append({"target": target, "ok": False, "why": f"LlmError: {exc}", "secs": time.monotonic() - t0})
            print(f"{target:20} #{i + 1}: ERROR {exc}", flush=True)
            continue
        secs = time.monotonic() - t0
        calls = [b for b in resp.blocks if b["type"] == "tool_use"]
        why = ""
        if resp.stop_reason != "tool_use" or not calls:
            why = f"no tool call (stop_reason={resp.stop_reason})"
        else:
            c = calls[0]
            model = INPUTS.get(c["name"])
            if model is None:
                why = f"unknown tool {c['name']!r}"
            else:
                try:
                    model.model_validate(c["input"])
                except ValidationError as exc:
                    why = f"invalid args for {c['name']}: {str(exc).splitlines()[0]}"
            if not why and c["name"] != target:
                why = f"valid call, but chose {c['name']} instead of {target}"
        ok = not why
        rows.append({"target": target, "ok": ok, "why": why, "secs": secs,
                     "in": resp.usage.input_tokens, "out": resp.usage.output_tokens,
                     "args": calls[0]["input"] if calls else None})
        print(f"{target:20} #{i + 1}: {'PASS' if ok else 'FAIL'} {secs:5.1f}s "
              f"in={resp.usage.input_tokens} out={resp.usage.output_tokens} {why}", flush=True)
        time.sleep(2)

print("\n=== summary for", MODEL, "===")
for target in PROMPTS:
    r = [x for x in rows if x["target"] == target]
    print(f"{target:20} {sum(x['ok'] for x in r)}/{len(r)} pass")
done = [x for x in rows if "in" in x]
if done:
    print(f"median latency {statistics.median(x['secs'] for x in done):.1f}s, "
          f"max {max(x['secs'] for x in done):.1f}s")
    print(f"mean tokens per call: in {statistics.mean(x['in'] for x in done):.0f}, "
          f"out {statistics.mean(x['out'] for x in done):.0f}")
fails = [x for x in rows if not x["ok"]]
if fails:
    print("\nfailures:")
    for x in fails:
        print(f"  {x['target']}: {x['why']}" + (f" args={json.dumps(x.get('args'))[:300]}" if x.get("args") else ""))
