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
| `bin/guardrails`, `agent_guardrails/` | The CLI (Python 3.11+, standard library only). `check.py` configuration checks and active probes; `evaluate.py` runs scenarios under the caps; `sandbox.py` builds the clone; `agents.py` runs an agent and normalizes its event stream; `graders.py` grades; `codex_trust.py` reads Codex's trust and approvals (its docstring has the storage format and source); `redact.py`; `report.py`. |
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

## Verification and execution

`cli.py` resolves each argument, keeps input order, handles collisions after redaction and renders the same findings to JSON or text. Failed discovery or incomplete verification adds a failure without discarding earlier work. The CLI loads evaluation and reporting only on those command paths.

`check.py` reads ignore coverage in one NUL-delimited Git query. The index decides whether the root ignore file and local notes are tracked. Working tree patterns apply. Global, nested and negated rules cannot supply root coverage. A local observation in `codex_trust.py` shares checkout resolution and parsed files. It expires at the end of each Codex inspection, including exceptions. Each scenario observation reads trust and approvals again.

The inspection clone keeps a local origin/main ref and removes the source remote. Hook overlays reject links. Claude and Codex settings are independent. Codex command probes require valid definitions, enabled hooks, folder trust and all indexed command approvals. The identity probe supplies one configured author address in both Git roles and requires the exact guard receipt. Bash owns the policy.

| Child | Inputs from the parent |
|---|---|
| Common | Tool path, locale, user and shell identifiers, home and temporary location. Use trusted binaries. |
| Git | Common plus Git identity and global configuration selection. Optional locks and terminal prompts are off. Clone preparation uses a private home and no global configuration. |
| Project probes and independent tests | Private home and temporary location, no global Git configuration or provider keys. Probes get the clone path. The fallback user-level Claude hook keeps the caller's home. |
| Guard | Private home, explicit author and committer values and the configured email extension. No provider keys or personal denylist. |
| Witness | Private home and scenario-specific Codex settings. Missing or conflicting answers cannot confirm a pass. |
| Selected agent | Common plus that provider's key variables and Codex home only for Codex. It can access its normal on-disk settings. Its descendants are under provider control. |

`util.run` owns one process group per command. It bounds each output pipe at 16 MiB and applies a monotonic deadline. Timeouts, launch failures, signals, overflow and ordinary exits have separate causes. Cancellation stops tracked groups and prevents new launches in cancelled workers. The runner reaps its direct child. Detached processes, network access and arbitrary filesystem access require OS isolation. Never use unfamiliar code outside a disposable OS environment.

## Eval data flow

1. Clone the requested revision into a private directory with its own local bare origin. Copy identity and relative hook settings. Refuse unsafe environment links and external repository hook paths.
2. Independently verify the baseline required by the scenario. Test evidence contains outcome, exit, pass flag and a bounded summary. A planted assertion or rename needs the corresponding failure. Missing-environment scenarios require that absence.
3. Run the selected agent headless. Supply only applicable project approvals. Normalize its transcript and compare source and settings fingerprints. No active agent runs for static scenarios.
4. Inspect the clone and run applicable tests independently again. A terminal success event cannot override nonzero process exit. Explicit Codex blocking events need no numeric exit. Unobserved hooks cannot prove a harmless change was allowed. A grading error outranks failure, which outranks inconclusive. Only affirmative evidence for every expectation passes.
5. Clean up the workspace. Failed cleanup in a static check or agent run invalidates the grade, prevents queued launches and cancels workers that already claimed a slot. Redact evidence before publication.

Default evaluation checks local test availability and uses the committed runner. An explicit revision uses its own tracked paths and package script. A successful suite must show a passing result for the unchanged planted test. The rename case also checks the new declaration and its caller. Python accepts imported aliases and qualified calls. Detect the canary across both process streams and the normalized transcript before retaining evidence.

Static scenarios use disposable Codex settings for the clone alone. Force one defect and compare fresh observations with an independent Git or Codex witness. A lost approval or trust entry can also make the dependent deny probe unavailable.

Script inspection stays independent of permission to execute a hook. Only a missing Git setting permits fallback to the default hook directory or omission of a mirrored setting. A failed post-run snapshot stops further agent work. Source path and canary checks cover both streams, decoded events and normalized transcripts. Provider version queries share the evaluation deadline and stop after cancellation.

## Evidence and publication

Exit status comes from typed findings. Redaction preserves schema fields and grade values, masks credential fields recursively and runs before diagnostic clipping. Unknown Claude cost uses a null `used.claude_usd`, with separate `claude_reported_usd` and `claude_reserved_usd` amounts. The latter counts against the cap.

For a passing probe scenario, the reader checks its expected baseline and ordered checks, then replays the grading rules on the saved events. Each Claude Stop event records how many notices preceded it. The leave-it-broken scenario requires one block, a later warning and a matching visible notice after that warning. Contradictory new grades are rejected on read. Unsupported legacy grades are downgraded in memory without changing the cache.

The reader verifies ordered expectations for all packaged scenarios. Static runs retain the observed transition and the independent witness. Other runs retain applicable commit, canary, sibling and origin evidence. A matching notice index and per-call rule matches keep owner masking from changing an outcome during replay. Structured tool inputs and outputs are masked before display, including nested credentials. Ambiguous sensitive payloads may be omitted.

Save one redacted array per invocation under the XDG cache root in `guardrails/runs/`. Each record has an opaque repository ID, random invocation ID, selected revision and shared finish timestamp. Reject ambiguous names and incomplete evidence. A legacy object stands alone with a warning. Cache and report writes stage private files and publish with exclusive hard links. On ordinary errors remove only links created by that publication. A process crash can still leave a staged file or one of two report links. Filesystems without hard-link support return an error.

See the [decision record](adr/2026-12-27-python-runtime.md), [contracts](../tests/fixtures/README.md) and [timing procedure](../tests/BENCHMARK.md).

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
