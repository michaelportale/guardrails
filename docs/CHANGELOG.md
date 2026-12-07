# Changelog

Newest first.

## 2026-12-05 — Identity allowlist, CI range fix, local half versioned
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

## 2026-12-01 — Created
- `guard.sh` with `staged` and `range` modes: agent files and working notes, 40-line AGENTS.md cap, personal denylist, gitleaks, commit identities (range only).
- Vendored CI workflow and `sync.sh`; synced to all 14 repositories, private and public.
- Global pre-commit hook switched to call `guard.sh`.
