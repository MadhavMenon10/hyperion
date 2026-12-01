# Running Hyperion on Lumen

Lumen is NCSA's model service at `https://lumen.computes.illinois.edu`. It speaks the Anthropic Messages protocol, so Hyperion reaches it through the same client with a different base URL and key. Each role (engineer, reviewer) picks its own endpoint, so the reviewer can stay on Claude while the engineer runs on a Lumen model.

## Setup

1. Create an API key in your own Lumen account. Each person uses their own login and key. Never share a key.
2. Put the key, and nothing else, in `~/.config/lumen/key` and run `chmod 600 ~/.config/lumen/key`.
3. Pass the key to one command at a time as a prefix. Do not export it, and never put it in code, tests, docs, logs or reports:

```
LUMEN_API_KEY="$(cat ~/.config/lumen/key)" uv run hyperion run --backend scripted --llm anthropic \
  --endpoint lumen --model nemotron-3-super-120b-a12b \
  --reviewer-endpoint lumen --reviewer-model nemotron-3-super-120b-a12b \
  --max-coins 1.0 --scenario examples/scenarios/<dev scenario>.yaml
```

## Flags

- `--endpoint {anthropic,lumen}` sets the engineer's endpoint (default `anthropic`). It also applies to the one-shot baseline.
- `--reviewer-endpoint {anthropic,lumen}` sets the reviewer's endpoint (default: the same as `--endpoint`).
- `--max-coins` is the coin limit per episode for calls on Lumen (default 2.0). `--max-usd` still limits calls on the Anthropic endpoint. The two are counted separately, and a call is checked against the limit of its own endpoint.
- Missing `LUMEN_API_KEY` stops the run at startup with a message naming the variable. A Lumen model with no entry in `LUMEN_COINS_PER_MTOK` (`src/hyperion/budget.py`) also stops it: add the price first.

The `anthropic` endpoint always uses `https://api.anthropic.com` and `ANTHROPIC_API_KEY`. A stray `ANTHROPIC_BASE_URL` in the shell is ignored for it.

## Base URL rule

Use `https://lumen.computes.illinois.edu` with no `/v1`. The SDK adds `/v1` itself, and a `/v1` suffix gives 404 on every request.

## Limitations

- No prompt caching. Cached input is billed at the input rate and cache writes are free.
- No strict tools. Lumen refuses `strict: true`, and refuses the server-side fallback beta header. The lumen endpoint forces both off and logs that it did.
- The `effort` setting is ignored.
- Reasoning tokens are billed. A model's hidden reasoning shows up as output tokens, so output counts run well above the visible text.
- No Claude models.
- A student account holds at most 10 coins and refills at 0.10 coins per hour.
- Coin prices in `LUMEN_COINS_PER_MTOK` (`src/hyperion/budget.py`, input and output coins per million tokens) were read from `lumen.computes.illinois.edu/models` on 2026-11-29. Lumen can change prices, so check the page before a long run and update the table if it differs.

## Smoke tests

Both scripts are in `scripts/lumen/` and use the lumen endpoint profile. Run one with `LUMEN_API_KEY="$(cat ~/.config/lumen/key)" uv run python scripts/lumen/<script>.py [model] [trials]`.

- `smoke_simple_tools.py`: 40 of 40 valid, correct calls across the four simple tools on nemotron-3-super-120b-a12b.
- `smoke_propose_experiment.py`: 7 of 10 calls to `propose_experiment`, all of them valid and sensible. The other 3 called `read_config` first.
