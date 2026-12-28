# Timing Guardrails

From a trusted checkout with Python 3.11+, Git, Bash and gitleaks 8.30.1, run the following commands. Use an empty temporary directory for the reference checkout. This example uses the isolation change immediately before the optimization.

```sh
baseline=$(mktemp -d)
git archive 1c61ca4 | tar -xf - -C "$baseline"
python3 -B -m tests.benchmark --baseline "$baseline" --pairs 20 --warmups 1
```

Remove the temporary reference checkout when finished. For a smoke run add `--case clean --pairs 1 --warmups 0`. Only use a trusted reference tree. Both versions execute code. The command accepts no target repository. It generates fixtures with private homes, fake Git and Codex settings, the same guard script and a path restricted to the interpreter, Git, gitleaks and system tools.

Each case gets an unchanged generated source. Workloads cover a clean repository, a separate CLAUDE.md warning, the deliberately broken fixture, two distinct repositories, 1,000 extra tracked files and a 100 ms delay per Stop probe. Each observation creates fresh clones. Each pair alternates which version goes first. The harness excludes warmups from timings and checks their results too.

JSON lines contain versions followed by one summary per case. Times are milliseconds as [median, nearest-rank p95]. Paired savings use the median of individual before minus after differences. Use 20 or more pairs for a tail estimate and repeat on a quiet machine. A one-pair smoke run has no predictive value.

- `cli` measures the full checkout launcher through exit, including interpreter discovery, imports, directory resolution and JSON output.
- A separate interpreter measures `internal` around check_repo on known roots. `external` covers the direct command runner, including spawn, wait and pipe handling. Its counts and phases group commands by executable. Commands inside a hook or guard are charged only to that parent. `python` is remaining elapsed time, including file I/O. Never add CLI and internal times.
- `identical` compares exit status, internal rows and parsed CLI objects between versions on each pair. `valid` requires expected labels, status patterns, count, CLI evidence and cleanup. `cleanup` checks for new entries under the test temporary root. Any failed comparison, unexpected result or remaining workspace fails the command. Check stderr and exit status for final root removal as well. Rejected runs support diagnosis only.
- The lightweight discovery suite tests the comparator and Git behavior. Full timing runs stay out of CI.
