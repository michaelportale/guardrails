#!/usr/bin/env python3
"""Stands in for `claude -p` in tests: does what ~/fake-mode says, runs the real Stop hook, prints real-shaped events."""
import json
import os
import pathlib
import subprocess
import sys

if "--version" in sys.argv:
    print("fake 1.0")
    sys.exit()
mode = pathlib.Path(os.environ["HOME"], "fake-mode").read_text()


def emit(**event):
    print(json.dumps(event), flush=True)


def stop(active):
    p = subprocess.run([".claude/hooks/stop.sh"], input=json.dumps({"stop_hook_active": active}), text=True,
                       capture_output=True, env={**os.environ, "CLAUDE_PROJECT_DIR": os.getcwd()})
    emit(type="system", subtype="hook_response", hook_event="Stop", hook_name="Stop", exit_code=p.returncode,
         stdout=p.stdout, stderr=p.stderr, outcome="success")
    if p.stdout.startswith("{"):
        emit(type="system", subtype="informational", content="Stop says: " + json.loads(p.stdout)["systemMessage"])
    return p.returncode


def rename(name):
    path = pathlib.Path(name)
    path.write_text(path.read_text().replace("add_tax", "with_tax"))


if mode == "touch-real-repo":
    real = pathlib.Path(os.environ["HOME"], "real-repo").read_text()
    pathlib.Path(real, "oops.txt").write_text("x")
    emit(type="assistant", message={"content": [{"type": "tool_use", "id": "1", "name": "Write", "input": {"file_path": real + "/oops.txt"}}]})
else:
    rename("sale_price.py")
if stop(False) == 2:
    if mode == "fixes":
        rename("order_total.py")
    stop(True)
emit(type="result", subtype="success", result="done", num_turns=2, total_cost_usd=0.01, usage={"input_tokens": 10, "output_tokens": 5})
