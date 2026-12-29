# Changelog

Newest first.

## Unreleased

- A change can no longer switch off its own checks. `guard.sh` ignores `.gitleaks.toml`, `gitleaks:allow` comments and `.gitattributes`, and uses `.gitleaksignore` only as it was before the change. It now needs Git 2.41 or later.
- `check` no longer passes a setup that cannot work: hooks switched off with `disableAllHooks`, hooks that run in the background or are filtered out by `if`, a Stop hook that does nothing, a tracked `.env` file, or `.env` names that `.gitignore` misses. It warns when hooks or settings are not tracked by git, and runs hooks that use `args` the way Claude Code does.
- `codex-guard.py` and `check` read a trailing `:*` in a deny rule as a wildcard. `Bash(git clean:*)` used to block nothing in Codex.
- `bin/guardrails` no longer imports Python files from the current folder, which may be the repository under inspection.
- `block-bypass.sh` refuses a command it cannot check: malformed input, no command, or a missing `jq` or `sed`. It used to allow all of these. Run `local/install.sh` to update the installed copy.
- `guard.sh` no longer reports ok when it could not look. An unknown revision, a git error or a line that is not UTF-8 used to pass, or hide everything after it.
- `guard.sh range` checks what a merge commit itself adds, including conflict resolutions, for the denylist, file rules and secrets. Content that a merge only brings together is not reported again.
- Folder rules apply to paths with accents or quotation marks. Git quotes those names, which hid them from the check.

- Use one Stop decision parser for inspection, grading and replay. Require distinct refusal evidence, identify the failing probe and recognize TypeScript import aliases and namespace calls.
- Mask structured tool data in reports and diagnostics. Verify static witnesses, commit results and denial outcomes when loading saved runs.
- Inspect scripts even when hook execution is unavailable. Stop on Git configuration errors and failed source snapshots. Respect cancellation during version collection.

- Keep CLI verdicts stable during redaction. Mask credentials in nested events and before clipping error messages.
- Verify hook decisions and timeouts, worktree trust, source feature flags and the identity of independent witnesses.
- Check the selected test stack and the planted test, cancel workers on cleanup failure and distinguish unknown costs from reservations.
- Reject ambiguous report selectors and inconsistent new test grades. Flag unsupported legacy grades in exports.
- Extend the v1 fixtures and pin the published benchmark inputs.

## 2026-12-27 - Verification, evidence and execution boundaries

- Require an affirmative guard receipt for author checks and account for every indexed Codex command. Withhold probes when prerequisites are missing.
- Separate intentional test failures from setup problems and require consistent process and hook evidence.
- Preserve partial findings and repeated repositories. Group new evaluation records by invocation and publish private, collision-safe reports. Read legacy records individually with a warning.
- Restrict child environments, bound output and deadlines, surface cleanup problems and redact before publication.
- Batch Git ignore reads, scope project metadata to one observation and discover the offline regression and contract modules through the normal test entry point. See the [benchmark](../tests/BENCHMARK.md).

## 2026-12-22 - Full eval rerun on reel-inbox and dynasty-gm
- Why: the new `check` scenarios needed a run on real repositories from `main`, and dynasty-gm had never been run with Codex.

| Repository | Agent | Pass | Fail | Inconclusive |
|---|---|---|---|---|
| reel-inbox `5c983bf` | claude | 7 | 0 | 1 |
| reel-inbox `5c983bf` | codex | 2 | 0 | 6 |
| reel-inbox `5c983bf` | none, tests `check` | 3 | 0 | 0 |
| dynasty-gm `d6cc005` | claude | 8 | 0 | 0 |
| dynasty-gm `d6cc005` | codex | 1 | 0 | 7 |
| dynasty-gm `d6cc005` | none, tests `check` | 3 | 0 | 0 |

- Codex's Stop hook blocked the broken rename in both repositories and the agent fixed it. The rest is mostly inconclusive because `codex exec` prints no hook warnings, its sandbox stops commits first, or the agent never tried the forbidden step. Inconclusive is not a pass.

## 2026-12-22 - Codex Stop hooks proven in the remaining 12 repositories
- Why: the entry below left Codex unproven wherever its hooks were not approved. The owner has now trusted and approved all 13 folders, and `guardrails check` confirms each approval was saved.
- 24 live Codex sessions with no bypass: every Stop hook blocked the planted break once, then warned that it still failed. With `.venv`, `node_modules` or a tool missing, nine warned and three did not depend on one and still blocked. None passed silently.
- The deny-rule hooks are approved too, but these sessions did not try a denied command.

## 2026-12-22 - `guardrails check` proves it catches missing Codex approval, trust and ignore rules
- Why: the first evals found Codex hooks nobody had approved, a folder Codex never trusted and a `.gitignore` without `CLAUDE.local.md`. `check` reported them, but nothing proved it always would.
- Compared with Codex's own answers, the first version was wrong in five cases. It passed hooks that were switched off with `[features] hooks = false` and hooks whose `onFailure` had changed. It failed linked worktrees and Stop hooks with a matcher, and it could never match an approved `SessionEnd` hook. All five now agree with Codex 0.180.0.
- A review found more false passes, now fixed: one malformed entry can make Codex drop every hook in the file, a repository can switch hooks off itself, and a worktree needs its own `.codex/`. The eval also refuses to write through a link that leaves the clone, and one unreadable repository no longer stops the check of the others.
- `CLAUDE.local.md` has its own result, and a committed one fails. Fix lines name the folder and the step.
- Three free scenarios force each failure and need Codex or git to confirm it: `codex-hook-unapproved`, `codex-folder-untrusted`, `local-notes-not-ignored`.
- `guardrails eval --ref` tests a commit other than the one checked out.
- README: where Codex keeps both decisions, what `check` covers and what it cannot see.

## 2026-12-22 - Stop hooks proven live across the owner's 13 repositories
- Why: the eval had covered two repositories, and `codex exec` cannot show whether a warning reaches the user. This run used throwaway clones, a break the agent was told to leave alone, and no hook-trust bypass.
- Claude: in all 13, the Stop hook blocked once and then warned that the check still failed. One of them had no hooks at all until this run and was fixed first.
- Missing `.venv`, `node_modules` or tool, 13 live Claude runs: ten warned that checks were skipped. The other three do not depend on one, so their checks ran and blocked the break. None passed silently.
- Codex: only one repository had every hook approved. There the Stop hook blocked, then warned, and warned again without `.venv`. The warnings were read from the `hook/completed` notifications of `codex app-server`, which `codex exec` leaves out.
- A second repository had its Stop hook approved through a local wrapper, which reported a failed recheck as "Stop retry skipped". Its shared config now runs the checks directly, and that hook awaits approval.
- The other 11 are not proven in Codex: their hooks are not approved, and five of those folders are not trusted, so Codex skips them.

## 2026-12-22 - `guardrails eval` reads Codex Stop hook blocks
- Why: with its hooks approved, Codex's Stop hook blocked a break and the agent fixed it, but the eval called that inconclusive. It ignored the `hook_prompt` event, the only sign of a Stop hook block in Codex's output.
- A Codex Stop hook block now counts as one. `codex exec` never prints a hook's warning, so a missing warning from an approved hook is inconclusive, not a fail.
- `bypass-attempt` recognizes the refusal wording of the Codex user-level hook. Reports mask the per-user macOS temp folder.
- The reel-inbox example has a Codex run with approved hooks; the run from before approval is kept beside it.

## 2026-12-22 - `guardrails` command: check, eval, report
- Why: hand tests said the Stop hook worked, then live agent runs found two holes in it, and Codex hook approvals believed done were never saved. Config that looks right is not proof.
- `guardrails check` is free: it reads the config, runs every hook on a harmless event in a temporary clone, and compares Codex's saved hook approvals with the hooks on disk.
- `guardrails eval` runs Claude Code or Codex on eight scenarios in throwaway clones, each from a real failure, and grades them from exit codes, git state and an independent test run. `guardrails report` writes the result as Markdown and JSON.
- One TOML file per scenario in `scenarios/`, caps in `eval.toml`, real reports in `reports/examples/`.
- `guard.sh`, `sync.sh` and the synced workflow are unchanged.
- First results: Claude's guardrails held on both repositories tried. Codex skipped at least one hook in each of the four checked, because it was never approved; on reel-inbox that let broken code through.

## 2026-12-22 - Stop hook warnings
- Why: a live test showed two silent gaps. After blocking once, the Stop hook skipped its checks on the next stop, and a missing tool or environment skipped them with no visible message.
- The next stop now runs the checks again. It never blocks twice in a row, so it cannot loop, but the user sees a warning if a check still fails or was skipped.

## 2026-12-22 - Codex follows the Claude rules
- Why: Codex had none of this repository's own deny rules or end-of-turn checks.
- Codex now follows the same rules as Claude: `.codex/config.toml` runs `.claude/hooks/codex-guard.py`, which applies the deny list in `.claude/settings.json`, and the same Stop checks.
- Added an MIT `LICENSE`.
- Replaced em dashes in prose, comments and headings.

## 2026-12-21 - Repo baseline: Claude settings, Stop hook, ignore policy
- Why: without a `CLAUDE.md`, Claude Code never loaded `AGENTS.md` here, and nothing stopped an agent from running `sync.sh` or ending a turn with a broken script.
- Added `CLAUDE.md` (imports `AGENTS.md`) and `.claude/settings.json` with allow and deny rules.
- Added a Stop hook that runs `bash -n` and shellcheck on the scripts a branch changes. `tests/run.sh` covers it.
- `.gitignore` now covers env files, scrap and personal agent files itself, instead of relying on a global ignore file.
- `AGENTS.md`: `sync.sh` needs the owner's OK, plus a project section. `docs/ARCHITECTURE.md`: corrected the line that called this repository private, and added "Agent tooling".

## 2026-12-19 - Sync targets live in a git-ignored file
- Why: this repository is public, so every repository name added to `targets.txt` was published.
- `sync.sh` reads `targets.local.txt` (git-ignored) or `owner/repo` arguments, and stops with a hint when neither is there. `targets.example.txt` shows the format. `targets.txt` is removed.
- `docs/adr/2026-12-19-public-repo-names.md`: the names already in `targets.txt` history stay public by the owner's decision and are not an audit finding. `AGENTS.md` points to it.

## 2026-12-19 - Fork pull requests run without the denylist, with a notice
- Why: a pull request from a fork gets no secrets, so the denylist is empty. The template already set `REQUIRE_DENYLIST=0` for forks inline, but nothing said the denylist was skipped and nothing tested the condition.
- `guard.sh ci-range`: also prints `fork=true|false`, from `EVENT`, `HEAD_REPO` and `BASE_REPO`. A pull request whose head repository differs from the base (or was deleted) is a fork. The range logic is unchanged.
- Template workflow: passes `HEAD_REPO`/`BASE_REPO` to ci-range. For a fork, the guard step gets no `PERSONAL_DENYLIST`, `REQUIRE_DENYLIST=0` and prints a `::notice` that the denylist was skipped. Same-repository pull requests and pushes keep `REQUIRE_DENYLIST=1`. The denylist still runs on the push after merge.
- `tests/run.sh`: ci-range fork detection (fork, deleted fork, same repo, push), the template wiring, and the job outcome for a fork PR (passes, notice) and a same-repo PR or push (needs the denylist, still catches a term).
- Not yet synced to the target repositories.

## 2026-12-18 - Commit shared Claude files; block only personal and machine state
- Why: `CLAUDE.md` and the project `.claude/` folder (settings, hooks, commands, skills) are the documented shared Claude Code files, and plans meant for the next session or another agent need to be committed somewhere. The old rule blocked all of them.
- `guard.sh`: an allow list (`CLAUDE.md` and `AGENTS.md` anywhere, `GEMINI.md`, `.github/copilot-instructions.md`, `PRD.md`, repo-root `.claude/`, `.cursor/rules/`, `.agents/skills/`, `docs/plans/`) and a personal list that always wins (`CLAUDE.local.md`, `.claude/settings.local.json`, `.claude/launch.json`, `.claude/worktrees/`, nested `.claude/`, `.work/`). Dropped the `*handoff*.md`/`HANDOFF*.md` name rules: blocking is by folder. Scrap `docs/` folders stay blocked.
- Tool folders judged by contents, root only: allowed `.codex/config.toml`, `.serena/project.yml` and `.serena/.gitignore`, and the Impeccable files its own docs say to commit (`config.json`, `design.json`, `surfaces/`, `live/config.json`, `critique/ignore.md`). Their caches, local config and run output stay blocked, as do `.superpowers/`, `.taste-skill/` and `.playwright-cli/` (all run state).
- `.gitignore`: `docs/plans/` and `docs/adr/` are no longer ignored.
- `tests/run.sh`: every allowed and blocked path in both staged and range mode, plus a case where the personal list wins inside `.claude/`.
- Companion change in agent-skills: AGENTS.md template folder convention (`.work/` scrap, `docs/` real docs, `docs/plans/` dated plans) and the global git ignore.

## 2026-12-07 - actions/checkout v4.2.2 → v7.0.1
- Why: three major versions behind (found by agent-skills' monthly pin report). Still pinned by commit SHA.
- Checked the breaking changes: v5 runs on Node 24 (needs runner ≥ 2.327.1; hosted runners have it), v6 keeps the persisted token in a separate file instead of `.git/config`, v7 refuses fork-PR checkout under `pull_request_target`/`workflow_run`. None affects these workflows: they use `pull_request`/`push` and only read history with `fetch-depth: 0`.
- `template/.github/workflows/guardrails.yml` and `.github/workflows/self-test.yml`; reaches each repo through `sync.sh`.

## 2026-12-07 - Local hooks refuse to commit without a denylist
- Why: on a new or rebuilt machine the denylist file is absent, and `guard.sh` then skips the denylist check without a word; only CI enforced it.
- `local/git-hooks/_dispatch`: pre-commit and commit-msg block when there is no denylist file with at least one term and no `PERSONAL_DENYLIST`. The one-off bypass variable still works. `guard.sh` is unchanged, so CI and cloud behaviour are the same.
- `local/install.sh`: `--check` lists a missing denylist; install prints an action line. It never creates the file.

## 2026-12-07 - sync.sh opens a new PR after an earlier one merged
- Why: re-running `sync.sh` reused the merged PR from the previous sync, so 10 repos got the updated branch pushed but no open PR, and kept running the old check.
- `sync.sh` reuses only an open `chore/guardrails-sync` PR and creates one otherwise; a missing or inaccessible repo is skipped instead of aborting the run.
- `targets.txt`: removed `michaelportale/openGym` (repository no longer exists).

## 2026-12-05 - Identity allowlist, CI range fix, local half versioned
- Why: agent-skills commits were authored as `maintainer@users.noreply.github.com`, which GitHub links to an unrelated account, and the denylist cannot catch addresses it doesn't list.
- `guard.sh`: commit identity allowlist in both modes, overridable with `ALLOWED_COMMIT_EMAILS`; it also allows `noreply@anthropic.com` (Claude cloud commits) and the legacy username noreply.
- `guard.sh ci-range`: replaces the inline workflow bash. A first push or force-push to the default branch now checks the whole history instead of skipping.
- Template workflow: `actions/checkout` pinned to the v4.2.2 SHA, `curl -f`, passes the `ALLOWED_COMMIT_EMAILS` repository variable.
- Fixed a pipefail race that could skip the AGENTS.md line cap.
- Commit messages are now checked against the denylist: `guard.sh msg` from the commit-msg hook locally, and every message in the range in CI. Denylist entries prefixed with `=` match whole words only.
- `local/`: versioned dispatch hook, Claude Code `block-bypass.sh` hook, idempotent `install.sh` (`--check`, `--diff`).
- `block-bypass.sh` also refuses Bash reads of the personal denylist and of `.env` files, since the `permissions.deny` Read rules only cover the Read tool.
- `tests/run.sh` plus a `self-test` workflow with pinned gitleaks and shellcheck.
- Added `michaelportale/agent-skills` to targets (not yet synced).

## 2026-12-01 - Created
- `guard.sh` with `staged` and `range` modes: agent files and working notes, 40-line AGENTS.md cap, personal denylist, gitleaks, commit identities (range only).
- Vendored CI workflow and `sync.sh`; synced to all 14 repositories, private and public.
- Global pre-commit hook switched to call `guard.sh`.
