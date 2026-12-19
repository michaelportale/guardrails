#!/usr/bin/env bash
# sync.sh: copy guard.sh + the guardrails workflow into each target repo and open a PR there.
#
#   ./sync.sh owner/repo [owner/repo ...]      (default: the repos in targets.local.txt)
#
# targets.local.txt is git-ignored so repository names stay out of this public repo; copy
# targets.example.txt to start one.
#
# For each repo: clones the default branch into a temp dir, copies
#   guard.sh                                  -> .github/guardrails/guard.sh
#   template/.github/workflows/guardrails.yml -> .github/workflows/guardrails.yml
# and, if anything changed, pushes branch chore/guardrails-sync and opens (or updates) a PR.
# It also sets the PERSONAL_DENYLIST secret from ~/.config/git/personal-denylist.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
targets=("$@")
if [ ${#targets[@]} -eq 0 ]; then
  list="$here/targets.local.txt"
  if [ ! -f "$list" ]; then echo "No $list: copy targets.example.txt to targets.local.txt and list your repos, or pass owner/repo arguments." >&2; exit 2; fi
  while read -r t; do targets+=("$t"); done < <(grep -vE '^\s*(#|$)' "$list")
fi
deny="$HOME/.config/git/personal-denylist"
work=$(mktemp -d)

for slug in "${targets[@]}"; do
  echo "== $slug"
  if ! gh repo view "$slug" --json name >/dev/null 2>&1; then echo "  skipped: repository not found or no access"; continue; fi
  grep -vE '^\s*(#|$)' "$deny" | gh secret set PERSONAL_DENYLIST --repo "$slug" >/dev/null && echo "  secret PERSONAL_DENYLIST set"
  d="$work/${slug//\//_}"
  gh repo clone "$slug" "$d" -- -q
  cd "$d"
  def=$(git symbolic-ref --short HEAD)
  git switch -q -c chore/guardrails-sync
  mkdir -p .github/guardrails .github/workflows
  cp "$here/guard.sh" .github/guardrails/guard.sh
  cp "$here/template/.github/workflows/guardrails.yml" .github/workflows/guardrails.yml
  git add .github/guardrails/guard.sh .github/workflows/guardrails.yml
  if git diff --cached --quiet; then echo "  up to date"; cd "$here"; continue; fi
  git commit -q -m "ci: sync guardrails privacy check

Managed by michaelportale/guardrails. Runs guard.sh on every push and PR:
agent files, personal denylist, gitleaks, commit identities.

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
  git push -q -f -u origin chore/guardrails-sync 2>&1 | grep -v '^remote:' || true
  # Reuse an open PR only: a merged or closed one from an earlier sync must not hide the new commit.
  url=$(gh pr list --repo "$slug" --head chore/guardrails-sync --state open --json url --jq '.[0].url // empty')
  [ -n "$url" ] || url=$(gh pr create --repo "$slug" --base "$def" --head chore/guardrails-sync \
        --title "ci: sync guardrails privacy check" \
        --body "Adds (or updates) the managed guardrails check from michaelportale/guardrails: \`.github/guardrails/guard.sh\` and \`.github/workflows/guardrails.yml\`. Do not edit these here; edit guardrails and re-run \`sync.sh\`.

🤖 Generated with [Claude Code](https://claude.com/claude-code)")
  echo "  $url"
  cd "$here"
done
