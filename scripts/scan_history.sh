#!/usr/bin/env bash
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
if ! command -v gitleaks >/dev/null 2>&1; then
    echo "scan_history: gitleaks not found on PATH" >&2
    exit 1
fi
gitleaks git --redact --no-banner --exit-code 1 --log-opts="--all"
