#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/common.sh"
require_root
if [[ $# -ne 1 || ! "$1" =~ ^[a-z0-9-]{3,40}$ ]]; then
    echo "usage: collect_results.sh SESSION_NAME (lowercase letters, digits and dashes)" >&2
    exit 2
fi
name="$1"
dest="$REPO_DIR/results/$name"
commit="$(git -C "$REPO_DIR" rev-parse HEAD)"
changed="$(git -C "$REPO_DIR" status --porcelain --untracked-files=no -- . ':!results' | awk '{print $NF}')"
mkdir -p "$dest/episodes" "$dest/evidence" "$dest/raw"
testbed_id="$(awk '$1 == "testbed_id:" {print $2}' "$CONF_DIR/testbed.yaml")"
if [[ -z "$testbed_id" ]]; then
    echo "refusing: $CONF_DIR/testbed.yaml has no testbed_id line" >&2
    exit 1
fi
jq -n --arg commit "$commit" --arg changed "$changed" --arg host "$(hostname)" --arg packed "$(date -u +%Y-%m-%dT%H:%M:%SZ)" --arg testbed_id "$testbed_id" \
    '{testbed_id: $testbed_id, commit: $commit, dirty: ($changed != ""), changed_files: ($changed | split("\n") | map(select(. != ""))), host: $host, packed_utc: $packed}' \
    > "$dest/code-version.json"
for f in "$STATE_DIR"/qualify-*.json "$STATE_DIR"/check-backend.json "$STATE_DIR"/stock-captured.yaml "$STATE_DIR"/cpu_topology.txt "$STATE_DIR"/noise-*.json; do
    [[ -f "$f" ]] && cp "$f" "$dest/"
done
for f in "$STATE_DIR"/raw/*.txt; do
    [[ -f "$f" ]] && cp "$f" "$dest/raw/"
done
for f in "$STATE_DIR"/evidence/*.jsonl; do
    [[ -f "$f" ]] && cp "$f" "$dest/evidence/"
done
mkdir -p "$dest/calibration"
for f in "$STATE_DIR"/calibration/*.jsonl "$STATE_DIR"/calibration/*.json; do
    [[ -f "$f" ]] && cp "$f" "$dest/calibration/"
done
[[ -f "$STATE_DIR/metrics.jsonl" ]] && cp "$STATE_DIR/metrics.jsonl" "$dest/raw/metrics.jsonl"
for run in "$STATE_DIR"/runs/*/; do
    [[ -d "$run" ]] || continue
    out="$dest/episodes/$(basename "$run")"
    mkdir -p "$out"
    for f in result.json audit.jsonl backend.jsonl; do
        [[ -f "$run$f" ]] && cp "$run$f" "$out/"
    done
    for f in "$run"*_transcript.jsonl; do
        [[ -f "$f" ]] && cp "$f" "$out/"
    done
done
for f in "$STATE_DIR"/runs/results.jsonl "$STATE_DIR"/runs/summary.json; do
    [[ -f "$f" ]] && cp "$f" "$dest/episodes/"
done
# bench --out puts each bench in its own folder: runs/bench-<time>/<episode>/ plus results.jsonl and summary.json.
for bench in "$STATE_DIR"/runs/*/; do
    [[ -f "${bench}results.jsonl" ]] || continue
    bout="$dest/episodes/$(basename "$bench")"
    mkdir -p "$bout"
    for f in results.jsonl summary.json; do
        [[ -f "$bench$f" ]] && cp "$bench$f" "$bout/"
    done
    for run in "$bench"*/; do
        out="$bout/$(basename "$run")"
        mkdir -p "$out"
        for f in result.json audit.jsonl backend.jsonl; do
            [[ -f "$run$f" ]] && cp "$run$f" "$out/"
        done
        for f in "$run"*_transcript.jsonl; do
            [[ -f "$f" ]] && cp "$f" "$out/"
        done
    done
done
big="$(find "$dest" -type f -size +10M)"
if [[ -n "$big" ]]; then
    echo "refusing: files over 10 MB: $big" >&2
    exit 1
fi
if grep -rlE 'PRIVATE KEY|sk-ant-|AKIA[0-9A-Z]{16}|ASIA[0-9A-Z]{16}|ghp_[A-Za-z0-9]{20}' "$dest" >/dev/null 2>&1; then
    echo "refusing: something in $dest looks like a key or credential:" >&2
    grep -rlE 'PRIVATE KEY|sk-ant-|AKIA[0-9A-Z]{16}|ASIA[0-9A-Z]{16}|ghp_[A-Za-z0-9]{20}' "$dest" >&2
    exit 1
fi
count="$(find "$dest" -type f | wc -l)"
out=/home/ubuntu/hyperion-results-$name.tar.gz
tar -C "$REPO_DIR/results" -czf "$out" "$name"
sha256sum "$out" | awk '{print $1}' > "$out.sha256"
chown ubuntu:ubuntu "$out" "$out.sha256"
if [[ -d "$STATE_DIR/runs" ]]; then
    mv "$STATE_DIR/runs" "$STATE_DIR/runs-packed-$name-$(date -u +%Y%m%d%H%M%S)"
fi
rm -rf "$dest"
log "packed $count files into $out (sha256 $(cat "$out.sha256")); copy it off the host and push it with scripts/push_results.sh"
