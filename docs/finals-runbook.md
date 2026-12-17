# Finals runbook (draft, Dec 15)

The first held-out final run starts on the evening of Dec 16 (decision 28). Before it starts: Madhav has pushed `results/session7-madhav1`, and D12's attempt 3 has run on najam-1. From that moment the scenarios and the agent are frozen (decision 24 item 4, team context section 2).

## 1. Before the first run (both testbeds)

1. Both boxes run the same commit of `main`. Write it down. It is the agent version for every final episode.
   After updating the code, rebuild the load generator, or the box keeps running the old binary: `cd /opt/hyperion/tools/loadgen && go build -o /usr/local/bin/hyperion-loadgen .` The binary from before #71 can exit when it restarts in the same second as memcached (D12, and any memcached restart through the backend), so check `grep -a -c dialUntil /usr/local/bin/hyperion-loadgen` prints 1 or more.
2. Every scenario in the final runs has qualified on the box it runs on. All 7 tuners for a scenario run on that one box (team context section 5).
3. Each box has a calibration file for every goal it runs (section 3), and the final-run check passes for every scenario (section 4).
4. Console spend limit is still $40 and the spend so far is known (decision 19).
5. Every qualification and recording the finals depend on is off both boxes and pushed, because scenario states come from those files: on najam-1, D5 attempt 2, D6 attempt 3, D12 attempt 3, any G1 attempt, and the X1, N1F and N1K recordings; on madhav-1, `results/session7-madhav1` (D7) and `results/session8-madhav1` (D1 attempt 4, D11 attempt 3).

## 2. Which scenario runs where

Held-out first, because every success criterion is judged on held-out scenarios (team context section 9). Dev scenarios run after, if there is time, and are reported separately.

| Box | Held-out | Dev |
|---|---|---|
| najam-1 | D5, D9 (p99); D10 (fio p999); D12 (rps), if it qualifies; N4 (p99, 5 repeats) | D2, TR1, N2 (p99); D6, G1 (p99), if they qualify |
| madhav-1 | D7 (p99), if it qualifies; D11 (p50), if it qualifies; N3 (p99, 5 repeats) | X1, N1 (p99); D1 (p99), if it qualifies |

Every scenario runs all 7 tuners: hyperion, one_shot_llm, bayes_opt, random_search, expert_profile, reset_to_stock, do_nothing. Repeats: 3, and 5 for N3 and N4 (decision 1).

## 3. Calibration files

| File | Built from | Covers |
|---|---|---|
| `testbeds/najam-1/calibration-p99.json` | najam-1 N1 (healthy), X1 recording from Dec 15 (rare_spike) | D2, TR1, D9, N4 now. Add D5, D6, G1, N2 by rebuilding with `--assign` (N2 needs the X1 recording) |
| `testbeds/najam-1/calibration-wr_p999_us.json` | N1F recording (decision 29) | D10 |
| `testbeds/najam-1/calibration-rps.json` | N1K recording (decision 29) | D12 |
| `testbeds/madhav-1/calibration-p99.json` | madhav-1 N1, X1 | X1, N1, N3, D7 (#69). Add D1 with `--assign` if it qualifies |
| `testbeds/madhav-1/calibration-p50_us.json` | madhav-1 N1 and X1; or an N1K recording on madhav-1 if D11 moves to kvhigh (decision 29) | D11, if it qualifies |

One bench run takes one calibration file, so each box runs one `bench` per goal.

## 4. Check before starting

On each box, for each calibration file and its scenarios, the same check the run makes:

```bash
.venv/bin/python -c "
from pathlib import Path
from hyperion import verdictstats as vs
from hyperion.scenario import load_scenario
import sys
cal = vs.Calibration.load(Path(sys.argv[1]))
scs = [load_scenario(Path(p)) for p in sys.argv[2:]]
print(vs.final_problems(cal, [(s.task.scenario_id, s.task.goal) for s in scs], vs.experiment_shapes(3), cal.testbed_id) or 'OK')
" testbeds/najam-1/calibration-p99.json scenarios/d5.yaml scenarios/d9.yaml scenarios/n4.yaml
```

It must print `OK`.

## 5. The command

Every final bench uses these flags. Several defaults are wrong for the finals (scripted backend and LLM, Opus, a $3 cap, a 20-window skip), so none of them may be left out:

```bash
FINAL="--final --backend kvm --testbed /etc/hyperion/testbed.yaml --llm anthropic \
  --model claude-sonnet-5-5 --reviewer-model claude-sonnet-5-5 --max-usd 1 \
  --skip-windows 48 --block-windows 3 --record --record-backend --out /var/lib/hyperion/runs"
TUNERS="hyperion one_shot_llm bayes_opt random_search expert_profile reset_to_stock do_nothing"
```

Example, najam-1 held-out p99:

```bash
.venv/bin/hyperion bench $FINAL --calibration testbeds/najam-1/calibration-p99.json \
  --scenarios scenarios/d5.yaml scenarios/d9.yaml --tuners $TUNERS --repeats 3 --max-total-usd 10
.venv/bin/hyperion bench $FINAL --calibration testbeds/najam-1/calibration-p99.json \
  --scenarios scenarios/n4.yaml --tuners $TUNERS --repeats 5 --max-total-usd 6
```

The box owner types this step on the box. It is never typed by Claude in Chrome or pasted into any chat, because the key must not pass through one.

Put each night's bench commands in one script that starts with `cd /opt/hyperion` and ends with `shutdown -h now`, and start it with the API key prompt (the key never goes in a file or the shell history):

```bash
shutdown -h +780 "finals fail-safe"
read -rsp 'Anthropic API key: ' K; echo
if [ -n "$K" ]; then ANTHROPIC_API_KEY="$K" setsid nohup bash /root/finals/night1.sh > /var/lib/hyperion/raw/finals-night1.log 2>&1 < /dev/null & fi; unset K
```

Then check it started: `pgrep -af night1.sh` must show the script. An empty key (a typo at the prompt) starts nothing.

Do not use `scripts/testbed/unattended.sh` for the finals. It starts the run with `systemd-run`, which does not pass the API key through, so the LLM tuners would fail. Passing it with `--setenv` would expose it, because a transient unit's properties are readable by any user with `systemctl show`.

If the box is still running the next morning after the fail-safe time, the night script hung or the fail-safe was cancelled. Do not kill anything on a guess: check `pgrep -af 'hyperion bench'` and the newest folder in `/var/lib/hyperion/runs/`. If an episode is still writing windows, let it finish; if nothing has written for more than 30 minutes, stop the bench, note which episode was cut, and list it for re-run.

## 6. Time and cost (estimates, not measured)

- Episode length is not measured for the final settings. An estimate from the settings (about 5 s per window, a 48-window skip, a 12-window baseline, 6 experiments of 14 windows) is 7 to 15 minutes per episode, about 4 hours per scenario at 3 repeats and about 6.5 hours at 5. On that estimate najam-1 needs about 22 hours for its held-out scenarios and about 19 for dev, and madhav-1 about 14 and 12.
- Measure it on the first night: the start times of the episode folders in `/var/lib/hyperion/runs/` give each episode's length. Re-plan the remaining nights from the measured figure.
- Cost: Dec 13 live episodes cost about $0.06 each. Each LLM episode is capped at $1, and `--max-total-usd` caps each bench run.

## 7. Each morning

Collect results (`scripts/testbed/collect_results.sh finals-<box>-<night>`), copy the archive off through CloudShell, push it with `scripts/push_results.sh`, and log the episode count, failures and spend in the tracker. A failed episode is re-run only if it failed before the tuner acted (setup failure); every attempt is reported.
