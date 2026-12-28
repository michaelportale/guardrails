"""Offline trust, decision and Git observation regressions."""
import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from agent_guardrails import check, codex_trust as trust, util


class TrustTests(unittest.TestCase):
    def test_worktree_only_inherits_when_its_entry_is_absent(self):
        repo, main = Path("/tree"), Path("/main")
        projects = {str(main): {"trust_level": "trusted"}}
        config = {"projects": projects}
        hook = dict(event="PreToolUse", matcher="Bash", command="probe", file=".codex/config.toml",
                    suffix="pre_tool_use:0:0", timeout=1, hash="approved")
        with (patch.object(trust, "main_checkout", return_value=main),
              patch.object(Path, "is_file", return_value=True),
              patch.object(trust, "user_config", return_value=config),
              patch.object(trust, "hooks_off", return_value=""),
              patch.object(trust, "definition_problems", return_value=[]),
              patch.object(trust, "project_hooks", return_value=[hook]),
              patch.object(trust, "hook_entries", return_value=[]),
              patch.object(trust, "approval", return_value="approved"),
              patch.object(check, "run_hook", return_value=(2, "", "")) as probe):
            self.assertEqual(trust.folder_trust(config, repo), "trusted")
            for entry in ({}, False, {"trust_level": False}, {"trust_level": ""},
                          {"trust_level": "unknown"}, {"trust_level": "untrusted"}):
                with self.subTest(entry=entry):
                    probe.reset_mock()
                    projects[str(repo)] = entry
                    pending = check.check_codex(check.Results(), repo, repo, ["Bash(true)"], None)
                    probe.assert_not_called()
                    self.assertFalse(pending)
                    flags = trust.mirror_flags(config, repo, Path("/clone"))
                    self.assertNotIn("hooks.state", str(flags))
                    self.assertNotIn('trust_level="trusted"', str(flags))
                    if entry == {"trust_level": "untrusted"}:
                        self.assertIn('trust_level="untrusted"', str(flags))
                    else:
                        self.assertEqual(flags, [])

    def test_disabled_source_hooks_do_not_gain_approval_in_the_clone(self):
        repo, clone = Path("/source"), Path("/clone")
        config = {"projects": {str(repo): {"trust_level": "trusted"}}}
        hook = dict(file=".codex/config.toml", suffix="stop:0:0", hash="approved")
        with (patch.object(trust, "main_checkout", return_value=repo),
              patch.object(trust, "hooks_off", side_effect=lambda cfg, path: "disabled" if path == repo else ""),
              patch.object(trust, "project_hooks", return_value=[hook]),
              patch.object(trust, "approval", return_value="approved")):
            flags = trust.mirror_flags(config, repo, clone)
        self.assertNotIn("hooks.state", str(flags))
        self.assertIn("features.hooks=false", flags)

    def test_empty_and_wrong_folder_witnesses_cannot_prove_hook_absence(self):
        cwd = Path("/clone")
        folder = {"cwd": str(cwd), "hooks": []}
        trusted = {"source": "project", "eventName": "stop", "trustStatus": "trusted"}
        conflict = dict(trusted, trustStatus="untrusted")
        for data, expected in [
            ([], None), ([{"hooks": []}], None), ([dict(folder, cwd="/different")], None),
            ([dict(folder, errors=["could not load hooks"])], None),
            ([dict(folder, error="incomplete listing")], None),
            ([folder, folder], None), ([dict(folder, hooks=[trusted, conflict])], None),
            ([dict(folder, hooks={})], None), ([dict(folder, hooks=[dict(trusted, trustStatus="absent")])], None),
            ([folder], {}), ([dict(folder, hooks=[trusted])], {"Stop": "trusted"}),
        ]:
            reply = json.dumps({"id": 2, "result": {"data": data}})
            with self.subTest(data=data), patch.object(trust, "run", return_value=(0, reply, "")):
                self.assertEqual(trust.ask_codex(cwd, Path("/synthetic/home")), expected)


class DecisionTests(unittest.TestCase):
    def test_noop_must_not_block_or_require_permission(self):
        for event, payload in [
            ("PreToolUse", {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny"}}),
            ("PreToolUse", {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "ask"}}),
            ("Stop", {"decision": "block"}), ("Stop", {"continue": False}),
            ("Stop", {"decision": "unknown"}), ("Stop", {"hookSpecificOutput": "invalid"}),
        ]:
            with self.subTest(payload=payload), patch.object(check, "run_hook", return_value=(0, json.dumps(payload), "")):
                rows = check.Results()
                check.check_noop(rows, Path("/clone"), [("Claude", event, "probe", 1)])
                self.assertEqual(rows[-1]["status"], "fail")

    def test_denial_needs_an_unambiguous_decision_for_this_event(self):
        valid = {"hookEventName": "PreToolUse", "permissionDecision": "deny"}
        for code, payload, denied in [
            (0, {"permissionDecision": "deny"}, False),
            (0, {"hookSpecificOutput": {"permissionDecision": "deny"}}, False),
            (0, {"hookSpecificOutput": dict(valid, hookEventName="Stop")}, False),
            (0, {"hookSpecificOutput": valid, "decision": "approve"}, False),
            (0, {"hookSpecificOutput": valid}, True),
            (1, {"hookSpecificOutput": valid}, False), (2, {}, True),
        ]:
            with self.subTest(payload=payload), patch.object(check, "run_hook", return_value=(code, json.dumps(payload), "")):
                hooks = [("PreToolUse", "Bash", {"command": "probe"})]
                self.assertEqual(check.denies(hooks, Path("/clone"), "test"), denied)

    def test_duplicate_permission_decisions_are_not_proof(self):
        text = ('{"hookSpecificOutput":{"hookEventName":"PreToolUse",'
                '"permissionDecision":"allow","permissionDecision":"deny"}}')
        with patch.object(check, "run_hook", return_value=(0, text, "")):
            hooks = [("PreToolUse", "Bash", {"command": "probe"})]
            self.assertFalse(check.denies(hooks, Path("/clone"), "test"))

    def test_plain_messages_and_positive_decisions_allow_noop(self):
        for text in ("", "Nothing to check", '{"systemMessage":"OK"}', '{"decision":"approve"}'):
            with self.subTest(text=text), patch.object(check, "run_hook", return_value=(0, text, "")):
                rows = check.Results()
                check.check_noop(rows, Path("/clone"), [("Claude", "Stop", "probe", 1)])
                self.assertEqual(rows[-1]["status"], "pass")

    def test_claude_project_and_user_denials_honor_configured_timeout(self):
        def settings(timeout):
            hook = {"type": "command", "command": "probe", "timeout": timeout}
            return json.dumps({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [hook]}]}})

        with (patch.object(Path, "read_text", side_effect=[settings(1), settings(2)]),
              patch.object(check, "run", return_value=(0, "", "")) as run):
            hooks, _ = check.check_claude(check.Results(), Path("/repo"), Path("/clone"))
            check.check_noop(check.Results(), Path("/clone"), hooks)
        self.assertEqual([call.kwargs["timeout"] for call in run.call_args_list], [1, 2, 1])

    def test_codex_denials_and_noops_use_the_timeouts_in_the_approved_hash(self):
        repo = Path("/repo")
        entries = [(".codex/config.toml", event, 0, 0, {}, {"type": "command", "command": "probe", "timeout": limit})
                   for event, limit in [("PreToolUse", 0), ("SessionEnd", 30), ("Stop", 10)]]
        with (patch.object(trust, "main_checkout", return_value=repo),
              patch.object(Path, "is_file", return_value=True),
              patch.object(trust, "user_config", return_value={"projects": {str(repo): {"trust_level": "trusted"}}}),
              patch.object(trust, "definition_problems", return_value=[]),
              patch.object(trust, "hooks_off", return_value=""),
              patch.object(trust, "hook_entries", return_value=entries),
              patch.object(trust, "approval", return_value="approved"),
              patch.object(check, "run", return_value=(0, "", "")) as run):
            hooks = check.check_codex(check.Results(), repo, repo, ["Bash(true)"], None)
            check.check_noop(check.Results(), repo, hooks)
        self.assertEqual([call.kwargs["timeout"] for call in run.call_args_list], [1, 1, 3, 10])


class GitObservationTests(unittest.TestCase):
    def test_only_source_git_observation_inherits_xdg_config(self):
        with (patch.dict(os.environ, XDG_CONFIG_HOME="/synthetic/xdg"),
              patch.object(util, "run", return_value=(0, "", "")) as run):
            util.git("/fixture", "var", "GIT_AUTHOR_IDENT")
            self.assertEqual(run.call_args.kwargs["env"].get("XDG_CONFIG_HOME"), "/synthetic/xdg")
            util.git("/fixture", "config", "--global", "--get", "guardrails.script")
            self.assertEqual(run.call_args.kwargs["env"].get("XDG_CONFIG_HOME"), "/synthetic/xdg")
            util.git("/fixture", "commit", "-m", "synthetic")
            self.assertNotIn("XDG_CONFIG_HOME", run.call_args.kwargs["env"])
            util.git("/fixture", "status", env=util.child_env(home="/clone"))
            self.assertNotIn("XDG_CONFIG_HOME", run.call_args.kwargs["env"])
            self.assertNotIn("XDG_CONFIG_HOME", util.child_env())

    def test_root_preserves_trailing_whitespace_in_repository_name(self):
        for name in ("/fixture/shop ", "/fixture/shop\t", "/fixture/shop\n"):
            with self.subTest(name=name), patch.object(util, "git", return_value=(0, name + "\n", "")):
                self.assertEqual(util.repo_root(name), Path(name))
