# guardrails

One set of privacy and hygiene checks (`guard.sh`), run in two places:

- **Locally**, from the global git `pre-commit` hook, on staged changes (`guard.sh staged`). The hook finds this script through `git config --global guardrails.script`.
- **In CI**, on every push and pull request (`guard.sh range <base> <head>`). This also covers commits made by cloud agents, which never run local hooks.

This repository is the single source. `sync.sh` copies `guard.sh` and `template/.github/workflows/guardrails.yml` into each repository listed in your git-ignored `targets.local.txt` (start from `targets.example.txt`) and opens a PR there. To change the check everywhere: edit `guard.sh`, test it, run `./sync.sh`.

## What it checks

1. Shared agent files are committed; personal ones, tool state and scrap are not. Allowed: `CLAUDE.md` and `AGENTS.md` anywhere (the root `AGENTS.md` is capped at 40 lines), `GEMINI.md`, `.github/copilot-instructions.md`, `PRD.md`, `.mcp.json`, `docs/plans/` (dated plans and handoffs for the next session), and at the repo root: everything under `.claude/`, `.cursor/rules/`, `.agents/skills/`, `.codex/config.toml`, `.serena/project.yml` and `.serena/.gitignore`, and Impeccable's shared config (`.impeccable/config.json`, `design.json`, `surfaces/`, `live/config.json`, `critique/ignore.md`). Tool folders are judged by contents: config a teammate's tool reads is allowed, anything generated per run (cache, sessions, screenshots) is not. Always blocked, even inside an allowed folder: `CLAUDE.local.md`, `.claude/settings.local.json`, `.claude/launch.json`, `.claude/worktrees/`, any agent tool folder below the repo root, and `.work/` (scrap). Also blocked: the rest of `.codex/`, `.serena/`, `.impeccable/`, `.cursor/` and `.agents/`, all of `.superpowers/`, `.taste-skill/` and `.playwright-cli/`, `.cursorrules`, `.windsurfrules`, `NEXT_STEPS.md`, `STABILIZATION_CHECKPOINT.md`, and scrap folders under `docs/` (`superpowers`, `specs`, `ideation`, `reviews`, `handoffs`, `notes`, `scratch`, `drafts`). Blocking is by folder, not by file name.
2. Terms from a personal denylist never appear in added lines or commit messages (locally via the `commit-msg` hook, `guard.sh msg`; in CI via every commit in the range). A term matches anywhere, case-insensitive; prefix it with `=` to match whole words only, so `=hell` catches "hell" but not "shell". Use that for short words and profanity. The denylist is not in any repository: locally it is `~/.config/git/personal-denylist`; in CI it is the `PERSONAL_DENYLIST` repository secret (`sync.sh` sets it). Matched values are never printed.
3. No secrets, via a pinned, checksum-verified gitleaks.
4. In CI: no commit is authored or committed with a denylisted (personal) email.
5. Every author and committer email is on an allowlist: `172083893+michaelportale@users.noreply.github.com`, the legacy `michaelportale@users.noreply.github.com`, `noreply@github.com` (web merges), `noreply@anthropic.com` (Claude cloud sessions) and `*[bot]@users.noreply.github.com`. Locally it checks `git var GIT_AUTHOR_IDENT`/`GIT_COMMITTER_IDENT`; in CI, every commit in the range. Add entries with `ALLOWED_COMMIT_EMAILS` (newline-separated; exact, or `*suffix`), or per repository with the `ALLOWED_COMMIT_EMAILS` Actions variable.

### Private vault exemption

`~/ObsidianHomeBase` is a personal notes vault, so personal terms are its content. With `git config guardrails.privateVault true` set in that repository, the local hooks skip the denylist, the `docs/` scrap folders and the `AGENTS.md` cap. Gitleaks, the commit email allowlist and the agent tool state check still run, and the `pre-push` hook refuses any remote that GitHub does not report as private. The setting is ignored in every other path and in CI. To turn it off: `git config --unset guardrails.privateVault`.

## CI range

`guard.sh ci-range` works out what CI checks. Pull requests check base..head. Pushes check before..after. A new branch checks what it adds over the default branch. A first push or force-push to the default branch checks all of it, rather than skipping.

## Local half (`local/`)

- `local/git-hooks/_dispatch`: the global hook dispatcher (`core.hooksPath`). It runs `guard.sh staged` on pre-commit and chains each repository's own hooks. It refuses to commit when this machine has no denylist, since `guard.sh` would otherwise skip that check silently.
- `local/claude/block-bypass.sh`: a Claude Code `PreToolUse` hook for Bash. It refuses `git commit --no-verify`/`-n`, `PRIVACY_HOOK_SKIP=1`, setting `core.hooksPath` or `user.email`, force-pushing to main or master, and Bash commands that read the personal denylist or a `.env` file (the `permissions.deny` Read rules only cover the Read tool). It is a speed bump, not a sandbox.
- `local/install.sh`: reports a missing denylist (it never creates one: keep a copy in your password manager) and installs all of the above, plus a pinned gitleaks and `permissions.deny` rules for the denylist and `.env*` in `~/.claude/settings.json`. It is idempotent and merges without removing anything. Run it from the checkout you keep on main, because the hook links point into it. `--check` reports what is missing; `--diff` shows the settings change.

## Tests

`bash tests/run.sh` builds throwaway repositories with a fake `HOME` and a fake denylist term, and covers every check, `ci-range`, `block-bypass.sh` and `install.sh`, then runs shellcheck. `.github/workflows/self-test.yml` runs it on every push and pull request.

## Limits

- On GitHub Free, private repositories cannot require a passing check before merge, so a failure there is a red ✗, not a block.
- Pull requests from forks receive no secrets, so the denylist check is skipped for them and the job prints a notice saying so; the other checks still run. Same-repository pull requests and pushes require the denylist.
