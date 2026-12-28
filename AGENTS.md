# Agent rules

- `guard.sh` is the single source of truth for both the local pre-commit hook and CI (repos get copies via sync.sh). Keep the two modes (`staged`, `range`) behaving identically.
- Never add personal data to this repository: it is copied into other repositories. The denylist lives only in `~/.config/git/personal-denylist` and in each repository's `PERSONAL_DENYLIST` secret.
- Never print denylist values; report only file names or commit hashes.
- Audits: repo names in `targets.txt` history are public by the owner's decision, not a finding; see `docs/adr/2026-12-19-public-repo-names.md`. New targets go in git-ignored `targets.local.txt`.
- Keep gitleaks pinned to an exact version with a verified checksum.
- Run `bash tests/run.sh` (tests plus shellcheck, about 45s) before every commit: a broken check breaks CI in every repository at once. Add a case for every new check, in both modes. Tests must never read the real denylist.
- Never run `sync.sh` without the owner's OK: it sets secrets and force-pushes a branch in every target repository.
- `guard.sh` must run on macOS bash 3.2.

## This project
- No build step or formatter. Run `python3 -m unittest discover -s tests -t .` for every offline module. Keep agent processes fake and homes, Git settings and credentials synthetic.
- Review changes to `tests/fixtures/contracts-v1.json` independently of implementation output. Use `tests/BENCHMARK.md` for optional timings outside CI.
- `guardrails eval` runs real agents and costs money: run it only when asked. Never add a bypass flag to it; commit a report only from `reports/examples/`, read through first.
- Claude's Stop hook only runs `bash -n` and shellcheck on changed scripts, so passing it does not replace `tests/run.sh`.
- Layout: `guard.sh` (the check), `template/` (workflow copied to repos), `local/` (this Mac's hooks and installer), `agent_guardrails/` (the CLI, Python 3.11+ standard library only), `scenarios/` (one file per eval scenario), `eval.toml` (caps), `tests/`.
