# guardrails

One set of privacy and hygiene checks (`guard.sh`), run in two places:

- **Locally**, from the global git `pre-commit` hook, on staged changes (`guard.sh staged`). The hook finds this script through `git config --global guardrails.script`.
- **In CI**, on every push and pull request (`guard.sh range <base> <head>`). This also covers commits made by cloud agents, which never run local hooks.

This repository is the single source. `sync.sh` copies `guard.sh` and `template/.github/workflows/guardrails.yml` into each repository listed in `targets.txt` and opens a PR there. To change the check everywhere: edit `guard.sh`, test it, run `./sync.sh`.

## What it checks

1. Agent rule files and working notes are never committed (plans, specs, handoffs, ideation, reviews, agent tool state). One root `AGENTS.md` is allowed, capped at 40 lines.
2. Terms from a personal denylist never appear in added lines. The denylist is not in any repository: locally it is `~/.config/git/personal-denylist`; in CI it is the `PERSONAL_DENYLIST` repository secret (`sync.sh` sets it). Matched values are never printed.
3. No secrets, via a pinned, checksum-verified gitleaks.
4. In CI: no commit is authored or committed with a denylisted (personal) email.

## Limits

- On GitHub Free, private repositories cannot require a passing check before merge, so a failure there is a red ✗, not a block.
- Pull requests from forks receive no secrets, so the denylist check is skipped for them; the other checks still run.
- Public repositories are not in `targets.txt` yet: syncing would make `guard.sh` publicly visible in them.
