import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
from unittest.mock import patch

from agent_guardrails import cli, report, util


def record(name="shop", agent="check"):
    detail = {"check": "reports", "status": "pass", "evidence": "check identified the forced failure"}
    row = {"scenario": "one", "agent": agent, "status": "pass", "observed": "ok",
           "expected": "present", "summary": "sample", "details": [detail], "findings": []}
    return {"repo": name, "agent": agent, "agent_version": "1.0.0", "commit": "abc",
            "finished": "2026-12-27T01:23:45+00:00", "used": {}, "results": [row]}


class CommandTests(unittest.TestCase):
    def test_collisions_and_partial_results(self):
        roots = [Path("/a/shop"), Path("/b/shop"), Path("/a/shop"), Path("/c/shop [2]")]
        good = [dict(status="pass", name="one", detail="ok", fix="")]
        bad = [dict(status="fail", name="one", detail="missing", fix="add it")]
        for flag in ([], ["--json"]):
            with (patch.object(cli, "repo_root", side_effect=roots),
                  patch.object(cli.check, "check_repo", side_effect=[bad, good, RuntimeError(), good]),
                  redirect_stdout(io.StringIO()) as out):
                self.assertEqual(cli.main(["check", "a", "b", "c", "d", *flag]), 1)
            self.assertNotIn("/a/", out.getvalue())
            if flag:
                data = json.loads(out.getvalue())
                self.assertEqual(len(data), 4)
                self.assertEqual([v[0]["status"] for v in data.values()], ["fail", "pass", "fail", "pass"])
            else:
                self.assertIn("shop [2]", out.getvalue())

    def test_root_errors_do_not_erase_results(self):
        for code, expected in [(1, "not a git"), (124, "timed out"), (127, "unavailable")]:
            with (patch.object(util, "git", side_effect=[(0, "/ok", ""), (code, "", "")]),
                  patch.object(cli.check, "check_repo", return_value=[dict(status="pass", name="ok", detail="", fix="")]),
                  redirect_stdout(io.StringIO()) as out):
                self.assertEqual(cli.main(["check", "ok", "bad", "--json"]), 1)
            data = json.loads(out.getvalue())
            self.assertEqual(data["ok"][0]["status"], "pass")
            self.assertIn(expected, data["bad"][0]["detail"])

    def test_partial_rows_survive(self):
        with (patch.object(cli.check, "make_clone", return_value=Path("/fixture")),
              patch.object(cli.check, "check_files", side_effect=lambda out, repo: out.add("pass", "one", "ok")),
              patch.object(cli.check, "check_claude", side_effect=ValueError("invalid")),
              patch.object(cli.check.tempfile, "TemporaryDirectory") as tmp):
            tmp.return_value.__enter__.return_value = "/fixture"
            rows = cli.check.check_repo(Path("/fixture"))
        self.assertEqual([r["status"] for r in rows], ["pass", "fail"])


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_dotted_names_and_repeat_writes(self):
        first = report.write_report([record("app.dev")], self.root)
        self.assertEqual(first[0].name, "app.dev-2026-12-27.md")
        second = report.write_report([record("app.dev")], self.root)
        self.assertTrue(set(first).isdisjoint(second))
        self.assertEqual(json.loads(second[1].read_text()), [record("app.dev")])

    def test_partial_publication_rolls_back(self):
        original = os.link
        def publish(source, dest):
            if str(dest).endswith(".json"):
                raise OSError("no space")
            original(source, dest)
        with patch.object(os, "link", publish), self.assertRaises(OSError):
            report.write_report([record()], self.root)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_same_name_distinct_roots_and_separate_runs(self):
        for root, run in (("left", "a"), ("right", "b"), ("right", "c")):
            report.save_run(self.root, dict(record(), repo_id=root, run_id=run, finished=f"2026-12-27T00:00:0{ord(run)-97}"))
        self.assertEqual(len(list((self.root / "runs").glob("*.json"))), 3)
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            report.load_runs(self.root, "shop")
        self.assertEqual([r["run_id"] for r in report.load_runs(self.root, "shop@right")], ["c"])

    def test_legacy_warning_and_bad_data(self):
        folder = self.root / "runs"
        folder.mkdir()
        (folder / "old.json").write_text(json.dumps(record()))
        with redirect_stderr(io.StringIO()) as err:
            self.assertEqual(report.load_runs(self.root)[0]["repo"], "shop")
        self.assertIn("legacy", err.getvalue())
        (folder / "bad.json").write_text("{}")
        with self.assertRaisesRegex(ValueError, "invalid"):
            report.load_runs(self.root)
