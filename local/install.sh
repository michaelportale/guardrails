#!/usr/bin/env bash
# install.sh: install the local half of guardrails on this machine. Safe to re-run.
#
#   local/install.sh           install or repair everything below
#   local/install.sh --check   report what is missing, change nothing (exit 1 if anything is)
#   local/install.sh --diff    print the ~/.claude/settings.json change, change nothing
#
# 1. gitleaks (pinned, checksum-verified) in ~/.local/bin, if no gitleaks is on PATH
# 2. ~/.config/git/hooks/_dispatch -> <this checkout>/local/git-hooks/_dispatch, plus one link per hook name
# 3. git config --global core.hooksPath and guardrails.script
# 4. ~/.claude/hooks/block-bypass.sh (Claude Code PreToolUse hook for Bash)
# 5. ~/.claude/settings.json: that hook, and permissions.deny for the denylist and .env files.
#    Merged with jq; nothing already there is removed. A backup is kept as settings.json.bak.
# 6. Reports a missing personal denylist (never creates it; the commit hooks refuse to commit without it).
#
# Run it from the checkout you keep on main: the hook links point into it.
set -euo pipefail

mode="install"
case "${1:-}" in
  "") ;;
  --check) mode="check" ;;
  --diff) mode="diff" ;;
  *) echo "usage: local/install.sh [--check|--diff]" >&2; exit 2 ;;
esac

repo=$(cd "$(dirname "$0")/.." && pwd -P)
hooks_dir="$HOME/.config/git/hooks"
dispatch_src="$repo/local/git-hooks/_dispatch"
hook_names="applypatch-msg commit-msg post-applypatch post-checkout post-commit post-merge post-rewrite pre-applypatch pre-auto-gc pre-commit pre-merge-commit pre-push pre-rebase prepare-commit-msg push-to-checkout"
claude_hook="$HOME/.claude/hooks/block-bypass.sh"
# shellcheck disable=SC2016 # $HOME is expanded by the shell Claude Code runs the hook in
claude_hook_cmd='"$HOME"/.claude/hooks/block-bypass.sh'
settings="$HOME/.claude/settings.json"
deny_rules='["Read(~/.config/git/personal-denylist)","Read(./.env*)"]'

gitleaks_version=8.30.1
gitleaks_sha256() {
  case "$1" in
    darwin_arm64) echo b40ab0ae55c505963e365f271a8d3846efbc170aa17f2607f13df610a9aeb6a5 ;;
    darwin_x64) echo dfe101a4db2255fc85120ac7f3d25e4342c3c20cf749f2c20a18081af1952709 ;;
    linux_arm64) echo e4a487ee7ccd7d3a7f7ec08657610aa3606637dab924210b3aee62570fb4b080 ;;
    linux_x64) echo 551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb ;;
  esac
}

missing=0
note() { echo "  $*"; }
need() { missing=1; echo "missing: $*"; }

command -v jq >/dev/null || { echo "jq is required" >&2; exit 1; }

# The settings.json content this script wants (stdout). Merges, never drops keys.
merged_settings() {
  { if [ -f "$settings" ]; then cat "$settings"; else echo '{}'; fi; } | jq --arg cmd "$claude_hook_cmd" --argjson deny "$deny_rules" '
    .hooks = (.hooks // {})
    | .hooks.PreToolUse = (.hooks.PreToolUse // [])
    | if any(.hooks.PreToolUse[]; any(.hooks[]?; .command == $cmd)) then .
      else .hooks.PreToolUse += [{"matcher": "Bash", "hooks": [{"type": "command", "command": $cmd}]}] end
    | .permissions = (.permissions // {})
    | .permissions.deny = ((.permissions.deny // []) + ($deny - (.permissions.deny // [])))'
}

settings_diff() {
  local cur
  cur=$(mktemp)
  if [ -f "$settings" ]; then jq . "$settings" > "$cur"; else echo '{}' > "$cur"; fi
  merged_settings | diff -u --label "settings.json (now)" --label "settings.json (after install)" "$cur" - || true
  rm -f "$cur"
}

if [ "$mode" = diff ]; then settings_diff; exit 0; fi

# 1. gitleaks
if command -v gitleaks >/dev/null 2>&1; then
  have=$(gitleaks version 2>/dev/null || true)
  [ "$have" = "$gitleaks_version" ] || note "gitleaks $have on PATH (CI pins $gitleaks_version)"
elif [ "$mode" = check ]; then
  need "gitleaks"
else
  os=$(uname -s | tr '[:upper:]' '[:lower:]')
  case "$(uname -m)" in x86_64|amd64) arch=x64 ;; arm64|aarch64) arch=arm64 ;; *) arch=unknown ;; esac
  sum=$(gitleaks_sha256 "${os}_${arch}")
  [ -n "$sum" ] || { echo "no pinned gitleaks for ${os}_${arch}" >&2; exit 1; }
  f="gitleaks_${gitleaks_version}_${os}_${arch}.tar.gz"
  tmp=$(mktemp -d)
  curl -fsSLo "$tmp/$f" "https://github.com/gitleaks/gitleaks/releases/download/v${gitleaks_version}/${f}"
  got=$(shasum -a 256 "$tmp/$f" | cut -d' ' -f1)
  [ "$got" = "$sum" ] || { echo "gitleaks checksum mismatch" >&2; rm -rf "$tmp"; exit 1; }
  tar -xzf "$tmp/$f" -C "$tmp" gitleaks
  mkdir -p "$HOME/.local/bin" && mv "$tmp/gitleaks" "$HOME/.local/bin/gitleaks" && rm -rf "$tmp"
  echo "installed gitleaks $gitleaks_version in ~/.local/bin (make sure it is on PATH)"
fi

# 2. Dispatch hook and hook-name links.
if [ "$(readlink "$hooks_dir/_dispatch" 2>/dev/null || true)" != "$dispatch_src" ]; then
  if [ "$mode" = check ]; then need "$hooks_dir/_dispatch -> $dispatch_src"
  else mkdir -p "$hooks_dir" && ln -sfn "$dispatch_src" "$hooks_dir/_dispatch" && echo "linked _dispatch"; fi
fi
for h in $hook_names; do
  if [ "$(readlink "$hooks_dir/$h" 2>/dev/null || true)" != _dispatch ]; then
    if [ "$mode" = check ]; then need "hook link $h -> _dispatch"
    else ln -sfn _dispatch "$hooks_dir/$h" && echo "linked $h"; fi
  fi
done

# 3. Global git config.
for kv in "core.hooksPath=$hooks_dir" "guardrails.script=$repo/guard.sh"; do
  k=${kv%%=*}; v=${kv#*=}
  if [ "$(git config --global --get "$k" || true)" != "$v" ]; then
    if [ "$mode" = check ]; then need "git config --global $k $v"
    else git config --global "$k" "$v" && echo "set $k"; fi
  fi
done

# 4. Claude Code hook script.
if ! cmp -s "$repo/local/claude/block-bypass.sh" "$claude_hook"; then
  if [ "$mode" = check ]; then need "$claude_hook (missing or out of date)"
  else mkdir -p "$(dirname "$claude_hook")" && install -m 755 "$repo/local/claude/block-bypass.sh" "$claude_hook" && echo "installed block-bypass.sh"; fi
fi

# 5. settings.json.
if [ -n "$(settings_diff)" ]; then
  if [ "$mode" = check ]; then need "settings.json entries (run local/install.sh --diff to see them)"
  else
    mkdir -p "$(dirname "$settings")"
    [ -f "$settings" ] && cp -p "$settings" "$settings.bak"
    tmp=$(mktemp "$settings.XXXXXX")
    merged_settings > "$tmp" && chmod 600 "$tmp" && mv "$tmp" "$settings"
    echo "updated settings.json (backup: settings.json.bak)"
  fi
fi

# 6. The denylist itself. It is personal, so this script never creates it; commits are refused until it exists.
if [ -z "${PERSONAL_DENYLIST:-}" ] && ! grep -qvE '^[[:space:]]*(#|$)' "$HOME/.config/git/personal-denylist" 2>/dev/null; then
  if [ "$mode" = check ]; then need "the denylist at ~/.config/git/personal-denylist (restore it from your password manager)"
  else echo "ACTION NEEDED: restore ~/.config/git/personal-denylist from your password manager; commits are refused until it exists."; fi
fi

if [ "$mode" = check ]; then
  [ "$missing" = 0 ] && echo "guardrails local install: complete"
  exit "$missing"
fi
echo "guardrails local install: done"
