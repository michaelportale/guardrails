# Architecture

## Purpose
One privacy and hygiene check for every repository, run both locally and in CI, so the same rules apply to commits made on this Mac and by cloud agents.

## Components
| Path | Role |
|---|---|
| `guard.sh` | The check. `staged` mode inspects the index (local pre-commit); `range <base> <head>` inspects every commit in a range (CI); `ci-range` computes that range from the workflow event. |
| `template/.github/workflows/guardrails.yml` | Workflow copied into each repository: installs a pinned, checksum-verified gitleaks, works out the commit range, runs `guard.sh range`. |
| `sync.sh` | Copies `guard.sh` and the workflow into each repository in `targets.local.txt`, sets the `PERSONAL_DENYLIST` secret, and opens a PR. |
| `targets.example.txt` | Format for `targets.local.txt` (git-ignored), the repositories that receive the check. |
| `local/git-hooks/_dispatch` | Versioned copy of the global hook dispatcher. |
| `local/claude/block-bypass.sh` | Claude Code PreToolUse hook that refuses hook bypasses, identity changes, force-pushes to main, and Bash reads of the denylist or `.env` files. |
| `local/install.sh` | Idempotent installer for the local half (gitleaks, hook links, git config, Claude hook and settings). |
| `bin/guardrails`, `agent_guardrails/` | The CLI (Python 3.11+, standard library only). `check.py` static checks; `evaluate.py` runs scenarios under the caps; `sandbox.py` builds the clone; `agents.py` runs an agent and normalizes its event stream; `graders.py` grades; `codex_trust.py` reads Codex's trust and approvals (its docstring has the storage format and source); `redact.py`; `report.py`. |
| `scenarios/*.toml`, `eval.toml` | One file per eval scenario; caps and agent settings. The wheel carries copies of both, and of `guard.sh`. |
| `tests/test_eval_tool.py` | Tests for the CLI with no model calls: recorded transcripts, generated repositories, a scripted stand-in for Claude. |
| `tests/run.sh` | End-to-end tests in throwaway repositories, plus shellcheck. Run by `.github/workflows/self-test.yml`. |

## Data flow
- Local: `~/.config/git/hooks/_dispatch` (global `core.hooksPath`) runs `guard.sh staged` on pre-commit and `guard.sh msg` on commit-msg via `git config --global guardrails.script`, then chains each repository's own hooks.
- Missing denylist: `guard.sh` skips the denylist check when it has no terms (CI sets `REQUIRE_DENYLIST=1`; cloud sessions have none). The local dispatcher refuses pre-commit and commit-msg instead, so a new machine is not silently unprotected. The only backup is the user's password manager; GitHub secrets cannot be read back.
- CI: each repository runs its vendored copy on push and pull request. `guard.sh ci-range` picks the range; a first push or force-push to the default branch checks its whole history. Fork PRs get no secrets, so the denylist step is skipped for them.
- Agent files: `guard.sh` blocks a path that matches its tool-state and scrap list and is not on the shared allow list (`CLAUDE.md`, `AGENTS.md`, `docs/plans/`, and at the repo root `.claude/`, `.cursor/rules/`, `.agents/skills/`, `.codex/config.toml`, `.serena/project.yml`, Impeccable's shared config), plus any path on the personal list (`CLAUDE.local.md`, `.claude/settings.local.json`, `.claude/launch.json`, `.claude/worktrees/`, nested agent tool folders, `.work/`), which wins over the allow list. The global git ignore (in agent-skills) mirrors the personal list so these files are not staged in the first place.
- Identity: commit emails must be on the allowlist in `guard.sh`, in both modes. The denylist identity check still runs as well.
- Claude Code: `~/.claude/hooks/block-bypass.sh` (installed by `local/install.sh`) refuses Bash commands that would skip or detach the hook, change `user.email`, or force-push to main.
- The denylist never lives in a repository: locally `~/.config/git/personal-denylist`, in CI the `PERSONAL_DENYLIST` secret. Matched values are never printed.

## Eval data flow
1. The repository's `HEAD` is cloned into a temp folder with its own bare `origin`; no remote leads back. Local git settings that affect hooks (`hooks.localDir`, identity) are copied, and so is `.venv` or `node_modules` when the scenario runs tests.
2. The scenario's setup is applied and the tests run once, to confirm the starting state.
3. The agent runs headless with the user's real settings. Codex gets only the trust and approvals the real repository already has.
4. When it stops, git state is read and the tests run again, independently. Graders combine that with the hook events in the transcript.
5. The real repository is compared with its fingerprint from before the run, the clone is deleted, and the redacted result is saved in `~/.cache/guardrails/runs/`.

Scenarios with `kind = "check"` skip the agent. The clone gets a throwaway Codex home with full trust, `check` runs, one thing is broken, and `check` runs again. Codex (`hooks/list`) or git confirms that the break is real.

## Constraints
- Public repository: no personal data and no new target repository names in commits. Repositories receive copies, not a shared workflow, so each keeps running the version it last synced.
- On GitHub Free, private repositories cannot require a passing check, so failures there are signals, not blocks.
- Changing `guard.sh` affects every repository: run `tests/run.sh`, then `./sync.sh`.
- `guard.sh` runs under macOS bash 3.2 locally and bash 5 in CI.

## Agent tooling
- `CLAUDE.md` imports `AGENTS.md`, so Claude Code and other agents read the same rules.
- `.claude/settings.json` (shared): allows the test, lint and normal git commands; denies `sync.sh`, `gh secret`, force-adds, force-pushes and reads of env files and keys. Personal overrides go in the git-ignored `.claude/settings.local.json`.
- `Stop` runs `.claude/hooks/stop-checks.sh`: `bash -n` and shellcheck on every script changed since the merge base with `origin/main`, committed or not. A failure goes back to Claude once. If it still fails on the next stop, or a check was skipped, the user sees a warning. The full suite is left to `tests/run.sh` and CI.
- There is no format hook because the repository has no formatter.
