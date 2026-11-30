import fcntl
import importlib
import os
import signal
import subprocess
import time
from pathlib import Path

from . import common
from .common import tail

LOCK_WAIT = int(os.environ.get("LNG_LOCK_WAIT") or 1200)


class Busy(Exception):
    def __init__(self, results=()):
        super().__init__("heavy lock busy")
        self.results = list(results)


def acquire(lock, wait=None):
    deadline = time.monotonic() + (LOCK_WAIT if wait is None else wait)
    while True:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            if time.monotonic() > deadline:
                raise Busy()
            time.sleep(2)


def heavy_lock():
    common.HOME.mkdir(parents=True, exist_ok=True)
    return open(common.HOME / "heavy.lock", "w")


def shell(cmd, cwd, env=None, timeout=600):
    proc = subprocess.Popen(cmd, shell=True, cwd=cwd, env={**os.environ, **(env or {})}, text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            stdin=subprocess.DEVNULL, start_new_session=True)
    try:
        text, _ = proc.communicate(timeout=timeout)
        return proc.returncode, text
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        text, _ = proc.communicate()
        return "timeout", text


def run_local(ctx, check):
    lock = heavy_lock() if check.get("heavy") else None
    try:
        if lock:
            acquire(lock)
        started = time.monotonic()
        rc, text = shell(check["cmd"], ctx["root"], check.get("env"), check.get("timeout", 600))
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


def run_one(ctx, check):
    runner = check.get("runner", "local")
    k = kind(runner)
    if k == "local":
        return run_local(ctx, check)
    try:
        mod = importlib.import_module(f".runner_{k}", __package__)
    except ImportError:
        return {"rc": "unsupported", "text": f"runner {runner} is not implemented", "status": "fail"}
    return mod.run(ctx, check)


def run_checks(ctx, checks, log_path, services=None, cache=None):
    Path(log_path).parent.mkdir(parents=True, exist_ok=True)
    results, failure = [], None
    with open(log_path, "a" if cache else "w") as log:
        for check in checks:
            hit = (cache or {}).get(check["name"])
            if hit and hit.get("cmd") == (check.get("cmd") or check.get("ask")) \
                    and hit.get("runner", "local") == check.get("runner", "local"):
                results.append(dict(hit, cached=True))
                continue
            started = time.monotonic()
            try:
                problem = services(ctx, check) if services is not None and check.get("services") else None
                res = {"rc": "service", "text": problem, "status": "fail"} if problem else run_one(ctx, check)
            except Busy:
                raise Busy(results)
            text = res.get("text") or ""
            log.write(f"$ [{check.get('runner', 'local')}] {check.get('cmd') or check.get('ask')}\n{text}\nexit {res['rc']}\n\n")
            log.flush()
            results.append({"name": check["name"], "cmd": check.get("cmd") or check.get("ask"),
                            "runner": check.get("runner", "local"), "rc": res["rc"], "status": res["status"],
                            "secs": round(time.monotonic() - started), **({"note": res["note"]} if res.get("note") else {})})
            if res["status"] == "fail":
                failure = {"name": check["name"], "evidence": tail(text)}
                break
    return results, failure


def pending(results):
    return [r["name"] for r in results if r["status"] == "pending"]
