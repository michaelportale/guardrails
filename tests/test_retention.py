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
