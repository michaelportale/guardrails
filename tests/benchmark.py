"""Synthetic benchmark. Only pass a trusted Guardrails checkout as --baseline."""
import argparse
from collections import Counter
import json
import math
import os
from pathlib import Path
import platform
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
CASES = ("clean", "warning", "broken", "multiple", "large", "delay")


def worker(paths):
    """Measure the internal check separately in a fresh interpreter from the selected checkout."""
    from agent_guardrails import check, util
    counts, phases = Counter(), Counter()
    run = util.run

    def measured(cmd, *args, **kwargs):
        name = Path(cmd[0]).name
        counts[name] += 1
        start = time.perf_counter()
        try:
            return run(cmd, *args, **kwargs)
        finally:
            phases[name] += (time.perf_counter() - start) * 1000

    with patch.object(util, "run", measured), patch.object(check, "run", measured):
        start = time.perf_counter()
        rows = [check.check_repo(Path(p)) for p in paths]
        elapsed = (time.perf_counter() - start) * 1000
    print(json.dumps(dict(internal=elapsed, external=sum(phases.values()),
                          python=elapsed - sum(phases.values()), counts=counts, phases=phases, rows=rows)))


def environment(base):
    tools = base / "bin"
    tools.mkdir()
    for name in ("git", "gitleaks", "python3"):
        exe = sys.executable if name == "python3" else shutil.which(name)
        if not exe:
            raise RuntimeError(f"missing {name}")
        (tools / name).symlink_to(exe)
    env = dict(PATH=f"{tools}:/usr/bin:/bin", HOME=str(base), TMPDIR=str(base),
               GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, LANG="C",
               CODEX_HOME=str(base / "codex"), USER="benchmark", LOGNAME="benchmark",
               PYTHONDONTWRITEBYTECODE="1", PYTHONNOUSERSITE="1")
    if any(shutil.which(agent, path=env["PATH"]) for agent in ("claude", "codex")):
        raise RuntimeError("agent executable in benchmark path")
    return env


def workload(base, case):
    from tests.fixture_repo import build
    repo, env = build(base, broken=case == "broken")
    repos = [repo]
    if case == "warning":
        (repo / "CLAUDE.md").write_text("independent rules\n")
    if case == "multiple":
        other = base / "store"
        shutil.copytree(repo, other)
        config = Path(env["CODEX_HOME"]) / "config.toml"
        with config.open("a") as file:
            file.write(config.read_text().replace(str(repo), str(other)))
        repos.append(other)
    if case == "large":
        for i in range(1000):
            (repo / f"item-{i}.txt").write_text(f"item {i}\n" * 100)
        for args in (["add", "."], ["commit", "-qm", "more data"]):
            subprocess.run(["git", *args], cwd=repo, env=env, check=True)
    if case == "delay":
        path = repo / ".claude/hooks/stop.sh"
        path.write_text(path.read_text().replace("set -u", "set -u\nsleep 0.1"))
    tmp = base / "tmp"
    tmp.mkdir()
    return repos, dict(env, TMPDIR=str(tmp))


def sample(root, repos, env):
    def invoke(args):
        return subprocess.run(args, env=env, cwd=root, capture_output=True, text=True, timeout=180)

    tmp = Path(env["TMPDIR"])
    previous = set(tmp.iterdir())
    start = time.perf_counter()
    cli = invoke(["./bin/guardrails", "check", "--json", *repos])
    elapsed = (time.perf_counter() - start) * 1000
    source = ("import sys; sys.path.insert(0, '.'); "
              "from runpy import run_path; run_path(sys.argv[1])['worker'](sys.argv[2:])")
    proc = invoke([sys.executable, "-IBc", source, __file__, *repos])
    if proc.returncode or proc.stderr or cli.stderr:
        raise RuntimeError("unexpected diagnostics or worker failure")
    result = json.loads(proc.stdout)
    public = json.loads(cli.stdout)
    return dict(result, cli=elapsed, code=cli.returncode, public=public, cleanup=set(tmp.iterdir()) == previous)


def correct(case, result):
    from agent_guardrails.redact import redact

    groups = result["rows"]
    if list(result["public"]) != (["shop", "store"] if case == "multiple" else ["shop"]):
        return False
    if result["code"] != int(case == "broken") or not result["cleanup"]:
        return False
    if list(result["public"].values()) != redact(groups):
        return False
    order = json.loads((ROOT / "tests/fixtures/contracts-v1.json").read_text())["check_order"]
    for rows in groups:
        if any(list(row) != ["status", "name", "detail", "fix"] or not all(isinstance(v, str) for v in row.values())
               or not row["detail"].strip() for row in rows):
            return False
        if [r["name"] for r in rows] != order:
            return False
        bad = {r["name"]: r["status"] for r in rows if r["status"] != "pass"}
        if case == "broken":
            failures = (".gitignore", "CLAUDE.local.md ignore", "Claude Stop hook", "Codex hook approval",
                        "Hook scripts", "Hooks on a no-op", "Commit identity")
            expected = {key: "fail" for key in failures}
            expected.update({".claude/settings.json": "warn", "Codex deny rules": "warn"})
            if bad != expected:
                return False
        elif bad != ({"CLAUDE.md": "warn"} if case == "warning" else {}):
            return False
    return True


def distribution(values):
    return [round(statistics.median(values), 1), round(sorted(values)[math.ceil(.95 * len(values)) - 1], 1)]


def compare(roots, repos, env, case, pairs, warmups):
    samples = [[], []]
    equivalent = valid = cleanup = True
    for n in range(-warmups, pairs):
        pair = [None, None]
        for i in (n % 2, 1 - n % 2):
            row = pair[i] = sample(roots[i], repos, env)
            with patch.dict(os.environ, env, clear=True):
                valid &= correct(case, row)
            cleanup &= row["cleanup"]
            if n >= 0:
                samples[i].append(row)
        equivalent &= all(pair[0][k] == pair[1][k] for k in ("code", "rows", "public"))
    summary = dict(case=case, identical=equivalent, valid=valid, cleanup=cleanup, pairs=pairs)
    for name, group in zip(("before", "after"), samples):
        summary[name] = {k: distribution([x[k] for x in group]) for k in ("cli", "internal", "external", "python")}
        summary[name]["outcomes"] = dict(Counter(r["status"] for rows in group[0]["rows"] for r in rows))
        summary[name]["counts"] = group[0]["counts"]
        summary[name]["stable_counts"] = all(x["counts"] == group[0]["counts"] for x in group)
        summary[name]["phases"] = {k: distribution([x["phases"].get(k, 0) for x in group])
                                    for k in group[0]["phases"]}
    summary["paired_ms_saved"] = {k: round(statistics.median(a[k] - b[k] for a, b in zip(*samples)), 1)
                                  for k in ("internal", "cli")}
    return summary


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--baseline", required=True, type=Path)
    p.add_argument("--candidate", type=Path, default=ROOT, help="trusted checkout to compare (default: this one)")
    p.add_argument("--pairs", type=int, default=20)
    p.add_argument("--warmups", type=int, default=1)
    p.add_argument("--case", choices=CASES, action="append")
    args = p.parse_args()
    if args.pairs < 1 or args.warmups < 0:
        p.error("need positive pairs and nonnegative warmups")
    roots = args.baseline.resolve(), args.candidate.resolve()
    if any(not all((root / path).is_file() for path in ("bin/guardrails", "agent_guardrails/check.py"))
           for root in roots):
        p.error("both checkouts must contain the Guardrails launcher and Python check module")
    base = Path(tempfile.mkdtemp(prefix="guard-bench-")).resolve()
    ok = True
    try:
        with patch.dict(os.environ, environment(base), clear=True):
            versions = {name: subprocess.check_output([name, flag], text=True).splitlines()[0]
                        for name, flag in (("git", "--version"), ("bash", "--version"), ("gitleaks", "version"))}
            print(json.dumps(dict(versions, python=platform.python_version(), os=platform.platform())), flush=True)
            for case in args.case or CASES:
                repos, env = workload(base / case, case)
                summary = compare(roots, repos, env, case, args.pairs, args.warmups)
                print(json.dumps(summary), flush=True)
                ok &= summary["identical"] and summary["valid"] and summary["cleanup"]
    finally:
        try:
            shutil.rmtree(base)
        except OSError:
            print("benchmark cleanup failed", file=sys.stderr)
            ok = False
    return 0 if ok and not base.exists() else 1


if __name__ == "__main__":
    raise SystemExit(main())
