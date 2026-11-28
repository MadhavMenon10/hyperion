#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/common.sh"
require_root
if [[ $# -ne 1 || ! "$1" =~ ^[a-z0-9-]{3,40}$ ]]; then
    echo "usage: collect_results.sh SESSION_NAME (lowercase letters, digits and dashes)" >&2
    exit 2
fi
name="$1"
key=/root/.ssh/hyperion_deploy
dest="$REPO_DIR/results/$name"
mkdir -p "$dest/episodes" "$dest/evidence" "$dest/raw"
for f in "$STATE_DIR"/qualify-*.json "$STATE_DIR"/check-backend.json "$STATE_DIR"/stock-captured.yaml "$STATE_DIR"/cpu_topology.txt "$STATE_DIR"/noise-*.json; do
    [[ -f "$f" ]] && cp "$f" "$dest/"
done
for f in "$STATE_DIR"/raw/*.txt; do
    [[ -f "$f" ]] && cp "$f" "$dest/raw/"
done
for f in "$STATE_DIR"/evidence/*.jsonl; do
    [[ -f "$f" ]] && cp "$f" "$dest/evidence/"
done
for run in "$STATE_DIR"/runs/*/; do
    [[ -d "$run" ]] || continue
    out="$dest/episodes/$(basename "$run")"
    mkdir -p "$out"
    for f in result.json audit.jsonl backend.jsonl; do
        [[ -f "$run$f" ]] && cp "$run$f" "$out/"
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
size="$(du -sh "$dest" | cut -f1)"
cd "$REPO_DIR"
export GIT_SSH_COMMAND="ssh -i $key -o UserKnownHostsFile=/root/.ssh/known_hosts -o IdentitiesOnly=yes"
git checkout -q -B "results/$name"
git add "results/$name"
git -c user.name="Madhav Anand Menon" -c user.email="136590874+MadhavMenon10@users.noreply.github.com" -c commit.gpgsign=false \
    commit -q -m "Testbed results: $name"
git push -q origin "results/$name"
git checkout -q main
log "pushed $count files ($size) to branch results/$name"
