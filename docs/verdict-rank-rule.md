# The rank verdict rule

Status: proposed by Madhav (decision 33, awaiting Najam). Opt in with `--verdict-rule rank`; the default is still the interval rule, so every reported result reproduces unchanged. It applies to every tuner, Bayesian optimization, random search and the one-shot LLM included.

## The problem

The interval rule scales its interval by the spread of the 12 baseline windows. Those windows are measured with the fault already active. A fault that stalls some windows inflates that spread, so the interval becomes tens or hundreds of percent wide and a real fix is reported as "no change", which cannot be committed.

## The rule

1. Round one is today's design: old, new, new, old, in blocks of 3 windows.
2. The experiment stops there as "no change" if the effect is within the floor (3%), if the effect and the rank shift disagree in sign, or if the rank shift is below 0.2 in size.
3. Otherwise it runs the mirror image, new, old, old, new. Over the two rounds a linear drift cancels.
4. It says "improved" or "worse" only if, over all 24 windows, the effect is beyond the floor and the rank shift is at least 0.65 in the same direction.

The rank shift compares every old window with every new one: +1 if all new windows are better, 0 if there is no difference, -1 if all are worse. One stalled window can move it by at most 2/12, however large the stall is. The effect size reported is unchanged: the percentile over all requests in each arm.

`ci_low_pct` and `ci_high_pct` hold the leave-one-block-out range for this rule. That is a sensitivity range, not a confidence interval. Restart-only changes keep the interval rule.

## Offline check

`scripts/verdict_rank_validate.py` runs the shipped rule functions on recorded testbed windows. "No change" pieces come from the do-nothing episodes of the finals. For power, the new arm is replaced by windows measured with the reference fix during qualification.

| Scenario | Split | Real fix detected, interval rule | Real fix detected, rank rule | False "improved", rank rule | False "worse", rank rule |
|---|---|---|---|---|---|
| D1 | dev | 36% | 69% | 0% | 0% |
| D2 | dev | 82% | 100% | 0% | 0% |
| D6 | dev | 11% | 100% | 0% | 2.2% |
| TR1 | dev | 49% | 100% | 0% | 0% |
| X1 | dev | 65% | 100% | 0% | 0% |
| N1 | dev | | | 0% | 0% |
| N2 | dev | | | 0% | 0% |
| D5 | held-out | 100% | 100% | 0% | 0% |
| D7 | held-out | 100% | 100% | 0% | 0% |
| D9 | held-out | 100% | 100% | 0% | 2.2% |
| D10 | held-out | 8% | 74% | 0% | 0% |
| N3 | held-out | | | 0% | 0% |
| N4 | held-out | | | 0% | 0% |

The thresholds were chosen on dev recordings only, then the held-out rows were scored once.

## What this does not show

- It is offline. No agent has run with this rule on the testbed, so it says nothing yet about fix rates.
- Each row has 45 or 75 overlapping pieces cut from 3 or 5 episodes. Zero errors in 45 overlapping pieces does not prove a rate below 3%.
- The dev rows are in-sample.
- D6 is too optimistic: its fixed windows come from long stretches, and in live episodes its effect showed up as one stall landing in the old arm. The rule correctly refuses that case.
- The interval rule is scored with 12 windows and the rank rule with up to 24, so part of the gain is more data. A no-change experiment averages 12 to 18 windows.
- The thresholds were not swept again for other block lengths. Use `--block-windows 3`.

## Cost

A full experiment is 36 windows with the switch gaps, about 180 seconds, against 18 windows and about 90 seconds. Six full experiments plus the 48-window skip and the baseline come to about 1,400 seconds before any LLM time. Finals with this rule should use `--max-seconds 2700` for every tuner.
