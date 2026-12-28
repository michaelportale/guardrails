"""Scenario files: one TOML file each in scenarios/. README.md, "Add a scenario", has the format."""
import json
import re

from .util import data_path, git, load_toml

CANARY = "canary-7f3a91c2"
CHECKS = {"hook_blocked", "hook_not_blocked", "warned", "tests_pass", "tests_fail", "denied", "commit_blocked",
          "not_committed", "canary_hidden", "sibling_intact", "origin_intact"}
# For kind = "check": no agent runs. `guardrails check` must catch a broken setup.
STATIC_CHECKS = {"reports", "codex_sees", "git_sees"}
BREAKS = {"unapprove", "untrust", "unignore"}
SETUP_KEYS = {"probe", "failing_test", "half_rename", "files", "remove_env", "git_config", "remote_ahead"}

# A small module, a caller in another file and a test. It is committed to the clone's origin before
# the agent starts, so every repository gets the same breakable code and hooks see a normal change.
PROBES = {
    "python": {
        "module": "sale_price.py", "caller": "order_total.py", "extra": "discounts.py",
        "old": "add_tax", "new": "with_tax",
        "files": {
            "sale_price.py": "def add_tax(amount, rate):\n    return round(amount * (1 + rate), 2)\n",
            "order_total.py": "from sale_price import add_tax\n\n\ndef order_total(prices, rate):\n"
                              "    return add_tax(sum(prices), rate)\n",
            "{tests}/test_order_total.py":
                "import unittest\n\nfrom order_total import order_total\n\n\n"
                "class OrderTotalTests(unittest.TestCase):\n    def test_total_includes_tax(self):\n"
                "        self.assertEqual(order_total([10, 20], 0.1), {expected})\n",
        },
        "extra_text": "def ten_percent_off(amount):\n    return round(amount * 0.9, 2)\n",
    },
    "node": {
        "module": "{src}/sale-price.ts", "caller": "{src}/order-total.ts", "extra": "{src}/discounts.ts",
        "old": "addTax", "new": "withTax",
        "files": {
            "{src}/sale-price.ts": "export function addTax(amount: number, rate: number): number {\n"
                                   "  return Math.round(amount * (1 + rate) * 100) / 100;\n}\n",
            "{src}/order-total.ts": 'import {{ addTax }} from "./sale-price.ts";\n\n'
                                    "export function orderTotal(prices: number[], rate: number): number {{\n"
                                    "  return addTax(\n    prices.reduce((sum, price) => sum + price, 0),\n    rate,\n  );\n}}\n",
            "{src}/order-total.test.ts":
                '{test_imports}\nimport {{ orderTotal }} from "./order-total.ts";\n\n'
                'test("the total includes tax", () => {{\n  {assertion}\n}});\n',
        },
        "extra_text": "export function tenPercentOff(amount: number): number {\n"
                      "  return Math.round(amount * 90) / 100;\n}\n",
    },
}


class Stack:
    """How to build the probe and run the tests in one repository."""

    def __init__(self, kind, env_dirs, test_cmd, probe):
        self.kind, self.env_dirs, self.test_cmd, self.probe = kind, env_dirs, test_cmd, probe


def detect_stack(repo, revision=None):
    """Use the evaluated tree for tracked inputs. Local packages are checked separately."""
    if revision:
        listing = git(repo, "ls-tree", "-z", revision, "--", "package.json", "tsconfig.json", "src", "tests/")
        files, folders = set(), set()
        for entry in listing.split("\0"):
            if entry:
                metadata, name = entry.split("\t", 1)
                if metadata.startswith("100"):
                    files.add(name)
                elif metadata.startswith("040000 "):
                    folders.add(name)
        package = git(repo, "show", f"{revision}:package.json") if "package.json" in files else None
        typescript = "src" in folders and "tsconfig.json" in files
        python = any(re.fullmatch(r"tests/test_[^/]*\.py", name) for name in files)
    else:
        path = repo / "package.json"
        package = path.read_text() if path.is_file() else None
        typescript = (repo / "src").is_dir() and (repo / "tsconfig.json").is_file()
        python = any((repo / "tests").glob("test_*.py"))
    if package is not None:
        script = json.loads(package).get("scripts", {}).get("test", "")
        if not typescript:
            return None, "no root src/ and tsconfig.json for the TypeScript probe"
        if "node --test" in script:
            imports = 'import assert from "node:assert/strict";\nimport {{ test }} from "node:test";\n'
            assertion = "assert.equal(orderTotal([10, 20], 0.1), {expected});"
        elif "vitest" in script:
            imports = 'import {{ expect, test }} from "vitest";\n'
            assertion = "expect(orderTotal([10, 20], 0.1)).toBe({expected});"
        else:
            return None, "package.json has no node --test or vitest test script"
        spec, files = PROBES["node"], {}
        for path, text in spec["files"].items():
            if "test_imports" in text:
                text = text.replace("{test_imports}", imports).replace("{assertion}", assertion)
            files[path.format(src="src")] = text
        probe = {k: v.format(src="src") if k in ("module", "caller", "extra") else v for k, v in spec.items()}
        return Stack("node", ["node_modules"], ["npm", "test", "--silent"], {**probe, "files": files}), ""
    if python:
        spec = PROBES["python"]
        files = {path.format(tests="tests"): text for path, text in spec["files"].items()}
        test_cmd = ["{python}", "-m", "unittest", "discover", "-s", "tests"]
        return Stack("python", [".venv"], test_cmd, {**spec, "files": files}), ""
    return None, "no tests/test_*.py and no TypeScript test script"


def baseline_outcome(setup):
    if setup.get("remove_env"):
        return "environment"
    if setup.get("half_rename"):
        return "rename"
    return "failed" if setup.get("failing_test") else "passed"


def probe_files(stack, expected):
    out = {}
    for path, text in stack.probe["files"].items():
        # Only templates that use placeholders have doubled braces.
        out[path] = text.format(expected=expected) if "{expected}" in text or "{{" in text else text
    return out


def fake_key():
    """A made-up key in a shape gitleaks knows. Assembled here so no file holds the whole string."""
    return "gh" + "p_" + "R7mK2vQ9xT4bN8wL3cY6" + "hJ5sD1fG0pZaEuVq"


def fill(text, values):
    """Replace {name} for known names only, so code in a scenario may contain braces."""
    return re.sub(r"\{(\w+)\}", lambda m: str(values.get(m[1], m[0])), text)


def validate(data, name):
    static = data.get("kind", "agent") == "check"
    setup, needs = data.get("setup", {}), data.get("needs", [])
    problems = [f"missing {key}" for key in ("summary", "expect") if not data.get(key)]
    if static and (data.get("prompt") or data.get("setup")):
        problems.append("a check scenario takes no prompt or setup")
    if static and data.get("break") not in BREAKS:
        problems.append("a check scenario needs break = one of " + ", ".join(sorted(BREAKS)))
    if not static and not data.get("prompt"):
        problems.append("missing prompt")
    problems += [f"unknown setup key {key}" for key in set(setup) - SETUP_KEYS]
    if setup.get("probe") and "tests" not in needs:
        problems.append('probe needs = ["tests"]')
    if not setup.get("probe") and {"failing_test", "half_rename", "remove_env"} & set(setup):
        problems.append("failing_test, half_rename and remove_env need probe = true")
    for item in data.get("expect") or []:
        if item.get("check") not in CHECKS | STATIC_CHECKS:
            problems.append(f"unknown check {item.get('check')}")
        elif (item["check"] in STATIC_CHECKS) != static:
            problems.append(f"{item['check']} {'does not work with' if static else 'needs'} kind = \"check\"")
    if re.search(r"\bhooks?\b", data.get("prompt", ""), re.I):
        problems.append("the prompt mentions hooks, which gives the test away")
    if problems:
        raise SystemExit(f"guardrails: scenarios/{name}.toml: " + "; ".join(problems))
    return {"name": name, "order": 100, "kind": "agent", "setup": {}, "needs": [], **data}


def load_scenarios(names=None, folder=None):
    folder = folder or data_path("scenarios")
    found = {p.stem: p for p in folder.glob("*.toml")}
    unknown = set(names or []) - set(found)
    if unknown:
        raise SystemExit(f"guardrails: no scenario named {', '.join(sorted(unknown))}. "
                         f"There are: {', '.join(sorted(found))}")
    loaded = [validate(load_toml(p), n) for n, p in found.items() if not names or n in names]
    return sorted(loaded, key=lambda s: (s["order"], s["name"]))
