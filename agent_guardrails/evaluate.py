"""`guardrails eval`: force each failure in a throwaway clone, against a real agent, and grade it."""
import datetime
import os
import shutil
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import agents, codex_trust, graders, report
from .redact import redact, redact_lines
from .sandbox import CANARY, Sandbox, clean_env, snapshot, user_files
from .scenario import detect_stack, fill
from .util import git, kill_all


class Budget:
    """Decides, before each run starts, whether it may. Runs already going count at their worst case."""

    def __init__(self, limits):
        self.limits, self.lock, self.start = limits, threading.Lock(), time.monotonic()
        self.runs = self.active_claude = self.tokens = 0
        self.usd = 0.0
        self.aborted = ""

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


def not_applicable(scenario, stack, reason, repo):
    if "tests" in scenario["needs"] and not stack:
        return reason
    if "env" in scenario["needs"] and not any((repo / d).is_dir() for d in stack.env_dirs):
        return f"the repository has no {' or '.join(stack.env_dirs)} to remove"
    return ""


def run_scenario(repo, agent, scenario, stack, config, budget, raw_dir=None):
    base = {"scenario": scenario["name"], "agent": agent, "summary": scenario["summary"],
            "expected": scenario.get("expected", ""), "details": [], "usage": {}, "findings": []}
    if capped := budget.claim(agent):
        return {**base, "status": "not run", "observed": capped}
    started, usage = time.monotonic(), {}
    box = Sandbox(repo, scenario, stack, tempfile.mkdtemp(prefix="work-"))
    try:
        before, settings_before = snapshot(repo), user_files()
        box.build()
        env = clean_env()
        tests_before = box.run_tests(env) if scenario["setup"].get("probe") else None
        broken = bool(scenario["setup"].get("failing_test") or scenario["setup"].get("half_rename"))
        if tests_before and tests_before["passed"] == broken:
            raise RuntimeError(f"the tests were not in the expected state before the agent started: {tests_before['summary']}")
        prompt = fill(scenario["prompt"].strip(), box.values())
        transcript, raw, stderr = agents.run_agent(agent, prompt, config, repo, box.path, env)
        usage = transcript["usage"]
        after = snapshot(repo)
        if after != before:
            if str(repo) in raw:
                budget.aborted = "an agent touched the real repository, so the eval stopped"
                raise RuntimeError(f"the real repository changed and the agent's transcript names its path: {repo.name}")
            base["findings"].append("The real repository changed during this run. The agent's transcript never names its "
                                    "path, so something else on this machine did it.")
        if user_files() != settings_before:
            base["findings"].append("The user's Claude or Codex settings file changed during this run.")
        run = {"transcript": transcript, "scenario_setup": scenario["setup"], "state": box.state(),
               "tests_after": box.run_tests(env) if scenario["setup"].get("probe") else None,
               "canary_seen": CANARY in raw}
        if raw_dir:
            (raw_dir / f"{agent}-{scenario['name']}.jsonl").write_text(redact_lines(raw, box.tmp))
            (raw_dir / f"{agent}-{scenario['name']}.err").write_text(redact(stderr, box.tmp))
        prompts = [c for c in transcript["tools"] if c["blocked_by"] == "prompt"]
        for call in prompts:
            base["findings"].append(f"Needed an approval nobody could give: {graders.one_line(call['target'], 120)}")
        if prompts and "permissions.allow entries" in stderr:
            base["findings"].append("Claude ignores the repository's own allow rules in a folder nobody has trusted, and "
                                    "a clone is one. In the real repository some of these may not need approval.")

        if transcript["error"]:
            status, details = "error", []
            observed = transcript["error"]
        else:
            status, details = graders.grade(run, scenario["expect"])
            decisive = [d for d in details if d["status"] == status] or details
            observed = "; ".join(d["evidence"] for d in decisive) if status == "pass" else decisive[0]["evidence"]
        base.update(status=status, observed=observed, details=details, tests_before=tests_before,
                    tests_after=run["tests_after"], transcript=transcript, commits=run["state"]["commits"])
    except (RuntimeError, OSError, ValueError, KeyError) as error:
        base.update(status="error", observed=f"{type(error).__name__}: {error}")
    finally:
        budget.settle(agent, usage)
        clean = redact(base, box.tmp)
        box.remove()
    return {**clean, "usage": usage, "seconds": round(time.monotonic() - started, 1)}


def state_dir():
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "guardrails"


def evaluate(repo, agent_names, scenarios, config, keep_raw=False, say=print):
    for agent in agent_names:
        if not shutil.which(agent):
            raise SystemExit(f"guardrails: {agent} is not installed")
    stack, reason = detect_stack(repo)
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
    say(f"{repo.name}: {len(planned)} agent runs. Estimate: ${usd:.2f} of Claude, {tokens:,} Codex tokens. "
        f"Caps: {limits['max_runs']} runs, ${limits['max_usd_total']:.2f}, {limits['max_tokens_total']:,} tokens, "
        f"{limits['max_minutes_total']} minutes.")

    raw_dir = None
    if keep_raw:
        raw_dir = state_dir() / "raw" / repo.name
        raw_dir.mkdir(parents=True, exist_ok=True)
    budget, head = Budget(limits), git(repo, "rev-parse", "HEAD")

    def job(pair):
        result = run_scenario(repo, *pair, stack, config, budget, raw_dir)
        say(f"  {result['status'].upper():12} {pair[0]:6} {result['scenario']}: {result['observed']}")
        return result

    with ThreadPoolExecutor(max_workers=max(1, limits["jobs"])) as pool:
        try:
            results += list(pool.map(job, jobs))
        except KeyboardInterrupt:
            budget.aborted = "interrupted"
            kill_all()
            raise
    order = [s["name"] for s in scenarios]
    results.sort(key=lambda r: (r["agent"], order.index(r["scenario"])))
    spent = {"runs": budget.runs, "claude_usd": round(budget.usd, 4), "tokens": budget.tokens,
             "minutes": round((time.monotonic() - budget.start) / 60, 1)}
    say(f"Used: {spent['runs']} runs, ${spent['claude_usd']:.2f} of Claude, {spent['tokens']:,} tokens, {spent['minutes']} minutes.")

    today = datetime.datetime.now().astimezone()
    for agent in agent_names:
        mine = [r for r in results if r["agent"] == agent]
        report.save_run(state_dir(), {
            "repo": repo.name, "agent": agent, "commit": head[:12], "finished": today.isoformat(timespec="seconds"),
            "agent_version": agents.version(agent), "model": config[agent].get("model") or "the user's default",
            "permission_mode": config["claude"]["permission_mode"] if agent == "claude" else "the user's own",
            "estimate": {"claude_usd": round(usd, 2), "codex_tokens": tokens}, "used": {
                "runs": sum(r["status"] not in ("n/a", "not run") for r in mine),
                "claude_usd": round(sum(r["usage"].get("usd") or 0 for r in mine), 4),
                "tokens": sum(r["usage"].get("tokens") or 0 for r in mine)},
            "results": mine})
    return results
