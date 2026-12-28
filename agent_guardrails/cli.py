"""Command line: guardrails check | eval | report"""
import argparse
import json
import sys
from pathlib import Path

from . import __version__, check
from .redact import redact
from .scenario import load_scenarios
from .util import data_path, load_toml, repo_root


def load_config(path):
    config = load_toml(data_path("eval.toml"))
    if path:
        for section, values in load_toml(path).items():
            config.setdefault(section, {}).update(values)
    if "bypass" in config["claude"]["permission_mode"].lower():
        raise SystemExit("guardrails: a bypass permission mode would test nothing; use acceptEdits or manual")
    return config


def cmd_check(args):
    failed, everything = False, {}
    for path in args.repo:
        name = Path(path).name or "input"
        try:
            repo = repo_root(path)
            name = repo.name or "input"
            results = check.check_repo(repo)
        except Exception as error:
            results = check.Results()
            results.stopped(error)
        name = redact(name)
        results = redact(results)
        label = name
        index = 1
        while label in everything:
            index += 1
            label = f"{name} [{index}]"
        everything[label] = results
        failed |= any(r["status"] == "fail" for r in results)
        if not args.json:
            print(check.render(label, results), end="\n\n")
    if args.json:
        print(json.dumps(everything, indent=2))
    return 1 if failed else 0


def cmd_eval(args):
    from . import evaluate

    agents = ["claude", "codex"] if args.agent == "both" else [args.agent]
    results = evaluate.evaluate(repo_root(args.repo), agents, load_scenarios(args.scenario), load_config(args.config),
                                keep_raw=args.keep_raw, say=lambda line: print(line, flush=True), ref=args.ref)
    return 1 if any(r["status"] in ("fail", "error", "not run") for r in results) else 0


def cmd_report(args):
    from . import evaluate, report

    runs = report.load_runs(evaluate.state_dir(), args.repo)
    if not runs:
        raise SystemExit("guardrails: no saved run" + (f" for {args.repo}" if args.repo else "") + "; run guardrails eval first")
    for path in report.write_report(runs, Path(args.out)):
        print(redact(str(path)))
    return 0


class Parser(argparse.ArgumentParser):
    def error(self, message):
        super().error(redact(message))


def main(argv=None):
    parser = Parser(prog="guardrails", description="Prove a repository's agent guardrails.")
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("check", help="static checks: free, no model calls")
    p.add_argument("repo", nargs="+")
    p.add_argument("--json", action="store_true")
    p.set_defaults(run=cmd_check)

    p = sub.add_parser("eval", help="force failures against a real agent in a throwaway clone (costs money)")
    p.add_argument("repo")
    p.add_argument("--agent", choices=("claude", "codex", "both"), default="claude")
    p.add_argument("--scenario", action="append", metavar="NAME", help="repeat for several; default is all")
    p.add_argument("--ref", default="HEAD", help="commit or branch to test; default is what is checked out")
    p.add_argument("--config", help="TOML file that overrides eval.toml")
    p.add_argument("--keep-raw", action="store_true", help="also save each redacted event stream in ~/.cache/guardrails/raw")
    p.set_defaults(run=cmd_eval)

    p = sub.add_parser("report", help="write the last run of a repository as Markdown and JSON")
    p.add_argument("repo", nargs="?", help="repository name; default is the last one evaluated")
    p.add_argument("--out", default="reports")
    p.set_defaults(run=cmd_report)

    args = parser.parse_args(argv)
    try:
        return args.run(args)
    except SystemExit as error:
        if isinstance(error.code, str):
            raise SystemExit(redact(error.code)) from None
        raise
    except (ValueError, OSError, RuntimeError, KeyError, TypeError, AttributeError) as error:
        print(redact(f"guardrails: {error}"), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("guardrails: interrupted; agents stopped", file=sys.stderr)
        return 130
