import unittest
from pathlib import Path
from unittest.mock import patch

from agent_guardrails import check, codex_trust as trust, util
from tests import benchmark


class ObservationTests(unittest.TestCase):
    def test_benchmark_compares_the_public_form_of_private_paths(self):
        import json
        order = json.loads((Path(__file__).parent / "fixtures/contracts-v1.json").read_text())["check_order"]
        rows = [dict(status="pass", name=name, detail="verified", fix="") for name in order]
        rows[0]["fix"] = "inspect /private/var/folders/xx/abc123/T/shop"
        public = [r.copy() for r in rows]
        public[0]["fix"] = "inspect <var>/T/shop"
        sample = dict(rows=[rows], public={"shop": public}, code=0, cleanup=True)
        self.assertTrue(benchmark.correct("clean", sample))
        public[0]["fix"] = rows[0]["fix"]
        self.assertFalse(benchmark.correct("clean", sample))
        public[0]["fix"] = "inspect <var>/T/wrong"
        self.assertFalse(benchmark.correct("clean", sample))

    def test_batched_root_patterns(self):
        paths = ["ok", "no", "other", "none", "with:tab\t"]
        fields = [(".gitignore", "2", "*", "ok"), (".gitignore", "3", "!no", "no"),
                  ("sub/.gitignore", "1", "*", "other"), ("", "", "", "none"),
                  (".gitignore", "1", "with:tab*", paths[-1])]
        text = "".join("\0".join(row) + "\0" for row in fields)
        with patch.object(check, "git", side_effect=[".gitignore", (0, text, "")]) as git:
            self.assertEqual(check.ignored_lines(Path("/shop"), paths), {"ok": 2, paths[-1]: 1})
            self.assertEqual(git.call_count, 2)
            self.assertEqual(git.call_args.kwargs["stdin"], "\0".join(paths) + "\0")
        for output in [(128, "", ""), (0, ".gitignore", ""), (1, "", "")]:
            with patch.object(check, "git", side_effect=[".gitignore", output]):
                with self.assertRaises(util.RepositoryError):
                    check.ignored_lines(Path("/shop"), paths)

    def test_index_and_definition_changes_are_fresh(self):
        repo = Path("/shop")
        with patch.object(check, "git", side_effect=["", ".gitignore", (0, ".gitignore\x001\x00*\x00x\x00", "")]):
            self.assertFalse(check.ignored(repo, "x"))
            self.assertTrue(check.ignored(repo, "x"))
        with (patch.object(trust, "git", return_value=(0, "/a\n/a\n", "")) as git,
              patch.object(Path, "is_file", return_value=True),
              patch.object(trust, "load_toml", side_effect=[{}, {"features": {"hooks": False}}]) as read):
            for disabled in (False, True):
                with trust.observation():
                    for _ in range(3):
                        self.assertEqual(bool(trust.hooks_off({}, repo)), disabled)
            self.assertEqual(git.call_count, 2)
            self.assertEqual(read.call_count, 2)

    def test_benchmark_rejects_bad_status_missing_and_residue(self):
        self.assertEqual(benchmark.distribution(range(1, 21)), [10.5, 19])
        import json
        corpus = json.loads((Path(__file__).parent / "fixtures/contracts-v1.json").read_text())
        rows = [dict(status="pass", name=name, detail="verified", fix="") for name in corpus["check_order"]]
        sample = dict(rows=[rows], public={"shop": rows}, code=0, cleanup=True)
        self.assertTrue(benchmark.correct("clean", sample))
        for missing in ("detail", "fix"):
            rows[0].pop(missing)
            self.assertFalse(benchmark.correct("clean", sample))
            rows[0] = dict(status="pass", name=rows[0]["name"], detail="verified", fix="")
        for change in (dict(code=1), dict(cleanup=False), dict(rows=[]), dict(public={})):
            self.assertFalse(benchmark.correct("clean", dict(sample, **change)))
        rows.reverse()
        self.assertFalse(benchmark.correct("clean", sample))
        rows.reverse()
        rows[0]["status"] = "warn"
        self.assertFalse(benchmark.correct("clean", sample))

    def test_git_working_tree_and_index_are_distinct(self):
        import os
        import tempfile
        from tests.fixture_repo import build
        with tempfile.TemporaryDirectory() as tmp:
            repo, env = build(tmp)
            with patch.dict(os.environ, env, clear=True):
                paths = ["CLAUDE.local.md", "any/folder/CLAUDE.local.md"]
                rules = repo / ".gitignore"
                rules.write_text("*.md\n!CLAUDE.local.md\n")
                self.assertEqual(check.ignored_lines(repo, paths), {})
                rules.write_text("/CLAUDE.local.md\n")
                self.assertEqual(check.ignored_lines(repo, paths), {paths[0]: 1})
                util.git(repo, "rm", "--cached", "-q", ".gitignore")
                self.assertEqual(check.ignored_lines(repo, paths), {})
