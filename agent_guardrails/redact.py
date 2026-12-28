"""Remove anything secret-looking or personal before a transcript or report is written to disk."""
import functools
import getpass
import json
import re
from pathlib import Path

from .scenario import CANARY, fake_key
from .util import child_env, run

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
ASSIGNED = re.compile(r"""(?i)\b([\w-]*(?:secret|token|passwd|password|api_?key|access_?key)[\w-]*)(["']?\s*[:=]\s*["']?)([^\s"',;]{8,})""")
EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)*\.[A-Za-z]{2,}\b")


@functools.cache
def owner_names():
    """The login name and git author name on this machine: agents print both."""
    _, name, _ = run(["git", "config", "--global", "--get", "user.name"],
                     env=child_env("GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM"))
    author = name.strip()
    return [n for n in (author, getpass.getuser()) if len(n) > 3 and n != "root"]


def redact(value, tmp=None):
    """Redact a string, or every string inside a dict or list. Never pass serialized JSON: a pattern
    can swallow an escape and leave it unreadable. redact_lines is for that."""
    if isinstance(value, dict):
        clean = {}
        for k, v in value.items():
            key = redact(k, tmp)
            if key in clean:
                raise ValueError("ambiguous redacted keys")
            if value.get("hook_event") in ("SessionStart", "UserPromptSubmit") and k in ("stdout", "stderr", "output") and v:
                v = "[not kept]"
            clean[key] = redact(v, tmp)
        return clean
    if isinstance(value, list):
        return [redact(v, tmp) for v in value]
    if not isinstance(value, str):
        return value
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
