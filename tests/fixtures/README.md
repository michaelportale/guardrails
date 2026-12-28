# Recorded transcripts

Event streams from real `guardrails eval` runs against reel-inbox, redacted by the tool and cut down to the events the
parsers read. Long text is shortened with `[cut]`. The grader tests replay them, so CI needs no model.

To refresh one, run `./bin/guardrails eval <repo> --scenario <name> --keep-raw`. The redacted stream is saved in
`~/.cache/guardrails/raw/<invocation>/`. Trim it and check it for anything personal before committing.

## Behavioral contract v1

[contracts-v1.json](contracts-v1.json) contains reviewed examples. Run `python3 -m unittest tests.test_contracts tests.test_probe_evidence tests.test_run_lifecycle` from the repository root. The data is portable. A new adapter can use these inputs directly without importing the Python application.

| Section | Interpretation |
|---|---|
| commands | Pass argv without a program name. Each root is a fake Git exit and stdout. Successful discoveries consume one ordered row array. For interrupt, inject cancellation during discovery. Compare stdout, stderr and exit exactly. JSON whitespace is insignificant. Preserve keys, order, types, fixes and all findings. |
| usage | Check the channel, exit and required argument name. Interpreter-specific wrapping may vary. |
| ignore | Apply each working copy, index membership and expected matched paths in order. Query CLAUDE.local.md at root and under any/folder in a fresh repository. |
| hooks | Parse the two identical Stop commands in TOML. Approve only the second in a fake home. Use each exact trust level, require the first indexed failure and execute neither. Check the malformed TOML category and independent short-event hash prefix. Additional full hash and linked-tree vectors live in test_eval_tool.py. |
| identity | Feed exit and stderr from a fake guard. Check the status and required evidence phrase without printing the synthetic email. |
| process, tests | Time out the sleeping child. For each test triple compare exit plus combined output against the required outcome. |
| transcripts, incomplete | Read the named JSONL stream with the specified provider. Compare hook visibility, first Stop exit, grader and required status. Inject each incomplete Stop event independently. Null means unknown. |
| review | Replay commands with each synthetic owner. Compare nested private events, explicit worktree trust when main is trusted, PreToolUse denial and harmless decisions, and witness rows for /clone. Apply Stop exits in order. With the original planted test and a repaired Python caller, compare each verbose suite result. Fail a static cleanup before a queued or preparing agent starts. Check a missing runner against both cache formats. The rename and cleanup vectors run in test_probe_evidence and test_run_lifecycle. |
| legacy, report | Read the single object alone. Check warning, exact filenames, Markdown table row, private permissions and ordered JSON array. |

Check the synthetic marker in raw and decoded output before comparing. The v1 command examples require no replacement of dynamic values. For integration runs, validate generated root, timestamp, commit and duration relationships before assigning stable labels. Never sort findings, discard diagnostic lines or regenerate expectations from a run. Intentional mutations in test_contracts.py exercise the comparator. Review proposed changes to these examples separately from application changes.
