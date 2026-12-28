# Keep one Python runtime for Guardrails

Accepted 2026-12-27. This decision covers the application. The distributed check remains Bash 3.2 compatible, with the same staged and range policy, verified tool pin, installer and workflow.

## Decision

Keep Python 3.11+ and the standard library for check, eval and report. Share one implementation of Git observation, configuration, execution, evidence and reporting. Preserve the existing checkout launcher, package entry point and distribution model. A permanent Go check engine alongside Python would require synchronizing trust decisions, failure semantics, packaging and process lifecycles across two implementations. Its maintenance cost would persist even if its speed advantage disappeared.

The corrected contract requires an affirmative guard receipt, one approval per indexed definition, trusted and enabled Codex execution, fresh observations after edits, attributable test outcomes, completed agent processes and explicit unknown evidence. Preserve each requested repository, ordered findings, actionable fixes, failure visibility and redaction. Store one invocation as a unit. The [v1 examples](../../tests/fixtures/README.md) are independent review targets.

## Evidence and limits

The [measurement record](../../tests/BENCHMARK.md) compares the corrected execution boundary with the Git optimization. The clean fixture used 35 direct calls before and 19 after. In 20 alternating pairs median internal time went from 955 to 749 ms and median full command time from 1,132 to 932 ms. Both versions yielded 14 positive findings and a cleanup failure because the measurement host denied directory removal. These diagnostic measurements support reducing Git calls. They cannot establish successful end-to-end latency, portability or a native speed advantage. Repeat on unrestricted hosts before performance decisions.

## When to revisit

Reconsider a single complete native application if three independent onboarding attempts hit the same runtime obstacle or a required CI consumer needs a Python-free application. First timebox the [synthetic prototype](../plans/2026-12-27-option-c-handoff.md) to 24 to 40 hours. It must compare trust, process lifecycle, grading, redaction and report evidence end to end with no Python runtime fallback. A successful experiment permits further planning only.

For adoption require a durable user need, complete parity across check, eval and report, and green native macOS arm64 and Linux amd64 runs in two independent sessions. Require one fewer installation step and at least 30% lower median time to first correct check, or at least 20% and 100 ms lower median full check latency on both one and ten repositories. Reject any representative p95 regression above 5%. Count setup and external prerequisites separately.

Require zero unexplained differences, unsafe cap changes, incorrect passes, lost inputs, leaked markers, unintended writes, approval escalations, orphan processes or hidden cleanup errors. Keep one canonical copy of the Bash policy, scenarios and limits. Verify two reproducible builds, signed artifacts, offline startup, version output, upgrades and timed rollback with compatible data. Keep the last working Python release restorable through two successful native releases. Retire the application as a unit only after an explicit decision. No transition may change installed hooks or grant trust.
