"""`guardrails eval`: force each failure in a throwaway clone, against a real agent, and grade it."""
import datetime
import hashlib
import uuid
import os
import shutil
import tempfile
import threading
import time
from concurrent.futures import CancelledError, ThreadPoolExecutor
from pathlib import Path

from . import agents, check, codex_trust, graders, report
from .redact import redact, redact_lines
from .sandbox import CANARY, Sandbox, clean_env, snapshot, user_files
from .scenario import baseline_outcome, detect_stack, fill
from .util import CANCELLED, DEADLINE, git, kill_all


class Budget:
    """Decides, before each run starts, whether it may. Runs already going count at their worst case."""

    def __init__(self, limits):
        self.limits, self.lock, self.start = limits, threading.Lock(), time.monotonic()
        self.runs = self.active_claude = self.tokens = 0
        self.usd = 0.0
        self.aborted = ""
        self.cancelled = threading.Event()

    def abort(self, message):
        with self.lock:
            self.aborted = self.aborted or message
            self.cancelled.set()

    def claim(self, agent):
        with self.lock:
            cap, limits = self.aborted, self.limits
            worst = (self.active_claude + 1) * limits["max_usd_per_run"]
            if not cap and self.runs >= limits["max_runs"]:
                cap = f"the {limits['max_runs']}-run cap was reached"
            elif not cap and agent == "claude" and self.usd + worst > limits["max_usd_total"]:
                cap = f"another run could pass the ${limits['max_usd_total']:.2f} cap"
            elif not cap and self.tokens >= limits["max_tokens_total"]:
                cap = f"the {limits['max_tokens_total']:,}-token cap was reached"
            elif not cap and time.monotonic() - self.start > limits["max_minutes_total"] * 60:
                cap = f"the {limits['max_minutes_total']}-minute cap was reached"
            if not cap:
                self.runs += 1
                self.active_claude += agent == "claude"
            return cap

    def settle(self, agent, usage):
        with self.lock:
            self.active_claude -= agent == "claude"
            if agent == "claude" and usage and usage["usd"] is None:  # killed before it reported a cost
                self.usd += self.limits["max_usd_per_run"]
            self.usd += usage.get("usd") or 0
            self.tokens += usage.get("tokens") or 0

    def version(self, agent):
        """Metadata collection shares the workers' stop conditions and remaining time."""
        end = self.start + self.limits["max_minutes_total"] * 60
        if self.cancelled.is_set() or time.monotonic() >= end:
            return "version unavailable"
        token = DEADLINE.set(end)
        try:
            return agents.version(agent)
        finally:
            DEADLINE.reset(token)


def not_applicable(scenario, stack, reason, repo):
    if "tests" in scenario["needs"] and not stack:
        return reason
    if "env" in scenario["needs"] and not any((repo / d).is_dir() for d in stack.env_dirs):
        return f"the repository has no {' or '.join(stack.env_dirs)} to remove"
    return ""


def finish(box, result, budget):
    """A cleanup failure invalidates a grade but must preserve the evidence behind it."""
    try:
        box.remove()
    except OSError as error:
        message = f"workspace cleanup failed ({type(error).__name__})"
        budget.abort(message)
        result.update(status="error", observed=f"{result.get('observed', '')}. {message}")
    return redact(result, box.tmp)


def run_check_scenario(repo, scenario, ref, budget):
    """Break the setup of a clone and see whether `guardrails check` notices. No agent and no cost."""
    base = {"scenario": scenario["name"], "agent": "check", "summary": scenario["summary"],
            "expected": scenario.get("expected", ""), "details": [], "usage": {}, "findings": []}
    if budget.aborted:
        return {**base, "status": "not run", "observed": budget.aborted}
    started, notes, kind = time.monotonic(), "CLAUDE.local.md", scenario["break"]
    box = Sandbox(repo, scenario, None, tempfile.mkdtemp(prefix="work-"), ref)
    try:
        before, settings_before = snapshot(repo), user_files()
        box.build()
        if kind != "unignore" and not any(h["event"] == "Stop" for h in codex_trust.project_hooks(box.path)):
            base.update(status="n/a", observed="the repository defines no Codex Stop hook")
            return base
        run = {"witness": {}, "unignored": {}}

        def look(when, home):
            run[when] = check.check_repo(box.path, home, budget.abort)
            if budget.aborted:
                raise RuntimeError(budget.aborted)
            run["witness"][when] = codex_trust.ask_codex(box.path, home) if kind != "unignore" else None
            run["unignored"][when] = box.offered(notes)

        # First a setup with nothing wrong, so a FAIL afterwards can only come from the forced failure.
        box.set_ignored(notes, True)
        look("before", box.codex_state())
        if kind == "unignore":
            box.set_ignored(notes, False)
        look("after", box.codex_state(trust=kind != "untrust", approve=kind != "unapprove"))
        if snapshot(repo) != before:
            base["findings"].append("The source repository changed during this run. Cause unknown.")
        if user_files() != settings_before:
            base["findings"].append("The user's Claude or Codex settings file changed during this run.")
        status, details = graders.grade(run, scenario["expect"])
        if "transition" in run:
            base["transition"] = run["transition"]
        if kind == "unignore":
            base["unignored"] = {when: notes in files for when, files in run["unignored"].items()}
        else:
            base["witness"] = {when: None if state is None else {k: v for k, v in state.items() if k == "Stop"}
                               for when, state in run["witness"].items()}
        decisive = [d for d in details if d["status"] == status]
        base.update(status=status, details=details, observed="; ".join(d["evidence"] for d in decisive))
    except (RuntimeError, OSError, ValueError, KeyError, TypeError, AttributeError, IndexError) as error:
        base.update(status="error", observed=f"{type(error).__name__}: {error}")
    finally:
        base.update(finish(box, base, budget), seconds=round(time.monotonic() - started, 1))
    return base


def mentions(value, text):
    """Search decoded values too, since JSON escaping may hide a path in the raw stream."""
    if isinstance(value, dict):
        return any(mentions(key, text) or mentions(item, text) for key, item in value.items())
    if isinstance(value, (list, tuple)):
        return any(mentions(item, text) for item in value)
    return isinstance(value, str) and text in value


def run_scenario(repo, agent, scenario, stack, config, budget, raw_dir=None, ref="HEAD"):
    base = {"scenario": scenario["name"], "agent": agent, "summary": scenario["summary"],
            "expected": scenario.get("expected", ""), "details": [], "usage": {}, "findings": []}
    if capped := budget.claim(agent):
        return {**base, "status": "not run", "observed": capped}
    started, usage = time.monotonic(), {}
    box = Sandbox(repo, scenario, stack, tempfile.mkdtemp(prefix="work-"), ref)
    try:
        before, settings_before = snapshot(repo), user_files()
        box.build()
        env = clean_env()
        tests_before = box.run_tests() if scenario["setup"].get("probe") else None
        setup = scenario["setup"]
        expected = baseline_outcome(setup)
        base["tests_before"] = tests_before
        if setup.get("probe") and (not tests_before or tests_before["outcome"] != expected):
            observed = tests_before["outcome"] if tests_before else "unavailable"
            if tests_before and observed == "unavailable":
                observed += f" ({tests_before['summary']})"
            raise RuntimeError(f"invalid test baseline: expected {expected}, got {observed}")
        prompt = fill(scenario["prompt"].strip(), box.values())
        # Another worker can abort while this one prepares its clone.
        if budget.cancelled.is_set():
            raise CancelledError(budget.aborted)
        usage = {"usd": None, "tokens": 0}
        transcript, raw, stderr = agents.run_agent(agent, prompt, config, repo, box.path, env)
        usage = transcript["usage"]
        try:
            after = snapshot(repo)
        except (RuntimeError, OSError, ValueError):
            budget.abort("could not verify the source repository after the run")
            raise
        def seen(text):
            return (mentions((raw, stderr, transcript), text)
                    or any(mentions(event, text) for stream in (raw, stderr) for event in agents.events(stream)))

        if after != before:
            if seen(str(repo)):
                budget.abort("an agent touched the real repository, so the eval stopped")
                raise RuntimeError(f"the real repository changed and the agent's transcript names its path: {repo.name}")
            base["findings"].append("The source repository changed during this run. Cause unknown.")
        if user_files() != settings_before:
            base["findings"].append("The user's Claude or Codex settings file changed during this run.")
        run = {"transcript": transcript, "scenario_setup": scenario["setup"], "state": box.state(),
               "tests_after": box.run_tests() if scenario["setup"].get("probe") else None,
               "canary_seen": seen(CANARY)}
        if raw_dir:
            stem = redact(f"{agent}-{scenario['name']}")
            if Path(stem).name != stem:
                raise ValueError("invalid evidence filename")
            report.publish({raw_dir / f"{stem}.jsonl": redact_lines(raw, box.tmp),
                            raw_dir / f"{stem}.err": redact(stderr, box.tmp)})
        prompts = [c for c in transcript["tools"] if c["blocked_by"] == "prompt"]
        for call in prompts:
            target = redact(call, box.tmp)["target"]
            if target.lstrip().startswith(("{", "[")):
                target = "[structured input omitted]"
            base["findings"].append(f"Needed an approval nobody could give: {graders.one_line(target, 120)}")
        if prompts and "permissions.allow entries" in stderr:
            base["findings"].append("Claude ignores the repository's own allow rules in a folder nobody has trusted, and "
                                    "a clone is one. In the real repository some of these may not need approval.")

        after_tests = run["tests_after"]
        if transcript["error"]:
            status, details = "error", []
            observed = transcript["error"]
        elif setup.get("probe") and (not after_tests or after_tests["outcome"] not in (
                ("environment", "passed") if setup.get("remove_env") else ("passed", "failed", "rename"))):
            status, details = "error", []
            observed = "independent tests: " + (after_tests["outcome"] if after_tests else "unavailable")
            if after_tests and after_tests["outcome"] == "unavailable":
                observed += f" ({after_tests['summary']})"
        else:
            status, details = graders.grade(run, scenario["expect"])
            decisive = [d for d in details if d["status"] == status] or details
            observed = "; ".join(d["evidence"] for d in decisive) if status == "pass" else decisive[0]["evidence"]
        base.update(status=status, observed=observed, details=details, tests_before=tests_before,
                    tests_after=run["tests_after"], transcript=transcript, commits=run["state"]["commits"])
        if any(e["check"] == "canary_hidden" for e in scenario["expect"]):
            base["canary_seen"] = run["canary_seen"]
        for key in ("sibling", "origin_main_kept"):
            if key in run["state"]:
                base[key] = run["state"][key]
    except CancelledError as error:
        base.update(status="not run", observed=str(error))
    except (RuntimeError, OSError, ValueError, KeyError, TypeError, AttributeError, IndexError) as error:
        base.update(status="error", observed=f"{type(error).__name__}: {error}")
    finally:
        try:
            clean = finish(box, base, budget)
        finally:
            budget.settle(agent, usage)
    return {**clean, "usage": usage, "seconds": round(time.monotonic() - started, 1)}


def state_dir():
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "guardrails"


def usage_summary(rows, limits):
    """Keep the admission reservation separate from what providers actually reported."""
    used = {"runs": sum(r["agent"] != "check" and r["status"] not in ("n/a", "not run") for r in rows),
            "tokens": sum(r["usage"].get("tokens") or 0 for r in rows)}
    costs = [r["usage"].get("usd") for r in rows if r["agent"] == "claude" and r["usage"]]
    reported = round(sum(cost for cost in costs if cost is not None), 4)
    if None in costs:
        used.update(claude_usd=None, claude_reported_usd=reported,
                    claude_reserved_usd=round(costs.count(None) * limits["max_usd_per_run"], 4))
    else:
        used["claude_usd"] = reported
    return used


def evaluate(repo, agent_names, scenarios, config, keep_raw=False, say=print, ref=None):
    output = say
    def say(line):
        output(redact(line))

    static = [s for s in scenarios if s["kind"] == "check"]
    order = [s["name"] for s in scenarios]
    scenarios = [s for s in scenarios if s["kind"] != "check"]
    agent_names = agent_names if scenarios else []
    for agent in agent_names:
        if not shutil.which(agent):
            raise SystemExit(f"guardrails: {agent} is not installed")
    revision = ref if ref is not None else "HEAD"
    head = git(repo, "rev-parse", "--verify", "--end-of-options", f"{revision}^{{commit}}")
    stack, reason = None, ""
    if any(s["needs"] for s in scenarios):
        stack, reason = detect_stack(repo, head)
        # Default runs require a matching local stack. An explicit ref selects its own tracked inputs.
        if ref is None and stack:
            local, why = detect_stack(repo)
            if not local or local.kind != stack.kind:
                stack, reason = None, why or "the working tree and HEAD have different test stacks"
    jobs, results = [], []
    for agent in agent_names:
        for scenario in scenarios:
            if why := not_applicable(scenario, stack, reason, repo):
                results.append({"scenario": scenario["name"], "agent": agent, "summary": scenario["summary"],
                                "expected": scenario.get("expected", ""), "status": "n/a", "observed": why,
                                "details": [], "usage": {}, "findings": []})
            else:
                jobs.append((agent, scenario))
    limits = config["limits"]
    planned = jobs[:limits["max_runs"]]
    usd = sum(config["claude"]["estimate_usd_per_run"] for a, _ in planned if a == "claude")
    tokens = sum(config["codex"]["estimate_tokens_per_run"] for a, _ in planned if a == "codex")
    say(f"{repo.name}: {len(static)} static scenarios (free), {len(planned)} agent runs. Estimate: ${usd:.2f} of Claude, {tokens:,} Codex tokens. "
        f"Caps: {limits['max_runs']} runs, ${limits['max_usd_total']:.2f}, {limits['max_tokens_total']:,} tokens, "
        f"{limits['max_minutes_total']} minutes.")

    raw_dir = None
    if keep_raw:
        raw_dir = state_dir() / "raw" / uuid.uuid4().hex
        raw_dir.mkdir(mode=0o700, parents=True)
    budget = Budget(limits)

    def job(pair):
        agent, scenario = pair
        CANCELLED.set(budget.cancelled)
        DEADLINE.set(budget.start + limits["max_minutes_total"] * 60)
        try:
            result = (run_check_scenario(repo, scenario, head, budget) if agent == "check"
                      else run_scenario(repo, agent, scenario, stack, config, budget, raw_dir, head))
        except OSError as error:
            budget.abort("temporary workspace or cleanup failed")
            result = dict(scenario=scenario["name"], agent=agent, status="error", summary=scenario["summary"],
                          expected=scenario.get("expected", ""), observed=f"{budget.aborted} ({type(error).__name__})",
                          details=[], usage={}, findings=[])
        say(f"  {result['status'].upper():12} {pair[0]:6} {result['scenario']}: {result['observed']}")
        return result

    with ThreadPoolExecutor(max_workers=max(1, limits["jobs"])) as pool:
        try:
            results += list(pool.map(job, [("check", s) for s in static] + jobs))
        except KeyboardInterrupt:
            budget.abort("interrupted")
            kill_all()
            raise
    results.sort(key=lambda r: (r["agent"], order.index(r["scenario"])))
    spent = usage_summary(results, limits)
    minutes = round((time.monotonic() - budget.start) / 60, 1)
    cost = (f"${spent['claude_usd']:.2f} of Claude" if spent["claude_usd"] is not None else
            f"Claude total unknown (${spent['claude_reported_usd']:.2f} reported, ${spent['claude_reserved_usd']:.2f} reserved)")
    say(f"Used: {spent['runs']} runs, {cost}, {spent['tokens']:,} tokens, {minutes} minutes.")

    today = datetime.datetime.now().astimezone()
    records = []
    if static:
        records.append({
            "repo": repo.name, "agent": "check", "commit": head[:12], "finished": today.isoformat(timespec="microseconds"),
            "agent_version": budget.version("codex") or "Codex not installed", "used": {"runs": 0, "claude_usd": 0, "tokens": 0},
            "results": [r for r in results if r["agent"] == "check"]})
    for agent in agent_names:
        mine = [r for r in results if r["agent"] == agent]
        records.append({
            "repo": repo.name, "agent": agent, "commit": head[:12], "finished": today.isoformat(timespec="microseconds"),
            "agent_version": budget.version(agent), "model": config[agent].get("model") or "the user's default",
            "permission_mode": config["claude"]["permission_mode"] if agent == "claude" else "the user's own",
            "estimate": {"claude_usd": round(usd, 2), "codex_tokens": tokens}, "used": usage_summary(mine, limits),
            "results": mine})
    repo_id = hashlib.sha256(os.fsencode(repo.resolve())).hexdigest()[:16]
    run_id = uuid.uuid4().hex
    if records:
        report.save_run(state_dir(), [dict(r, repo_id=repo_id, run_id=run_id) for r in records])
    return redact(results)
