#!/usr/bin/env bash
set -u
stopped=()
while read -r timer; do
    [ -n "$timer" ] || continue
    unit="$(systemctl show -p Unit --value "$timer" 2>/dev/null || true)"
    if sudo systemctl stop "$timer"; then
        stopped+=("$timer")
    fi
    if [ -n "$unit" ] && systemctl is-active --quiet "$unit"; then
        sudo systemctl stop "$unit" && stopped+=("$unit")
    fi
done < <(systemctl list-units --type=timer --state=active --plain --no-legend | awk '{print $1}')
if systemctl is-active --quiet unattended-upgrades.service; then
    sudo systemctl stop unattended-upgrades.service && stopped+=(unattended-upgrades.service)
fi
if command -v snap >/dev/null 2>&1; then
    if timeout 20 sudo snap refresh --hold >/dev/null 2>&1; then
        stopped+=(snap-refresh-held)
    else
        stopped+=(snap-refresh-hold-failed)
    fi
fi
left="$(systemctl list-units --type=timer --state=active --plain --no-legend | awk '{print $1}' | tr '\n' ' ')"
echo "stopped: ${stopped[*]:-none} | timers_still_active: ${left:-none}"
