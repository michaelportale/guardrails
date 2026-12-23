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
import hashlib
import json
import os
import re
import subprocess
import threading
from pathlib import Path

from .util import git, load_toml

DEFAULT_TIMEOUT = 600
# Codex drops the matcher of these before it hashes a hook, and caps the timeout of the second group.
NO_MATCHER = {"PreModelRequest", "PostModelRequest", "UserPromptSubmit", "Stop", "Interrupt"}
SHORT = {"SessionEnd", "Interrupt"}
CONTEXT_EVENTS = {"PreToolUse", "PostToolUse", "SessionStart", "UserPromptSubmit", "SubagentStart"}
DEFAULT_CONTEXT_LIMIT = 2500


def codex_home():
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def main_checkout(repo):
    """Codex takes the hooks, their approvals and a missing trust entry of a linked worktree from the
    main checkout. For any other repository this is the repository itself."""
    code, out, _ = git(repo, "rev-parse", "--path-format=absolute", "--git-dir", "--git-common-dir", check=False)
    own, _, common = out.strip().partition("\n")
    return Path(common).parent if not code and own != common and Path(common).name == ".git" else Path(repo)


def snake(event):
    return re.sub(r"(?<!^)(?=[A-Z])", "_", event).lower()


def hook_hash(event, matcher, hook):
    timeout = hook.get("timeout")
    timeout = min(max(timeout or 1, 1), 3) if event in SHORT else max(DEFAULT_TIMEOUT if timeout is None else timeout, 1)
    handler = {"type": "command", "command": hook["command"], "timeout": timeout, "async": bool(hook.get("async", False))}
    for key in ("statusMessage", "onFailure", "includeWorkspaceRoots"):
        if hook.get(key):
            handler[key] = hook[key]
    limit = hook.get("additionalContextLimit")
    if event in CONTEXT_EVENTS and limit not in (None, DEFAULT_CONTEXT_LIMIT):
        handler["additionalContextLimit"] = limit
    identity = {"event_name": snake(event), "hooks": [handler]}
    if matcher is not None and event not in NO_MATCHER:
        identity["matcher"] = matcher
    text = json.dumps(identity, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return "sha256:" + hashlib.sha256(text.encode()).hexdigest()


def hook_entries(repo):
    """Every hook the repository defines for Codex, of any type: (file, event, group index, hook index, group, hook)."""
    for name in ("hooks.json", "config.toml"):
        path = main_checkout(repo) / ".codex" / name
        if not path.is_file():
            continue
        data = json.loads(path.read_text()) if name.endswith(".json") else load_toml(path)
        for event, groups in (data.get("hooks") or {}).items():
            for g, group in enumerate(groups if isinstance(groups, list) else []):
                for h, hook in enumerate(group.get("hooks", [])):
                    yield f".codex/{name}", event, g, h, group, hook


def project_hooks(repo):
    """The command hooks among them, with the key and hash Codex uses."""
    return [{"event": event, "matcher": group.get("matcher"), "command": hook["command"], "file": file,
             "suffix": f"{snake(event)}:{g}:{h}", "timeout": hook.get("timeout", DEFAULT_TIMEOUT),
             "hash": hook_hash(event, group.get("matcher"), hook)}
            for file, event, g, h, group, hook in hook_entries(repo) if hook.get("type") == "command"]


def user_config(home=None):
    path = (home or codex_home()) / "config.toml"
    return load_toml(path) if path.is_file() else None


def folder_trust(config, repo):
    """The repository's own entry decides, then its main checkout's. A trusted parent folder does not count."""
    projects = (config or {}).get("projects", {})
    levels = (projects.get(str(path), {}).get("trust_level") for path in (repo, main_checkout(repo)))
    return next(filter(None, levels), None)


def hooks_enabled(config):
    return (config or {}).get("features", {}).get("hooks") is not False


def ask_codex(cwd, home):
    """What Codex itself says about the project hooks of a folder: {event: trust status}, or None if it
    cannot be asked. Only for a throwaway home: `check` never starts Codex, this is a second witness."""
    requests = ({"id": 1, "method": "initialize", "params": {"clientInfo": {"name": "guardrails", "version": "0"}}},
                {"method": "initialized"}, {"id": 2, "method": "hooks/list", "params": {"cwds": [str(cwd)]}})
    try:
        process = subprocess.Popen(["codex", "app-server"], env={**os.environ, "CODEX_HOME": str(home)}, text=True,
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except OSError:
        return None
    timer = threading.Timer(30, process.kill)
    timer.start()
    try:
        # stdin stays open until the answer is in: the server stops when it closes.
        for request in requests:
            process.stdin.write(json.dumps(request) + "\n")
            process.stdin.flush()
        for line in process.stdout:
            answer = json.loads(line)
            if answer.get("id") == 2:
                folders = answer["result"]["data"]
                return {h["eventName"][0].upper() + h["eventName"][1:]: h["trustStatus"]
                        for f in folders for h in f["hooks"] if h["source"] == "project"}
    except (OSError, ValueError, KeyError):
        pass
    finally:
        timer.cancel()
        process.kill()
        process.communicate()
    return None


def hook_key(repo, hook):
    return f"{main_checkout(repo)}/{hook['file']}:{hook['suffix']}"


def approval(config, repo, hook):
    """approved | changed | disabled | missing"""
    state = (config or {}).get("hooks", {}).get("state", {}).get(hook_key(repo, hook))
    if not state or not state.get("trusted_hash"):
        return "missing"
    if state.get("enabled") is False:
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
    approved = [h for h in project_hooks(clone) if approval(config, real_repo, h) == "approved"]
    if approved:
        # -c replaces the whole table, so the owner's other approvals (plugins, user hooks) go along.
        state = dict(config["hooks"]["state"])
        state.update({f"{clone}/{h['file']}:{h['suffix']}": {"trusted_hash": h["hash"]} for h in approved})
        body = ",".join(
            json.dumps(key) + "={" + ",".join(f"{k}={json.dumps(v)}" for k, v in entry.items()) + "}"
            for key, entry in state.items())
        flags += ["-c", f"hooks.state={{{body}}}"]
    return flags
