#!/usr/bin/env bash
# block-bypass.sh: Claude Code PreToolUse hook (matcher "Bash").
# Refuses commands that switch off or route around the privacy checks:
#   - git commit --no-verify / -n                     (skips the pre-commit hook)
#   - PRIVACY_HOOK_SKIP=1                             (the dispatch hook's one-off bypass)
#   - setting core.hooksPath (git config, git -c)     (detaches the global hook)
#   - force-pushing to main or master                 (--force, -f, --force-with-lease, +ref)
#   - setting user.email (git config, git -c)         (commit identity is fixed per machine)
#   - any command that names the personal denylist    (permissions.deny only covers the Read tool)
#   - reading a .env file with cat, grep, source, <...(templates like .env.example are fine)
# Exit 2 tells Claude Code to block the call and show the reason to the model.
# Input it cannot read, or a missing jq or sed, is refused too: exit 0 would let every command through unchecked.
# A speed bump, not a sandbox: a command written into a script file is not inspected.
set -u
set -f # never glob the tokens we split

unchecked() { echo "Blocked by block-bypass.sh: $1, so the command could not be checked. Ask the user to fix this." >&2; exit 2; }

command -v jq >/dev/null || unchecked "jq is not installed or not on PATH"
input=$(cat)
cmd=$(printf '%s' "$input" | jq -er '.tool_input.command | if type == "string" then . else error("no command") end' 2>/dev/null) \
  || unchecked "the hook input holds no command it can read"
cwd=$(printf '%s' "$input" | jq -r '.cwd // empty' 2>/dev/null)

block() { echo "Blocked by block-bypass.sh: $1. The privacy checks stay on; fix the cause instead." >&2; exit 2; }

case "$cmd" in
  *PRIVACY_HOOK_SKIP=*) block "PRIVACY_HOOK_SKIP bypasses the pre-commit privacy check" ;;
  *personal-denylist*) echo "Blocked by block-bypass.sh: the personal denylist is never read, printed or edited by an agent. Ask the user to change it." >&2; exit 2 ;;
esac

# A real .env file (not a committed template such as .env.example).
is_env_file() {
  local b=${1##*/}
  case "$b" in
    .env.example|.env.sample|.env.template|.env.dist|.env.*.example|.env.*.sample|.env.*.template) return 1 ;;
    .env|.env.*) return 0 ;;
  esac
  return 1
}
env_reader() {
  case "${1##*/}" in
    cat|tac|less|more|head|tail|bat|nl|grep|egrep|fgrep|rg|ag|awk|gawk|sed|cut|sort|uniq|strings|xxd|od|hexdump|base64|source|.|diff|cmp|jq|yq|dotenv|envsubst|scp|rsync|curl|open|code|vim|vi|nano) return 0 ;;
  esac
  return 1
}
check_env_read() {
  local first="" w prev=""
  for w in "$@"; do
    case "$w" in *=*) [ -z "$first" ] && continue ;; esac # leading VAR=value
    [ -z "$first" ] && first=$w
    case "$w" in
      \<?*) is_env_file "${w#<}" && block "reading ${w#<} (secrets stay out of the transcript)" ;;
    esac
    if [ "$prev" = "<" ] && is_env_file "$w"; then block "reading $w (secrets stay out of the transcript)"; fi
    if [ "$w" != "$first" ] && env_reader "$first" && { is_env_file "$w" || is_env_file "${w##*@}"; }; then
      block "${first##*/} $w would put secrets in the transcript"
    fi
    prev=$w
  done
}

lower() { printf '%s' "$1" | tr '[:upper:]' '[:lower:]'; }
protected_key() { case "$(lower "$1")" in core.hookspath|user.email) return 0 ;; esac; return 1; }
is_main() { case "$1" in main|master|refs/heads/main|refs/heads/master) return 0 ;; esac; return 1; }

current_branch() {
  if [ -n "$git_dir_opt" ]; then git -C "$git_dir_opt" rev-parse --abbrev-ref HEAD 2>/dev/null
  elif [ -n "$cwd" ]; then git -C "$cwd" rev-parse --abbrev-ref HEAD 2>/dev/null
  else git rev-parse --abbrev-ref HEAD 2>/dev/null; fi
}

check_commit() {
  local skip_next=0 a rest c
  for a in "$@"; do
    if [ "$skip_next" = 1 ]; then skip_next=0; continue; fi
    case "$a" in
      --no-verify) block "git commit --no-verify skips the pre-commit hook" ;;
      --) return 0 ;;
      --*) ;;
      -?*)
        rest=${a#-}
        while [ -n "$rest" ]; do
          c=${rest%"${rest#?}"}; rest=${rest#?}
          case "$c" in
            n) block "git commit -n skips the pre-commit hook" ;;
            m|F|c|C|t) [ -z "$rest" ] && skip_next=1; break ;; # option takes a value
          esac
        done ;;
    esac
  done
}

check_config() {
  local write=0 read_only=0 a args=()
  for a in "$@"; do
    case "$a" in
      --unset|--unset-all|--replace-all|--add) write=1 ;;
      --get|--get-all|--get-regexp|--get-urlmatch|-l|--list|--show-origin|--show-scope|--name-only) read_only=1 ;;
      -*) ;;
      *) args+=("$a") ;;
    esac
  done
  [ ${#args[@]} -gt 0 ] || return 0
  case "${args[0]}" in
    set|unset) [ ${#args[@]} -gt 1 ] && protected_key "${args[1]}" && block "git config ${args[0]} ${args[1]}" ; return 0 ;;
    get|list) return 0 ;;
  esac
  protected_key "${args[0]}" || return 0
  [ "$read_only" = 1 ] && [ "$write" = 0 ] && return 0
  if [ "$write" = 1 ] || [ ${#args[@]} -gt 1 ]; then block "git config sets ${args[0]}"; fi
}

check_push() {
  local force=0 a refs=() r dst
  for a in "$@"; do
    case "$a" in
      --force|--force-with-lease|--force-with-lease=*) force=1 ;;
      --mirror|--all) refs+=("main") ;; # pushes main too
      --*) ;;
      -*) case "$a" in *f*) force=1 ;; esac ;;
      *) refs+=("$a") ;;
    esac
  done
  # refs[0] is the remote; the rest are refspecs.
  if [ ${#refs[@]} -le 1 ]; then
    [ "$force" = 1 ] && is_main "$(current_branch)" && block "force-push to $(current_branch)"
    return 0
  fi
  for r in "${refs[@]:1}"; do
    dst=${r#+}; dst=${dst##*:}
    [ "$dst" = HEAD ] && dst=$(current_branch)
    if is_main "$dst"; then
      { [ "$force" = 1 ] || [ "${r:0:1}" = + ]; } && block "force-push to $dst"
    fi
  done
  return 0
}

check_git() {
  local a kv
  git_dir_opt=""
  while [ $# -gt 0 ]; do
    a=$1
    case "$a" in
      -c) shift; kv=${1:-}; protected_key "${kv%%=*}" && block "git -c ${kv%%=*}" ;;
      --config-env=*) kv=${a#--config-env=}; protected_key "${kv%%=*}" && block "git --config-env ${kv%%=*}" ;;
      -C) shift; git_dir_opt=${1:-} ;;
      --git-dir|--work-tree|--namespace) shift ;;
      -*) ;;
      *) break ;;
    esac
    shift
  done
  [ $# -gt 0 ] || return 0
  local sub=$1; shift
  case "$sub" in
    commit) check_commit "$@" ;;
    config) check_config "$@" ;;
    push) check_push "$@" ;;
  esac
}

# Drop quoted text that contains spaces (commit messages), unquote the rest,
# then split into simple commands on ; && || | ( ) and newlines.
flat=$(printf '%s' "$cmd" | sed -E "s/\"([^\" ]*)\"/\1/g; s/'([^' ]*)'/\1/g; s/\"[^\"]*\"/Q/g; s/'[^']*'/Q/g") \
  || unchecked "sed failed"
nl=$'\n'
for sep in '&&' '||' ';' '|' '(' ')' '&'; do flat=${flat//"$sep"/$nl}; done

while IFS= read -r line; do
  # shellcheck disable=SC2206 # word splitting is the point; globbing is off
  words=($line)
  [ ${#words[@]} -gt 0 ] && check_env_read "${words[@]}"
  i=0
  while [ $i -lt ${#words[@]} ]; do
    case "${words[$i]##*/}" in
      git) check_git "${words[@]:$((i + 1))}"; break ;;
    esac
    i=$((i + 1))
  done
done <<EOF_CMD
$flat
EOF_CMD
exit 0
