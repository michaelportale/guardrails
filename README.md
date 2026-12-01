# guardrails

One set of privacy and hygiene checks, run in two places:

- **Locally**, from the global git `pre-commit` hook, on staged changes (`guard.sh staged`).
- **In CI**, on every push and pull request, through a reusable workflow (`guard.sh range <base> <head>`). This also covers commits made by cloud agents, which never run local hooks.

## What it checks

1. Agent rule files and working notes are never committed (plans, specs, handoffs, ideation, reviews, agent tool state). One root `AGENTS.md` is allowed, capped at 40 lines.
2. Terms from a personal denylist never appear in added lines. The denylist is not in this repo: locally it is `~/.config/git/personal-denylist`; in CI it is the `PERSONAL_DENYLIST` repository secret. Matched values are never printed.
3. No secrets, via a pinned, checksum-verified gitleaks.
4. In CI: no commit is authored or committed with a denylisted (personal) email.

## Use it in a repository

1. Add the `PERSONAL_DENYLIST` secret (one term per line).
2. Add `.github/workflows/guardrails.yml`:

```yaml
name: guardrails
on: [push, pull_request]
permissions:
  contents: read
jobs:
  guard:
    uses: michaelportale/guardrails/.github/workflows/guard.yml@main
    secrets:
      PERSONAL_DENYLIST: ${{ secrets.PERSONAL_DENYLIST }}
```

Changing `guard.sh` here changes the check everywhere: local hooks and every repository's CI.

## Limits

- On GitHub Free, private repositories cannot require a passing check before merge, so a failure there is a red ✗, not a block.
- Pull requests from forks receive no secrets, so the denylist check is skipped for them; the other checks still run.
