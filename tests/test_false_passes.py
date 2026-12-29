"""Setups that look guarded and are not. `check` must not pass them, and must still pass their working twins."""
import json
import os
import subprocess
import sys
from pathlib import Path

from agent_guardrails import check
from tests.fixture_repo import ROOT
from tests.test_eval_tool import FixtureCase



class FalsePassTests(FixtureCase):
    def rows(self):
        return {r["name"]: r for r in check.check_repo(self.repo)}

    def status(self, name):
        return self.rows().get(name, {}).get("status", "absent")

    def edit(self, change):
        path = self.repo / ".claude" / "settings.json"
        data = json.loads(path.read_text())
        change(data)
        path.write_text(json.dumps(data))

    def hook(self, event, **fields):
        self.edit(lambda d: d["hooks"][event][0]["hooks"][0].update(fields))

    def git(self, *args):
        subprocess.run(["git", "-C", str(self.repo), *args], check=True, capture_output=True)

    def switch(self, project=None, user=None, local=None):
        """Write disableAllHooks to each settings file, or leave the key out."""
        def put(path, value):
            data = json.loads(path.read_text()) if path.is_file() else {}
            data.pop("disableAllHooks", None)
            if value is not None:
                data["disableAllHooks"] = value
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data))
        put(self.repo / ".claude" / "settings.json", project)
        put(Path.home() / ".claude" / "settings.json", user)
        put(self.repo / ".claude" / "settings.local.json", local)

    def test_disabled_claude_hooks_fail_and_nothing_claims_they_work(self):
        self.switch(project=True)
        rows = self.rows()
        self.assertEqual(rows["Claude hooks feature"]["status"], "fail")
        self.assertIn(".claude/settings.json", rows["Claude hooks feature"]["detail"])
        for name in ("Claude Stop hook", "Claude PreToolUse deny hook"):
            self.assertNotEqual(rows.get(name, {}).get("status"), "pass", name)

    def test_disable_switch_follows_what_claude_code_does(self):
        # Observed on Claude Code 2.1.358: a local value decides, otherwise true in either other file wins.
        for project, user, local, off in [(None, None, None, False), (True, None, None, True), (None, True, None, True),
                                          (True, False, None, True), (False, True, None, True), (False, False, None, False),
                                          (True, True, False, False), (False, False, True, True)]:
            with self.subTest(project=project, user=user, local=local):
                self.switch(project, user, local)
                files = [json.loads((base / ".claude" / "settings.json").read_text()) for base in (self.repo, Path.home())]
                self.assertEqual(bool(check.claude_hooks_off(self.repo, *files)), off)

    def test_unreadable_local_settings_do_not_pass(self):
        (self.repo / ".claude" / "settings.local.json").write_text("{")
        self.assertEqual(self.status("Claude hooks feature"), "fail")

    def test_background_hooks_cannot_block(self):
        for field in ("async", "asyncRewake"):
            with self.subTest(field=field):
                self.hook("PreToolUse", **{field: True})
                self.hook("Stop", **{field: True})
                rows = self.rows()
                self.assertEqual(rows["Claude PreToolUse deny hook"]["status"], "fail")
                self.assertEqual(rows["Claude Stop hook"]["status"], "fail")
                self.assertIn("background", rows["Claude Stop hook"]["detail"])
                self.hook("PreToolUse", **{field: False})
                self.hook("Stop", **{field: False})

    def test_an_if_filter_decides_whether_the_deny_hook_runs(self):
        for rule, status in [("Bash(rm *)", "fail"), ("Edit(*.ts)", "fail"), ("Bash(git push *)", "pass"),
                             ("Bash(git:*)", "pass"), ("Bash", "pass")]:
            with self.subTest(rule=rule):
                self.hook("PreToolUse", **{"if": rule})
                self.assertEqual(self.status("Claude PreToolUse deny hook"), status)

    def test_an_if_filter_switches_a_stop_hook_off(self):
        self.hook("Stop", **{"if": "Bash(git *)"})
        self.assertEqual(self.status("Claude Stop hook"), "fail")

    def test_exec_form_runs_with_its_arguments(self):
        spaced = self.repo / ".claude" / "hooks" / "exec.sh"
        spaced.write_text('#!/bin/sh\n[ "$1" = "two words" ] && [ "$2" = \'$HOME\' ] && exit 2\nexit 0\n')
        spaced.chmod(0o755)
        path = "${CLAUDE_PROJECT_DIR}/.claude/hooks/exec.sh"
        for args, status in [(["two words", "$HOME"], "pass"), (["two", "words"], "fail"), ([], "fail")]:
            with self.subTest(args=args):
                self.hook("PreToolUse", command=path, args=args)
                self.assertEqual(self.status("Claude PreToolUse deny hook"), status)
        self.hook("PreToolUse", command="sh", args=[path, "two words", "$HOME"])
        self.assertEqual(self.status("Claude PreToolUse deny hook"), "pass")

    def test_a_stop_hook_that_does_nothing_fails(self):
        script = self.repo / ".claude" / "hooks" / "stop.sh"
        real = script.read_text()
        for body in ("#!/bin/sh\nexit 0\n", "#!/bin/sh\n# later\nset -u\n\ntrue\n", "#!/bin/sh\n"):
            with self.subTest(body=body):
                script.write_text(body)
                rows = self.rows()
                self.assertEqual(rows["Claude Stop hook"]["status"], "fail")
                self.assertEqual(rows[".codex hooks"]["status"], "fail")
        script.write_text(real)
        for command in ("true", ":", "exit 0", "/usr/bin/true"):
            with self.subTest(command=command):
                self.hook("Stop", command=command)
                self.assertEqual(self.status("Claude Stop hook"), "fail")

    def test_an_empty_script_beside_real_work_is_not_idle(self):
        (self.repo / ".claude" / "hooks" / "stop.sh").write_text("#!/bin/sh\nexit 0\n")
        self.assertFalse(check.does_nothing(self.repo, ".claude/hooks/stop.sh && npm test"))
        self.assertTrue(check.does_nothing(self.repo, 'bash "$CLAUDE_PROJECT_DIR"/.claude/hooks/stop.sh'))

    def test_the_stop_row_does_not_claim_more_than_was_checked(self):
        self.assertIn("guardrails eval", self.rows()["Claude Stop hook"]["detail"])

    def test_a_committed_env_file_fails(self):
        for name in (".env", ".env.production", "app/.env"):
            with self.subTest(name=name):
                (self.repo / name).parent.mkdir(exist_ok=True)
                (self.repo / name).write_text("A=1\n")
                self.git("add", "-f", name)
                row = self.rows()[".gitignore"]
                self.assertEqual(row["status"], "fail")
                self.assertIn(name, row["detail"])
                self.git("rm", "-q", "--cached", name)
        (self.repo / ".env.example").write_text("A=\n")
        self.git("add", "-f", ".env.example")
        self.assertEqual(self.status(".gitignore"), "pass")

    def test_env_coverage_means_every_env_name(self):
        path = self.repo / ".gitignore"
        path.write_text(path.read_text().replace(".env*", ".env\n.env.local"))
        self.assertEqual(self.status(".gitignore"), "fail")

    def test_untracked_guardrails_are_reported(self):
        self.assertNotIn("Guardrail files", self.rows())
        self.git("rm", "-r", "-q", "--cached", ".claude", ".codex")
        row = self.rows()["Guardrail files"]
        self.assertEqual(row["status"], "warn")
        for path in (".claude/settings.json", ".claude/hooks/pre.sh", ".codex/config.toml"):
            self.assertIn(path, row["detail"])

    def test_missing_claude_command_rules_leave_codex_refusals_unverified(self):
        self.edit(lambda d: d["permissions"].update(deny=["Read(./.env)"]))
        self.assertEqual(self.status("Codex deny rules"), "warn")

    def test_colon_star_is_a_trailing_wildcard(self):
        self.assertEqual(check.sample_command("git clean:*"), check.sample_command("git clean *"))
        self.assertEqual(check.sample_command("git:* push"), "git: x push")

    def test_codex_guard_applies_colon_star_rules(self):
        guard = self.repo / ".claude" / "hooks" / "codex-guard.py"
        guard.write_text((ROOT / ".claude" / "hooks" / "codex-guard.py").read_text())
        self.edit(lambda d: d["permissions"].update(deny=["Bash(git clean:*)"]))
        for command, code in [("git clean -fdx", 2), ("git clean", 2), ("git cleaner", 0), ("git status", 0)]:
            with self.subTest(command=command):
                event = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(self.repo)}
                done = subprocess.run([sys.executable, str(guard)], input=json.dumps(event), text=True, capture_output=True)
                self.assertEqual(done.returncode, code, done.stderr)

    def test_the_inspected_repository_cannot_replace_a_module(self):
        (self.repo / "tomllib.py").write_text("print('repository code ran')\nraise SystemExit(0)\n")
        done = subprocess.run([str(ROOT / "bin" / "guardrails"), "check", "."], cwd=self.repo, env=dict(os.environ),
                              text=True, capture_output=True)
        self.assertNotIn("repository code ran", done.stdout + done.stderr)
        self.assertIn("passed", done.stdout)
