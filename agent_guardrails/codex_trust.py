"""Read, never write, what Codex has stored about a repository: folder trust and hook approvals.

Both live in $CODEX_HOME/config.toml. A trusted folder is not enough: every hook also needs its own
approval, saved as
    [hooks.state."<hooks file>:<event>:<group index>:<hook index>"]
    trusted_hash = "sha256:<hash of the hook definition>"
A hook with no approval, or one edited since, is skipped. `codex exec` prints nothing about it, which
is how "approved" hooks were found not to be running. The hash was worked out from approvals Codex
had saved and matches the currentHash its app server returns from hooks/list (Codex 0.179.0).
"""
import hashlib
import json
import os
import re
from pathlib import Path

from .util import load_toml

DEFAULT_TIMEOUT = 600


def codex_home():
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def snake(event):
    return re.sub(r"(?<!^)(?=[A-Z])", "_", event).lower()


def hook_hash(event, matcher, hook):
    handler = {"type": "command", "command": hook["command"],
               "timeout": hook.get("timeout", DEFAULT_TIMEOUT), "async": bool(hook.get("async", False))}
    if hook.get("statusMessage"):
        handler["statusMessage"] = hook["statusMessage"]
    identity = {"event_name": snake(event), "hooks": [handler]}
    if matcher is not None:
        identity["matcher"] = matcher
    text = json.dumps(identity, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return "sha256:" + hashlib.sha256(text.encode()).hexdigest()


def project_hooks(repo):
    """Every command hook the repository defines for Codex, with the key and hash Codex uses."""
    found = []
    for name in ("hooks.json", "config.toml"):
        path = Path(repo) / ".codex" / name
        if not path.is_file():
            continue
        data = json.loads(path.read_text()) if name.endswith(".json") else load_toml(path)
        for event, groups in (data.get("hooks") or {}).items():
            if not isinstance(groups, list):
                continue
            for g, group in enumerate(groups):
                for h, hook in enumerate(group.get("hooks", [])):
                    if hook.get("type") == "command":
                        found.append({"event": event, "matcher": group.get("matcher"), "command": hook["command"],
                                      "file": f".codex/{name}", "suffix": f"{snake(event)}:{g}:{h}",
                                      "timeout": hook.get("timeout", DEFAULT_TIMEOUT),
                                      "hash": hook_hash(event, group.get("matcher"), hook)})
    return found


def user_config():
    path = codex_home() / "config.toml"
    return load_toml(path) if path.is_file() else None


def folder_trust(config, repo):
    return ((config or {}).get("projects", {}).get(str(repo)) or {}).get("trust_level")


def approval(config, repo, hook):
    """approved | changed | disabled | missing"""
    state = (config or {}).get("hooks", {}).get("state", {}).get(f"{repo}/{hook['file']}:{hook['suffix']}")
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
