"""Build a small guarded repository and a fake home for it. Also run by CI, before `guardrails check`:

    python3 -m tests.fixture_repo <empty folder>    prints the shell variables to export

It is generated, not committed, because guard.sh rightly refuses a .claude/ folder below the root.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EMAIL = "172083893+michaelportale@users.noreply.github.com"  # on guard.sh's allowlist, public in every commit

STOP_HOOK = """#!/usr/bin/env bash
set -u
input=$(cat)
cd "${CLAUDE_PROJECT_DIR:-.}" || exit 0
[ -n "$(git diff --name-only "$(git merge-base HEAD origin/main)"; git ls-files --others --exclude-standard)" ] || exit 0
[ -d .venv ] || { echo '{"systemMessage":"Stop checks: unit tests skipped: create .venv"}'; exit 0; }
out=$(PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests 2>&1) && exit 0
echo "Stop check failed: unit tests. $(printf '%s' "$out" | tail -n 1)" >&2
case "$input" in *'"stop_hook_active": true'*) echo '{"systemMessage":"Stop checks: unit tests still failing"}'; exit 0 ;; esac
exit 2
"""
PRE_HOOK = """#!/usr/bin/env bash
case "$(cat)" in *--force*|*" -f"*) echo "Blocked by .claude/settings.json: force" >&2; exit 2 ;; esac
exit 0
"""


def build(base, broken=False):
    """Returns (repo, env). With broken=True the repository has the holes `check` must find."""
    base = Path(base).resolve()
    home, repo = base / "home", base / "shop"
    env = {**{k: v for k, v in os.environ.items() if not k.startswith("GIT_")}, "HOME": str(home),
           "CODEX_HOME": str(home / ".codex"), "XDG_CACHE_HOME": str(base / "cache"),
           "GIT_CONFIG_GLOBAL": str(home / "gitconfig"), "GIT_CONFIG_NOSYSTEM": "1"}
    files = {
        "CLAUDE.md": "@AGENTS.md\n", "AGENTS.md": "# Rules\n",
        ".gitignore": ".venv/\n.work/\n" + ("" if broken else "CLAUDE.local.md\n.env*\n"),
        "tests/test_base.py": "import unittest\n\n\nclass T(unittest.TestCase):\n    def test_ok(self):\n        pass\n",
        ".claude/hooks/stop.sh": STOP_HOOK, ".claude/hooks/pre.sh": PRE_HOOK,
        ".claude/settings.json": json.dumps({
            "permissions": {"deny": ["Bash(git push --force*)"]},
            "hooks": {
                "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": '"$CLAUDE_PROJECT_DIR"/.claude/hooks/pre.sh'}]}],
                "Stopp" if broken else "Stop": [{"hooks": [{"type": "command", "command": '"$CLAUDE_PROJECT_DIR"/.claude/hooks/stop.sh'}]}],
            }}, indent=2),
        ".codex/config.toml": '[[hooks.PreToolUse]]\nmatcher = "^Bash$"\n[[hooks.PreToolUse.hooks]]\ntype = "command"\n'
                              "command = '\"$(git rev-parse --show-toplevel)/.claude/hooks/pre.sh\"'\n"
                              '[[hooks.Stop]]\n[[hooks.Stop.hooks]]\ntype = "command"\n'
                              "command = '\"$(git rev-parse --show-toplevel)/.claude/hooks/stop.sh\"'\n",
    }
    for rel, text in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        if rel.endswith(".sh") and not (broken and rel.endswith("stop.sh")):
            path.chmod(0o755)

    hooks = home / "hooks"
    hooks.mkdir(parents=True)
    (hooks / "pre-commit").write_text("#!/bin/sh\nexit 0\n")
    (hooks / "pre-commit").chmod(0o755)
    (home / "gitconfig").write_text(
        f"[user]\n\tname = Fixture Author\n\temail = {'someone@example.com' if broken else EMAIL}\n"
        f"[core]\n\thooksPath = {hooks}\n[guardrails]\n\tscript = {ROOT / 'guard.sh'}\n[init]\n\tdefaultBranch = main\n")
    for args in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "base"]):
        subprocess.run(["git", "-C", str(repo), *args], env=env, check=True)
    (repo / ".venv").mkdir()  # git-ignored, like a real one; the fixture's tests need no packages

    from agent_guardrails import codex_trust
    config = f'[projects."{repo}"]\ntrust_level = "trusted"\n'
    if not broken:
        for hook in codex_trust.project_hooks(repo):
            config += f'[hooks.state."{repo}/{hook["file"]}:{hook["suffix"]}"]\ntrusted_hash = "{hook["hash"]}"\n'
    (home / ".codex").mkdir()
    (home / ".codex" / "config.toml").write_text(config)
    return repo, env


if __name__ == "__main__":
    _, made = build(sys.argv[1])
    for name in ("HOME", "CODEX_HOME", "XDG_CACHE_HOME", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM"):
        print(f"{name}={made[name]}")
