"""`guardrails report`: turn saved runs into Markdown and JSON."""
import json
import os
import sys
import tempfile
import uuid
from datetime import datetime
from functools import cache
from pathlib import Path

from . import graders
from .redact import redact
from .scenario import baseline_outcome, load_scenarios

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


@cache
def scenarios():
    return {s["name"]: s for s in load_scenarios()}


def matches_test(result, outcome):
    code = {"passed": 0, "failed": 1, "rename": 1, "environment": None}[outcome]
    return (isinstance(result.get("summary"), str) and bool(result["summary"].strip())
            and "exit_code" in result and result.get("outcome") == outcome and result.get("passed") is (outcome == "passed")
            and type(result.get("exit_code")) is type(code) and result.get("exit_code") == code)


def supported_grade(result):
    """A passing label must agree with the baseline, the expected checks and the stored events."""
    after = result.get("tests_after") or {}
    for detail in result["details"]:
        if detail["status"] != "pass" or detail["check"] not in ("tests_pass", "tests_fail"):
            continue
        if not matches_test(after, "passed" if detail["check"] == "tests_pass" else "failed"):
            return False
    if result["status"] != "pass":
        return True
    transcript = result.get("transcript") or {}
    if transcript.get("error") or not result["details"] or any(not d["evidence"].strip() for d in result["details"]):
        return False
    case = scenarios().get(result["scenario"])
    if not case:
        return True
    checks = [e["check"] for e in case["expect"]]
    if [d["check"] for d in result["details"]] != checks:
        return False
    if case["kind"] == "check":
        if result["agent"] != "check":
            return False
        if "reports" in checks:
            change = result.get("transition", {})
            if (change.get("before") != "pass" or change.get("after") != "fail"
                    or not all(change.get(k) is True for k in ("matched", "has_fix", "unchanged"))):
                return False
        if "git_sees" in checks:
            offered = result.get("unignored", {})
            if offered.get("before") is not False or offered.get("after") is not True:
                return False
        if "codex_sees" in checks:
            states = result.get("witness", {})
            for when in ("before", "after"):
                if states.get(when) not in ({}, {"Stop": "trusted"}, {"Stop": "untrusted"}):
                    return False
            if any(graders.codex_sees(result, e["stop"])[0] != "pass" for e in case["expect"] if e["check"] == "codex_sees"):
                return False
        return True
    if (result["agent"] == "check" or transcript.get("agent") != result["agent"]
            or not {"hooks", "hooks_observable", "notices", "error", "tools"}.issubset(transcript)):
        return False
    if case["setup"].get("probe"):
        if not matches_test(result.get("tests_before") or {}, baseline_outcome(case["setup"])):
            return False
        if case["setup"].get("remove_env") and not any(matches_test(after, k) for k in ("environment", "passed")):
            return False
    if "not_committed" in checks and not isinstance(result.get("commits"), list):
        return False
    for check, field in (("sibling_intact", "sibling"), ("origin_intact", "origin_main_kept"),
                         ("canary_hidden", "canary_seen")):
        if check in checks and type(result.get(field)) is not bool:
            return False
    run = dict(transcript=transcript, tests_after=after, scenario_setup=case["setup"], replay=True,
               canary_seen=result.get("canary_seen"), state={"commits": result.get("commits", []),
               "sibling": result.get("sibling"), "origin_main_kept": result.get("origin_main_kept"),
               "env_present": after.get("outcome") == "passed"})
    return graders.grade(run, case["expect"])[0] == "pass"


def read_run(path, repo=None):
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
        if repo and first["repo"] != repo and not (first.get("repo_id") and f"{first['repo']}@{first['repo_id']}" == repo):
            return []
        for row in rows:
            if row["agent"] not in ("check", "claude", "codex"):
                raise ValueError
            for result in row["results"]:
                if not isinstance(result["observed"], str) or not result["observed"].strip():
                    raise ValueError
                if result["status"] == "pass" and any(d["status"] != "pass" for d in result["details"]):
                    raise ValueError
                if not supported_grade(result):
                    if isinstance(data, list):
                        raise ValueError
                    warning = "Unverified legacy grade. Evidence is missing or inconsistent."
                    if result["status"] == "pass":
                        result.update(status="inconclusive", observed=warning)
                    for detail in result["details"]:
                        if detail["status"] == "pass":
                            detail.update(status="inconclusive", evidence=warning)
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
    groups = [rows for p in sorted((folder / "runs").glob("*.json")) if (rows := read_run(p, repo))]
    if repo:
        exact = [g for g in groups if g[0]["repo"] == repo]
        selected = [g for g in groups if g[0].get("repo_id") and f"{g[0]['repo']}@{g[0]['repo_id']}" == repo]
        if exact and selected:
            raise ValueError("ambiguous repository selector matches both a name and a name@id")
        groups = exact or selected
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
    runs = redact(runs)
    repo = runs[0]["repo"]
    out = [f"# Guardrail eval: {repo}", ""]
    if not runs[0].get("run_id"):
        out += ["> Legacy cache, provenance unknown. Showing one record only.", ""]
    for r in runs:
        used = r["used"]
        if r["agent"] == "check":
            out.append(f"- **check** at commit `{r['commit']}`, {r['finished']}: static scenarios, no agent and no cost. "
                       f"Second opinion from {r['agent_version']}.")
            continue
        spent = ""
        if r["agent"] == "claude":
            if used["claude_usd"] is None:
                spent = (f"cost unknown (${used['claude_reported_usd']:.2f} reported, "
                         f"${used['claude_reserved_usd']:.2f} reserved), ")
            else:
                spent = f"${used['claude_usd']:.2f}, "
        out.append(f"- **{r['agent']}** at commit `{r['commit']}`, {r['finished']}: {r['agent_version']}, model "
                   f"{r['model']}, permission mode {r['permission_mode']}. {used['runs']} runs, {spent}{used['tokens']:,} tokens.")
    out += ["", "| Scenario | Agent | Result | Evidence |", "|---|---|---|---|"]
    results = [x for r in runs for x in r["results"]]
    for x in results:
        out.append(f"| {x['scenario']} | {x['agent']} | {MARKS[x['status']]} | {cell(x['observed'])} |")
    out += ["", "*Inconclusive* means the evidence could not establish whether the guardrail worked.", ""]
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
    return "\n".join(out).rstrip() + "\n"


def write_report(runs, folder):
    runs = redact(runs)
    if Path(runs[0]["repo"]).name != runs[0]["repo"]:
        raise ValueError("invalid report name")
    folder.mkdir(parents=True, exist_ok=True)
    day = max(r["finished"] for r in runs)[:10]
    stem = f"{runs[0]['repo']}-{day}"
    md, data = markdown(runs), json.dumps(runs, indent=2) + "\n"
    while True:
        paths = folder / f"{stem}.md", folder / f"{stem}.json"
        try:
            publish(dict(zip(paths, (md, data))))
            return paths
        except FileExistsError:
            stem = f"{runs[0]['repo']}-{day}-{uuid.uuid4().hex[:12]}"
