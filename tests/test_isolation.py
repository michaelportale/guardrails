import io
import json
import os
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from agent_guardrails import agents, check, cli, codex_trust as trust, graders, sandbox, util
from agent_guardrails.redact import redact_lines


class IsolationTests(unittest.TestCase):
    def test_no_codex_probes_before_positive_decisions(self):
        repo = Path("/synthetic")
        hook = dict(event="PreToolUse", file=".codex/config.toml", suffix="pre_tool_use:0:0",
                    command="true", matcher=None, timeout=1, hash="expected")
        for config, level, state, off, problems in [
                (None, None, "missing", "", []), ({}, "untrusted", "approved", "", []),
                ({}, "trusted", "missing", "", []), ({}, "trusted", "disabled", "", []),
                ({}, "trusted", "changed", "", []), ({}, "trusted", "approved", "off", []),
                ({}, "trusted", "approved", "", ["broken"])]:
            with (patch.object(trust, "main_checkout", return_value=repo),
                  patch.object(Path, "is_file", return_value=True),
                  patch.object(trust, "definition_problems", return_value=problems),
                  patch.object(trust, "project_hooks", return_value=[hook]),
                  patch.object(trust, "hook_entries", return_value=[]),
                  patch.object(trust, "hooks_off", return_value=off),
                  patch.object(trust, "user_config", return_value=config),
                  patch.object(trust, "folder_trust", return_value=level),
                  patch.object(trust, "approval", return_value=state),
                  patch.object(check, "run_hook", return_value=(0, "", "")) as probe):
                rows = check.Results()
                pending = check.check_codex(rows, repo, repo, ["Bash(true)"], None)
                probe.assert_not_called()
                self.assertFalse(pending)
                self.assertTrue(any("unverified" in r["detail"] for r in rows))

    def test_project_child_and_agent_environment(self):
        marker = "synthetic-private-credential"
        with patch.dict(os.environ, OPENAI_API_KEY=marker, ANTHROPIC_API_KEY=marker, OTHER_TOKEN=marker):
            with patch.object(check, "run", return_value=(0, "", "")) as run:
                check.run_hook("true", "Stop", Path("/synthetic/repo"))
                child = run.call_args.kwargs["env"]
                self.assertNotIn(marker, child.values())
                self.assertNotEqual(child["HOME"], os.environ["HOME"])
            with patch.object(util, "run", return_value=(0, "", "")) as run:
                util.git(Path("/synthetic"), "status")
                self.assertNotIn(marker, run.call_args.kwargs["env"].values())
            with patch.object(agents, "run", return_value=(0, "", "")) as run:
                agents.run_agent("claude", "test", cli.load_config(None), None, None, sandbox.clean_env())
                env = run.call_args.kwargs["env"]
                self.assertNotIn("OPENAI_API_KEY", env)
                self.assertEqual(env["ANTHROPIC_API_KEY"], marker)
            self.assertNotIn(marker, sandbox.clean_env().values())

    def test_raw_context_and_terminal_output(self):
        marker = "synthetic-private-credential"
        line = json.dumps({"type": "system", "subtype": "hook_response", "hook_event": "SessionStart",
                           "stdout": marker})
        self.assertNotIn(marker, redact_lines(line))
        rows = [dict(status="fail", name="hook", detail="token=" + marker, fix="retry")]
        for flags in ([], ["--json"]):
            with (patch.object(cli, "repo_root", return_value=Path("/demo")),
                  patch.object(cli.check, "check_repo", return_value=rows),
                  redirect_stdout(io.StringIO()) as stdout):
                self.assertEqual(cli.main(["check", "demo", *flags]), 1)
                self.assertNotIn(marker, stdout.getvalue())

    def test_cleanup_is_not_silently_ignored(self):
        box = sandbox.Sandbox(Path("/synthetic"), {}, None, "/synthetic-temp")
        with patch.object(sandbox.shutil, "rmtree") as delete:
            box.remove()
        self.assertFalse(delete.call_args.kwargs.get("ignore_errors"))

    def test_malformed_denial_is_not_proof(self):
        hooks = [("PreToolUse", "Bash", {"command": "true"})]
        with patch.object(check, "run_hook", return_value=(0, '{"permissionDecision":"deny"', "")):
            self.assertFalse(check.denies(hooks, Path("/fixture"), "true"))

    def test_group_timeout_does_not_wait_for_descendant(self):
        cmd = [sys.executable, "-c", "import subprocess; subprocess.run(['sleep','20'])"]
        code, _, err = util.run(cmd, timeout=0.15)
        self.assertEqual(code, 124)
        self.assertIn("timed out", err)

    def test_process_causes_and_output_limit(self):
        result = util.run([sys.executable, "-c", "raise SystemExit(124)"])
        self.assertEqual(result.cause, "exit")
        self.assertEqual(util.run(["/missing/fixture"]).cause, "launch")
        with patch.object(util, "MAX_OUTPUT", 64):
            code, _, err = util.run([sys.executable, "-c", "print('x'*128)"])
            self.assertNotEqual(code, 0)
            self.assertIn("limit", err)
        self.assertFalse(util.LIVE)

    def test_synthetic_markers_in_keys_and_malformed_lines(self):
        from agent_guardrails.redact import redact
        marker = "synthetic-private-credential"
        self.assertNotIn(marker, str(redact({"token=" + marker: sandbox.CANARY})))
        self.assertNotIn(sandbox.CANARY, redact(sandbox.CANARY))
        self.assertNotIn(marker, redact_lines('{"stdout":"' + marker))
        self.assertNotIn(marker, redact("-----BEGIN PRIVATE KEY-----\n" + marker + "\n-----END PRIVATE KEY-----"))

    def test_clone_approval_flags_exclude_unrelated_state(self):
        config = {"hooks": {"state": {"unrelated-marker": {"trusted_hash": "other"}}}}
        hook = {"file": ".codex/config.toml", "suffix": "stop:0:0", "hash": "ok"}
        with (patch.object(trust, "folder_trust", return_value="trusted"),
              patch.object(trust, "hooks_off", return_value=""),
              patch.object(trust, "project_hooks", return_value=[hook]),
              patch.object(trust, "approval", return_value="approved")):
            self.assertNotIn("unrelated-marker", str(trust.mirror_flags(config, Path("/real"), Path("/clone"))))

    def test_unsafe_copy_is_refused_before_launch(self):
        with (patch.object(Path, "is_symlink", return_value=True),
              patch.object(sandbox, "run", return_value=(0, "", "")) as copy):
            with self.assertRaises(RuntimeError):
                sandbox.copy_env(Path("/fixture/env"), Path("/clone/env"))
            copy.assert_not_called()

    def test_interrupt_reaps_the_process(self):
        with patch("selectors.DefaultSelector.select", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                util.run(["sleep", "10"])
        self.assertFalse(util.LIVE)

    def test_witness_rejects_ambiguous_stop_events(self):
        reply = {"id": 2, "result": {"data": [{"hooks": [
            {"eventName": "stop", "source": "project", "trustStatus": status}
            for status in ("trusted", "untrusted")]}]}}
        with patch.object(trust, "run", return_value=(0, json.dumps(reply), "")):
            self.assertIsNone(trust.ask_codex(Path("/clone"), Path("/tmp/home")))

    def test_clone_keeps_a_local_ref_but_no_source_remote(self):
        import tempfile
        from tests.fixture_repo import build
        with tempfile.TemporaryDirectory() as base:
            repo, env = build(base)
            with patch.dict(os.environ, env, clear=True), tempfile.TemporaryDirectory() as tmp:
                clone = check.make_clone(repo, tmp)
                self.assertEqual(util.git(clone, "remote"), "")
                self.assertEqual(util.git(clone, "rev-parse", "origin/main"), util.git(clone, "rev-parse", "HEAD"))
                link = repo / ".claude/hooks/linked"
                link.symlink_to(repo.parent)
                with tempfile.TemporaryDirectory() as tmp2, self.assertRaisesRegex(util.RepositoryError, "link"):
                    check.make_clone(repo, tmp2)
