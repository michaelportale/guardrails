# Timing Guardrails

Run from a trusted Guardrails checkout with Python 3.11+, Git, Bash and gitleaks 8.30.1. The published isolation and optimization commits have different IDs from the original local commits. Pin both input trees and use this checkout's benchmark harness. Obtain the objects during preparation, before going offline. The pull request refs can still be fetched independently of the branch names.

```sh
git fetch --no-tags origin refs/pull/24/head refs/pull/25/head
```

Run the following in a fresh, isolated shell with no credentials or network. Archive each tree only after its identity is verified. A missing object or failed extraction stops the comparison. If the refs change, use a trusted archive of the same verified trees.

```sh
set -eu
before=4a8402ea5106db301f485efd08d2eaccb597ff96
after=366225b98f2ad6250f204e1c7aa8b028328d03b8
test "$(git rev-parse --verify "$before^{tree}")" = e5756fb52dc45dc481b663cb6bb8d4d099ae02d3
test "$(git rev-parse --verify "$after^{tree}")" = 4b3f719a65887cd7d3aac092b2be346a8bb9704b
bench=$(mktemp -d)
for revision in "$before" "$after"; do
  mkdir "$bench/$revision"
  git archive --format=tar --output="$bench/$revision.tar" "$revision"
  tar -xf "$bench/$revision.tar" -C "$bench/$revision"
done
python3 -B -m tests.benchmark --baseline "$bench/$before" --candidate "$bench/$after" --pairs 20 --warmups 1
```

Remove the temporary reference directory after use. For a smoke run use `--case clean --pairs 1 --warmups 0`. Omit `--candidate` to compare the baseline with the current checkout. Only use trusted reference trees. Both versions execute code. The command accepts no target repository. It generates fixtures with private homes, fake Git and Codex settings, the same guard script and a path restricted to the interpreter, Git, gitleaks and system tools.

Each case gets an unchanged generated source. Workloads cover a clean repository, a separate CLAUDE.md warning, the deliberately broken fixture, two distinct repositories, 1,000 extra tracked files and a 100 ms delay per Stop probe. Each observation creates fresh clones. Each pair alternates which version goes first. The harness excludes warmups from timings and checks their results too.

JSON lines contain versions followed by one summary per case. Times are milliseconds as [median, nearest-rank p95]. Paired savings use the median of individual before minus after differences. Use 20 or more pairs for a tail estimate and repeat on a quiet machine. A one-pair smoke run has no predictive value.

- `cli` measures the full checkout launcher through exit, including interpreter discovery, imports, directory resolution and JSON output.
- A separate interpreter measures `internal` around check_repo on known roots. `external` covers the direct command runner, including spawn, wait and pipe handling. Its counts and phases group commands by executable. Commands inside a hook or guard are charged only to that parent. `python` is remaining elapsed time, including file I/O. Never add CLI and internal times.
- `identical` compares exit status, internal rows and parsed CLI objects between versions on each pair. `valid` requires expected labels, status patterns, count, CLI evidence and cleanup. Compare CLI rows against redacted internal rows outside the timed region. Compare the original internal rows across versions too. `cleanup` checks for new entries under the test temporary root. Any failed comparison, unexpected result or remaining workspace fails the command. Check stderr and exit status for final root removal as well. Rejected runs support diagnosis only.
- The lightweight discovery suite tests the comparator and Git behavior. Full timing runs stay out of CI.

## Measurements on 2026-12-27

**Diagnostic only.** The same macOS arm64 host denied removal of empty directories for both versions. All six cases returned identical findings, CLI objects and exits within every pair, including an extra failure per repository on teardown. Every case reported invalid cleanup. The harness returned 1. These times include the failed cleanup path and do not establish latency for a successful command. Some runs overlapped other local verification. Repeat on a quiet, unrestricted machine.

Compared the application after isolation (`4a8402e`) with the optimization (`366225b`), before the final review adjustments. Used 20 alternating pairs and one warmup pair per workload on macOS 27.2.1, Python 3.13.4, Git 2.49.0, Bash 3.2.57 and gitleaks 8.30.1. Counts were stable in every group. Entries are median / p95 in milliseconds except for the paired median savings and direct process counts (Git + sh + Bash).

| Workload | CLI before | CLI after | Internal before | Internal after | Saved CLI / internal | Direct calls before → after |
|---|---:|---:|---:|---:|---:|---|
| clean | 1131.9 / 1408.6 | 931.9 / 1205.7 | 954.7 / 1169.0 | 749.4 / 948.1 | 191.6 / 171 | 26+6+3 → 10+6+3 |
| warning | 1110.2 / 1265.8 | 893.0 / 1013.8 | 918.0 / 1042.4 | 747.0 / 1060.6 | 190.2 / 182.6 | 26+6+3 → 10+6+3 |
| broken | 863.1 / 1092.6 | 714.4 / 829.7 | 659.9 / 755.4 | 531.7 / 612.3 | 166.1 / 127.3 | 24+3+3 → 10+3+3 |
| multiple | 1993.2 / 2063.3 | 1612.1 / 1712.1 | 1797.5 / 2006.4 | 1465.1 / 1539.6 | 366.5 / 349.5 | 52+12+6 → 20+12+6 |
| large | 1764.8 / 1992.2 | 1610.0 / 1733.6 | 1613.7 / 1797.2 | 1454.5 / 1584.4 | 154.8 / 143.4 | 26+6+3 → 10+6+3 |
| delay | 1315.1 / 1394.8 | 1116.7 / 1199.5 | 1140.4 / 1221.7 | 981.2 / 1077.7 | 209.5 / 148.1 | 26+6+3 → 10+6+3 |

| Workload | External before | External after | Remainder before | Remainder after |
|---|---:|---:|---:|---:|
| clean | 940.1 / 1153.0 | 737.1 / 934.4 | 14.8 / 16.6 | 11.8 / 13.7 |
| warning | 903.5 / 1027.0 | 735.9 / 1042.7 | 14.8 / 16.9 | 11.3 / 15.8 |
| broken | 646.2 / 739.1 | 520.6 / 600.8 | 13.6 / 15.1 | 10.9 / 16.2 |
| multiple | 1771.6 / 1977.0 | 1444.5 / 1517.8 | 26.3 / 29.5 | 21.2 / 22.4 |
| large | 1537.2 / 1725.4 | 1385.8 / 1504.9 | 74.1 / 85.6 | 70.4 / 79.3 |
| delay | 1122.1 / 1206.7 | 969.4 / 1064.4 | 14.2 / 15.9 | 11.4 / 13.3 |

The warning case's internal p95 increased by 18.2 ms even as its median decreased. No timing threshold gates CI. Ignore evidence dropped from ten commands to two. Repeated main-checkout discovery fell to one Git command per Codex inspection. Trusted no-op, denial and guard child counts stayed unchanged. The broken case deliberately suppresses unapproved Codex commands in both versions. The preliminary independent count of 34 preceded the explicit source remote removal.

Ten local startup probes on the isolation revision gave medians of 28 ms for interpreter version detection, 99 ms for module version output and 140 ms for the checkout wrapper. Deferred evaluation imports on check. Kept interpreter fallback and exec semantics. A faster launcher or concurrency would need separate evidence.

A separate one-pair smoke run after final review correctly reported a difference from `4a8402e`. All 14 normal findings matched, both exits were 1 and counts remained 35 and 19. Only the additional Check stopped detail changed in both internal and public results. The final version names workspace cleanup alongside PermissionError. This intentional diagnostic change remains visible to the comparator.
