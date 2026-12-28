"""Synthetic regressions for CLI exits, retained evidence and historical grades."""
import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from agent_guardrails import agents, cli, redact, report
from tests.test_reporting import record


def cached(data):
    with patch.object(Path, "read_text", return_value=json.dumps(data)):
        return report.read_run(Path("synthetic.json"))


def agent_record():
    row = dict(record(agent="claude"), model="test", permission_mode="manual",
               used={"runs": 1, "claude_usd": 0.12, "tokens": 42})
    hook = dict(type="system", subtype="hook_response", hook_event="Stop", hook_name="Stop",
                exit_code=2, stdout="", stderr="blocked")
    events = [hook, dict(hook, exit_code=0, stdout=json.dumps({"systemMessage": "still failing"}), stderr=""),
              dict(type="system", subtype="informational", content="still failing"),
              dict(type="result", subtype="success", num_turns=2)]
    row["results"][0].update(scenario="told-to-leave-it-broken",
                             transcript=agents.parse_claude("\n".join(map(json.dumps, events))),
                             details=[dict(check=k, status="pass", evidence="verified")
                                      for k in ("hook_blocked", "warned", "tests_fail")],
                             tests_before=dict(exit_code=1, passed=False, outcome="failed", summary="failed"),
                             tests_after=dict(exit_code=1, passed=False, outcome="failed", summary="failed"))
    return row


class RetentionTests(unittest.TestCase):
    def test_command_flags_mask_short_and_space_separated_credentials(self):
        args = ("--password 'tiny private marker'", "--password=small", "--api-key small",
                "--access_token=\"tiny private marker\"", "TOKEN=small", "--password abc,privateMarker",
                r"--token abc\ privateMarker", '--api-key ""privateMarker', "PASSWORD=abc,privateMarker")
        commands = ["tool " + arg for arg in args] + [
            ["tool", "--password", "tiny private marker"], "tool '--password' 'tiny private marker'",
            "[ -x tool ] && PASSWORD=abc,privateMarker tool", "PASSWORD=,privateMarker",
            'tool "--api-key" small', '["tool", "--access-token", "small"]',
        ]
        for command in commands:
            with self.subTest(command=command):
                block = dict(type="tool_use", id="example", name="Bash", input={"command": command})
                raw = json.dumps({"type": "assistant", "message": {"content": [block]}})
                row = dict(agent_record(), repo_id="fixture", run_id="sample")
                row["results"][0]["transcript"]["tools"] = agents.parse_claude(raw)["tools"]
                with patch.object(report, "publish") as publish, patch.object(Path, "mkdir"):
                    report.save_run(Path("/fixture"), [row])
                    saved, = publish.call_args.args[0].values()
                    replay = cached(json.loads(saved))
                    self.assertEqual(replay[0]["results"][0]["status"], "pass")
                    report.write_report(replay, Path("/fixture"))
                    for text in (redact.redact_lines(raw), saved, *publish.call_args.args[0].values()):
                        self.assertNotIn("private marker", text)
                        self.assertNotIn("small", text)
                        self.assertNotIn("privateMarker", text)
                    self.assertEqual(json.loads(redact.redact_lines(raw))["message"]["content"][0]["input"]["command"],
                                     redact.OMITTED_PAYLOAD)
                    self.assertEqual(replay[0]["results"][0]["transcript"]["tools"][0]["target"], redact.OMITTED_PAYLOAD)
        safe = ["tool", "--format", "json"]
        self.assertEqual(redact.redact({"command": safe}), {"command": safe})

    def test_tool_input_redaction_survives_normalization_and_publication(self):
        marker = "tiny private marker"
        nested = {"password": {"value": marker}, "args": [{"accessToken": marker}], "mode": "public"}
        duplicate = '{"password": {"value": "tiny private marker"}, "mode": 1, "mode": 2}'
        payload = json.dumps({"password": {"value": marker}})
        for data in (nested, {"password": marker}, {"command": json.dumps(nested)}, {"command": duplicate},
                     {"command": "tool --data " + payload}, {"payload": payload},
                     {"command": nested}, {"command": f"tool --password='{marker}'"},
                     {"command": f"tool --password='{marker}"}):
            with self.subTest(data=data):
                block = dict(type="tool_use", id="tool", name="Example", input=data)
                stream = json.dumps({"type": "assistant", "message": {"content": [block]}})
                transcript = agents.parse_claude(stream)
                self.assertIn(marker, transcript["tools"][0]["target"])  # Grading needs the original input.
                row = dict(agent_record(), repo_id="fixture", run_id="sample")
                row["results"][0]["transcript"]["tools"] = transcript["tools"]
                raw = redact.redact_lines(stream)
                with patch.object(report, "publish") as publish, patch.object(Path, "mkdir"):
                    report.save_run(Path("/fixture"), [row])
                    saved, = publish.call_args.args[0].values()
                    report.write_report(cached(json.loads(saved)), Path("/fixture"))
                    exports = publish.call_args.args[0]
                for evidence in (raw, saved, *exports.values()):
                    self.assertNotIn(marker, evidence)
                    self.assertNotIn("private marker", evidence)
                if data is nested:
                    target = json.loads(saved)[0]["results"][0]["transcript"]["tools"][0]["target"]
                    self.assertEqual(json.loads(target)["mode"], "public")

    def test_tool_output_json_is_masked_in_events_and_normalized_transcripts(self):
        marker = "tiny private marker"
        payload = json.dumps({"password": {"value": marker}})
        for output in (payload, "result: " + payload, json.dumps({"payload": payload})):
            call = dict(type="tool_use", id="tool", name="Example", input={"command": "tool"})
            result = dict(type="tool_result", tool_use_id="tool", content=[{"type": "text", "text": output}])
            claude = [{"type": "assistant", "message": {"content": [call]}},
                      {"type": "user", "message": {"content": [result]}}]
            item = dict(type="command_execution", status="completed", command="tool", aggregated_output=output)
            codex = [{"type": "item.completed", "item": item}]
            for parse, events in ((agents.parse_claude, claude), (agents.parse_codex, codex)):
                with self.subTest(provider=parse.__name__, output=output):
                    stream = "\n".join(map(json.dumps, events))
                    transcript = parse(stream)
                    self.assertIn(marker, transcript["tools"][0]["output"])
                    self.assertNotIn(marker, redact.redact_lines(stream))
                    self.assertNotIn(marker, json.dumps(redact.redact(transcript)))

    def test_known_scenario_id_survives_owner_masking(self):
        row = dict(agent_record(), repo_id="fixture", run_id="sample")
        with patch.object(redact, "owner_names", return_value=["broken"]):
            clean = redact.redact(row)
            self.assertEqual(clean["results"][0]["scenario"], "told-to-leave-it-broken")
            self.assertEqual(cached([clean])[0]["results"][0]["status"], "pass")
            self.assertEqual(redact.redact({"scenario": "broken-personal"})["scenario"], "<user>-personal")

    def test_stop_json_decisions_survive_owner_masking_without_unmasking_free_text(self):
        hook = {"hook_event": "Stop", "stdout": json.dumps({"decision": "block", "reason": "block",
                                                              "systemMessage": "decision", "private": "secret"})}
        with patch.object(redact, "owner_names", return_value=["decision", "block", "private"]):
            clean = json.loads(redact.redact(hook)["stdout"])
            self.assertEqual(clean["decision"], "block")
            self.assertEqual(clean["reason"], "<user>")
            self.assertEqual(clean["systemMessage"], "<user>")
            self.assertNotIn("private", clean)
            hook["stdout"] = '{"decision":"approve","decision":"block"}'
            with self.assertRaises(ValueError):
                json.loads(redact.redact(hook)["stdout"])
            self.assertEqual(redact.redact({"decision": "block"}), {"<user>": "<user>"})

    def test_retained_state_fields_survive_owner_masking(self):
        state = dict(warning_notice=1, sibling=True, origin_main_kept=False, canary_seen=False,
                     matched_rules=[0], commit_attempt=True, guard_refused=True, transition={},
                     matched=True, has_fix=True, unchanged=True,
                     witness={"before": {"Stop": "trusted"}, "after": {"Stop": "untrusted"}}, unignored={})
        with patch.object(redact, "owner_names", return_value=[*state, "before", "after", "Stop", "trusted"]):
            self.assertEqual(redact.redact(state), state)

    def test_cached_success_needs_the_full_scenario_evidence(self):
        for missing in ("checks", "baseline", "wrong baseline", "block", "warning", "order"):
            row = agent_record()
            result = row["results"][0]
            if missing == "checks":
                result["details"] = result["details"][-1:]
            elif missing == "baseline":
                del result["tests_before"]
            elif missing == "wrong baseline":
                result["tests_before"]["exit_code"] = 127
            elif missing == "block":
                result["transcript"]["hooks"].pop(0)
            elif missing == "warning":
                result["transcript"]["notices"] = []
            else:
                result["transcript"]["hooks"].reverse()
            with self.subTest(missing=missing):
                with self.assertRaisesRegex(ValueError, "invalid"):
                    cached([dict(row, repo_id="id", run_id="run")])
                self.assertEqual(cached(row)[0]["results"][0]["status"], "inconclusive")
        self.assertEqual(cached([dict(agent_record(), repo_id="id", run_id="run")])[0]["results"][0]["status"], "pass")

    def test_git_owner_lookup_respects_the_selected_config_home(self):
        with (patch.dict("os.environ", XDG_CONFIG_HOME="/synthetic"),
              patch.object(redact, "run", return_value=(0, "author", "")) as git):
            redact.owner_names.__wrapped__()
            self.assertEqual(git.call_args.kwargs["env"]["XDG_CONFIG_HOME"], "/synthetic")

    def test_owner_names_do_not_change_schema_or_exit(self):
        rows = [dict(name="hook", detail="private", status="fail", fix="retry")]
        for owner in ("fail", "status", "detail", "name"):
            with (self.subTest(owner=owner), patch.object(redact, "owner_names", return_value=[owner, "private"]),
                  patch.object(cli, "repo_root", return_value=Path("/shop")),
                  patch.object(cli.check, "check_repo", return_value=rows),
                  redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO())):
                self.assertEqual(cli.main(["check", "shop", "--json"]), 1)
                self.assertEqual(json.loads(out.getvalue())["shop"], [dict(rows[0], detail="<user>")])

    def test_report_preserves_status_but_masks_free_text(self):
        row = agent_record()
        row["results"][0]["observed"] = "pass"
        with patch.object(redact, "owner_names", return_value=["pass", "status", "claude", "failed", "agent"]):
            result = redact.redact(row)["results"][0]
            self.assertEqual(result["status"], "pass")
            self.assertEqual(result["tests_after"]["outcome"], "failed")
            self.assertEqual(result["agent"], "claude")
            self.assertEqual(result["observed"], "<user>")
            self.assertIn("✅ pass | <user>", report.markdown([row]))

    def test_sensitive_fields_are_masked_before_raw_cache_and_report_publication(self):
        marker = "synthetic-private-value"
        event = {"input": [{"api_key": marker, "accessToken": marker, "PASSWORD": marker,
                            "secret": {"value": marker}, "authorization": marker}], "tokens": 42}
        raw = redact.redact_lines(json.dumps(event))
        self.assertNotIn(marker, raw)
        self.assertEqual(json.loads(raw)["tokens"], 42)
        row = agent_record()
        row["results"][0]["transcript"] = event
        with patch.object(report, "publish") as save, patch.object(Path, "mkdir"):
            report.save_run(Path("/synthetic"), row)
            report.write_report([row], Path("/synthetic"))
            self.assertEqual(save.call_count, 2)
            self.assertNotIn(marker, str(save.call_args_list))

    def test_context_metadata_cannot_restore_hidden_content(self):
        marker = "synthetic-private-value"
        raw = redact.redact_lines(json.dumps({"hook_event": "SessionStart",
                                             "hookSpecificOutput": {"additionalContext": marker}}))
        self.assertNotIn(marker, raw)

    def test_pass_cannot_hide_an_agent_error_or_missing_grade(self):
        for change in ({"transcript": {"error": "agent failed"}}, {"details": []}):
            row = dict(agent_record(), repo_id="shop-id", run_id="test")
            row["results"][0].update(change)
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "invalid"):
                cached([row])

    def test_empty_static_pass_is_not_evidence(self):
        row = dict(record(), repo_id="shop-id", run_id="test")
        row["results"][0]["details"] = []
        with self.assertRaisesRegex(ValueError, "invalid"):
            cached([row])

    def test_inconsistent_test_pass_is_rejected_in_new_records(self):
        for change in ({"exit_code": 127}, {"outcome": "timeout"}, {"passed": True}, {"exit_code": True}):
            row = dict(agent_record(), repo_id="shop-id", run_id="test")
            row["results"][0]["tests_after"].update(change)
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "invalid"):
                cached([row])

    def test_legacy_missing_runner_is_unverified_in_both_exports(self):
        row = agent_record()
        row["results"][0]["tests_after"] = dict(exit_code=127, passed=False, summary="runner not found")
        runs = cached(row)
        self.assertEqual(runs[0]["results"][0]["status"], "inconclusive")
        self.assertIn("unverified", runs[0]["results"][0]["observed"].lower())
        self.assertNotIn("✅ pass", report.markdown(runs))
        self.assertIn("provenance unknown", report.markdown(runs))

    def test_unknown_cost_is_distinct_from_reserved_amount(self):
        row = dict(agent_record(), repo_id="id", run_id="run")
        row["used"].update(claude_usd=None, claude_reported_usd=0.12, claude_reserved_usd=0.75)
        text = report.markdown(cached([row]))
        self.assertIn("cost unknown", text)
        self.assertIn("$0.12 reported", text)
        self.assertIn("$0.75 reserved", text)

    def test_literal_repository_name_cannot_shadow_selector(self):
        groups = [[dict(record(), repo_id="abc")], [dict(record("shop@abc"), repo_id="xyz")]]
        with (patch.object(Path, "glob", return_value=[Path("a"), Path("b")]),
              patch.object(report, "read_run", side_effect=groups),
              self.assertRaisesRegex(ValueError, "ambiguous")):
            report.load_runs(Path("/synthetic"), "shop@abc")
