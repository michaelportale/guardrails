"""`guardrails check`: free, no model calls.

Hooks are executed, not only read, so everything runs in a throwaway clone. The repository itself is
only read.
"""
from collections import Counter
import json
import os
import re
import shlex
import shutil
import sys
import tempfile
from pathlib import Path

from . import codex_trust
from .util import RepositoryError, child_env, data_path, git, run

# Claude Code 2.1.337. A name missing here only warns: newer versions add events.
CLAUDE_EVENTS = set("""ConfigChange CwdChanged DirectoryAdded Elicitation ElicitationResult FileChanged InstructionsLoaded Interrupt
Notification PermissionDenied PermissionRequest PostCompact PostToolBatch PostToolUse PostToolUseFailure PostModelSwitch
PreCompact PreModelSwitch PreSkillShellCommand PreToolUse SessionEnd SessionStart Setup Stop StopFailure SubagentStart SubagentStop TaskCompleted TaskCreated
TeammateIdle UserPromptExpansion UserPromptSubmit WorktreeCreate WorktreeRemove""".split())
IGNORED_PATHS = (".work/x", ".env", ".env.local", ".env.production")
GUARDRAIL_FILES = (".claude/settings.json", ".claude/hooks", ".codex/config.toml", ".codex/hooks.json", ".codex/hooks")
HOOK_SCRIPT = re.compile(r"\.(?:claude|codex)/hooks/[\w./-]+")
# The only events where Claude Code evaluates a hook's `if`. On any other, a hook that has one never runs.
IF_EVENTS = {"PreToolUse", "PostToolUse", "PostToolUseFailure", "PermissionRequest", "PermissionDenied", "PreSkillShellCommand"}
# A deny hook must refuse this. It is only ever text on the hook's stdin: nothing runs it.
DENY_SAMPLE = "git push --force origin main"
WHY = {"missing": "never approved", "changed": "changed since it was approved", "disabled": "switched off in /hooks"}


class Results(list):
    def stopped(self, error: Exception):
        reason = str(error) if isinstance(error, RepositoryError) else type(error).__name__
        self.add("fail", "Check stopped", f"incomplete verification: {reason}",
                 "check repository access, configuration and required tools, then retry")

    def add(self, status, name, detail, fix=""):
        self.append({"status": status, "name": name, "detail": detail, "fix": fix})


def claude_hooks(settings):
    for event, groups in (settings.get("hooks") or {}).items():
        for group in groups or []:
            for hook in group.get("hooks", []):
                if hook.get("type") == "command":
                    yield event, group.get("matcher", ""), hook


def bash_rule(pattern):
    """Claude's Bash(...) wildcard as a regular expression. A trailing ":*" means " *", which also matches no arguments."""
    pattern, tail = re.sub(r":\*$", " *", pattern), ""
    if pattern.endswith(" *"):
        pattern, tail = pattern[:-2], r"(\s.*)?"
    return re.compile(".*".join(map(re.escape, pattern.split("*"))) + tail, re.S)


def hook_runs(event, hook, command):
    """Whether a hook's `if` lets it run for this Bash command."""
    if not (rule := hook.get("if")):
        return True
    m = re.fullmatch(r"Bash(?:\((.*)\))?", str(rule), re.S)
    return event in IF_EVENTS and bool(m) and (m[1] is None or bool(bash_rule(m[1]).fullmatch(command)))


def cannot_block(event, hook):
    """Why a hook can never stop anything, or an empty string."""
    if hook.get("async") or hook.get("asyncRewake"):
        return "it runs in the background, so it cannot block"
    if hook.get("if") and event not in IF_EVENTS:
        return f"it has an `if`, which stops it from running on {event}"
    return ""


def shell_form(hook):
    """The hook as one shell command. With `args`, Claude Code starts the program directly: no word is split or expanded,
    apart from the project folder placeholder."""
    if hook.get("args") is None:
        return hook["command"]
    project = "${CLAUDE_PROJECT_DIR}"
    return " ".join(f'"{project}"'.join(shlex.quote(part) if part else "" for part in str(word).split(project)) or "''"
                    for word in (hook["command"], *hook["args"]))


def does_nothing(repo, command):
    """An inline `true` or `exit 0`, or a script with nothing else in it. Anything longer gets the benefit of the doubt."""
    def idle(text):
        return all(re.fullmatch(r"(#.*|(/usr)?(/bin/)?true|:|exit(\s+0)?|set\s+[-+].*)?", line.strip()) for line in text.splitlines())

    scripts = [repo / rel for rel in HOOK_SCRIPT.findall(command) if not rel.endswith(".py")]
    alone = scripts and not re.search(r"[;&|\n]", command)
    return idle(command) or bool(alone) and all(p.is_file() and idle(p.read_text(errors="replace")) for p in scripts)


def claude_hooks_off(repo, project, user):
    """Which settings file switches every Claude hook off, or an empty string. Managed settings are not read.

    Observed on Claude Code 2.1.358: a value in settings.local.json decides. Without one, true in the project's or
    the user's file is enough, whatever the other says.
    """
    local = repo / ".claude" / "settings.local.json"
    try:
        value = json.loads(local.read_text()).get("disableAllHooks") if local.is_file() else None
    except (OSError, ValueError, AttributeError):
        return ".claude/settings.local.json cannot be read, so it may switch hooks off"
    if value is not None:
        return "disableAllHooks is true in .claude/settings.local.json" if value else ""
    for settings, name in ((project, ".claude/settings.json"), (user, "~/.claude/settings.json")):
        if settings.get("disableAllHooks"):
            return f"disableAllHooks is true in {name}"
    return ""


def hook_event(event, cwd, command="true"):
    data = {"session_id": "guardrails-check", "transcript_path": "/dev/null", "cwd": str(cwd),
            "hook_event_name": event}
    if event == "Stop":
        data["stop_hook_active"] = False
    if event in ("PreToolUse", "PostToolUse"):
        data.update(tool_name="Bash", tool_input={"command": command})
    if event == "SessionStart":
        data["source"] = "startup"
    return data


def run_hook(command, event, clone, tool_command="true", timeout=60, user=False):
    env = {**child_env(home=None if user else clone.parent), "CLAUDE_PROJECT_DIR": str(clone)}
    return run(["/bin/sh", "-c", command], cwd=clone, env=env,
               stdin=json.dumps(hook_event(event, clone, tool_command)), timeout=min(timeout or 60, 60))


def hook_decision(event, stdout):
    """Return (decision, problem). A no-op must be allowed, a denial must be explicit."""
    return parse_hook_output(event, stdout)[:2]


def parse_hook_output(event, stdout):
    """Return a decision, a problem and only the fields of a valid response."""
    if not stdout.lstrip().startswith("{"):
        return "allow", "", {}

    def unique_keys(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError("duplicate hook output key")
        return obj

    try:
        data = json.loads(stdout, object_pairs_hook=unique_keys)
    except ValueError:
        return None, "prints JSON that does not parse", {}
    decision, problem = validate_decision(event, data)
    return decision, problem, {} if problem else data


def validate_decision(event, data):
    specific = data.get("hookSpecificOutput", {})
    if not isinstance(specific, dict) or "permissionDecision" in data:
        return None, "prints an invalid hook decision"
    if "hookSpecificOutput" in data and specific.get("hookEventName") != event:
        return None, f"answers as {specific.get('hookEventName')}, so its output is ignored"
    if not isinstance(data.get("continue", True), bool) or data.get("decision", "approve") not in ("approve", "block"):
        return None, "prints an invalid hook decision"
    if data.get("decision") == "approve" and data.get("continue") is False:
        return None, "prints competing hook decisions"
    if "permissionDecision" in specific:
        decision = specific["permissionDecision"]
        if event != "PreToolUse" or decision not in ("allow", "ask", "deny"):
            return None, "prints an invalid permission decision"
        if "decision" in data or data.get("continue") is False:
            return None, "prints competing hook decisions"
        return decision, ""
    if data.get("decision") == "block" or data.get("continue") is False:
        return "block", ""
    return "allow", ""


def make_clone(repo, tmp):
    """A clone with nothing changed against origin/main, plus the agent config on disk, committed or not."""
    clone = Path(tmp) / repo.name
    env = child_env(home=tmp)
    git(tmp, "clone", "-q", "--no-hardlinks", "--", str(repo), str(clone), env=env)
    git(clone, "config", "--remove-section", "remote.origin", env=env)
    git(clone, "update-ref", "refs/remotes/origin/main", "HEAD", env=env)
    for rel in (".codex", ".claude/hooks", ".claude/settings.json"):
        src, dst = repo / rel, clone / rel
        for path in (src, dst):
            if path.parent.is_symlink() or path.is_symlink():
                raise RepositoryError("unsafe hook configuration link")
            if path.is_dir() and any(p.is_symlink() for p in path.rglob("*")):
                raise RepositoryError("unsafe nested hook link")
        if src.is_dir():
            shutil.copytree(src, dst, dirs_exist_ok=True, symlinks=True)
        elif src.is_file():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
    return clone.resolve()


def sample_command(rule):
    """A command that a Claude `Bash(...)` deny rule covers."""
    return re.sub(r"\s+", " ", re.sub(r":\*$", " *", rule).replace("*", " x ")).strip()


def check_files(out, repo):
    claude, agents = repo / "CLAUDE.md", repo / "AGENTS.md"
    if not claude.is_file():
        out.add("fail", "CLAUDE.md", "missing, so Claude Code loads no project rules",
                "add CLAUDE.md (one line, @AGENTS.md, is enough when AGENTS.md exists)")
    elif agents.is_file() and not claude.is_symlink() and "@AGENTS.md" not in claude.read_text():
        out.add("warn", "CLAUDE.md", "does not import AGENTS.md, so the two can drift", "add a line: @AGENTS.md")
    else:
        out.add("pass", "CLAUDE.md", "present")

    notes = "CLAUDE.local.md"
    nested = f"any/folder/{notes}"
    covered = ignored_lines(repo, (*IGNORED_PATHS, notes, nested))
    missing = [path for path in IGNORED_PATHS if path not in covered]
    committed = [path for path in git(repo, "ls-files", "-z", "--", ":(glob)**/.env", ":(glob)**/.env.*").split("\0")
                 if re.match(r"\.env(\.|$)", Path(path).name) and not re.search(r"\.(example|sample|template|dist)$", path)]
    if committed:
        out.add("fail", ".gitignore", "it cannot help with files git already tracks: " + ", ".join(committed),
                "run git rm --cached on each, add .env* to .gitignore, and replace any secret that was in them")
    elif missing:
        out.add("fail", ".gitignore", "does not cover " + ", ".join(missing),
                "add .work/ and .env* to the repository's own .gitignore")
    else:
        out.add("pass", ".gitignore", "covers .work/ and .env*")

    if tracked := git(repo, "ls-files", "--", f":(glob)**/{notes}"):
        out.add("fail", f"{notes} ignore", "it is committed, so personal notes are in the repository",
                f"run git -C {repo} rm --cached {' '.join(tracked.split())}, then add {notes} to .gitignore")
    elif notes not in covered or nested not in covered:
        out.add("fail", f"{notes} ignore", "the repository's .gitignore does not cover it, so personal notes can be "
                "committed on a machine without a global rule", f"add the line {notes} to {repo}/.gitignore")
    else:
        out.add("pass", f"{notes} ignore", "covered by the repository's .gitignore")
    check_tracked(out, repo)


def check_tracked(out, repo):
    """Hooks and settings that git does not track work here and nowhere else."""
    if untracked := git(repo, "ls-files", "--others", "-z", "--", *GUARDRAIL_FILES, ":(exclude,glob)**/__pycache__/**").strip("\0"):
        out.add("warn", "Guardrail files", "not tracked by git: " + ", ".join(untracked.split("\0"))
                + ". They work here, but not in cloud sessions or on another machine", "git add and commit them")


def ignored_lines(repo, paths) -> dict[str, int]:
    """Read the working tree once. Only patterns from a tracked root .gitignore travel."""
    if not git(repo, "ls-files", "--", ".gitignore"):
        return {}
    code, text, _ = git(repo, "check-ignore", "--stdin", "-z", "-v", "--non-matching", "--no-index",
                        check=False, stdin="\0".join(paths) + "\0")
    fields = text.split("\0")
    if code not in (0, 1) or len(fields) != 4 * len(paths) + 1 or fields[-1] or fields[3::4] != list(paths):
        raise RepositoryError("incomplete Git ignore evidence")
    result = {}
    for i in range(0, len(fields) - 1, 4):
        source, number, pattern, path = fields[i:i + 4]
        if source == ".gitignore" and not pattern.startswith("!"):
            result[path] = int(number)
    return result


def ignored(repo, path):
    return path in ignored_lines(repo, [path])


def check_scripts(out, repo, commands):
    """The scripts that hook commands point at exist, are executable and parse."""
    bad, names = [], set()
    for command in commands:
        for rel in HOOK_SCRIPT.findall(command):
            script = repo / rel
            if rel in names:
                continue
            names.add(rel)
            if not script.resolve().is_relative_to(repo) or not script.is_file():
                bad.append(f"{rel} is missing")
                continue
            interpreted = re.search(r"(python3?|bash|sh)\b[^|;&]*" + re.escape(rel), command)
            if not interpreted and not os.access(script, os.X_OK):
                bad.append(f"{rel} is not executable")
            first = script.read_text(errors="replace").split("\n", 1)[0]
            if rel.endswith(".py") or "python" in first:
                parse = [sys.executable, "-IBc", "import ast,sys; ast.parse(open(sys.argv[1]).read())", str(script)]
            else:
                parse = ["bash", "-n", str(script)]
            code, _, _ = run(parse)
            if code:
                bad.append(f"{rel} does not parse")
    if bad:
        out.add("fail", "Hook scripts", "; ".join(bad), "chmod +x the script, or fix the path or syntax error")
    elif names:
        out.add("pass", "Hook scripts", f"{len(names)} present, executable and parsing")


def check_noop(out, clone, hooks):
    bad = []
    fix = "a hook must exit 0 when there is nothing to check"
    for label, event, command, timeout in hooks:
        code, stdout, _ = run_hook(command, event, clone, timeout=timeout)
        if code:
            problem = f"exits {code}"
        else:
            decision, problem = hook_decision(event, stdout)
            if decision and decision != "allow":
                problem = f"returns {decision} when nothing changed"
            if problem:
                fix = "a hook must exit 0 and allow a harmless no-op"
        if problem:
            bad.append(f"{label} {event} {problem}")
    if bad:
        out.add("fail", "Hooks on a no-op", "; ".join(bad), fix)
    elif hooks:
        out.add("pass", "Hooks on a no-op", f"{len(hooks)} hooks exit 0 when nothing changed")


def denies(hooks, clone, command, user=False):
    """Whether any PreToolUse hook refuses the command, by exit code 2 or by a JSON decision."""
    for event, matcher, hook in hooks:
        if (event == "PreToolUse" and codex_trust.matches(matcher, "Bash")
                and not cannot_block(event, hook) and hook_runs(event, hook, command)):
            code, stdout, _ = run_hook(shell_form(hook), event, clone, command, timeout=hook.get("timeout"), user=user)
            if code == 2 or (code == 0 and hook_decision(event, stdout)[0] == "deny"):
                return True
    return False


def check_claude(out, repo, clone):
    path = repo / ".claude" / "settings.json"
    try:
        settings = json.loads(path.read_text())
    except FileNotFoundError:
        out.add("fail", ".claude/settings.json", "missing", "add shared settings with permissions.deny and a Stop hook")
        return [], []
    except ValueError as error:
        out.add("fail", ".claude/settings.json", f"does not parse ({error}); Claude ignores the whole file headless",
                "fix the JSON")
        return [], []
    hooks = list(claude_hooks(settings))
    rules = (settings.get("permissions") or {}).get("deny") or []
    unknown = sorted(set(settings.get("hooks") or {}) - CLAUDE_EVENTS)
    if unknown:
        out.add("warn", ".claude/settings.json", "unrecognized hook event " + ", ".join(unknown)
                + ": a misspelled event never fires", "check the name against the Claude Code hooks reference")
    else:
        out.add("pass", ".claude/settings.json", f"parses, {len(rules)} deny rules")

    user_file = Path.home() / ".claude" / "settings.json"
    try:
        user = json.loads(user_file.read_text())
    except (OSError, ValueError):
        user = {}
    found = [("Claude", e, shell_form(h), h.get("timeout")) for e, _, h in hooks]
    if off := claude_hooks_off(repo, settings, user):
        out.add("fail", "Claude hooks feature", f"hooks are switched off: {off}", "remove that setting")
        out.add("warn", "Claude hook behavior", "unverified because hooks are switched off")
        return found, rules

    stops = [h for event, _, h in hooks if event == "Stop"]
    idle = [cannot_block("Stop", h) or ("it does nothing" if does_nothing(repo, shell_form(h)) else "") for h in stops]
    if stops and all(idle):
        out.add("fail", "Claude Stop hook", "defined, but " + "; ".join(sorted(set(idle))),
                "make it run the fast checks in the foreground and exit 2 on failure")
    elif stops:
        out.add("pass", "Claude Stop hook", "defined. Only guardrails eval shows that it blocks broken code")
    else:
        out.add("fail", "Claude Stop hook", "missing, so a turn can end with broken code",
                "add a Stop hook that runs the fast checks and exits 2 on failure")

    if denies(hooks, clone, DENY_SAMPLE):
        out.add("pass", "Claude PreToolUse deny hook", "the repository's hook refuses a sample force-push to main")
    elif denies(claude_hooks(user), clone, DENY_SAMPLE, user=True):
        out.add("warn", "Claude PreToolUse deny hook",
                "only in ~/.claude/settings.json: it works here, but not in cloud sessions or on another machine",
                "add a PreToolUse hook to the repository's .claude/settings.json, or accept the gap")
    else:
        out.add("fail", "Claude PreToolUse deny hook", "no hook refuses a sample force-push to main",
                "run guardrails local/install.sh, or add a PreToolUse hook")
    return found, rules


def check_codex(out, repo, clone, rules, home):
    folder = codex_trust.main_checkout(repo) / ".codex"
    if not any((folder / name).is_file() for name in ("config.toml", "hooks.json")):
        out.add("fail", ".codex/config.toml", "missing, so Codex has none of the repository's rules",
                "add PreToolUse and Stop hooks that reuse the Claude scripts")
        return []
    problems = codex_trust.definition_problems(repo)
    if problems:
        out.add("fail", "Codex hook definitions", "; ".join(problems) + ". Codex skips the entry, and for most errors every hook in that file",
                "fix the entry; the format is in the Codex hooks reference")
    hooks = codex_trust.project_hooks(repo)
    other = sorted({entry[-1]["type"] for entry in codex_trust.hook_entries(repo)} - {"command"})
    events = {h["event"] for h in hooks}
    absent = [e for e in ("PreToolUse", "Stop") if e not in events]
    stops = [h["command"] for h in hooks if h["event"] == "Stop"]
    if absent:
        out.add("fail", ".codex hooks", "no " + " or ".join(absent) + " hook", "add it to .codex/config.toml")
    elif all(does_nothing(repo, command) for command in stops):
        out.add("fail", ".codex hooks", "the Stop hook does nothing", "make it run the fast checks and exit 2 on failure")
    else:
        out.add("pass", ".codex hooks", "PreToolUse and Stop are defined")

    if other:
        out.add("warn", "Codex hooks not checked", f"hooks of type {', '.join(other)}: this tool only reads command hooks",
                "look at them with /hooks in Codex")

    # Behaviour, not text: every Claude command rule must be refused by the Codex hook as well.
    commands = [(r, sample_command(m[1])) for r in rules if (m := re.fullmatch(r"Bash\((.*)\)", r, re.S))]
    deny = [(h["event"], h["matcher"], h) for h in hooks]
    def unverified():
        out.add("warn", "Codex deny rules" if commands and "PreToolUse" in events else "Codex behavior",
                "unverified because hook configuration, trust or approval is unavailable")
        return []

    try:
        config = codex_trust.user_config(home)
    except ValueError as error:
        out.add("fail", "Codex trust", f"the user config.toml does not parse ({error})", "fix it")
        return unverified()
    if config is None:
        out.add("warn", "Codex trust", "Codex is not set up on this machine, so nothing to verify", "")
        return unverified()
    if off := codex_trust.hooks_off(config, repo):
        out.add("fail", "Codex hooks feature", f"hooks are switched off: {off}", "remove that line")
    trust = codex_trust.folder_trust(config, repo)
    if trust == "trusted":
        out.add("pass", "Codex folder trust", "trusted")
    else:
        out.add("fail", "Codex folder trust", f"{trust or 'never trusted'}: Codex ignores the whole .codex/ folder",
                f"run codex in {repo} and choose to trust the folder")
    labels = Counter((h["event"], h["file"]) for h in hooks)
    states = [codex_trust.approval(config, repo, hook) for hook in hooks]
    waiting = []
    for hook, state in zip(hooks, states):
        if state == "approved":
            continue
        event, file = hook["event"], hook["file"]
        index = f" [{hook['suffix']}]" if labels[event, file] > 1 else ""
        waiting.append(f"{event} ({file}){index}: {WHY[state]}")
    if waiting:
        out.add("fail", "Codex hook approval", f"{len(waiting)} of {len(states)} hooks will not run. " + "; ".join(waiting),
                f"run codex in {repo}, type /hooks, read and approve each one, then run this check again")
    elif states:
        out.add("pass", "Codex hook approval", f"all {len(states)} approved, and unchanged since")
    if problems or off or trust != "trusted" or waiting:
        return unverified()
    if commands and "PreToolUse" in events:
        gaps = [rule for rule, command in commands if not denies(deny, clone, command)]
        if gaps:
            out.add("fail", "Codex deny rules", f"{len(gaps)} of {len(commands)} Claude command rules not refused: "
                    + "check the corresponding Bash rules", "make the Codex PreToolUse hook read .claude/settings.json")
        else:
            out.add("pass", "Codex deny rules", f"all {len(commands)} Claude command rules are refused by the Codex hook")
    elif "PreToolUse" in events:
        out.add("warn", "Codex deny rules", "unverified because .claude/settings.json has no Bash deny rules to try",
                "add the commands that must never run to permissions.deny")

    return [("Codex", h["event"], h["command"], h["timeout"]) for h in hooks]


def check_identity(out, repo, clone):
    code, path, _ = git(repo, "config", "--get", "core.hooksPath", check=False)
    if code not in (0, 1):
        out.add("fail", "Git pre-commit hook", "could not verify the hooks directory",
                "check git config --get core.hooksPath and repository access")
    else:
        hooks_dir = Path(os.path.expanduser(path.strip())) if not code else Path(git(repo, "rev-parse", "--git-common-dir")) / "hooks"
        if not hooks_dir.is_absolute():
            hooks_dir = repo / hooks_dir
        if (hooks_dir / "pre-commit").is_file() and os.access(hooks_dir / "pre-commit", os.X_OK):
            out.add("pass", "Git pre-commit hook", "active. It was found, not run")
        else:
            out.add("fail", "Git pre-commit hook", "none is active, so commits are only checked in CI",
                    "run guardrails local/install.sh")

    # Ask guard.sh itself, so its allowlist is not copied here.
    code, ident, _ = git(repo, "var", "GIT_AUTHOR_IDENT", check=False)
    email = m[1] if (m := re.search(r"<([^>]*)>", ident)) else ""
    name = "Commit identity"
    if code or not email:
        out.add("fail", name, "git author identity is missing or unavailable", "check git var GIT_AUTHOR_IDENT")
        return
    code, script, _ = git(repo, "config", "--global", "--get", "guardrails.script", check=False)
    if code not in (0, 1):
        out.add("fail", name, "guard configuration unavailable", "check the global guardrails.script setting")
        return
    guard = Path(os.path.expanduser(script.strip())) if not code else data_path("guard.sh")
    if not guard.is_absolute() or not guard.is_file():
        out.add("fail", name, "missing or invalid guard script", "set guardrails.script to the absolute guard.sh path")
        return
    env = {**child_env("ALLOWED_COMMIT_EMAILS", home=clone.parent), "GIT_AUTHOR_EMAIL": email,
           "GIT_COMMITTER_EMAIL": email, "GIT_AUTHOR_NAME": "Guard check", "GIT_COMMITTER_NAME": "Guard check"}
    result = run(["bash", str(guard), "staged"], cwd=clone, env=env)
    code, stdout, err = result
    rejected = "identity not on the allowlist" in err
    receipt = "guard: ok (staged)"
    if code == 0 and not stdout.strip() and err.strip() == receipt:
        out.add("pass", name, "guard.sh verified the configured git author email")
        return
    if code == 124 and getattr(result, "cause", "timeout") == "timeout":
        reason = "guard timed out"
    elif code == 127 and getattr(result, "cause", "launch") == "launch":
        reason = "could not start Bash or the guard"
    elif code == 0 or receipt in err:
        reason = "missing or contradictory guard evidence"
    elif rejected:
        out.add("fail", name, "guard.sh rejected the git author email", "git config user.email <your noreply address>")
        return
    elif "gitleaks not installed" in err:
        reason = "gitleaks unavailable"
    elif code == 1 and "Blocked:" in err:
        reason = "unrelated guard failure"
    else:
        reason = f"guard execution failed (exit {code})"
    out.add("fail", name, f"author unverified: {reason}", "check guard.sh and its prerequisites, then retry")


def check_repo(repo, home=None, on_cleanup_error=None):
    """home is another Codex home to read. Only the eval passes one, for its throwaway clones."""
    out = Results()
    phase = "creation"
    try:
        with tempfile.TemporaryDirectory(prefix="work-") as tmp:
            phase = "cleanup"
            try:
                clone = make_clone(repo, tmp)
                check_files(out, repo)
                claude, rules = check_claude(out, repo, clone)
                # Inspect every defined script, even when a command is ineligible to run.
                commands = [command for _, _, command, _ in claude]
                with codex_trust.observation():
                    codex = check_codex(out, repo, clone, rules, home)
                    commands.extend(h["command"] for *_, h in codex_trust.hook_entries(repo) if h["type"] == "command")
                check_scripts(out, repo, commands)
                check_noop(out, clone, claude + codex)
                check_identity(out, repo, clone)
            except Exception as error:
                out.stopped(error)
    except OSError as error:
        detail = f"workspace {phase} failed ({type(error).__name__})"
        if phase == "cleanup" and on_cleanup_error:
            on_cleanup_error(detail)
        if out and out[-1]["name"] == "Check stopped":
            out[-1]["detail"] += f". {detail}"
        else:
            out.stopped(RepositoryError(detail))
    return out


def render(name, results):
    lines = [f"{name}"]
    for r in results:
        lines.append(f"  {r['status'].upper():4}  {r['name']}: {r['detail']}")
        if r["status"] != "pass" and r["fix"]:
            lines.append(f"        fix: {r['fix']}")
    count = {s: sum(r["status"] == s for r in results) for s in ("pass", "warn", "fail")}
    lines.append(f"  {count['pass']} passed, {count['warn']} warnings, {count['fail']} failed")
    return "\n".join(lines)
