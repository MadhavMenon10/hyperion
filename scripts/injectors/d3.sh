#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/../testbed/common.sh"
require_root
mapfile -t rows < <(lscpu -p=CPU,CORE | grep -v '^#')
declare -A core_of=()
for row in "${rows[@]}"; do
    core_of[${row%%,*}]="${row##*,}"
done
c0="${core_of[0]}"
other=()
mate=""
for cpu in "${!core_of[@]}"; do
    if [[ $cpu -eq 0 ]]; then
        continue
    fi
    if [[ ${core_of[$cpu]} == "$c0" ]]; then
        mate="$cpu"
    else
        other+=("$cpu")
    fi
done
mapfile -t other < <(printf '%s\n' "${other[@]}" | sort -n)
if [[ -z "$mate" || ${#other[@]} -ne 2 || ${core_of[${other[0]}]} != "${core_of[${other[1]}]}" ]]; then
    echo "D3 needs 2 cores x 2 hyperthreads with CPU 0 sharing a core; got: ${rows[*]}" >&2
    exit 1
fi
a="${other[0]}"
b="${other[1]}"
pin_vm t1 "$a,$mate"
pin_vm t2 "$b"
pin_vm t3 "$b"
gssh t2 'nohup stress-ng --cpu 1 --timeout 0 >/dev/null 2>&1 &'
log "D3: t1 on CPUs $a,$mate; busy t2 on CPU $b, the hyperthread sibling of t1's CPU $a"
log "D3 reference fix: vcpu_pin t1 -> $a,$b (one whole core) and vcpu_pin t2 -> $mate"
