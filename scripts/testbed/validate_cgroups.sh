#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/common.sh"
require_root
METRICS="$STATE_DIR/metrics.jsonl"

cpu_share() {
    sleep 35
    tail -n 5 "$METRICS" | jq -s '{t1: ((map(.tenants.t1.cpu_pct // 0) | add / length) * 2 / 100), t2: ((map(.tenants.t2.cpu_pct // 0) | add / length) / 100)}'
}

check() {
    local name="$1" got="$2" want="$3" tol="$4"
    if awk -v g="$got" -v w="$want" -v t="$tol" 'BEGIN { d = g - w; if (d < 0) d = -d; exit !(d <= t) }'; then
        printf '%-34s got %.2f want %.2f +/- %.2f  PASS\n' "$name" "$got" "$want" "$tol"
    else
        printf '%-34s got %.2f want %.2f +/- %.2f  FAIL\n' "$name" "$got" "$want" "$tol"
    fi
}

"$(dirname "$0")/reset.sh" >/dev/null
pin_vm t1 3
pin_vm t2 3
pin_vm t3 2
cg1="$(vm_cgroup t1)"
cg2="$(vm_cgroup t2)"
gssh t1 'nohup stress-ng --cpu 2 --timeout 0 >/dev/null 2>&1 &'
gssh t2 'nohup stress-ng --cpu 1 --timeout 0 >/dev/null 2>&1 &'
log "t1 (2 vCPUs) and t2 (1 vCPU) both busy on host CPU 3; each case takes about 35 s"

echo 100 > "$cg1/cpu.weight"
echo 100 > "$cg2/cpu.weight"
s="$(cpu_share)"
check "equal weight: t1 CPU share" "$(jq .t1 <<< "$s")" 0.50 0.10

echo 400 > "$cg1/cpu.weight"
s="$(cpu_share)"
check "t1 weight 4x: t1 CPU share" "$(jq .t1 <<< "$s")" 0.80 0.10

echo 100 > "$cg1/cpu.weight"
echo "20000 100000" > "$cg2/cpu.max"
s="$(cpu_share)"
check "t2 cpu.max 20%: t2 CPUs used" "$(jq .t2 <<< "$s")" 0.20 0.05
check "t2 cpu.max 20%: t1 CPUs used" "$(jq .t1 <<< "$s")" 0.80 0.10

"$(dirname "$0")/reset.sh" >/dev/null
log "cgroup validation done; testbed reset"
