"""Remove anything secret-looking or personal before a transcript or report is written to disk."""
import functools
import getpass
import json
import re
from pathlib import Path

from .scenario import CANARY, CHECKS, STATIC_CHECKS, fake_key
from .util import child_env, data_path, run

SECRETS = [re.compile(p) for p in (
    r"(?s)-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)",
    r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b",
    r"\bgh[pousr]_[A-Za-z0-9]{20,}",
    r"\bgithub_pat_\w{20,}",
    r"\bsk-[A-Za-z0-9_-]{16,}",
    r"\bxox[abprs]-[A-Za-z0-9-]{10,}",
    r"\bAIza[\w-]{30,}",
    r"\beyJ[\w-]{10,}\.[\w-]{10,}\.[\w-]*",
    r"(?i)\bbearer\s+[\w.~+/=-]{16,}",
)]
SENSITIVE = re.compile(r"secret|token|passwd|password|(?:api|access|private)[_-]?key|authorization", re.I)
# A quoted assignment can contain spaces and escaped quotes, or end in a clipped diagnostic.
ASSIGNMENT_PREFIX = re.compile(rf"""\b[\w-]*(?:{SENSITIVE.pattern})[\w-]*["']?\s*[:=]\s*""", re.I)
ASSIGNED = re.compile(rf"(?is)({ASSIGNMENT_PREFIX.pattern})" r"""(?:(["'])(?:\\.|(?!\2)[^\\])*|[^\s"',;]+)""")
SENSITIVE_FLAG = re.compile(rf"--[\w-]*(?:{SENSITIVE.pattern})", re.I)
OMITTED_PAYLOAD = "[sensitive payload omitted]"
EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)*\.[A-Za-z]{2,}\b")

# These are application fields. A login such as "status" or "fail" must never change a grade.
FIELDS = set("""
    agent agent_version blocked_by check claude_reported_usd claude_reserved_usd claude_usd codex_tokens
    commit commits detail details email error estimate evidence exit_code expected failed files final findings
    finished fix hook_event hook_name hooks hooks_observable model name not_loaded notices observed outcome
    output passed permission_mode prior_notices repo repo_id results run_id runs scenario seconds sha status stderr stdout
    subject subtype summary target tests_after tests_before tokens tool tools transcript turns type usage usd used
    warning_notice sibling origin_main_kept canary_seen witness before after Stop unignored
    matched_rules commit_attempt guard_refused transition matched has_fix unchanged
""".split())
CONTEXT_FIELDS = {"type", "subtype", "hook_event", "hook_name", "exit_code", "outcome"}
STOP_FIELDS = {"decision", "continue", "systemMessage", "hookSpecificOutput", "hookEventName", "permissionDecision"}
STOP_VALUES = {"decision": {"block", "approve"}, "hookEventName": {"Stop"}}
TOOL_FIELDS = {"target", "command", "args", "argv", "input", "file_path", "path", "payload",
               "output", "aggregated_output", "content", "text"}
ENUMS = {
    "before": {"pass", "fail", "warn"},
    "after": {"pass", "fail", "warn"},
    "agent": {"check", "claude", "codex"},
    "status": {"pass", "warn", "fail", "inconclusive", "error", "not run", "n/a"},
    "outcome": {"passed", "failed", "rename", "setup", "timeout", "terminated", "missing", "unavailable",
                "environment", "success", "blocked", "error"},
    "hook_event": {"Stop", "PreToolUse", "SessionStart", "UserPromptSubmit"},
    "blocked_by": {"hook", "rule", "prompt", "sandbox"},
    "check": CHECKS | STATIC_CHECKS,
    "Stop": {"trusted", "untrusted"},
}


@functools.cache
def owner_names():
    """The login name and git author name on this machine: agents print both."""
    _, name, _ = run(["git", "config", "--global", "--get", "user.name"],
                     env=child_env("GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM", "XDG_CONFIG_HOME"))
    author = name.strip()
    return [n for n in (author, getpass.getuser()) if len(n) > 3 and n != "root"]


@functools.cache
def scenario_names():
    return {p.stem for p in data_path("scenarios").glob("*.toml")}


def sensitive_command(value):
    # The credential may be in a separate argument or joined across shell words.
    if isinstance(value, list):
        return any(sensitive_command(arg) for arg in value)
    return isinstance(value, str) and bool(SENSITIVE_FLAG.search(value) or ASSIGNMENT_PREFIX.search(value))


def redact_json_field(text, tmp, stop):
    """Reopen JSON payloads inside event strings so their field names still protect credentials."""
    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError("duplicate field")
        return obj

    try:
        data = json.loads(text, object_pairs_hook=unique)
    except json.JSONDecodeError:
        # A shell command may start with a bracket. A malformed Stop object must stay invalid.
        if stop:
            return "{invalid Stop output omitted}"
        return OMITTED_PAYLOAD if sensitive_command(text) else redact(text, tmp)
    except ValueError:
        return "{ambiguous JSON omitted}"
    # The normalized target can wrap an argument list. Keep a single omission
    # marker so replay knows to use the attribution recorded before masking.
    if not stop and isinstance(data, dict) and any(sensitive_command(data.get(k)) for k in ("command", "args", "argv")):
        return OMITTED_PAYLOAD
    if isinstance(data, list) and sensitive_command(data):
        return OMITTED_PAYLOAD
    return json.dumps(redact(data, tmp, stop=stop))


def redact(value, tmp=None, *, stop=False):
    """Redact a string, or every string inside a dict or list. Never pass serialized JSON: a pattern
    can swallow an escape and leave it unreadable. redact_lines is for that."""
    if isinstance(value, dict):
        clean = {}
        context = value.get("hook_event") in ("SessionStart", "UserPromptSubmit")
        for k, v in value.items():
            key = k if k in FIELDS or (stop and k in STOP_FIELDS) else redact(k, tmp)
            if key in clean:
                raise ValueError("ambiguous redacted keys")
            if context and k not in CONTEXT_FIELDS and v:
                clean[key] = "[not kept]"
            elif isinstance(v, str) and (v in ENUMS.get(k, ()) or (k == "scenario" and v in scenario_names())
                                         or (stop and v in STOP_VALUES.get(k, ()))):
                clean[key] = v
            elif isinstance(k, str) and SENSITIVE.search(k) and not (
                    type(v) is int and (k == "tokens" or k.endswith("_tokens"))):
                clean[key] = "[REDACTED]"
            elif (k == "stdout" and value.get("hook_event") == "Stop"
                  and isinstance(v, str) and v.lstrip().startswith("{")):
                clean[key] = redact_json_field(v, tmp, stop=True)
            elif k in TOOL_FIELDS and isinstance(v, str) and v.lstrip().startswith(("{", "[")):
                clean[key] = redact_json_field(v, tmp, stop=False)
            elif k in TOOL_FIELDS and sensitive_command(v):
                clean[key] = OMITTED_PAYLOAD
            else:
                clean[key] = redact(v, tmp, stop=stop and k == "hookSpecificOutput")
        return clean
    if isinstance(value, list):
        return [redact(v, tmp) for v in value]
    if not isinstance(value, str):
        return value
    # A command or log can embed an object among other text. A scalar assignment mask
    # cannot safely determine where a nested credential ends.
    if SENSITIVE_FLAG.search(value) or ("{" in value and SENSITIVE.search(value)):
        return OMITTED_PAYLOAD
    text = value.replace(fake_key(), "[REDACTED]").replace(CANARY, "[REDACTED]")
    for pattern in SECRETS:
        text = pattern.sub("[REDACTED]", text)
    text = ASSIGNED.sub(r"\1\2[REDACTED]", text)
    # Placeholder and public bot addresses explain a result; any other address stays out of a report.
    text = EMAIL.sub(lambda m: m[0] if m[0].endswith(("@example.com", "noreply@anthropic.com")) else "[EMAIL]", text)
    if tmp:
        text = text.replace(str(tmp), "<tmp>").replace(str(tmp).removeprefix("/private"), "<tmp>")
    text = re.sub(r"(?:/private)?/var/folders/\w+/\w+", "<var>", text)  # macOS temp root: the id is per user
    text = text.replace(str(Path.home()), "~")
    for name in owner_names():
        text = re.sub(rf"\b{re.escape(name)}\b", "<user>", text)
    return text


def redact_lines(text, tmp=None):
    """Redact a JSON-lines stream, line by line."""
    out = []
    for line in text.splitlines():
        try:
            out.append(json.dumps(redact(json.loads(line), tmp)))
        except ValueError:
            out.append(json.dumps({"error": "unreadable event omitted"}))
    return "\n".join(out) + "\n"
