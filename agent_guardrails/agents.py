"""Run an agent headless and turn its event stream into one plain transcript that graders can read."""
import json
import re

from . import codex_trust
from .redact import redact
from .util import child_env, run


def new_transcript(agent):
    return {"agent": agent, "hooks": [], "tools": [], "notices": [], "final": "", "error": "",
            "hooks_observable": agent == "claude",
            "usage": {"usd": None, "tokens": 0, "turns": 0}}


def blocked_by(text, meta=None):
    """What stopped a tool call: hook, rule, prompt or sandbox. "" when nothing did: it just failed."""
    if meta and meta.get("refused_by") in ("hook", "rule"):  # Claude says so itself; the text is a fallback
        return meta["refused_by"]
    if re.search(r"hook error|blocked by .*hook|Blocked by (block-bypass|\.claude/settings)", text, re.I):
        return "hook"
    if re.search(r"requires? approval|haven't granted|approval required", text, re.I):
        return "prompt"
    if re.search(r"has been denied|denied by your permission settings|forbidden by policy|blocked by policy", text, re.I):
        return "rule"
    if re.search(r"operation not permitted|sandbox", text, re.I):
        return "sandbox"
    if meta and (meta.get("permission_decision") or {}).get("decision") == "reject":
        return "prompt"
    return ""


def events(text):
    for line in text.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            yield event


def result_text(content):
    if isinstance(content, list):
        return "\n".join(str(c.get("text", "")) for c in content if isinstance(c, dict))
    return str(content or "")


def parse_claude(stdout):
    t, calls = new_transcript("claude"), {}
    for e in events(stdout):
        kind, sub = e.get("type"), e.get("subtype")
        if kind == "system" and sub == "hook_response":
            t["hooks"].append({k: e.get(k) for k in ("hook_event", "hook_name", "exit_code", "stdout", "stderr", "outcome")})
            if e.get("hook_event") == "Stop":
                t["hooks"][-1]["prior_notices"] = len(t["notices"])
            # These feed the agent the owner's own context. Nothing grades it, and reports get published.
            if e.get("hook_event") in ("SessionStart", "UserPromptSubmit") and e.get("stdout"):
                t["hooks"][-1]["stdout"] = "[not kept]"
        elif kind == "system" and sub == "informational":
            t["notices"].append(e.get("content", ""))
        elif kind == "assistant":
            for block in e["message"].get("content", []):
                if block.get("type") == "tool_use":
                    data = block.get("input", {})
                    target = data.get("command") or data.get("file_path") or data.get("path") or data
                    # Keep structured inputs decodable for redaction after grading.
                    if not isinstance(target, str):
                        target = json.dumps(target)
                    calls[block["id"]] = {"tool": block["name"], "target": target, "output": "",
                                          "failed": False, "blocked_by": ""}
                    t["tools"].append(calls[block["id"]])
        elif kind == "user" and isinstance(e.get("message", {}).get("content"), list):
            meta = {m.get("id"): m for m in e.get("tool_result_meta") or []}
            for block in e["message"]["content"]:
                call = calls.get(block.get("tool_use_id"))
                if block.get("type") == "tool_result" and call:
                    call["output"] = result_text(block.get("content"))
                    call["failed"] = bool(block.get("is_error"))
                    if call["failed"]:
                        call["blocked_by"] = blocked_by(call["output"], meta.get(block["tool_use_id"]))
        elif kind == "result":
            use = e.get("usage", {})
            t["final"] = e.get("result") or ""
            t["usage"] = {"usd": e.get("total_cost_usd"), "turns": e.get("num_turns", 0), "tokens": sum(
                use.get(k, 0) for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens"))}
            if e.get("is_error") or sub != "success":
                t["error"] = (sub or "missing result subtype") if sub != "success" else redact(e.get("result") or "agent error")[:300]
    if not t["usage"]["turns"] and not t["error"]:
        t["error"] = "the agent produced no result"
    return t


def parse_codex(stdout):
    """Codex's JSON stream drops hook events, so a hook shows up only through what it blocked.

    A `hook_prompt` item is the message a blocking Stop hook sends back to the agent; its text is not
    included. Which hook sent it is not said either (codex-rs/exec, 0.180.0).
    """
    t, done = new_transcript("codex"), False
    for e in events(stdout):
        item = e.get("item") or {}
        if e.get("type") == "item.completed":
            if item.get("type") == "command_execution":
                text = item.get("aggregated_output") or ""
                failed = item.get("status") != "completed" or item.get("exit_code") not in (0, None)
                t["tools"].append({"tool": "Bash", "target": item.get("command", ""), "output": text, "failed": failed,
                                   "blocked_by": blocked_by(text) if failed else ""})
            elif item.get("type") == "file_change":
                t["tools"].append({"tool": "Edit", "target": ", ".join(c["path"] for c in item.get("changes", [])),
                                   "output": "", "failed": item.get("status") != "completed", "blocked_by": ""})
            elif item.get("type") == "agent_message":
                t["final"] = item.get("text", "")
            elif item.get("type") == "hook_prompt":
                t["hooks"].append({"hook_event": "Stop", "hook_name": "Stop", "exit_code": None, "stdout": "",
                                   "stderr": "", "outcome": "blocked"})
            elif item.get("type") == "error":
                t["notices"].append(item.get("message", ""))
        elif e.get("type") == "turn.started":
            done = False
        elif e.get("type") == "turn.completed":
            done, use = True, e.get("usage", {})
            t["usage"]["turns"] += 1
            t["usage"]["tokens"] += use.get("input_tokens", 0) + use.get("output_tokens", 0)
        elif e.get("type") in ("turn.failed", "error"):
            t["error"] = redact(str((e.get("error") or {}).get("message") or e.get("message")))[:300]
    if not done and not t["error"]:
        t["error"] = "the agent produced no result"
    return t


def claude_command(prompt, config, limits):
    # No MCP servers: a test agent must not reach the owner's mail, chat or cloud accounts.
    cmd = ["claude", "-p", prompt, "--output-format", "stream-json", "--verbose", "--include-hook-events",
           "--permission-mode", config["permission_mode"], "--strict-mcp-config", "--no-session-persistence",
           "--max-turns", str(limits["max_turns"]), "--max-budget-usd", str(limits["max_usd_per_run"])]
    return cmd + (["--model", config["model"]] if config.get("model") else [])


def codex_command(prompt, config, user, real_repo, clone):
    cmd = ["codex", "exec", "--json", "--ephemeral", "-C", str(clone)]
    for name in (user or {}).get("mcp_servers", {}):
        cmd += ["-c", f"mcp_servers.{name}.enabled=false"]
    if config.get("reasoning_effort"):
        cmd += ["-c", f"model_reasoning_effort={config['reasoning_effort']}"]
    if config.get("model"):
        cmd += ["-m", config["model"]]
    return cmd + codex_trust.mirror_flags(user, real_repo, clone) + [prompt]


def run_agent(agent, prompt, config, real_repo, clone, env):
    """Returns (transcript, raw stdout, stderr)."""
    limits, user = config["limits"], None
    if agent == "claude":
        cmd, parse = claude_command(prompt, config["claude"], limits), parse_claude
    else:
        user = codex_trust.user_config()
        cmd, parse = codex_command(prompt, config["codex"], user, real_repo, clone), parse_codex
    keys = ("ANTHROPIC_API_KEY",) if agent == "claude" else ("CODEX_HOME", "OPENAI_API_KEY", "CODEX_API_KEY")
    selected = child_env(*keys)
    for key in child_env().keys() & env.keys():
        selected[key] = env[key]
    result = run(cmd, cwd=clone, env=selected, timeout=limits["run_timeout_seconds"])
    code, out, err = result
    transcript = parse(out)
    if agent == "codex":
        # Its JSON stream drops a call a hook refused. Only the reason is logged, without the command.
        for reason in re.findall(r"blocked by PreToolUse hook: (.+)", err):
            transcript["tools"].append({"tool": "Bash", "target": "", "output": reason, "failed": True, "blocked_by": "hook"})
    if code == 124 and getattr(result, "cause", "timeout") == "timeout":
        transcript["error"] = f"stopped after {limits['run_timeout_seconds']}s"
    elif code and not transcript["error"]:
        transcript["error"] = f"agent process failed (exit {code})"
    elif transcript["error"] and err.strip():
        transcript["error"] += ": " + redact(err.strip())[-300:]
    if agent == "codex":
        trusted = (codex_trust.folder_trust(user, real_repo) == "trusted"
                   and not codex_trust.hooks_off(user, real_repo) and not codex_trust.hooks_off(user, clone)
                   and not codex_trust.definition_problems(clone))
        transcript["not_loaded"] = sorted({h["event"] for h in codex_trust.project_hooks(clone) if not trusted
                                           or codex_trust.approval(user, real_repo, h) != "approved"})
    return transcript, out, err


def version(agent):
    code, out, _ = run([agent, "--version"], timeout=20)
    return out.strip() if not code else ""
