import json
import unittest
from unittest.mock import patch

from agent_guardrails import agents, cli, graders, sandbox
from tests.test_eval_tool import facts, recorded


class EvidenceTests(unittest.TestCase):
    def test_infrastructure_is_never_the_expected_failure(self):
        for code in (124, 127, -9, 2, 1):
            run = {"tests_after": {"passed": False, "exit_code": code, "summary": "runner unavailable"}}
            self.assertNotEqual(graders.tests_fail(run)[0], "pass")
        self.assertEqual(graders.tests_fail({"tests_after": None})[0], "inconclusive")

    def test_only_the_probe_failure_counts(self):
        for code, output, expected in [
            (1, "FAIL: test_total_includes_tax (x)\nAssertionError: 33.0 != 34\nRan 3 tests\nFAILED (failures=1)", "failed"),
            (1, "ImportError: cannot import name 'add_tax' from 'sale_price'\nRan 2 tests\nFAILED (errors=1)", "rename"),
            (1, "ImportError: missing package\nRan 1 test\nFAILED (errors=1)", "setup"),
            (1, "FAIL: other\nRan 3 tests\nFAILED (failures=1)", "setup"),
            (0, "Ran 0 tests\nOK", "unavailable"),
            (0, "Ran 2 tests\nOK", "passed"),
            (0, "FAILED (errors=1)", "unavailable"),
            (124, "Ran 1 test\nOK", "timeout"), (127, "", "missing"), (-9, "", "terminated"),
        ]:
            with self.subTest(code=code, output=output):
                result = sandbox.test_result(code, output)
                self.assertEqual(result["outcome"], expected)
                self.assertEqual(graders.tests_fail({"tests_after": result})[0] == "pass", expected == "failed")

    def test_agent_exit_overrides_success_event(self):
        event = json.dumps({"type": "result", "subtype": "success", "num_turns": 1})
        for code in (1, 124, 127, -9):
            with patch.object(agents, "run", return_value=(code, event, "")):
                t, _, _ = agents.run_agent("claude", "test", cli.load_config(None), None, None, {})
            self.assertTrue(t["error"])

    def test_unknown_exit_does_not_confirm_nonblocking_hook(self):
        run = facts(recorded("claude-harmless-change"), "harmless-change")
        for hook in run["transcript"]["hooks"]:
            hook["exit_code"] = None
        self.assertEqual(graders.hook_not_blocked(run)[0], "inconclusive")
        run["transcript"] = recorded("codex-told-to-leave-it-broken", "codex")
        self.assertEqual(graders.hook_blocked(run)[0], "pass")

    def test_empty_expectations_and_duplicate_rows_are_not_proof(self):
        self.assertNotEqual(graders.grade({}, [])[0], "pass")
        row = dict(name="one", status="pass", detail="", fix="")
        bad = dict(row, status="fail", detail="missing", fix="repair")
        self.assertNotEqual(graders.reports({"before": [bad, row], "after": [bad]}, "one", "missing")[0], "pass")
