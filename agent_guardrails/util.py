"""Small helpers shared by the commands."""
import os
import signal
import subprocess
import tomllib
from pathlib import Path

PACKAGE = Path(__file__).resolve().parent
LIVE = set()  # running children, so an interrupted eval can stop its agents


def data_path(name):
    """A file kept at the repository root, or the copy inside an installed wheel."""
    for base in (PACKAGE / "data", PACKAGE.parent):
        if (base / name).exists():
            return base / name
    raise FileNotFoundError(name)


def run(cmd, cwd=None, env=None, stdin="", timeout=120):
    """Run a command and return (exit code, stdout, stderr). Exit code 124 means it timed out.

    It gets its own process group, so a timeout also stops anything it started.
    """
    try:
        p = subprocess.Popen(cmd, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, errors="replace", start_new_session=True)
    except OSError as error:
        return 127, "", str(error)
    LIVE.add(p)
    try:
        out, err = p.communicate(stdin, timeout=timeout)
        return p.returncode, out, err
    except subprocess.TimeoutExpired:
        kill(p)
        out, err = p.communicate()
        return 124, out, err + f"\ntimed out after {timeout}s"
    except BaseException:
        kill(p)
        raise
    finally:
        LIVE.discard(p)


def kill(process):
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def kill_all():
    for process in list(LIVE):
        kill(process)


def git(repo, *args, check=True, env=None):
    # GIT_OPTIONAL_LOCKS=0 keeps `git status` from rewriting the index of a repository we only read.
    env = {**(os.environ if env is None else env), "GIT_OPTIONAL_LOCKS": "0"}
    code, out, err = run(["git", "-C", str(repo), *args], env=env)
    if check and code:
        raise RuntimeError(f"git {' '.join(args[:3])} failed: {(err or out).strip()[-600:]}")
    return out.strip() if check else (code, out, err)


class RepositoryError(RuntimeError):
    """A safe diagnostic for a repository that cannot be inspected."""


def repo_root(path):
    code, out, _ = git(path, "rev-parse", "--show-toplevel", check=False)
    if code or not out.strip():
        raise RepositoryError({124: "Git timed out", 127: "Git unavailable"}.get(
            code, "not a git repository or inaccessible"))
    return Path(out.strip()).resolve()


def load_toml(path):
    with open(path, "rb") as f:
        return tomllib.load(f)
