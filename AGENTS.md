# Agent rules

- `guard.sh` is the single source of truth for both the local pre-commit hook and CI (repos get copies via sync.sh). Keep the two modes (`staged`, `range`) behaving identically.
- Never add personal data to this repository: it is copied into other repositories. The denylist lives only in `~/.config/git/personal-denylist` and in each repository's `PERSONAL_DENYLIST` secret.
- Never print denylist values; report only file names or commit hashes.
- Keep gitleaks pinned to an exact version with a verified checksum.
- Test any change to `guard.sh` against both modes in a scratch repository before pushing: a broken check breaks CI in every repository at once.
- Run `bash tests/run.sh` (tests plus shellcheck) before every commit; add a case for every new check. Tests must never read the real denylist.
- `guard.sh` must run on macOS bash 3.2.
