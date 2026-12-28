"""Small helpers shared by the commands."""
from contextvars import ContextVar
from dataclasses import dataclass
import os
import selectors
import time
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


MAX_OUTPUT = 16 * 1024 * 1024
DEADLINE = ContextVar("deadline", default=None)
CANCELLED = ContextVar("cancelled", default=None)


def child_env(*extra, home=None):
    keep = ("PATH", "LANG", "LC_ALL", "USER", "LOGNAME", "SHELL", "HOME", "TMPDIR", *extra)
    env = {key: os.environ[key] for key in keep if key in os.environ}
    if home is not None:
        env.update(HOME=str(home), TMPDIR=str(home), GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    return env


@dataclass(frozen=True)
class ProcessResult:
    code: int
    out: str
    err: str
    cause: str

    def __iter__(self):
        return iter((self.code, self.out, self.err))


def run(cmd, cwd=None, env=None, stdin="", timeout=120, reply=None):
    """Drain both pipes under one deadline. Interactive witnesses keep stdin until a reply."""
    end = time.monotonic() + timeout
    if DEADLINE.get() is not None:
        end = min(end, DEADLINE.get())
    cancelled = CANCELLED.get()
    if cancelled and cancelled.is_set():
        return ProcessResult(130, "", "evaluation cancelled", "cancelled")
    if time.monotonic() >= end:
        return ProcessResult(124, "", "execution budget exhausted", "timeout")
    pending = memoryview(stdin.encode())
    try:
        p = subprocess.Popen(cmd, cwd=cwd, env=child_env() if env is None else env, stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
    except OSError:
        return ProcessResult(127, "", "could not launch process", "launch")
    LIVE.add(p)
    streams = {p.stdout: bytearray(), p.stderr: bytearray()}
    try:
        with selectors.DefaultSelector() as selector:
            for stream in streams:
                selector.register(stream, selectors.EVENT_READ)
            if pending:
                selector.register(p.stdin, selectors.EVENT_WRITE)
            else:
                p.stdin.close()
            while selector.get_map():
                remaining = end - time.monotonic()
                if cancelled and cancelled.is_set():
                    return ProcessResult(130, "", "evaluation cancelled", "cancelled")
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(cmd, timeout)
                # A different worker can abort while this child produces no output.
                for key, _ in selector.select(min(remaining, 0.1) if cancelled else remaining):
                    if key.fileobj is p.stdin:
                        try:
                            pending = pending[os.write(key.fd, pending[:512]):]
                        except BrokenPipeError:
                            pending = b""
                        if not pending:
                            selector.unregister(p.stdin)
                            if not reply:
                                p.stdin.close()
                        continue
                    data = os.read(key.fd, 65536)
                    if not data:
                        selector.unregister(key.fileobj)
                        continue
                    buf = streams[key.fileobj]
                    buf.extend(data)
                    if len(buf) > MAX_OUTPUT:
                        return ProcessResult(125, "", "output limit exceeded", "limit")
                    if reply and key.fileobj is p.stdout and b"\n" in data and reply(buf):
                        return ProcessResult(0, buf.decode(errors="replace"), "", "reply")
        while True:
            if cancelled and cancelled.is_set():
                return ProcessResult(130, "", "evaluation cancelled", "cancelled")
            remaining = max(0, end - time.monotonic())
            try:
                code = p.wait(timeout=min(remaining, 0.1) if cancelled else remaining)
                break
            except subprocess.TimeoutExpired:
                if not cancelled or time.monotonic() >= end:
                    raise
        out, err = (buf.decode(errors="replace") for buf in streams.values())
        return ProcessResult(code, out, err, "signal" if code < 0 else "exit")
    except subprocess.TimeoutExpired:
        return ProcessResult(124, "", f"timed out after {timeout}s", "timeout")
    finally:
        try:
            kill(p)
            p.wait(timeout=2)
        finally:
            for pipe in (p.stdin, *streams):
                pipe.close()
            LIVE.discard(p)


def kill(process):
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def kill_all():
    for process in list(LIVE):
        kill(process)


def git(repo, *args, check=True, env=None, stdin=""):
    if env is None:
        env = child_env("GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM", "GIT_AUTHOR_EMAIL", "GIT_AUTHOR_NAME",
                        "GIT_COMMITTER_EMAIL", "GIT_COMMITTER_NAME", "EMAIL")
        # Match the caller's Git identity and hook settings without widening the environment of clone writes.
        if args[0] == "var" or (args[0] == "config" and "--get" in args):
            if "XDG_CONFIG_HOME" in os.environ:
                env["XDG_CONFIG_HOME"] = os.environ["XDG_CONFIG_HOME"]
    # GIT_OPTIONAL_LOCKS=0 keeps `git status` from rewriting the index of a repository we only read.
    env = {**env, "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0"}
    code, out, err = run(["git", "-C", str(repo), *args], env=env, stdin=stdin)
    if check and code:
        reason = {124: "timed out", 127: "unavailable"}.get(code, f"failed (exit {code})")
        raise RepositoryError(f"Git {args[0]} {reason}")
    return out.strip() if check else (code, out, err)


class RepositoryError(RuntimeError):
    """A safe diagnostic for a repository that cannot be inspected."""


def repo_root(path):
    code, out, _ = git(path, "rev-parse", "--show-toplevel", check=False)
    root = Path(out.removesuffix("\n"))
    if code or not root.is_absolute():
        raise RepositoryError({124: "Git timed out", 127: "Git unavailable"}.get(
            code, "not a git repository or inaccessible"))
    return root.resolve()


def load_toml(path):
    with open(path, "rb") as f:
        return tomllib.load(f)
