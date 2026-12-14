#!/usr/bin/env bash
set -u
if [[ $# -lt 3 || ! "$1" =~ ^[0-9]+$ || ! "$2" =~ ^[1-9][0-9]*$ ]]; then
    echo "usage: qualify_queue.sh SKIP_WINDOWS ATTEMPT SCENARIO..." >&2
    echo "qualifies each scenario in turn against N1; results go to qualify-<TESTBED_ID>-<ID>-attempt<ATTEMPT>.json, progress to raw/qualify-progress.txt" >&2
    exit 2
fi
skip="$1"
attempt="$2"
shift 2
state="${STATE_DIR_OVERRIDE:-/var/lib/hyperion}"
cd "${REPO_DIR_OVERRIDE:-/opt/hyperion}" || exit 1
mkdir -p "$state/raw"
testbed="$(awk '$1 == "testbed_id:" {print $2}' "${TESTBED_YAML_OVERRIDE:-/etc/hyperion/testbed.yaml}")"
if [[ -z "$testbed" ]]; then echo "no testbed_id line in the testbed file" >&2; exit 1; fi
progress="$state/raw/qualify-progress.txt"
note() { echo "$(date -u +%FT%TZ) $*" >> "$progress"; }
note "queue start: $* skip=$skip attempt=$attempt commit=$(git log --oneline -1 2>/dev/null | cut -c1-7)"
for s in "$@"; do
    id="${s^^}"
    out="$state/qualify-$testbed-$id-attempt$attempt.json"
    partial="$state/raw/qualify-$testbed-$id-attempt$attempt-partial.txt"
    if [[ -s "$out" ]]; then note "$id already done, not re-run"; continue; fi
    if [[ -e "$partial" ]]; then note "$id attempted before without a result, not re-run"; continue; fi
    if [[ -e "$out.tmp" ]]; then mv "$out.tmp" "$partial"; note "$id was interrupted in an earlier run, kept as raw/qualify-$testbed-$id-attempt$attempt-partial.txt, not re-run"; continue; fi
    if [[ ! -f "scenarios/$s.yaml" ]]; then note "$id has no scenario file, skipped"; continue; fi
    start="$(date +%s)"
    note "$id started"
    .venv/bin/hyperion qualify --backend kvm --testbed /etc/hyperion/testbed.yaml --scenario "scenarios/$s.yaml" --clean scenarios/n1.yaml \
        --attempt "$attempt" --skip-windows "$skip" > "$out.tmp" 2> "$state/raw/qualify-$testbed-$id-attempt$attempt-stderr.txt"
    rc=$?
    mins=$(( ($(date +%s) - start) / 60 ))
    if jq -e .scenario_id "$out.tmp" > /dev/null 2>&1; then
        mv "$out.tmp" "$out"
        note "$id rc=$rc ${mins}min $(jq -c '{qualified, loss_pct, noise_log_sd_pct, drift_log_mean, recovery, signal_ok, fix_ok}' "$out")"
    else
        mv "$out.tmp" "$partial"
        note "$id rc=$rc ${mins}min no result, see raw/qualify-$testbed-$id-attempt$attempt-stderr.txt"
    fi
done
note "queue done"
