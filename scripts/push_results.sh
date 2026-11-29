#!/usr/bin/env bash
set -euo pipefail
if [[ $# -ne 2 || ! -f "$1" || ! "$2" =~ ^[0-9a-f]{64}$ ]]; then
    echo "usage: push_results.sh hyperion-results-NAME.tar.gz SHA256" >&2
    exit 2
fi
tarball="$(cd "$(dirname "$1")" && pwd)/$(basename "$1")"
expected="$2"
actual="$( (sha256sum "$tarball" 2>/dev/null || shasum -a 256 "$tarball") | awk '{print $1}')"
if [[ "$actual" != "$expected" ]]; then
    echo "refusing: checksum $actual does not match $expected" >&2
    exit 1
fi
name="$(basename "$tarball" .tar.gz)"
name="${name#hyperion-results-}"
if [[ ! "$name" =~ ^[a-z0-9-]{3,40}$ ]]; then
    echo "refusing: unexpected results name '$name'" >&2
    exit 1
fi
if tar -tzf "$tarball" | grep -qvE "^$name(/|$)" || tar -tzf "$tarball" | grep -qE '(^|/)\.\.(/|$)'; then
    echo "refusing: the archive holds paths outside $name/" >&2
    exit 1
fi
if tar -tvzf "$tarball" | grep -qvE '^[-d]'; then
    echo "refusing: the archive holds links or special files" >&2
    exit 1
fi
repo="$(git rev-parse --show-toplevel)"
cd "$repo"
if [[ -n "$(git status --porcelain)" ]]; then
    echo "refusing: commit or stash your changes first" >&2
    exit 1
fi
if ! command -v gitleaks >/dev/null 2>&1; then
    echo "refusing: install gitleaks so the results can be scanned before pushing" >&2
    exit 1
fi
start="$(git rev-parse --abbrev-ref HEAD)"
made=""
cleanup() {
    local status=$?
    if [[ $status -ne 0 && -n "$made" ]]; then
        git checkout -q -f "$start"
        git clean -fdq -- "results/$name"
        git branch -q -D "results/$name" 2>/dev/null || true
        echo "push_results: stopped; back on $start with nothing left behind" >&2
    fi
}
trap cleanup EXIT
git fetch -q origin main
made=1
git checkout -q -B "results/$name" origin/main
mkdir -p results
tar -C results -xzf "$tarball" --no-same-owner --no-same-permissions
gitleaks dir --no-banner --redact "results/$name"
code="unknown"
if [[ -f "results/$name/code-version.json" ]]; then
    code="$(sed -n 's/.*"commit": *"\([0-9a-f]\{7\}\).*/\1/p' "results/$name/code-version.json" | head -n 1)"
fi
git add "results/$name"
git commit -q -m "Testbed results: $name (code ${code:-unknown})"
git push -q origin "results/$name"
git checkout -q "$start"
echo "pushed results/$name"
