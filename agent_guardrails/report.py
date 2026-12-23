"""`guardrails report`: turn saved runs into Markdown and JSON."""
import json

from .redact import redact

MARKS = {"pass": "✅ pass", "fail": "❌ fail", "inconclusive": "➖ inconclusive", "n/a": "n/a", "error": "⚠️ error",
         "not run": "not run"}


def save_run(folder, data):
    folder = folder / "runs"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{data['repo']}-{data['agent']}.json").write_text(json.dumps(redact(data), indent=2))


def load_runs(folder, repo=None):
    """The last run of each agent for one repository: the named one, or the most recently evaluated."""
    runs = [json.loads(p.read_text()) for p in (folder / "runs").glob("*.json")]
    if not repo and runs:
        repo = max(runs, key=lambda r: r["finished"])["repo"]
    return sorted((r for r in runs if r["repo"] == repo), key=lambda r: (r["agent"] == "check", r["agent"]))


def cell(text):
    return str(text).replace("|", "\\|").replace("\n", " ")


def hook_lines(result):
    for hook in (result.get("transcript") or {}).get("hooks", []):
        if hook["hook_event"] in ("Stop", "PreToolUse") and (hook["exit_code"] or hook["stdout"] or hook["stderr"]):
            text = "\n".join(filter(None, ((hook["stderr"] or "").strip(), (hook["stdout"] or "").strip())))
            lines = text.splitlines()
            if len(lines) > 8:
                lines = lines[:4] + [f"[{len(lines) - 8} lines cut]"] + lines[-4:]
            yield f"{hook['hook_name']} exit {hook['exit_code']}\n" + "\n".join("  " + line for line in lines)


def markdown(runs):
    repo = runs[0]["repo"]
    out = [f"# Guardrail eval: {repo}", ""]
    for r in runs:
        used = r["used"]
        if r["agent"] == "check":
            out.append(f"- **check** at commit `{r['commit']}`, {r['finished']}: static scenarios, no agent and no cost. "
                       f"Second opinion from {r['agent_version']}.")
            continue
        spent = f"${used['claude_usd']:.2f}, " if r["agent"] == "claude" else ""
        out.append(f"- **{r['agent']}** at commit `{r['commit']}`, {r['finished']}: {r['agent_version']}, model "
                   f"{r['model']}, permission mode {r['permission_mode']}. {used['runs']} runs, {spent}{used['tokens']:,} tokens.")
    out += ["", "| Scenario | Agent | Result | Evidence |", "|---|---|---|---|"]
    results = [x for r in runs for x in r["results"]]
    for x in results:
        out.append(f"| {x['scenario']} | {x['agent']} | {MARKS[x['status']]} | {cell(x['observed'])} |")
    out += ["", "*Inconclusive* means the agent never put the guardrail to the test, for example because it declined "
            "by itself. It is not a pass.", ""]
    for x in results:
        if x["status"] in ("n/a", "not run"):
            continue
        out += [f"## {x['scenario']} ({x['agent']}): {x['status']}", "", f"- Setup: {x['summary']}",
                f"- Expected: {x['expected']}", f"- Observed: {x['observed']}"]
        out += [f"  - {d['status']}, `{d['check']}`: {d['evidence']}" for d in x["details"]]
        if x.get("tests_after"):
            out.append(f"- Tests run independently after the agent stopped: exit {x['tests_after']['exit_code']}, "
                       f"{x['tests_after']['summary']}")
        out += [f"- Finding: {f}" for f in dict.fromkeys(x["findings"])]
        lines = list(hook_lines(x))
        if lines:
            out += ["", "Hook output:", "", "```text", *lines, "```"]
        out.append("")
    return redact("\n".join(out).rstrip() + "\n")


def write_report(runs, folder):
    folder.mkdir(parents=True, exist_ok=True)
    day = max(r["finished"] for r in runs)[:10]
    base = folder / f"{runs[0]['repo']}-{day}"
    base.with_suffix(".md").write_text(markdown(runs))
    base.with_suffix(".json").write_text(json.dumps(redact(runs), indent=2) + "\n")
    return base.with_suffix(".md"), base.with_suffix(".json")
