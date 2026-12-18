# Hyperion Finals Dashboard

Single-file, zero-dependency frontend for reading bench output.

## Run it

Serve the **repo root** (so the dashboard can enumerate `results/…`):

```bash
python3 -m http.server 8000
```

Open:

- `http://localhost:8000/dashboard/?results=results/finals-najam1`
- merge multiple sets: `?results=results/finals-najam1,results/finals-najam1-rerun`
- or drop a run folder / bench folder / `results.jsonl` anywhere on the page (works fully offline, no server needed)

## What it reads (no hardcoding)

- `results/<set>/episodes/bench-<ts>/results.jsonl` — every run's grade
- `…/summary.json` — per-tuner aggregates (top cards)
- `<run_dir>/result.json` — report, hypotheses, experiments (predicted vs verdict), score, budget
- `<run_dir>/audit.jsonl` — full event timeline (engineer/reviewer calls, hypotheses, fresh_windows…)
- `<run_dir>/backend.jsonl` — **every window recorded**, per-metric line chart with guard-revert overlays, write/probe ops

New fields in the results schema are surfaced generically where possible; the metric
picker for backend windows is built from whatever tenant/host metrics appear in the data.
