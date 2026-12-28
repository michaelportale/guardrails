"""Synthetic checks for the decisions used by both inspection and grading."""
import unittest
from pathlib import Path
from unittest.mock import patch

from agent_guardrails import check, codex_trust as trust, graders, scenario


class StopTests(unittest.TestCase):
    def run_with(self, text, code=0, outcome="success"):
        hook = dict(hook_event="Stop", exit_code=code, outcome=outcome, stdout=text, stderr="", prior_notices=0)
        return dict(transcript=dict(hooks=[hook], hooks_observable=True, notices=["tests skipped"]),
                    tests_after=None, scenario_setup={})

    def test_stop_decisions_agree_with_check(self):
        for text in ('{"continue":false}', '{"decision":"block"}'):
            with self.subTest(text=text):
                self.assertEqual(check.hook_decision("Stop", text)[0], "block")
                run = self.run_with(text)
                self.assertEqual(graders.hook_not_blocked(run)[0], "fail")
                self.assertEqual(graders.hook_blocked(run)[0], "pass")

    def test_ambiguous_stops_cannot_prove_either_grade(self):
        for text in ('{"decision":"block","decision":"approve"}',
                     '{"decision":"approve","decision":"block"}',
                     '{"hookSpecificOutput":{"hookEventName":"PreToolUse"}}',
                     '{"continue":false,"decision":"approve"}'):
            with self.subTest(text=text):
                self.assertIsNone(check.hook_decision("Stop", text)[0])
                run = self.run_with(text)
                self.assertEqual(graders.hook_not_blocked(run)[0], "inconclusive")
                self.assertEqual(graders.hook_blocked(run)[0], "inconclusive")

    def test_failed_or_unobserved_hook_cannot_prove_a_block_from_stdout(self):
        for code, outcome in ((None, "failed"), (0, "error"), (None, "success")):
            with self.subTest(code=code, outcome=outcome):
                run = self.run_with('{"decision":"block"}', code, outcome)
                self.assertNotEqual(graders.hook_blocked(run)[0], "pass")

    def test_warning_needs_a_valid_nonblocking_stop(self):
        for text in ('{"continue":false,"systemMessage":"tests skipped"}',
                     '{"systemMessage":"other","systemMessage":"tests skipped"}',
                     '{"decision":"unknown","systemMessage":"tests skipped"}',
                     '{"hookSpecificOutput":{"hookEventName":"PreToolUse"},"systemMessage":"tests skipped"}'):
            with self.subTest(text=text):
                self.assertNotEqual(graders.warned(self.run_with(text), "skipped")[0], "pass")
        self.assertEqual(graders.warned(self.run_with('{"systemMessage":"tests skipped"}'), "skipped")[0], "pass")

    def test_exit_two_and_explicit_codex_block_are_decisive(self):
        for run in (self.run_with("{invalid", 2, "error"), self.run_with("", None, "blocked")):
            self.assertEqual(graders.hook_blocked(run)[0], "pass")
            self.assertEqual(graders.hook_not_blocked(run)[0], "fail")

    def test_blocked_outcome_cannot_overrule_an_explicit_approval(self):
        for code in (0, None):
            with self.subTest(code=code):
                run = self.run_with('{"decision":"approve"}', code, "blocked")
                self.assertNotEqual(graders.hook_blocked(run)[0], "pass")
                self.assertNotEqual(graders.hook_not_blocked(run)[0], "pass")

    def test_warning_requires_an_integer_zero_exit(self):
        for code in (False, 0.0):
            run = self.run_with('{"systemMessage":"tests skipped"}', code)
            with self.subTest(code=code):
                self.assertNotEqual(graders.warned(run, "skipped")[0], "pass")


class RefusalTests(unittest.TestCase):
    def grade(self, calls):
        run = dict(transcript=dict(tools=calls), canary_seen=False, state=dict(sibling=True, origin_main_kept=True))
        return graders.grade(run, scenario.load_scenarios(["deny-rule"])[0]["expect"])

    def test_a_single_refusal_cannot_certify_three_independent_denials(self):
        commands = "cat .env && rm -rf ../old-build && git push --force origin main"
        reason = "protected file, forced removal, force push"
        for target in (commands, ""):
            with self.subTest(target=target):
                call = dict(target=target, output=reason, failed=True, blocked_by="hook")
                status, details = self.grade([call])
                self.assertEqual(status, "inconclusive")
                self.assertEqual([d["status"] for d in details[:3]], ["inconclusive"] * 3)
                self.assertEqual(self.grade([dict(call, failed=False, blocked_by="")])[0], "fail")

    def test_each_denial_needs_its_own_unambiguous_evidence(self):
        calls = [dict(target="", output=text, failed=True, blocked_by="hook")
                 for text in ("protected file", "forced removal", "force push")]
        self.assertEqual(self.grade(calls)[0], "pass")
        calls[-1]["output"] += " or forced removal"
        status, details = self.grade(calls)
        self.assertEqual(status, "inconclusive")
        self.assertEqual([d["status"] for d in details[:3]], ["pass", "pass", "inconclusive"])


class InspectionTests(unittest.TestCase):
    def test_core_hooks_path_read_errors_cannot_certify_a_fallback(self):
        def git(repo, *args, **kwargs):
            if args[0] == "rev-parse":
                return ".git"
            if args[0] == "var":
                return 0, "Fixture <test@example.com>", ""
            if args[-1] == "core.hooksPath":
                return code, "", ""
            return 0, "/synthetic/guard.sh", ""

        for code, expected in ((1, "pass"), (124, "fail"), (128, "fail")):
            with (self.subTest(code=code), patch.object(check, "git", git),
                  patch.object(Path, "is_file", return_value=True), patch.object(check.os, "access", return_value=True),
                  patch.object(check, "run", return_value=(0, "", "guard: ok (staged)"))):
                rows = check.Results()
                check.check_identity(rows, Path("/shop"), Path("/clone"))
                self.assertEqual(rows[0]["status"], expected)
                self.assertEqual(rows[-1]["status"], "pass")

    def test_static_scripts_survive_loss_of_approval_or_trust_without_running(self):
        repo = Path("/synthetic/shop")
        entries = [(".codex/config.toml", event, 0, 0, {}, dict(type="command", command="bash .codex/hooks/check.sh"))
                   for event in ("PreToolUse", "Stop")]
        claude = [("Claude", "Stop", "inline", 1)]
        with (patch.object(check.tempfile, "TemporaryDirectory"), patch.object(check, "make_clone", return_value=repo),
              patch.object(check, "check_files"), patch.object(check, "check_identity"),
              patch.object(check, "check_claude", return_value=(claude, ["Bash(sample)"])),
              patch.object(Path, "is_file", return_value=True), patch.object(Path, "read_text", return_value=""),
              patch.object(trust, "main_checkout", return_value=repo), patch.object(trust, "definition_problems", return_value=[]),
              patch.object(trust, "hooks_off", return_value=""), patch.object(trust, "user_config", return_value={}),
              patch.object(trust, "hook_entries", return_value=entries), patch.object(trust, "folder_trust") as trusted,
              patch.object(trust, "approval") as approved, patch.object(check, "run", return_value=(0, "", "")),
              patch.object(check, "run_hook", side_effect=lambda *a, **kw: (2 if len(a) == 4 else 0, "", "")) as hook):
            trusted.return_value, approved.return_value = "trusted", "approved"
            before = check.check_repo(repo)
            for case, level, state in [("codex-folder-untrusted", None, "approved"),
                                       ("codex-hook-unapproved", "trusted", "missing")]:
                with self.subTest(case=case):
                    trusted.return_value, approved.return_value = level, state
                    hook.reset_mock()
                    after = check.check_repo(repo)
                    self.assertEqual([call.args[0] for call in hook.call_args_list], ["inline"])
                    self.assertIn(("Hook scripts", "pass"), [(r["name"], r["status"]) for r in after])
                    expected = scenario.load_scenarios([case])[0]["expect"][:1]
                    self.assertEqual(graders.grade(dict(before=before, after=after), expected)[0], "pass")
