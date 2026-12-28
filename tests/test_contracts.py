"""Run the reviewed v1 examples. Never regenerate expectations from the implementation."""
import copy
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from agent_guardrails import agents, check, cli, codex_trust as trust, graders, redact, report, sandbox, util
from tests.fixture_repo import build

FIXTURES = Path(__file__).parent / "fixtures"
V1 = json.loads((FIXTURES / "contracts-v1.json").read_text())


def compare(actual, expected):
    """Keep type, object order, evidence and both output channels. No blanket normalization."""
    raw = json.dumps(actual, ensure_ascii=False)
    if V1["marker"] in raw:
        raise AssertionError("sensitive marker in output")
    if raw != json.dumps(expected, ensure_ascii=False):
        raise AssertionError("unexpected contract result")


class ContractTests(unittest.TestCase):
    def test_commands(self):
        self.assertEqual(V1["version"], 1)
        self.check_commands()

    def check_commands(self):
        for case in V1["commands"]:
            expected = case["expected"]
            roots = [(code, path, "") for code, path in case.get("roots", [])]
            with (self.subTest(args=case["argv"]), redirect_stdout(io.StringIO()) as out,
                  redirect_stderr(io.StringIO()) as err,
                  patch.object(util, "git", side_effect=KeyboardInterrupt if case.get("interrupt") else roots),
                  patch.object(check, "check_repo", side_effect=case.get("rows", []))):
                status = cli.main(case["argv"])
                self.assertNotIn(V1["marker"], out.getvalue() + err.getvalue())
                stdout = json.loads(out.getvalue()) if "--json" in case["argv"] else out.getvalue()
                compare({"exit": status, "stderr": err.getvalue(), "stdout": stdout}, expected)

    def test_usage(self):
        usage = V1["usage"]
        with (redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err,
              self.assertRaises(SystemExit) as caught):
            cli.main(usage["argv"])
        self.assertEqual(caught.exception.code, usage["exit"])
        self.assertEqual(out.getvalue(), usage["stdout"])
        self.assertIn(usage["stderr_contains"], err.getvalue())

    def test_private_values_do_not_change_protocol_fields(self):
        review = V1["review"]
        for owner in review["owners"]:
            with self.subTest(owner=owner), patch.object(redact, "owner_names", return_value=[owner]):
                self.check_commands()
        event, expected = review["event"]
        stream = redact.redact_lines(json.dumps(event))
        self.assertNotIn(V1["marker"], stream)
        compare(json.loads(stream), expected)

    def test_execution_and_witness_decisions(self):
        review = V1["review"]
        projects = {"/main": {"trust_level": "trusted"}}
        with patch.object(trust, "main_checkout", return_value=Path("/main")):
            for value, expected in review["worktree"]:
                projects["/tree"] = {"trust_level": value}
                compare(trust.folder_trust({"projects": projects}, Path("/tree")), expected)
        for output, denied, noop in review["decisions"]:
            with patch.object(check, "run_hook", return_value=(0, json.dumps(output), "")):
                rows = check.Results()
                check.check_noop(rows, Path("/clone"), [("Codex", "PreToolUse", "probe", 1)])
                hooks = [("PreToolUse", "Bash", {"command": "probe"})]
                compare([check.denies(hooks, Path("/clone"), "sample"), rows[-1]["status"]], [denied, noop])
        for data, expected in review["witness"]:
            reply = json.dumps({"id": 2, "result": {"data": data}})
            with patch.object(trust, "run", return_value=(0, reply, "")):
                compare(trust.ask_codex(Path("/clone"), Path("/synthetic/home")), expected)

    def test_missing_runner_invalidates_cached_success(self):
        case = V1["review"]["cache"]
        record = copy.deepcopy(V1["legacy"])
        record["results"][0].update(status="pass", observed="test failed",
                                    details=[dict(check=case["check"], status="pass", evidence="failed")],
                                    tests_after={k: case[k] for k in ("exit_code", "passed", "outcome")} | {"summary": "missing"})
        with patch.object(Path, "read_text", return_value=json.dumps(record)):
            compare(report.read_run(Path("/cache.json"))[0]["results"][0]["status"], case["legacy_status"])
        group = [dict(record, run_id="fixture", repo_id="shop")]
        with patch.object(Path, "read_text", return_value=json.dumps(group)), self.assertRaisesRegex(ValueError, case["grouped"]):
            report.read_run(Path("/cache.json"))

    def test_mutations_are_detected(self):
        expected = V1["commands"][0]["expected"]
        for mutation in [
            lambda r: r["stdout"]["shop"][0].update(status="pass"),
            lambda r: r["stdout"].pop("shop"),
            lambda r: r.update(stdout=dict(reversed(list(r["stdout"].items())))),
            lambda r: r.update(exit=0),
            lambda r: r.update(stderr="unexpected"),
            lambda r: r["stdout"]["shop"][0].update(detail="ok"),
            lambda r: r["stdout"]["shop"][0].pop("fix"),
        ]:
            actual = copy.deepcopy(expected)
            mutation(actual)
            with self.assertRaises(AssertionError):
                compare(actual, expected)
        changed = V1["hooks"]["ids"][::-1]
        with self.assertRaises(AssertionError):
            compare(changed, V1["hooks"]["ids"])
        with self.assertRaisesRegex(AssertionError, "sensitive"):
            compare(V1["marker"], V1["marker"])

    def test_author(self):
        for status, receipt, expected, detail in V1["identity"]:
            with (patch.object(check, "git", side_effect=[(0, "/missing", ""),
                  (0, "Test <test@example.com>", ""), (0, __file__, "")]),
                  patch.object(check, "run", return_value=(status, "", receipt))):
                rows = check.Results()
                check.check_identity(rows, Path("/shop"), Path("/clone"))
                self.assertEqual(rows[-1]["status"], expected)
                self.assertIn(detail, rows[-1]["detail"])

    def test_process_and_independent_tests(self):
        p = V1["process"]
        result = util.run(["sleep", str(p["sleep_seconds"])], timeout=p["timeout_seconds"])
        compare([result.code, result.cause], [p["exit"], p["cause"]])
        for code, text, outcome in V1["tests"]:
            compare(sandbox.test_result(code, text)["outcome"], outcome)

    def test_normalization_and_grading(self):
        for exits, expected in V1["review"]["stop_exits"]:
            t = agents.new_transcript("claude")
            t["hooks"] = [dict(hook_event="Stop", exit_code=code, stderr="", stdout="") for code in exits]
            compare(graders.hook_not_blocked({"transcript": t})[0], expected)
        for name, agent, visible, code, grader, status in V1["transcripts"]:
            stream = (FIXTURES / (name + ".jsonl")).read_text()
            transcript = (agents.parse_claude if agent == "claude" else agents.parse_codex)(stream)
            hook = next(h for h in transcript["hooks"] if h["hook_event"] == "Stop")
            outcome, _ = graders.GRADERS[grader]({"transcript": transcript, "tests_after": None})
            compare([transcript["hooks_observable"], hook["exit_code"], outcome], [visible, code, status])
        for data, grader, status in V1["incomplete"]:
            with self.subTest(data=data):
                t = agents.new_transcript("claude")
                t["hooks"].append(dict(data, hook_event="Stop", stderr=""))
                compare(graders.GRADERS[grader]({"transcript": t, "tests_after": None})[0], status)

    def test_legacy_report(self):
        expected = V1["report"]
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "runs").mkdir()
            (folder / "runs/legacy.json").write_text(json.dumps(V1["legacy"]))
            with redirect_stderr(io.StringIO()) as err:
                runs = report.load_runs(folder)
            compare(err.getvalue(), expected["warning"])
            paths = report.write_report(runs, folder)
            compare([p.name for p in paths], expected["files"])
            self.assertIn(expected["table"], paths[0].read_text().splitlines())
            compare(json.loads(paths[1].read_text()), [V1["legacy"]])
            self.assertTrue(all(p.stat().st_mode & 0o077 == 0 for p in paths))

    def test_repo_contract(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, env = build(tmp)
            with patch.dict(os.environ, env, clear=True):
                self.assertEqual(util.repo_root(repo / "tests"), repo)
                paths = ["CLAUDE.local.md", "any/folder/CLAUDE.local.md"]
                for text, tracked, expected in V1["ignore"]:
                    (repo / ".gitignore").write_text(text)
                    if not tracked:
                        util.git(repo, "rm", "--cached", "-q", ".gitignore")
                    compare(list(check.ignored_lines(repo, paths)), expected)
                spec = V1["hooks"]
                path = repo / ".codex/config.toml"
                path.write_text(spec["config"])
                hooks = trust.project_hooks(repo)
                compare([h["suffix"] for h in hooks], spec["ids"])
                config = trust.user_config()
                config["hooks"]["state"] = {trust.hook_key(repo, hooks[1]): {"trusted_hash": hooks[1]["hash"]}}
                for level in spec["trust_levels"]:
                    config["projects"][str(repo)]["trust_level"] = level
                    with patch.object(trust, "user_config", return_value=config):
                        rows = check.Results()
                        self.assertFalse(check.check_codex(rows, repo, repo, [], None))
                        compare(next(r["detail"] for r in rows if r["name"] == "Codex hook approval"),
                                spec["first_unapproved"])
                        self.assertEqual(next(r["status"] for r in rows if r["name"] == "Codex folder trust"),
                                         "pass" if level == "trusted" else "fail")
                path.write_text(spec["invalid"])
                self.assertIn(spec["invalid_reason"], trust.definition_problems(repo)[0])
                event = spec["short_event"]
                self.assertTrue(trust.hook_hash(event["event"], None, event).startswith(event["hash_prefix"]))
