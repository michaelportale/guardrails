#!/usr/bin/env bash
# Stop: syntax-check and lint the shell scripts this branch changes, committed or not. Exit 2 (with
# the failure on stderr) sends Claude back to fix it; a missing tool never blocks. The full suite
# (tests/run.sh, about 45s) is too slow for every stop, so it stays a pre-commit step and in CI.
set -u

command -v jq >/dev/null 2>&1 || { echo '{"systemMessage":"Stop checks skipped: install jq (brew install jq)"}'; exit 0; }
active=$(jq -r '.stop_hook_active // false' 2>/dev/null)

# A failure blocks once per turn. The next stop checks again but only warns, so this cannot loop.
# finish shows the user what still fails or was skipped: stderr stays hidden when a hook exits 0.
warning=""
warn() { echo "$1" >&2; warning="$warning${warning:+; }$1"; }
finish() { [ -z "$warning" ] || jq -cn --arg m "Stop checks: $warning" '{systemMessage: $m}'; exit 0; }
fail() {
  { echo "Stop check failed: $1. Last 40 lines:"; printf '%s\n' "$2" | tail -n 40; } >&2
  [ "$active" = true ] || exit 2
  warn "$1 still failing, and Claude stopped anyway. Any later checks did not run"
  finish
}

cd "${CLAUDE_PROJECT_DIR:-$(dirname "$0")/../..}" || exit 0

# Diffing against HEAD alone would skip a change committed before Stop.
if ! base=$(git merge-base HEAD origin/main 2>/dev/null); then
  base=HEAD
  warn "no origin/main merge base, checking uncommitted changes only"
fi

files=()
while IFS= read -r f; do
  [ -f "$f" ] && files+=("$f")
done < <({ git diff --name-only "$base"; git ls-files --others --exclude-standard; } 2>/dev/null |
  grep -E '(\.sh|/_dispatch)$' | sort -u)
[ "${#files[@]}" -gt 0 ] || finish

for f in "${files[@]}"; do
  out=$(bash -n "$f" 2>&1) || fail "bash -n $f" "$out"
done
if command -v shellcheck >/dev/null 2>&1; then
  out=$(shellcheck "${files[@]}" 2>&1) || fail "shellcheck" "$out"
else
  warn "shellcheck skipped: brew install shellcheck"
fi
finish
