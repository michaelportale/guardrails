"""Affirmative guard evidence and per-definition approvals."""
import unittest
from pathlib import Path
from unittest.mock import patch

from agent_guardrails import check, codex_trust as trust


class IdentityTests(unittest.TestCase):
    def verify(self, code, stderr, ident="Fixture <author@example.com>", script=__file__):
        def git(repo, *args, **kwargs):
            value = {"var": ident, "config": str(script)}[args[0]]
            return 0, value, ""

        out = check.Results()
        with patch.object(check, "git", git), patch.object(check, "run", return_value=(code, "", stderr)):
            check.check_identity(out, Path("/fixture"), Path("/clone"))
        self.assertNotIn("author@example.com", str(out))
        return out[-1]

    def test_unavailable_guard_cannot_verify_identity(self):
        for code, stderr, reason in [
            (127, "", "start"), (124, "", "timed out"), (2, "", "execution"),
            (1, "Blocked: gitleaks not installed.", "gitleaks"),
            (1, "Blocked: other failure", "unrelated"),
            (0, "", "evidence"), (1, "guard: ok (staged)", "evidence"),
            (0, "guard: ok (staged)\nBlocked: commit identity not on the allowlist", "evidence"),
            (1, "Blocked: commit identity not on the allowlist", "rejected"),
        ]:
            with self.subTest(code=code, stderr=stderr):
                row = self.verify(code, stderr)
                self.assertEqual(row["status"], "fail")
                self.assertIn(reason, row["detail"])
                self.assertTrue(row["fix"])
        self.assertIn("missing", self.verify(0, "", ident="")["detail"])
        self.assertIn("script", self.verify(0, "", script="/missing/guard.sh")["detail"])

    def test_verified_author(self):
        row = self.verify(0, "guard: ok (staged)\n")
        self.assertEqual(row["status"], "pass")
        self.assertIn("author", row["detail"])


class ApprovalTests(unittest.TestCase):
    def test_all_indexes_count_even_for_identical_commands(self):
        repo, main = Path("/tree"), Path("/main")
        hooks = [dict(event="Stop", file=".codex/" + file, command="true", timeout=1,
                      matcher=None, hash="expected", suffix="stop:" + suffix)
                 for file, suffix in [("config.toml", "0:0"), ("config.toml", "0:1"),
                                      ("config.toml", "1:0"), ("hooks.json", "0:0")]]
        config = {"projects": {str(main): {"trust_level": "trusted"}}}
        with (patch.object(trust, "main_checkout", return_value=main),
              patch.object(Path, "is_file", return_value=True),
              patch.object(trust, "definition_problems", return_value=[]),
              patch.object(trust, "project_hooks", return_value=hooks),
              patch.object(trust, "hook_entries", return_value=[]),
              patch.object(trust, "hooks_off", return_value=""),
              patch.object(trust, "user_config", return_value=config)):
            for index, state, reason in [(0, {}, "never approved"), (1, {}, "never approved"),
                                         (2, {"trusted_hash": "old"}, "changed"),
                                         (0, {"enabled": False, "trusted_hash": "expected"}, "switched off")]:
                states = {trust.hook_key(repo, h): {"trusted_hash": "expected"} for h in hooks}
                states[trust.hook_key(repo, hooks[index])] = state
                config["hooks"] = {"state": states}
                out = check.Results()
                check.check_codex(out, repo, repo, [], None)
                row = next(r for r in out if r["name"] == "Codex hook approval")
                self.assertEqual(row["status"], "fail")
                self.assertIn("1 of 4", row["detail"])
                self.assertIn(hooks[index]["suffix"], row["detail"])
                self.assertIn(reason, row["detail"])
