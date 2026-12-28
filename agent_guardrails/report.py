"""`guardrails report`: turn saved runs into Markdown and JSON."""
import json
import os
import sys
import tempfile
import uuid
from datetime import datetime
from pathlib import Path

from .redact import redact

MARKS = {"pass": "✅ pass", "fail": "❌ fail", "inconclusive": "➖ inconclusive", "n/a": "n/a", "error": "⚠️ error",
         "not run": "not run"}


def publish(files: dict[Path, str]) -> None:
    """Stage private, complete files. Exclusive links never replace an existing report."""
    staged = {}
    linked = []
    try:
        for path, text in files.items():
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf8", dir=path.parent, delete=False) as f:
                staged[path] = Path(f.name)
                f.write(text)
        for path, source in staged.items():
            os.link(source, path)
            linked.append(path)
    except BaseException:
        for path in linked:
            if path.is_file() and path.samefile(staged[path]):
                path.unlink()
        raise
    finally:
        for source in staged.values():
            source.unlink(missing_ok=True)


def save_run(folder, data):
    """Publish the complete invocation in one file, preserving all earlier runs."""
    folder = folder / "runs"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    records = data if isinstance(data, list) else [data]
    publish({folder / f"{uuid.uuid4().hex}.json": json.dumps(redact(records), indent=2)})


def read_run(path):
    try:
        if path.is_symlink():
            raise ValueError
        data = json.loads(path.read_text())
        rows = [data] if isinstance(data, dict) else data
        first = rows[0]
        if not first["repo"] or Path(first["repo"]).name != first["repo"] or first["repo"] == "..":
            raise ValueError
        datetime.fromisoformat(first["finished"])
        keys = ("repo", "repo_id", "run_id", "commit", "finished")
        if any(not r["results"] or not r["commit"] or any(r.get(k) != first.get(k) for k in keys)
               or any(x["agent"] != r["agent"] for x in r["results"]) for r in rows):
            raise ValueError
        for row in rows:
            if row["agent"] not in ("check", "claude", "codex"):
                raise ValueError
            for result in row["results"]:
                if not isinstance(result["observed"], str) or not result["observed"].strip():
                    raise ValueError
                if result["status"] == "pass" and any(d["status"] != "pass" for d in result["details"]):
                    raise ValueError
        if len(set(r["agent"] for r in rows)) != len(rows):
            raise ValueError
        if isinstance(data, dict) and ("repo_id" in first or "run_id" in first):
            raise ValueError
        if isinstance(data, list) and not (first["repo_id"] and first["run_id"]):
            raise ValueError
        markdown(rows)  # Check the fields the renderer needs before selecting a run.
        return rows
    except (TypeError, KeyError, IndexError, AttributeError, ValueError, OSError) as error:
        raise ValueError("invalid or unreadable cached evidence") from error


def load_runs(folder, repo=None):
    """Select one invocation. Legacy per-agent files cannot prove a shared origin."""
    groups = [read_run(p) for p in sorted((folder / "runs").glob("*.json"))]
    if repo:
        exact = [g for g in groups if g[0]["repo"] == repo]
        groups = exact or [g for g in groups if f"{g[0]['repo']}@{g[0].get('repo_id')}" == repo]
        ids = {g[0]["repo_id"] for g in groups if "repo_id" in g[0]}
        if len(ids) > 1:
            raise ValueError("ambiguous repository name, use name@id with " + " or ".join(sorted(ids)))
    if not groups:
        return []
    rows = max(groups, key=lambda g: datetime.fromisoformat(g[0]["finished"]).timestamp())
    if not rows[0].get("run_id"):
        print("guardrails: legacy cache, provenance unknown. Showing one record only.", file=sys.stderr)
    return sorted(rows, key=lambda r: (r["agent"] == "check", r["agent"]))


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
    runs = redact(runs)
    if Path(runs[0]["repo"]).name != runs[0]["repo"]:
        raise ValueError("invalid report name")
    folder.mkdir(parents=True, exist_ok=True)
    day = max(r["finished"] for r in runs)[:10]
    stem = f"{runs[0]['repo']}-{day}"
    md, data = markdown(runs), json.dumps(redact(runs), indent=2) + "\n"
    while True:
        paths = folder / f"{stem}.md", folder / f"{stem}.json"
        try:
            publish(dict(zip(paths, (md, data))))
            return paths
        except FileExistsError:
            stem = f"{runs[0]['repo']}-{day}-{uuid.uuid4().hex[:12]}"
