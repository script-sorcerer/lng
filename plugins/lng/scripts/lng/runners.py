import fcntl
import importlib
import json
import os
import signal
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import common
from .common import tail

LOCK_WAIT = int(os.environ.get("LNG_LOCK_WAIT") or 1200)


class Busy(Exception):
    def __init__(self, results=()):
        super().__init__("heavy lock busy")
        self.results = list(results)


def acquire(lock, wait=None, holder=None):
    """Take the machine-wide heavy lock. A wait prints one line to stderr naming the holder, so a queue is not taken
    for a hang; the new holder then writes its own name into the lock file."""
    deadline = time.monotonic() + (LOCK_WAIT if wait is None else wait)
    told = False
    while True:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            lock.seek(0)
            lock.truncate()
            lock.write(json.dumps({"pid": os.getpid(), "at": common.now(), **(holder or {})}))
            lock.flush()
            return
        except BlockingIOError:
            if not told:
                lock.seek(0)
                print(f"lng: waiting up to {LOCK_WAIT if wait is None else wait} s for the heavy-check lock, held by "
                      f"{lock.read().strip() or 'an unknown process'}", file=sys.stderr, flush=True)
                told = True
            if time.monotonic() > deadline:
                raise Busy()
            time.sleep(2)


def heavy_lock():
    common.HOME.mkdir(parents=True, exist_ok=True)
    return open(common.HOME / "heavy.lock", "a+")


STOP_POLL = 0.2


def kill(proc):
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):  # gone, or (macOS) a group left with only an unreaped leader
        pass


def abandon(proc):
    """Stop waiting for a command whose output pipe a child outside its process group may still hold."""
    kill(proc)
    try:
        proc.wait(timeout=2)
    except subprocess.TimeoutExpired:
        pass
    if proc.stdout:
        proc.stdout.close()


class Group:
    """The commands of checks that run at the same time. `stop` kills them all, and any that starts later."""

    def __init__(self):
        self.lock, self.procs, self.stopped = threading.Lock(), set(), False

    def add(self, proc):
        with self.lock:
            self.procs.add(proc)
            late = self.stopped
        if late:
            kill(proc)

    def drop(self, proc):
        with self.lock:
            self.procs.discard(proc)

    def stop(self):
        with self.lock:
            self.stopped, procs = True, list(self.procs)
        for proc in procs:
            kill(proc)


def shell(cmd, cwd, env=None, timeout=600, group=None):
    proc = subprocess.Popen(cmd, shell=True, cwd=cwd, env={**os.environ, **(env or {})}, text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            stdin=subprocess.DEVNULL, start_new_session=True)
    if group is not None:
        group.add(proc)
    deadline = time.monotonic() + timeout
    try:
        while True:
            left = deadline - time.monotonic()
            try:
                # inside a group the wait is cut into short ones, so a stop is seen even while the pipe stays open
                text, _ = proc.communicate(timeout=left if group is None else max(0, min(left, STOP_POLL)))
                return proc.returncode, text
            except subprocess.TimeoutExpired:
                if group is not None and group.stopped:
                    abandon(proc)
                    return "stopped", ""
                if time.monotonic() >= deadline:
                    kill(proc)
                    text, _ = proc.communicate()
                    return "timeout", text
    finally:
        if group is not None:
            group.drop(proc)


def run_local(ctx, check, group=None):
    lock = heavy_lock() if check.get("heavy") else None
    try:
        if lock:
            acquire(lock, holder={"check": check.get("name"), "root": str(ctx["root"]),
                                  "unit": (ctx.get("unit") or {}).get("id")})
        started = time.monotonic()
        rc, text = shell(check["cmd"], ctx["root"], check.get("env"), check.get("timeout", 600), group)
        took = time.monotonic() - started
    finally:
        if lock:
            lock.close()
    return {"rc": rc, "text": text, "status": "pass" if rc == 0 else "fail", "took": round(took, 3)}


def kind(runner):
    if runner.startswith("remote:ssh:"):
        return "ssh"
    if runner.startswith("remote:ci:"):
        return "ci"
    return runner


def run_one(ctx, check, group=None):
    runner = check.get("runner", "local")
    k = kind(runner)
    if k == "local":
        return run_local(ctx, check, group)
    try:
        mod = importlib.import_module(f".runner_{k}", __package__)
    except ImportError:
        return {"rc": "unsupported", "text": f"runner {runner} is not implemented", "status": "fail"}
    return mod.run(ctx, check)


def light(check):
    """A check that may run beside others: local, without the machine-wide heavy lock and without a service."""
    return check.get("runner", "local") == "local" and not check.get("heavy") and not check.get("services")


def limit_of(ctx):
    n = (ctx.get("adapter") or {}).get("parallel")
    return n if isinstance(n, int) and not isinstance(n, bool) and n > 1 else 1


def attempt(ctx, check, services, cache, group=None):
    """One check: its result row and its output; the output is None for a pass taken from the cache."""
    hit = (cache or {}).get(check["name"])
    if hit and hit.get("cmd") == (check.get("cmd") or check.get("ask")) \
            and hit.get("runner", "local") == check.get("runner", "local"):
        return dict(hit, cached=True), None
    started = time.monotonic()
    problem = services(ctx, check) if services is not None and check.get("services") else None
    res = {"rc": "service", "text": problem, "status": "fail"} if problem else run_one(ctx, check, group)
    row = {"name": check["name"], "cmd": check.get("cmd") or check.get("ask"),
           "runner": check.get("runner", "local"), "rc": res["rc"], "status": res["status"],
           "secs": round(time.monotonic() - started), **({"note": res["note"]} if res.get("note") else {})}
    return row, res.get("text") or ""


def write_log(log, check, row, text):
    log.write(f"$ [{check.get('runner', 'local')}] {check.get('cmd') or check.get('ask')}\n{text}\nexit {row['rc']}\n\n")
    log.flush()


def run_together(ctx, checks, limit, log, cache):
    """Up to `limit` light checks at once. The first red kills the ones still running and keeps the rest from
    starting, so a cheap red returns at once; a killed check leaves no row."""
    group, lock, done, failure = Group(), threading.Lock(), {}, []

    def work(check):
        if group.stopped:
            return
        try:
            row, text = attempt(ctx, check, None, cache, group)
        except Exception as e:  # noqa: BLE001 - a check that cannot be run is a failed check, and the others stop
            row, text = {"name": check["name"], "cmd": check.get("cmd") or check.get("ask"), "runner": "local",
                         "rc": "error", "status": "fail", "secs": 0}, f"{type(e).__name__}: {e}"
        with lock:
            if failure:
                return
            if text is not None:
                write_log(log, check, row, text)
            done[check["name"]] = row
            if row["status"] == "fail":
                failure.append({"name": check["name"], "evidence": tail(text)})
                group.stop()

    with ThreadPoolExecutor(max_workers=limit) as pool:
        list(pool.map(work, checks))
    return done, failure[0] if failure else None


def run_checks(ctx, checks, log_path, services=None, cache=None):
    """Run the selected checks until the first failure. Returns the result rows in the order of `checks` with
    the failed one last, and the failure. With `parallel` in the adapter its light checks run first, together;
    the others, and the checks a unit brings from the plan, follow one at a time."""
    Path(log_path).parent.mkdir(parents=True, exist_ok=True)
    limit = limit_of(ctx)
    known = (ctx.get("adapter") or {}).get("checks") or {}  # a unit's own checks from the plan were never proven
    together = [c for c in checks if light(c) and c["name"] in known] if limit > 1 else []
    if len(together) < 2:
        together = []
    done, failure = {}, None

    def rows():
        found = [done[c["name"]] for c in checks if c["name"] in done and c["name"] != (failure or {}).get("name")]
        return found + ([done[failure["name"]]] if failure else [])

    with open(log_path, "a" if cache else "w") as log:
        if together:
            done, failure = run_together(ctx, together, limit, log, cache)
        for check in [] if failure else [c for c in checks if c not in together]:
            try:
                row, text = attempt(ctx, check, services, cache)
            except Busy:
                raise Busy(rows())
            if text is not None:
                write_log(log, check, row, text)
            done[check["name"]] = row
            if row["status"] == "fail":
                failure = {"name": check["name"], "evidence": tail(text)}
                break
    return rows(), failure


def pending(results):
    return [r["name"] for r in results if r["status"] == "pending"]
