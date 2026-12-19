# 2026-12-19: Repository names in targets.txt history stay public

## Status

Accepted by the owner on 2026-12-19.

## Context

Until 2026-12-19, `targets.txt` listed every repository that `sync.sh` pushes the check to,
including private ones. This repository went public on 2026-12-19, so every version of that file
in history, branches and pull request refs is public. Those versions name private repositories.
They hold names only, with no code, data or credentials.

## Decision

The names in `targets.txt` history stay public. This is the owner's decision, not a finding:
audits of this repository do not flag them and do not propose rewriting history for them.

New targets live in `targets.local.txt`, which is git-ignored. `targets.example.txt` shows the
format. `sync.sh` reads `targets.local.txt` (or `owner/repo` arguments) and stops with a hint
when neither is there.

## Consequences

- Adding a repository to the sync list no longer publishes its name.
- A fresh clone needs its own `targets.local.txt` before `./sync.sh` with no arguments works.
- Any other file that names a private repository is still a finding.
