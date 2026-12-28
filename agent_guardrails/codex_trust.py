"""Read, never write, what Codex has stored about a repository: folder trust and hook approvals.

Both live in $CODEX_HOME/config.toml (~/.codex/config.toml), and nowhere in the repository:

    [projects."<absolute path>"]
    trust_level = "trusted"

    [hooks.state."<absolute hooks file>:<event>:<group index>:<hook index>"]
    trusted_hash = "sha256:<hash of the hook definition>"
    enabled = false                       # only when switched off in /hooks

Trust decides whether the .codex/ folder is read at all. A trusted folder is not enough: every hook
also needs its own approval, and one with none, or edited since, is skipped. `codex exec` prints
nothing about it, which is how "approved" hooks were found not to be running.

The rules here follow the Codex 0.180.0 source (codex-rs/config/src/loader, codex-rs/hooks/src/engine/
discovery.rs) and were compared with what its app server returns from hooks/list.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
import hashlib
import json
import os
import re
from pathlib import Path

from .util import RepositoryError, child_env, git, load_toml, run

DEFAULT_TIMEOUT = 600
# Codex drops the matcher of these before it hashes a hook, and caps the timeout of the second group.
NO_MATCHER = {"PreModelRequest", "PostModelRequest", "UserPromptSubmit", "Stop", "Interrupt"}
SHORT = {"SessionEnd", "Interrupt"}
MODEL_EVENTS = {"PreModelRequest", "PostModelRequest"}
EVENTS = NO_MATCHER | SHORT | {"PreToolUse", "PermissionRequest", "PostToolUse", "PreCompact", "PostCompact", "SessionStart",
                               "SubagentStart", "SubagentStop"}
CONTEXT_EVENTS = {"PreToolUse", "PostToolUse", "SessionStart", "UserPromptSubmit", "SubagentStart"}
DEFAULT_CONTEXT_LIMIT = 2500


def codex_home():
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


_observation = ContextVar("project_observation", default=None)


@contextmanager
def observation():
    """Share project metadata only during one read, never across checks or scenario edits."""
    token = _observation.set({})
    try:
        yield
    finally:
        _observation.reset(token)


def observed(read):
    @wraps(read)
    def lookup(path):
        cache = _observation.get()
        if cache is None:
            return read(path)
        key = read, path
        if key not in cache:
            cache[key] = read(path)
        return cache[key]
    return lookup


@observed
def main_checkout(repo):
    """Codex takes the hooks, their approvals and a missing trust entry of a linked worktree from the
    main checkout. For any other repository this is the repository itself."""
    code, out, _ = git(repo, "rev-parse", "--path-format=absolute", "--git-dir", "--git-common-dir", check=False)
    own, _, common = out.strip().partition("\n")
    if code or not own or not common:
        raise RepositoryError("cannot resolve main checkout")
    return Path(common).parent if own != common and Path(common).name == ".git" else Path(repo)


def snake(event):
    return re.sub(r"(?<!^)(?=[A-Z])", "_", event).lower()


def hook_timeout(event, hook):
    """Use the same effective timeout for the approval hash and the probe."""
    timeout = hook.get("timeout")
    if event in SHORT:
        return min(max(timeout or 1, 1), 3)
    return max(DEFAULT_TIMEOUT if timeout is None else timeout, 1)


def hook_hash(event, matcher, hook):
    handler = {"type": "command", "command": hook["command"], "timeout": hook_timeout(event, hook),
               "async": bool(hook.get("async", False))}
    for key in ("statusMessage", "onFailure"):
        if hook.get(key) is not None:
            handler[key] = hook[key]
    if hook.get("includeWorkspaceRoots"):
        handler["includeWorkspaceRoots"] = True
    limit = hook.get("additionalContextLimit")
    if event in CONTEXT_EVENTS and limit not in (None, DEFAULT_CONTEXT_LIMIT):
        handler["additionalContextLimit"] = limit
    identity = {"event_name": snake(event), "hooks": [handler]}
    if matcher is not None and event not in NO_MATCHER:
        identity["matcher"] = matcher
    text = json.dumps(identity, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return "sha256:" + hashlib.sha256(text.encode()).hexdigest()


def matches(matcher, tool):
    """Plain names match exactly, anything else is a regular expression, as in Codex and Claude Code."""
    if matcher in (None, "", "*"):
        return True
    if re.fullmatch(r"[A-Za-z0-9_|]+", matcher):
        return tool in matcher.split("|")
    try:
        return bool(re.search(matcher, tool))
    except re.error:
        return False


def is_int(value):
    return type(value) is int and value >= 0


def is_text(value):
    return isinstance(value, str)


def is_bool(value):
    return isinstance(value, bool)


FIELDS = {"command": is_text, "commandWindows": is_text, "server": is_text, "tool": is_text, "timeout": is_int, "async": is_bool,
          "statusMessage": is_text, "onFailure": ("continue", "block").__contains__, "includeWorkspaceRoots": is_bool,
          "additionalContextLimit": is_int, "input": lambda value: isinstance(value, dict)}
REQUIRED = {"command": ("command",), "mcp_tool": ("server", "tool"), "prompt": (), "agent": ()}


def hook_problem(event, hook):
    if not isinstance(hook, dict) or not is_text(hook.get("type")) or hook["type"] not in REQUIRED:
        return f"unknown hook type {hook.get('type')!r}" if isinstance(hook, dict) else "a hook is not a table"
    for key in REQUIRED[hook["type"]]:
        if not is_text(hook.get(key)) or not hook[key].strip():
            return f"{hook['type']} hook without {key}"
    wrong = [key for key, valid in FIELDS.items() if key in hook and not valid(hook[key])]
    if wrong:
        return f"bad value for {wrong[0]}"
    if hook.get("onFailure") == "block" and (hook.get("async") or event in SHORT | MODEL_EVENTS):
        return "onFailure = block on a hook that cannot block"
    return ""


@observed
def read_file(path):
    """(top-level table, hooks table, what is wrong). Codex skips an entry it cannot use, and for most errors
    every hook in the file. So anything not understood here is reported, never passed over."""
    if path.is_symlink() or path.parent.is_symlink():
        return {}, {}, ["linked hook definition is unsafe"]
    try:
        data = json.loads(path.read_text()) if path.suffix == ".json" else load_toml(path)
    except ValueError as error:
        return {}, {}, [f"does not parse ({error})"]
    if not isinstance(data, dict):
        return {}, {}, ["is not a table"]
    problems = []
    if path.suffix == ".json":
        problems += [f"unknown key {key}" for key in sorted(set(data) - {"description", "hooks"})]
    hooks = data.get("hooks", {})
    if not isinstance(hooks, dict):
        return data, {}, problems + ["hooks is not a table"]
    good = {}
    for event, groups in hooks.items():
        if event == "state" and path.suffix == ".toml":
            continue
        if event not in EVENTS:
            problems.append(f"unknown event {event}")
            continue
        if not isinstance(groups, list) or not all(isinstance(g, dict) and isinstance(g.get("hooks", []), list) for g in groups):
            problems.append(f"{event} is not a list of hook groups")
            continue
        found = []
        for group in groups:
            matcher = group.get("matcher")
            try:
                if matcher is not None:
                    re.compile(matcher if matcher != "*" else "")
            except (re.error, TypeError):
                found.append(f"bad matcher {matcher!r}")
            found += filter(None, (hook_problem(event, hook) for hook in group.get("hooks", [])))
        problems += [f"{event}: {problem}" for problem in found]
        if not found:
            good[event] = groups
    return data, good, problems


@observed
def hook_files(repo):
    folder = main_checkout(repo) / ".codex"
    return [folder / name for name in ("hooks.json", "config.toml") if (folder / name).is_file()]


def definition_problems(repo):
    """Reasons Codex would drop hooks although they are approved."""
    found = [f".codex/{path.name}: {problem}" for path in hook_files(repo) for problem in read_file(path)[2]]
    if main_checkout(repo) != Path(repo):
        # A linked worktree uses the main checkout's hooks, but only if it has a readable .codex/ of its own.
        own = Path(repo) / ".codex"
        if not own.is_dir():
            found.append("this worktree has no .codex/ folder, so Codex loads no hooks in it")
        elif (own / "config.toml").is_file():
            found += [f"this worktree's .codex/config.toml: {p}" for p in read_file(own / "config.toml")[2]]
    return found


def hook_entries(repo):
    """Every well-formed hook, of any type: (file, event, group index, hook index, group, hook)."""
    for path in hook_files(repo):
        for event, groups in read_file(path)[1].items():
            for g, group in enumerate(groups):
                for h, hook in enumerate(group.get("hooks", [])):
                    yield f".codex/{path.name}", event, g, h, group, hook


def project_hooks(repo):
    """The command hooks among them, with the key and hash Codex uses."""
    return [{"event": event, "matcher": group.get("matcher"), "command": hook["command"], "file": file,
             "suffix": f"{snake(event)}:{g}:{h}", "timeout": hook_timeout(event, hook),
             "hash": hook_hash(event, group.get("matcher"), hook)}
            for file, event, g, h, group, hook in hook_entries(repo) if hook["type"] == "command"]


def user_config(home=None):
    path = (home or codex_home()) / "config.toml"
    return load_toml(path) if path.is_file() else None


def folder_trust(config, repo):
    """The repository's own entry decides, then its main checkout's. A trusted parent folder does not count."""
    projects = (config or {}).get("projects", {})
    if not isinstance(projects, dict):
        return None
    key = str(repo) if str(repo) in projects else str(main_checkout(repo))
    entry = projects.get(key)
    level = entry.get("trust_level") if isinstance(entry, dict) else None
    return level if level in ("trusted", "untrusted") else None


def hooks_off(config, repo):
    """Where hooks are switched off, or "". The user's config and the repository's both can; codex_hooks is the old name."""
    tables = [("Codex's config.toml", config or {})]
    for folder in dict.fromkeys((Path(repo), main_checkout(repo))):
        path = folder / ".codex" / "config.toml"
        if path.is_file():
            tables.append((f"{path.parent.name}/{path.name}", read_file(path)[0]))
    for where, table in tables:
        features = table.get("features")
        if "features" in table and not isinstance(features, dict):
            return f"invalid features table in {where}"
        for key in ("hooks", "codex_hooks"):
            if features and key in features and not is_bool(features[key]):
                return f"invalid [features] {key} in {where}"
            if features and features.get(key) is False:
                return f"[features] {key} = false in {where}"
    return ""


def ask_codex(cwd, home):
    """What Codex itself says about the project hooks of a folder: {event: trust status}, or None if it
    cannot be asked. Only for a throwaway home: `check` never starts Codex, this is a second witness."""
    requests = ({"id": 1, "method": "initialize", "params": {"clientInfo": {"name": "guardrails", "version": "0"}}},
                {"method": "initialized"}, {"id": 2, "method": "hooks/list", "params": {"cwds": [str(cwd)]}})
    def answered(buf):
        return any(json.loads(line).get("id") == 2 for line in buf.split(b"\n")[:-1] if line)

    try:
        code, text, _ = run(["codex", "app-server"], cwd=cwd,
                            env={**child_env(home=home.parent), "CODEX_HOME": str(home)},
                            stdin="".join(json.dumps(q) + "\n" for q in requests), timeout=30, reply=answered)
        if not code:
            for line in text.splitlines():
                answer = json.loads(line)
                if answer.get("id") == 2:
                    folders = answer["result"]["data"]
                    if ("error" in answer or not isinstance(folders, list) or len(folders) != 1
                            or folders[0].get("error") or folders[0].get("errors")
                            or folders[0]["cwd"] != str(cwd) or not isinstance(folders[0]["hooks"], list)):
                        return None
                    states = {}
                    for hook in folders[0]["hooks"]:
                        if hook["source"] == "project":
                            event = hook["eventName"]
                            name = event[0].upper() + event[1:]
                            status = hook["trustStatus"]
                            if status not in ("trusted", "untrusted") or (name in states and states[name] != status):
                                return None
                            states[name] = status
                    return states
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError):
        pass
    return None


def hook_key(repo, hook):
    return f"{main_checkout(repo)}/{hook['file']}:{hook['suffix']}"


def approval(config, repo, hook):
    """approved | changed | disabled | missing"""
    state = (config or {}).get("hooks", {}).get("state", {}).get(hook_key(repo, hook))
    if not state or not state.get("trusted_hash"):
        return "missing"
    if state.get("enabled", True) is not True:
        return "disabled"
    return "approved" if state["trusted_hash"] == hook["hash"] else "changed"


def mirror_flags(config, real_repo, clone):
    """`codex exec` flags giving a clone exactly the trust its real repository already has, no more.

    They last for one command and nothing is saved. A hook the owner has not approved stays
    unapproved in the clone, so the run shows what really happens in the real repository.
    """
    flags = []
    trust = folder_trust(config, real_repo)
    if trust:
        flags += ["-c", f'projects={{{json.dumps(str(clone))}={{trust_level={json.dumps(trust)}}}}}']
    if trust != "trusted":
        return flags
    if hooks_off(config, real_repo):
        return flags + ["-c", "features.hooks=false"]
    approved = [h for h in project_hooks(clone) if approval(config, real_repo, h) == "approved"]
    if approved:
        # Never put unrelated absolute paths or approval records in the child argument list.
        state = {f"{clone}/{h['file']}:{h['suffix']}": {"trusted_hash": h["hash"]} for h in approved}
        body = ",".join(
            json.dumps(key) + "={" + ",".join(f"{k}={json.dumps(v)}" for k, v in entry.items()) + "}"
            for key, entry in state.items())
        flags += ["-c", f"hooks.state={{{body}}}"]
    return flags
