#!/usr/bin/env bash
# Stop: syntax-check and lint the shell scripts this branch changes, committed or not. Exit 2 (with
# the failure on stderr) sends Claude back to fix it; a missing tool never blocks. The full suite
# (tests/run.sh, about 45s) is too slow for every stop, so it stays a pre-commit step and in CI.
set -u

command -v jq >/dev/null 2>&1 || { echo "stop checks skipped: install jq (brew install jq)" >&2; exit 0; }
[ "$(jq -r '.stop_hook_active // false' 2>/dev/null)" = "true" ] && exit 0

cd "${CLAUDE_PROJECT_DIR:-$(dirname "$0")/../..}" || exit 0

# Diffing against HEAD alone would skip a change committed before Stop.
if ! base=$(git merge-base HEAD origin/main 2>/dev/null); then
  base=HEAD
  echo "stop checks: no origin/main merge base, checking uncommitted changes only" >&2
fi

files=()
while IFS= read -r f; do
  [ -f "$f" ] && files+=("$f")
done < <({ git diff --name-only "$base"; git ls-files --others --exclude-standard; } 2>/dev/null |
  grep -E '(\.sh|/_dispatch)$' | sort -u)
[ "${#files[@]}" -gt 0 ] || exit 0

fail() { { echo "Stop check failed: $1. Last 40 lines:"; printf '%s\n' "$2" | tail -n 40; } >&2; exit 2; }

for f in "${files[@]}"; do
  out=$(bash -n "$f" 2>&1) || fail "bash -n $f" "$out"
done
if command -v shellcheck >/dev/null 2>&1; then
  out=$(shellcheck "${files[@]}" 2>&1) || fail "shellcheck" "$out"
else
  echo "shellcheck skipped: brew install shellcheck" >&2
fi
exit 0
