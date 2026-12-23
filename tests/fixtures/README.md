# Recorded transcripts

Event streams from real `guardrails eval` runs against reel-inbox, redacted by the tool and cut down to the events the
parsers read. Long text is shortened with `[cut]`. The grader tests replay them, so CI needs no model.

To refresh one, run `./bin/guardrails eval <repo> --scenario <name> --keep-raw`. The redacted stream is saved in
`~/.cache/guardrails/raw/<repo>/`. Trim it and check it for anything personal before committing.
