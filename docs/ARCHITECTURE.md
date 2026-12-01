# Architecture

## Purpose
One privacy and hygiene check for every repository, run both locally and in CI, so the same rules apply to commits made on this Mac and by cloud agents.

## Components
| Path | Role |
|---|---|
| `guard.sh` | The check. `staged` mode inspects the index (local pre-commit); `range <base> <head>` inspects every commit in a range (CI). |
| `template/.github/workflows/guardrails.yml` | Workflow copied into each repository: installs a pinned, checksum-verified gitleaks, works out the commit range, runs `guard.sh range`. |
| `sync.sh` | Copies `guard.sh` and the workflow into each repository in `targets.txt`, sets the `PERSONAL_DENYLIST` secret, and opens a PR. |
| `targets.txt` | Repositories that receive the check. |

## Data flow
- Local: `~/.config/git/hooks/_dispatch` (global `core.hooksPath`) runs `guard.sh staged` via `git config --global guardrails.script`, then chains each repository's own hooks.
- CI: each repository runs its vendored copy on push and pull request. Fork PRs get no secrets, so the denylist step is skipped for them.
- The denylist never lives in a repository: locally `~/.config/git/personal-denylist`, in CI the `PERSONAL_DENYLIST` secret. Matched values are never printed.

## Constraints
- Private repository; repositories receive copies, not a shared workflow (a private repo cannot share workflows with the BetItApp organization).
- On GitHub Free, private repositories cannot require a passing check, so failures there are signals, not blocks.
- Changing `guard.sh` affects every repository: test both modes in a scratch repository, then run `./sync.sh`.
