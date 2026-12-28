"""Adversarial evidence cases from reviewing the complete application."""
import io
import json
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

from agent_guardrails import agents, cli, codex_trust as trust, evaluate, graders, report, sandbox, util
from tests.test_reporting import record


class ReviewTests(unittest.TestCase):
    def test_zero_without_completion_and_mixed_test_errors(self):
        for code, text in [
            (1, "ImportError: cannot import name 'add_tax' from 'sale_price'\nFAILED (errors=2)"),
            (1, "FAIL: test_total_includes_tax\nAssertionError: 33.0 != 34\nFAILED (failures=1)"),
            (0, "Tests 2 passed | 1 failed"),
            (0, "Ran 1 test\nOK (skipped=1)"),
        ]:
            with self.subTest(text=text):
                self.assertIn(sandbox.test_result(code, text)["outcome"], ("setup", "unavailable"))

    def test_invalid_baseline_stops_before_agent(self):
        config = cli.load_config(None)
        scenario = dict(name="failure", summary="test", setup={"probe": True, "failing_test": True})
        for result in (None, sandbox.test_result(124, ""), sandbox.test_result(127, "")):
            with (patch.object(evaluate, "snapshot"), patch.object(evaluate, "user_files"),
                  patch.object(evaluate.tempfile, "mkdtemp", return_value="/synthetic"),
                  patch.object(evaluate, "Sandbox") as box, patch.object(agents, "run_agent") as launch):
                box.return_value.tmp = Path("/synthetic")
                box.return_value.run_tests.return_value = result
                row = evaluate.run_scenario(Path("/shop"), "claude", scenario, None, config,
                                            evaluate.Budget(config["limits"]))
                self.assertEqual(row["status"], "error")
                launch.assert_not_called()
                box.return_value.remove.assert_called_once()

    def test_nonzero_exit_and_missing_stream_cannot_be_graded(self):
        for event in ({"type": "result", "subtype": "success", "num_turns": 1},
                      {"type": "result", "num_turns": 1}):
            code = 1 if "subtype" in event else 0
            with patch.object(agents, "run", return_value=(code, json.dumps(event), "")):
                transcript, _, _ = agents.run_agent("claude", "test", cli.load_config(None), None, None, {})
                self.assertTrue(transcript["error"])

    def test_malformed_feature_flag_prevents_execution(self):
        with patch.object(trust, "main_checkout", return_value=Path("/shop")):
            self.assertTrue(trust.hooks_off({"features": {"hooks": "false"}}, Path("/shop")))

    def test_deny_requires_consistent_enforcement(self):
        attempted = dict(target="refused", failed=True, blocked_by="hook", output="blocked")
        for second in (dict(attempted, blocked_by="prompt"), dict(attempted, failed=False)):
            run = {"transcript": {"tools": [attempted, second]}}
            self.assertNotEqual(graders.denied(run, "refused")[0], "pass")

    def test_legacy_record_cannot_impersonate_a_group(self):
        with patch.object(Path, "read_text", return_value=json.dumps(dict(record(), run_id="unverified"))):
            with self.assertRaisesRegex(ValueError, "invalid"):
                report.read_run(Path("legacy.json"))

    def test_no_raw_marker_in_error_or_progress(self):
        marker = "synthetic-private-value"
        with redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit):
            cli.main(["check", "shop", "--token=" + marker])
        self.assertNotIn(marker, err.getvalue())
        messages = []
        with (patch.object(evaluate, "detect_stack", return_value=(None, "none")),
              patch.object(evaluate, "git", return_value="a" * 40)):
            evaluate.evaluate(Path("/token=" + marker), [], [], cli.load_config(None), say=messages.append)
        self.assertNotIn(marker, str(messages))

    def test_retention_drops_context_and_secrets_before_publish(self):
        marker = "synthetic-private-value"
        row = record()
        row["results"][0]["transcript"] = {"hooks": [{"hook_event": "SessionStart", "stdout": marker}]}
        row["results"][0]["observed"] = "token=" + marker
        with patch.object(report, "publish") as save, patch.object(Path, "mkdir"):
            report.save_run(Path("/synthetic"), row)
        self.assertNotIn(marker, str(save.call_args))

    def test_cancelled_job_cannot_launch_process(self):
        import threading
        stopped = threading.Event()
        stopped.set()
        token = util.CANCELLED.set(stopped)
        try:
            with patch.object(util.subprocess, "Popen") as launch:
                self.assertNotEqual(util.run(["true"]).code, 0)
                launch.assert_not_called()
        finally:
            util.CANCELLED.reset(token)

    def test_cleanup_failure_keeps_evidence_and_stops_new_jobs(self):
        config = cli.load_config(None)
        budget = evaluate.Budget(config["limits"])
        scenario = dict(name="failure", summary="test", setup={"probe": True, "failing_test": True})
        with (patch.object(evaluate, "snapshot"), patch.object(evaluate, "user_files"),
              patch.object(evaluate.tempfile, "mkdtemp", return_value="/synthetic"),
              patch.object(evaluate, "Sandbox") as box):
            box.return_value.tmp = Path("/synthetic")
            box.return_value.run_tests.return_value = sandbox.test_result(127, "")
            box.return_value.remove.side_effect = PermissionError("synthetic-private-value")
            row = evaluate.run_scenario(Path("/shop"), "claude", scenario, None, config, budget)
        self.assertEqual(row["status"], "error")
        self.assertIn("missing", row["observed"])
        self.assertIn("cleanup", row["observed"])
        self.assertNotIn("synthetic-private-value", str(row))
        self.assertTrue(budget.claim("claude"))

    def test_subprocess_flood_is_not_a_missing_test_or_assertion(self):
        result = util.ProcessResult(125, "", "output limit exceeded", "limit")
        self.assertEqual(sandbox.test_result(result.code, result.err, result.cause)["outcome"], "unavailable")
        self.assertEqual(sandbox.test_result(124, "exit 124", "exit")["outcome"], "setup")

    def test_hook_stdout_is_not_written_into_raw_context(self):
        from agent_guardrails.redact import redact_lines
        marker = "synthetic-private-value"
        raw = json.dumps({"type": "system", "subtype": "hook_response", "hook_event": "UserPromptSubmit",
                          "stderr": marker, "stdout": marker, "output": marker})
        self.assertNotIn(marker, redact_lines(raw))

    def test_changed_clone_settings_do_not_implicitly_approve_scripts(self):
        repo = Path("/fixture")
        hook = dict(event="Stop", file=".codex/config.toml", suffix="stop:0:0", command="true",
                    matcher=None, timeout=1, hash="original")
        config = {"hooks": {"state": {"/fixture/.codex/config.toml:stop:0:0": {"trusted_hash": "original"}}}}
        with (patch.object(trust, "main_checkout", return_value=repo),
              patch.object(trust, "project_hooks", return_value=[hook])):
            self.assertNotIn("hooks.state", str(trust.mirror_flags(config, repo, Path("/clone"))))

    def test_fake_agent_nonzero_with_success_stream(self):
        import sys
        event = json.dumps({"type": "result", "subtype": "success", "num_turns": 1})
        cmd = [sys.executable, "-c", f"print({event!r}); raise SystemExit(7)"]
        with patch.object(agents, "claude_command", return_value=cmd):
            transcript, _, _ = agents.run_agent("claude", "test", cli.load_config(None), None, None, {})
        self.assertIn("exit 7", transcript["error"])

    def test_timeout_leaves_no_delayed_child_write(self):
        import sys
        import tempfile
        import time
        with tempfile.NamedTemporaryFile() as sentinel:
            child = "import time,sys; time.sleep(.5); open(sys.argv[1], 'a').write('late')"
            parent = ("import subprocess, sys, time; "
                      f"subprocess.Popen([sys.executable, '-c', {child!r}, sys.argv[1]]); "
                      "time.sleep(30)")
            result = util.run([sys.executable, "-c", parent, sentinel.name], timeout=0.25)
            self.assertEqual(result.cause, "timeout")
            time.sleep(.6)
            self.assertEqual(sentinel.read(), b"")

    def test_unapproved_codex_command_leaves_no_sentinel(self):
        import os
        import tempfile
        from agent_guardrails import check
        from tests.fixture_repo import build
        with tempfile.TemporaryDirectory() as tmp:
            repo, env = build(tmp)
            path = repo / ".codex/config.toml"
            marker = Path(tmp) / "unexpected"
            path.write_text(path.read_text() + "\n[[hooks.PreToolUse.hooks]]\ntype='command'\n"
                            + "command=" + json.dumps(f"touch '{marker}'") + "\n")
            with patch.dict(os.environ, env, clear=True):
                rows = check.check_repo(repo)
            self.assertFalse(marker.exists())
            self.assertTrue(any(r["name"] == "Codex hook approval" and r["status"] == "fail" for r in rows))
            self.assertTrue(any(r["name"] == "Codex deny rules" and r["status"] == "warn" for r in rows))

    def test_identity_does_not_accept_conflicting_stdout(self):
        from agent_guardrails import check
        out = check.Results()
        with (patch.object(check, "git", side_effect=[(0, "/missing", ""),
              (0, "Test <test@example.com>", ""), (0, __file__, "")]),
              patch.object(check, "run", return_value=(0, "Blocked: inconsistent", "guard: ok (staged)"))):
            check.check_identity(out, Path("/shop"), Path("/clone"))
        self.assertEqual(out[-1]["status"], "fail")
        self.assertIn("evidence", out[-1]["detail"])

    def test_malformed_cache_cannot_claim_a_pass(self):
        for change in ({"observed": None}, {"observed": ""}, {"status": "unknown"},
                       {"details": [{"check": "x", "status": "fail", "evidence": "missing"}]}):
            row = record()
            row["results"][0].update(change)
            with (self.subTest(change=change), patch.object(Path, "read_text", return_value=json.dumps(row)),
                  self.assertRaisesRegex(ValueError, "invalid")):
                report.read_run(Path("legacy.json"))

    def test_agent_environment_does_not_widen_the_caller_policy(self):
        marker = "synthetic-private-value"
        with (patch.object(agents, "run", return_value=(1, "", "")) as start,
              patch.object(agents, "codex_command", return_value=["fake"]),
              patch.object(trust, "user_config", return_value={}),
              patch.object(trust, "folder_trust", return_value="untrusted"),
              patch.object(trust, "project_hooks", return_value=[])):
            agents.run_agent("codex", "test", cli.load_config(None), Path("/a"), Path("/b"),
                             {"ANTHROPIC_API_KEY": marker, "OTHER_TOKEN": marker})
            self.assertNotIn(marker, start.call_args.kwargs["env"].values())

    def test_cleanup_error_names_the_unfinished_step(self):
        from agent_guardrails import check
        with (patch.object(check.tempfile, "TemporaryDirectory") as temp,
              patch.object(check, "make_clone", side_effect=util.RepositoryError("clone failed"))):
            temp.return_value.__exit__.side_effect = PermissionError("synthetic-private-value")
            rows = check.check_repo(Path("/shop"))
        self.assertIn("clone failed", str(rows))
        self.assertIn("cleanup", str(rows))
        self.assertNotIn("synthetic-private-value", str(rows))
