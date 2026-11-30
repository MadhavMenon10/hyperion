#!/usr/bin/env bash
set -u
stopped=()
failed=()
while read -r timer; do
    [ -n "$timer" ] || continue
    unit="$(systemctl show -p Unit --value "$timer" 2>/dev/null || true)"
    if sudo systemctl stop "$timer"; then
        stopped+=("$timer")
    else
        failed+=("$timer")
    fi
    if [ -n "$unit" ] && systemctl is-active --quiet "$unit"; then
        if sudo systemctl stop "$unit"; then
            stopped+=("$unit")
        else
            failed+=("$unit")
        fi
    fi
done < <(systemctl list-units --type=timer --state=active --plain --no-legend | awk '{print $1}')
if systemctl is-active --quiet unattended-upgrades.service; then
    if sudo systemctl stop unattended-upgrades.service; then
        stopped+=(unattended-upgrades.service)
    else
        failed+=(unattended-upgrades.service)
    fi
fi
if command -v snap >/dev/null 2>&1; then
    if timeout 20 sudo snap refresh --hold >/dev/null 2>&1; then
        stopped+=(snap-refresh-held)
    else
        failed+=(snap-refresh-hold)
    fi
fi
left="$(systemctl list-units --type=timer --state=active --plain --no-legend | awk '{print $1}' | tr '\n' ' ')"
echo "stopped: ${stopped[*]:-none} | failed: ${failed[*]:-none} | timers_still_active: ${left:-none}"
