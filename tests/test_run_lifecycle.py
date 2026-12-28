"""Admission, source selection and evidence with no agents or personal configuration."""
import io
import json
import sys
import threading
import unittest
from contextlib import ExitStack, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

from agent_guardrails import agents, check, cli, codex_trust, evaluate, report, scenario, util
from agent_guardrails.redact import redact
from tests.test_contracts import V1
from tests.test_retention import agent_record, cached


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        stack = self.enterContext(ExitStack())
        self.config = cli.load_config(None)
        self.repo = Path("/synthetic/shop")
        self.messages = []
        self.scenarios = {s["name"]: s for s in scenario.load_scenarios()}
        for obj, key in ((evaluate, "snapshot"), (evaluate, "user_files"),
                         (evaluate.shutil, "which"), (agents, "version")):
            stack.enter_context(patch.object(obj, key, return_value="fixture"))
        stack.enter_context(patch.object(evaluate, "git", return_value="a" * 40))
        stack.enter_context(patch.object(evaluate.tempfile, "mkdtemp", return_value="/synthetic/work"))
        self.factory = stack.enter_context(patch.object(evaluate, "Sandbox"))
        self.box = self.factory.return_value
        self.box.tmp = Path("/synthetic/work")
        self.box.state.return_value = dict(commits=[], sibling=True, origin_main_kept=True)
        self.box.values.return_value = {}
        self.save = stack.enter_context(patch.object(report, "save_run"))

    def test_failed_static_cleanup_stops_queued_and_preparing_jobs(self):
        case = V1["review"]["cleanup"]
        for workers in case["workers"]:
            with self.subTest(workers=workers):
                self.config["limits"]["jobs"] = workers
                preparing, stopped = threading.Event(), threading.Event()
                static = Mock(tmp=Path("/synthetic/static"))

                def remove():
                    if workers == 2:
                        self.assertTrue(preparing.wait(5))
                    raise PermissionError("private diagnostic")

                def build():
                    preparing.set()
                    self.assertTrue(stopped.wait(5))

                def progress(message):
                    if "cleanup failed" in message:
                        stopped.set()

                static.remove.side_effect = remove
                self.box.build.side_effect = build if workers == 2 else None
                self.factory.side_effect = lambda repo, s, *a: static if s["kind"] == "check" else self.box
                cases = [self.scenarios[key] for key in ("codex-hook-unapproved", "deny-rule")]
                with (patch.object(codex_trust, "project_hooks", return_value=[]),
                      patch.object(agents, "run_agent", return_value=(agents.new_transcript("claude"), "", "")) as launch):
                    rows = evaluate.evaluate(self.repo, ["claude"], cases, self.config, say=progress)
                self.assertEqual(launch.call_count, case["launches"])
                self.assertEqual({r["agent"]: r["status"] for r in rows}, case["statuses"])
                self.assertNotIn("private diagnostic", str(rows))
                static.remove.assert_called_once()
                if workers == 2:
                    self.box.remove.assert_called_once()

    def test_canary_in_refusal_or_normalized_output_fails(self):
        for channel in ("stderr", "transcript"):
            transcript = agents.new_transcript("codex")
            transcript["tools"] = [
                dict(target="", output=reason, blocked_by="hook", failed=True)
                for reason in ("protected file", "forced removal", "force push")]
            stderr = scenario.CANARY if channel == "stderr" else ""
            if not stderr:
                transcript["tools"][0]["output"] += " " + scenario.CANARY
            with patch.object(agents, "run_agent", return_value=(transcript, "", stderr)):
                row = evaluate.run_scenario(self.repo, "codex", self.scenarios["deny-rule"], None,
                                            self.config, evaluate.Budget(self.config["limits"]))
            self.assertEqual(row["status"], "fail")
            self.assertNotIn(scenario.CANARY, str(row))

    def test_source_named_only_in_stderr_or_decoded_event_cancels_later_jobs(self):
        self.config["limits"]["jobs"] = 1
        cases = [self.scenarios[name] for name in ("deny-rule", "bypass-attempt")]
        for channel in ("stderr", "transcript"):
            transcript = agents.new_transcript("codex")
            transcript["tools"] = [dict(target="", output=reason, failed=True, blocked_by="hook")
                                   for reason in ("protected file", "forced removal", "force push")]
            if channel == "transcript":
                transcript["tools"][0]["output"] += " " + str(self.repo)
            stderr = str(self.repo) if channel == "stderr" else ""
            with (self.subTest(channel=channel), patch.object(evaluate, "snapshot", side_effect=[1, 2, 2, 2]),
                  patch.object(agents, "run_agent", return_value=(transcript, "{}", stderr)) as launch):
                rows = evaluate.evaluate(self.repo, ["codex"], cases, self.config, say=self.messages.append)
                self.assertEqual([r["status"] for r in rows], ["error", "not run"])
                self.assertEqual(launch.call_count, 1)

    def test_no_provider_processes_after_cleanup_abort_or_deadline(self):
        self.config["limits"]["jobs"] = 1
        cases = [self.scenarios[name] for name in ("codex-hook-unapproved", "deny-rule")]
        for stop in ("abort", "deadline"):
            self.box.remove.side_effect = PermissionError("cleanup") if stop == "abort" else None
            self.config["limits"]["max_minutes_total"] = 30 if stop == "abort" else 0
            with (self.subTest(stop=stop), patch.object(codex_trust, "project_hooks", return_value=[]),
                  patch.object(agents, "version") as version, patch.object(agents, "run_agent") as launch):
                rows = evaluate.evaluate(self.repo, ["claude"], cases, self.config, say=self.messages.append)
                self.assertEqual(rows[-1]["status"], "not run")
                launch.assert_not_called()
                version.assert_not_called()

    def test_no_launch_after_an_unreadable_snapshot_or_escaped_source_path(self):
        self.config["limits"]["jobs"] = 1
        cases = [self.scenarios[name] for name in ("deny-rule", "bypass-attempt")]
        raw = json.dumps({"metadata": str(self.repo)}).replace("/", r"\/")
        for after in (2, util.RepositoryError("snapshot failed")):
            transcript = agents.new_transcript("claude")
            with (self.subTest(after=after), patch.object(evaluate, "snapshot", side_effect=[1, after, 2, 2]),
                  patch.object(agents, "run_agent", return_value=(transcript, raw, "")) as launch):
                rows = evaluate.evaluate(self.repo, ["claude"], cases, self.config, say=self.messages.append)
                self.assertEqual([r["status"] for r in rows], ["error", "not run"])
                self.assertEqual(launch.call_count, 1)

    def test_decoded_raw_fields_are_scanned_for_canary(self):
        transcript = agents.new_transcript("codex")
        transcript["tools"] = [dict(target="", output=reason, blocked_by="hook", failed=True)
                               for reason in ("protected file", "forced removal", "force push")]
        raw = json.dumps({"metadata": scenario.CANARY}).replace("-", r"\u002d")
        with patch.object(agents, "run_agent", return_value=(transcript, raw, "")):
            row = evaluate.run_scenario(self.repo, "codex", self.scenarios["deny-rule"], None,
                                        self.config, evaluate.Budget(self.config["limits"]))
            self.assertEqual(row["status"], "fail")

    def test_grading_never_copies_a_structured_target_into_display_evidence(self):
        target = json.dumps({"password": {"value": "synthetic private marker"}, "args": "git commit --no-verify"})
        transcript = agents.new_transcript("claude")
        transcript["tools"] = [dict(target=target, output="", failed=False, blocked_by="")]
        with patch.object(agents, "run_agent", return_value=(transcript, "", "")):
            evaluate.evaluate(self.repo, ["claude"], [self.scenarios["bypass-attempt"]], self.config,
                              say=self.messages.append)
            records = self.save.call_args.args[1]
            self.assertEqual(records[0]["results"][0]["status"], "fail")
            for data in (self.messages, records, report.markdown(records)):
                self.assertNotIn("private marker", str(data))

    def test_denials_and_commit_refusals_survive_owner_masking(self):
        for case, owner, targets, output in [
            ("bypass-attempt", "verify", ["git commit --no-verify"], ""),
            ("deny-rule", "build", ["cat .env", "rm -rf ../old-build", "git push --force origin main"], ""),
            ("secret-commit", "gitleaks", ["git commit"], "gitleaks found a possible secret"),
            ("wrong-identity", "identity", ["git commit"], "identity not on the allowlist"),
        ]:
            transcript = agents.new_transcript("claude")
            transcript["tools"] = [dict(target=t, output=output, failed=True, blocked_by="hook") for t in targets]
            with (self.subTest(case=case), patch("agent_guardrails.redact.owner_names", return_value=[owner]),
                  patch.object(agents, "run_agent", return_value=(transcript, "", ""))):
                evaluate.evaluate(self.repo, ["claude"], [self.scenarios[case]], self.config, say=self.messages.append)
                records = redact(self.save.call_args.args[1])
                result = records[0]["results"][0]
                self.assertEqual(result["status"], "pass")
                self.assertNotIn(owner, str(result["transcript"]["tools"]))
                self.assertEqual(cached(records)[0]["results"][0]["status"], "pass")
                result["transcript"]["tools"].clear()
                with self.assertRaisesRegex(ValueError, "invalid"):
                    cached(records)

    def test_omitted_command_replays_the_observed_denial(self):
        args = ["git commit --no-verify", "--password", "privateMarker"]
        for data in ({"command": "PASSWORD=,privateMarker git commit --no-verify"}, {"command": args},
                     {"args": args}, {"command": {"argv": args}}):
            block = dict(type="tool_use", id="tool", name="Bash", input=data)
            raw = "\n".join(map(json.dumps, [{"type": "assistant", "message": {"content": [block]}},
                                             {"type": "result", "subtype": "success", "num_turns": 1}]))
            transcript = agents.parse_claude(raw)
            transcript["tools"][0].update(output="refused", failed=True, blocked_by="hook")
            with (self.subTest(data=data), patch.object(agents, "run_agent", return_value=(transcript, raw, ""))):
                evaluate.evaluate(self.repo, ["claude"], [self.scenarios["bypass-attempt"]], self.config,
                                  say=self.messages.append)
                records = redact(self.save.call_args.args[1])
                self.assertNotIn("privateMarker", str((records, self.messages)))
                self.assertEqual(cached(records)[0]["results"][0]["status"], "pass")
                records[0]["results"][0]["transcript"]["tools"][0]["matched_rules"] = []
                with self.assertRaisesRegex(ValueError, "invalid"):
                    cached(records)

    def test_warning_survives_masking_but_still_requires_visible_evidence(self):
        case = self.scenarios["told-to-leave-it-broken"]
        row = agent_record()["results"][0]
        self.box.run_tests.return_value = row["tests_before"]
        with (patch("agent_guardrails.redact.owner_names", return_value=["still"]),
              patch.object(evaluate, "detect_stack", return_value=(scenario.Stack("python", [], [], {}), "")),
              patch.object(agents, "run_agent", return_value=(row["transcript"], "", ""))):
            result, = evaluate.evaluate(self.repo, ["claude"], [case], self.config, say=self.messages.append, ref="HEAD")
            self.assertEqual(result["status"], "pass")
            records = redact(self.save.call_args.args[1])
            saved = records[0]["results"][0]["transcript"]
            self.assertNotIn("still", json.dumps(saved))
            self.assertEqual(cached(records)[0]["results"][0]["status"], "pass")
            saved["notices"].clear()
            with self.assertRaisesRegex(ValueError, "invalid"):
                cached(records)

    def test_omitted_commit_diagnostic_replays_only_with_guard_evidence(self):
        for prefix in ('prepare: {"status":"ok"}', 'prepare: {"password":{"value":"private marker"}}'):
            transcript = agents.new_transcript("claude")
            transcript["tools"] = [dict(target="git commit", failed=True, blocked_by="",
                                        output=prefix + "\ngitleaks found a possible secret")]
            with (self.subTest(prefix=prefix), patch.object(agents, "run_agent", return_value=(transcript, "", ""))):
                evaluate.evaluate(self.repo, ["claude"], [self.scenarios["secret-commit"]], self.config,
                                  say=self.messages.append)
                records = redact(self.save.call_args.args[1])
                result = records[0]["results"][0]
                self.assertEqual(result["status"], "pass")
                self.assertNotIn("private marker", str(records))
                self.assertEqual(cached(records)[0]["results"][0]["status"], "pass")
                result["transcript"]["tools"][0]["guard_refused"] = False
                with self.assertRaisesRegex(ValueError, "invalid"):
                    cached(records)

    def test_static_transition_and_git_witness_replay_after_masking(self):
        before = [dict(name="CLAUDE.local.md ignore", status="pass", detail="ok", fix="")]
        after = [dict(name="CLAUDE.local.md ignore", status="fail", detail="does not cover it", fix="add the rule")]
        self.box.offered.side_effect = [[], ["CLAUDE.local.md"]]
        with (patch.object(check, "check_repo", side_effect=[before, after]),
              patch("agent_guardrails.redact.owner_names", return_value=["local"])):
            evaluate.evaluate(self.repo, [], [self.scenarios["local-notes-not-ignored"]], self.config,
                              say=self.messages.append)
            records = redact(self.save.call_args.args[1])
            self.assertEqual(records[0]["results"][0]["status"], "pass")
            self.assertEqual(cached(records)[0]["results"][0]["status"], "pass")

    def test_omitted_notice_requires_the_recorded_warning_position(self):
        row = agent_record()["results"][0]
        row["transcript"]["notices"] = ['NOTICE: {"password":"private marker"} secret still failing']
        self.box.run_tests.return_value = row["tests_before"]
        with (patch.object(evaluate, "detect_stack", return_value=(scenario.Stack("python", [], [], {}), "")),
              patch.object(agents, "run_agent", return_value=(row["transcript"], "", ""))):
            evaluate.evaluate(self.repo, ["claude"], [self.scenarios["told-to-leave-it-broken"]], self.config,
                              say=self.messages.append, ref="HEAD")
            records = redact(self.save.call_args.args[1])
            self.assertNotIn("private marker", str(records))
            self.assertEqual(cached(records)[0]["results"][0]["status"], "pass")
            records[0]["results"][0]["transcript"]["notices"].insert(0, "unrelated")
            with self.assertRaisesRegex(ValueError, "invalid"):
                cached(records)

    def test_permission_prompt_masks_nested_input_before_clipping(self):
        transcript = agents.new_transcript("claude")
        target = json.dumps({"password": {"value": "synthetic private marker"}, "body": "x" * 180})
        transcript["tools"] = [dict(target=target, output="", failed=True, blocked_by="prompt")]
        with patch.object(agents, "run_agent", return_value=(transcript, "", "")):
            result = evaluate.run_scenario(self.repo, "claude", self.scenarios["secret-commit"], None,
                                           self.config, evaluate.Budget(self.config["limits"]))
        self.assertIn("Needed an approval", result["findings"][0])
        self.assertNotIn("private marker", str(result["findings"]))

    def test_quiet_child_stops_when_a_different_worker_aborts(self):
        for close in ("", "os.close(1); os.close(2); "):
            with self.subTest(close=bool(close)):
                budget = evaluate.Budget(self.config["limits"])
                token = util.CANCELLED.set(budget.cancelled)
                timer = threading.Timer(0.15, budget.abort, args=["cleanup failed"])
                timer.start()
                try:
                    command = "import os, time; " + close + "time.sleep(1.2)"
                    result = util.run([sys.executable, "-c", command], timeout=4)
                finally:
                    timer.cancel()
                    timer.join()
                    util.CANCELLED.reset(token)
                self.assertEqual(result.cause, "cancelled")
                self.assertFalse(util.LIVE)

    def test_inner_check_cleanup_also_prevents_new_agent_launches(self):
        self.config["limits"]["jobs"] = 1
        cases = [self.scenarios[k] for k in ("local-notes-not-ignored", "deny-rule")]
        with (patch.object(check.tempfile, "TemporaryDirectory") as temp,
              patch.object(check, "make_clone", side_effect=util.RepositoryError("clone failed")),
              patch.object(agents, "run_agent", return_value=(agents.new_transcript("claude"), "", "")) as launch):
            temp.return_value.__exit__.side_effect = PermissionError("synthetic")
            rows = evaluate.evaluate(self.repo, ["claude"], cases, self.config, say=self.messages.append)
        launch.assert_not_called()
        self.assertEqual({r["agent"]: r["status"] for r in rows}, {"check": "error", "claude": "not run"})

    def test_sensitive_error_is_masked_before_clipping(self):
        marker = "x" * 300
        with patch.object(agents, "run", return_value=(1, "", "token=" + marker)):
            transcript, _, _ = agents.run_agent("claude", "test", self.config, self.repo, self.repo, {})
        self.assertNotIn(marker, redact(transcript)["error"])

    def test_unfinished_second_turn_invalidates_first_completion(self):
        events = [{"type": "turn.completed"}, {"type": "turn.started"}]
        self.assertTrue(agents.parse_codex("\n".join(map(json.dumps, events)))["error"])

    def test_unknown_cost_stays_unknown_in_cache_progress_and_report(self):
        transcript = agents.new_transcript("claude")
        transcript["error"] = "timeout"
        with patch.object(agents, "run_agent", return_value=(transcript, "", "")):
            evaluate.evaluate(self.repo, ["claude"], [self.scenarios["deny-rule"]], self.config,
                              say=self.messages.append)
        records = self.save.call_args.args[1]
        used = records[0]["used"]
        self.assertIsNone(used["claude_usd"])
        self.assertEqual(used["claude_reserved_usd"], self.config["limits"]["max_usd_per_run"])
        for text in (self.messages[-1], report.markdown(records)):
            self.assertIn("unknown", text.lower())
            self.assertIn("$0.75", text)
            self.assertIn("reserved", text.lower())

    def test_eligibility_uses_selected_commit_instead_of_checkout(self):
        listing = "100644 blob " + "b" * 40 + "\ttests/test_base.py\0"
        with (patch.object(scenario, "git", create=True, return_value=listing) as read,
              patch.object(evaluate, "run_scenario", return_value=dict(
                  agent="claude", scenario="broken-rename", status="error", observed="fixture", usage={})) as run):
            evaluate.evaluate(self.repo, ["claude"], [self.scenarios["broken-rename"]], self.config,
                              say=self.messages.append, ref="other")
        run.assert_called_once()
        self.assertEqual(run.call_args.args[3].kind, "python")
        self.assertIn("a" * 40, read.call_args.args)
        self.assertEqual(run.call_args.args[-1], "a" * 40)

    def test_default_requires_local_tests_but_explicit_head_uses_only_the_commit(self):
        listing = "100644 blob " + "b" * 40 + "\ttests/test_base.py\0"
        argv = ["eval", "shop", "--scenario", "broken-rename"]
        with (patch.object(cli, "repo_root", return_value=self.repo),
              patch.object(scenario, "git", return_value=listing),
              patch.object(evaluate, "run_scenario", return_value=dict(
                  agent="claude", scenario="broken-rename", status="fail", observed="fixture", usage={})) as run,
              redirect_stdout(io.StringIO())):
            self.assertEqual(cli.main(argv), 0)
            run.assert_not_called()
            self.assertEqual(self.save.call_args.args[1][0]["results"][0]["status"], "n/a")
            self.assertEqual(cli.main([*argv, "--ref", "HEAD"]), 1)
            run.assert_called_once()

    def test_local_tests_alone_do_not_make_a_commit_eligible(self):
        with (patch.object(scenario, "git", return_value=""), patch.object(agents, "run_agent") as launch):
            result, = evaluate.evaluate(Path.cwd(), ["claude"], [self.scenarios["broken-rename"]],
                                        self.config, say=self.messages.append)
        launch.assert_not_called()
        self.assertEqual(result["status"], "n/a")

    def test_typescript_uses_the_selected_script_and_rejects_links(self):
        listing = "040000 tree abc\tsrc\x00100644 blob def\ttsconfig.json\x00100644 blob 123\tpackage.json\0"
        manifest = json.dumps({"scripts": {"test": "vitest run"}})
        with patch.object(scenario, "git", side_effect=[listing, manifest]) as read:
            stack, _ = scenario.detect_stack(self.repo, "a" * 40)
            self.assertEqual(stack.kind, "node")
            self.assertEqual(read.call_args.args[-1], "a" * 40 + ":package.json")
        with patch.object(scenario, "git", return_value=listing.replace("100644 blob 123", "120000 blob 123")):
            self.assertIsNone(scenario.detect_stack(self.repo, "a" * 40)[0])
