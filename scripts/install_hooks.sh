#!/usr/bin/env bash
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
chmod +x scripts/hooks/pre-commit scripts/hooks/pre-push scripts/scan_history.sh
git config core.hooksPath scripts/hooks
echo "hooks installed: gitleaks runs on every commit (staged changes) and before every push (full history)"
