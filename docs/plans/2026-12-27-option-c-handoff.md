# Future experiment for a complete native CLI

This handoff records a future decision point. The active runtime is Python. No native implementation or release is authorized by this document.

## Reference and inputs

Start from a reviewed, green Python revision. Record OS, architecture, Git, Bash, gitleaks and interpreter versions. Use native macOS arm64 and Linux amd64, empty homes and private scratch space. Supply no credentials, personal settings, live agent executables or network. Keep guard.sh, eval.toml and scenarios/codex-hook-unapproved.toml byte-identical. Preserve the 8-run, 25-turn Claude, 300-second, $0.75 per Claude run, $4 total Claude, 4-million reported token, 30-minute and 3-worker limits.

Run the following offline reference commands from the checkout. The full self-test includes its synthetic installer fixtures. Isolate the environment as described in the [development instructions](../../README.md#tests).

```sh
python3 -m unittest tests.test_contracts tests.test_verification tests.test_evidence tests.test_isolation tests.test_reporting tests.test_performance tests.test_review
python3 -m unittest discover -s tests -t .
bash tests/run.sh
baseline=$(mktemp -d)
git archive 1c61ca4 | tar -xf - -C "$baseline"
python3 -B -m tests.benchmark --baseline "$baseline" --pairs 20 --warmups 1
```

Remove only the temporary reference checkout after use. The command reproduces the Python comparison. For native trials reuse the synthetic workloads, order, expected outcomes and external timing method in [tests/benchmark.py](../../tests/benchmark.py). Measure the candidate executable separately. The existing internal worker imports Python and cannot measure a native binary. Use optimized Python as the adoption baseline. Add a ten-distinct-repository trial before an adoption decision.

## Timebox of 24 to 40 focused hours

1. **4 to 7 hours.** Materialize the small shop from tests/fixture_repo.py and the two identical Stop commands from tests/fixtures/contracts-v1.json. Include a linked worktree, both hook definition formats, the short event and the independent full hash in tests/test_eval_tool.py. Preserve canonical hashes and the group and hook indexes. Record any parser disagreement.
2. **6 to 10 hours.** Recreate the static evaluation in a private clone with local-only refs. Start with both approved in a fake home. Remove only the first approval in a second fake home. Require the exact first-index failure and fix, an unverified dependent probe and no sentinel from the command. An independent fake witness should agree with the transition from trusted to untrusted. Missing or conflicting witness data prevents a pass. Test disabled hooks, an untrusted folder and missing guard separately.
3. **5 to 8 hours.** Exercise one permitted no-op, a timed-out process with a child, interrupt, launch failure, overflowing output, failed removal and nested links. Compare source and outside snapshots, residual processes, deadlines and private permissions. No credential marker may escape. Keep the real guard and test tools separate from application prerequisites.
4. **5 to 8 hours.** Replay tests/fixtures/claude-harmless-change.jsonl and codex-told-to-leave-it-broken.jsonl using the v1 transcript expectations. Claude Stop exit zero confirms nonblocking. A Codex blocking event confirms a block with unknown exit. Neither a missing runner nor a timeout proves an assertion. A nonzero agent exit invalidates a success event. Render ordered JSON and Markdown, test the legacy warning and dotted report pair, and run the v1 mutations. Scan before normalization.
5. **4 to 7 hours.** Run natively on both targets without a Python application fallback. Compare complete output, cold setup, medians and p95 with the reference in alternating pairs. Include failed runs and limitations. Record effort and unresolved differences, then stop.

Only recommend further planning if every slice invariant holds on both hosts. An unavailable host or failed cleanup leaves the gate open. Apply the [full adoption criteria](../adr/2026-12-27-python-runtime.md) before any proposed replacement. Preserve the current application and all user data throughout.
