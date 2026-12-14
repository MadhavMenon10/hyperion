# Testbed ID proposal (T7 step 1)

Status: step 1 (the proposal). Step 2 is implemented on `najam/testbed-id`, except the #10 parts below. Najam posts this to the team before step 2 (implementation). Written against `main` at `6855d9c`. Section 8 lists what #10, #14 and #15 add to it.

## 1. The problem

Two testbeds now exist, `madhav-1` and `najam-1`. Nothing in the code records which testbed produced a result, so nothing can refuse to compare them. Three things are also shared across hosts when they should not be:

- The noise floor. Every scenario gets the default `noise_floor_pct = 3.0` (`src/hyperion/models.py:81`). No scenario file sets another value. The noise study prints a suggested floor, and no code reads it.
- The stock profile. `reset_to_stock` loads the `stock` profile from the package file `src/hyperion/data/profiles.yaml` (`space.py:10`, `tuners.py:49`). That file was captured on Madhav's testbed in session 2. On `najam-1`, `reset_to_stock` would apply Madhav's values today. The runbook tells Najam to keep his own `capture-stock` output out of that file (`docs/testbed-setup.md`, line 225), and no code reads his copy.
- Verdict calibration files (#10). Their ratios come from one host's noise and are not valid on another.

## 2. The field

Add `testbed_id` to `TestbedConfig` (`src/hyperion/backend/kvm.py:63`), set in `testbed.yaml`. It is a required string matching `^[a-z0-9]+-[0-9]+$` (`madhav-1`, `najam-1`). `TestbedConfig` forbids unknown keys, so adding the field is an interface change, and an old `testbed.yaml` without it is refused with a message that names the file and the fix.

The id reaches records through the backend. The `Backend` protocol gets a read-only `testbed_id` property. `KvmBackend` returns it from its config. The scripted backend returns `scripted`. The replay backend returns `replay`. Writers copy it from the backend, not from a command-line flag, so a record cannot name a testbed other than the one that produced it.

Scripted and replay results are tests only. Giving them their own ids means the rule in section 5 also keeps them out of real results.

## 3. Where records are written

Each row is a writer on `main`. The change is one added field unless the row says otherwise.

| Writer | Location | Change |
|---|---|---|
| Episode result | `harness.py:273` (`result.json`) | add `testbed_id` to the result dict |
| Grade | `grader.py:grade` (returned dict) | copy `testbed_id` from the result into the grade |
| Bench results | `bench.py:87` (`results.jsonl`, grade plus result) | carried by the grade and result |
| Bench summary | `bench.py:91` (`summary.json`) | add `testbed_id` |
| Run command output | `cli.py:195` (printed grade) | carried by the grade |
| Audit log | `audit.py:50` (`audit.jsonl`) | add `testbed_id` to the `episode_start` event (`episode.py:105`) |
| Qualify output | `qualify.py:97` (printed by `cli.py:224`) | add top-level `testbed_id` |
| Noise study | `noise.py` (returned dict, written at `cli.py:232`) | add `testbed_id` |
| Snapshot evidence | `snapshot.py:39` summary, and the recording | add `testbed_id` to the summary and to the meta line at the start of the recording (section 6) |
| Calibration recording | `record_calibration.py:71` summary (`cli.py:318`), and the recording | same as snapshot |
| Backend recording | `backend/replay.py:18` (`RecordingBackend`) | write the testbed id in the `{"op": "meta", ...}` line that already carries the post-reset skip. The line is written first, and only into an empty file |
| Capture stock | `cli.py:248` (profile YAML) | add `testbed_id` next to `source` |
| Check backend | `cli.py:277` | add `testbed_id` |
| Analyze output | `cli.py:294` and `cli.py:295` (`.md` and `.json`) | add the single `testbed_id` of its inputs |
| Metrics collector | `collector.py:144` (`metrics.jsonl`, one line per window) | no per-line field; the session manifest below names the testbed |
| Result packing | `scripts/testbed/collect_results.sh:16` (`code-version.json`) | add `testbed_id`, read from the testbed file; `push_results.sh` is unchanged |
| LLM response log | `llm.py:154` | no change, it holds model output only |

## 4. Where per-testbed baselines live

A tracked directory at the repository root: `testbeds/<testbed_id>/`.

- `stock.yaml`: the stock profile for that testbed, in the existing `data/profiles.yaml` format. `testbeds/madhav-1/stock.yaml` is the current `stock` entry moved unchanged. `testbeds/najam-1/stock.yaml` is the output of Najam's `capture-stock`.
- `noise-floors.yaml`: the measured noise floor per scenario in percent, plus the run count, the window count and the date. It is written by hand from `hyperion noise` output, not by the code. A missing scenario falls back as described below.
- `calibration/` (from #10): the verdict calibration files for that testbed.

Lookups:

- `space.load_profile(name, testbed_id)`: `stock` comes from `testbeds/<id>/stock.yaml` and is an error if the file is missing. It never falls back to another testbed's stock. The `expert` profile stays in package data (it is a tuner definition, not a measurement), unless Madhav says its values depend on the stock capture.
- `noise_floor(scenario, testbed_id)`: the scenario file's `noise_floor_pct` if the file sets it (a person chose it), else the testbed's entry for that scenario, else 3.0 with a warning that names the testbed and the scenario. The six read sites (`harness.py:209`, `runner.py:174`, `runner.py:183`, `qualify.py:88`, `qualify.py:110`, `record_calibration.py:34`) and the brief at `episode.py:49` take the resolved value, so they do not each re-implement the lookup.

The directory is found through a `--testbeds-dir` option (default `testbeds` in the working directory, which is the repo checkout on both hosts).

## 5. The refusal rule

A result set is the input to one analysis. The rule for a scenario is the same everywhere: all its records carry one `testbed_id`, or the command exits with status 2 and names the files and the ids it found. Pooling happens across scenarios, never inside one.

- `analyze`, within a scenario: every record for a scenario carries one `testbed_id`, and that covers all arms (Hyperion, one-shot, the baselines and the ablation). A scenario whose records mix testbeds is refused, and the message names the ids and the files. This keeps every comparison inside a scenario on one machine.
- `analyze`, across scenarios: it pools across testbeds by default. The success criteria are judged over all held-out scenarios, even though the finals are split between `madhav-1` and `najam-1`, so each scenario is compared on one machine and the verdict is over the pooled scenarios. The ids `scripted` and `replay` are the exception: they are never pooled with a real testbed, in any scenario.
- `analyze`, reporting: besides the pooled result it reports each testbed separately.
- `analyze`, filtering: `--testbed-id ID` stays as a filter. It keeps only records from that testbed, so Najam and Madhav can each analyze their own results from the same files.
- `bench` and `run`: they run on one backend, so one run cannot mix. They refuse to start in three cases: the testbed file has no `testbed_id`, the tuner is `reset_to_stock` and `testbeds/<id>/stock.yaml` is missing, or `--out` points at a directory whose existing `results.jsonl` holds another testbed's records (bench appends to that file).
- `scripts/verdict_validate.py` and `hyperion calibrate` (#10): refuse inputs from more than one testbed. `calibrate` also refuses to write into another testbed's `calibration/` directory.
- Held-out and final runs: a calibration file for the testbed must exist and carry the same id. The existing `final_problems` check gains that condition.

## 6. Qualify results

A qualify output carries `testbed_id` at the top level. Its `design.attempt` already means "attempt number for this scenario on this testbed" (`cli.py:74` help text), so the pair `(testbed_id, scenario_id, attempt)` identifies a qualification. Nothing on `main` reads a qualify file to decide anything, so a scenario's qualified status is a table kept by people. I propose no enforcement for now: bench does not check qualification. The default seed stays `default_seed(scenario_id, attempt)`, so Madhav's existing seeds do not change.

Packing: `collect_results.sh` writes the id into `code-version.json`, and the file name convention in the runbook gains the id: `qualify-<testbed_id>-<scenario>-attempt<n>.json`.

Recordings: the testbed id goes in the same `{"op": "meta", ...}` line that holds the post-reset skip. `RecordingBackend` writes that line first, and only into an empty file, which is where the reader from #15 expects it and where the current `ReplayBackend` ignores it. `snapshot-evidence` and `record-calibration` write it too. It holds the testbed id only, never a hostname or an instance id. `ReplayBackend` reads the id if present and reports it. A recording without one reports `replay` and falls under the old-record rule below.

## 7. Old records

A record with no `testbed_id` is read as `madhav-1`, with a warning that names the file and says the id was assumed. It is never guessed silently, and a record that has the field is never overridden.

One case breaks this default: results from `najam-1` that were collected before the field existed (Session 4 and Session 4b, if both ran on his testbed) have no field and would be read as `madhav-1`. Those files sit on `results/*` branches that must not be rewritten. I propose `testbeds/legacy.yaml`, a map from results session directory to testbed id, consulted before the default. Najam fills in the sessions that ran on `najam-1`. I do not know which sessions those are, and I would not guess them.

## 8. Consumers, by name

Readers that must handle the field in step 2:

- `analysis.load_grades` (`analysis.py:26`), `analysis.analyze`, `analysis.to_markdown`, and `cli.cmd_analyze`
- `space.load_profile` and its callers: `tuners.py:49` (`reset_to_stock`, `expert_profile`) and the tests at `tests/test_testbed.py:232` and `tests/test_tuners.py:13`, `:61`
- the noise floor read sites listed in section 4
- `KvmBackend`, `ScriptedBackend` and `ReplayBackend` (the new property), and `RecordingBackend`
- `scripts/testbed/collect_results.sh`
- on #10: `verdictstats.load_recording`, `verdictstats.final_problems`, `hyperion calibrate`, and `scripts/verdict_validate.py`
- on #14 and #15: `qualify`'s saved run windows, and the harness baseline. They write records, so they get the same field.

Step 2 should start after #10, #14 and #15 are merged or at least approved, so one pass adds the field to every writer. If it starts earlier, it will conflict with all three.

## 9. Tests for step 2

- A scenario whose records mix testbeds is refused by `analyze`, and the message names both ids and the files, including when the mix is between arms.
- Two scenarios each on a single, different testbed are pooled, and the report also lists each testbed separately.
- `--testbed-id` filters a mixed input to one testbed.
- A per-testbed noise floor is used by `qualify` and the harness, and a missing one warns and falls back to 3.0.
- `reset_to_stock` on `najam-1` applies `testbeds/najam-1/stock.yaml`, not the Madhav values, and a missing file is an error.
- A record without the field reads as `madhav-1` and warns. A `legacy.yaml` entry wins over the default.
- A `testbed.yaml` without `testbed_id` is refused.
- Scripted or replay results cannot be pooled with real ones.

## 10. Needs decision

1. The id format (`^[a-z0-9]+-[0-9]+$`) and the two ids, `madhav-1` and `najam-1`.
2. Per-testbed files in a tracked `testbeds/` directory, versus a path outside the repo.
3. Which result sessions ran on `najam-1`, for `legacy.yaml`.
4. Whether the `expert` profile stays shared.
5. Confirmed by Madhav. `setup_host.sh` writes `/etc/hyperion/testbed_id` from a required `TESTBED_ID`, and `KvmBackend` refuses to start if the file differs from `testbed.yaml`. An AMI carries that file with it, so a testbed launched from an existing AMI must have the file rewritten. A build from stock Ubuntu, as the runbook does, is unaffected. Madhav adds the script change in step 2, after #10 merges.
6. Whether bench should refuse scenarios not qualified on this testbed. It needs a machine-readable qualification record that does not exist yet.
7. Confirmed by Madhav. The testbed id goes in the meta line that already holds the post-reset skip. The line is written first and only into an empty file, it is also written by `snapshot-evidence` and `record-calibration`, and it holds the testbed id only, never a hostname or an instance id. Recordings without it still replay.

## 11. What I did not check

I read the code paths above on `main`. I did not run anything, and I did not open any results branch, so the list of old result files is not exhaustive. Writers inside `scripts/` that I did not open (`unattended.sh`, `measure_overhead.sh`, `validate_cgroups.sh`) may produce files that need the same field.

## 12. Step 2 notes

Step 2 implements sections 2 to 7 and the consumers in section 8, except the #10 parts: calibration files (`testbeds/<id>/calibration/`), `verdictstats`, `hyperion calibrate`, `scripts/verdict_validate.py` and `final_problems`. #10 is parked and adds the field itself when it lands.

Settled choices: id format `^[a-z0-9]+-[0-9]+$` (`madhav-1`, `najam-1`); per-testbed files in the tracked `testbeds/` directory; `testbeds/legacy.yaml` exists and is empty (every older result came from madhav-1); `expert` stays in package data; bench does not check qualification.

Interpretations to confirm: a replay backend always reports `replay`, and keeps the id its recording names in `recorded_testbed_id`, so replay results never pool with real ones; scripted and replay runs read `testbeds/madhav-1/stock.yaml` for `reset_to_stock` so tests need no file of their own, and skip the noise-floor lookup.
