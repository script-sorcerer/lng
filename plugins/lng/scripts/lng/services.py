import fcntl
import hashlib
import os
import re
import time
from pathlib import Path

from . import common
from .adapter import matches_any
from .practice_scan import tracked_files
from .runners import shell

UP_TIMEOUT = 300
HEALTH_TIMEOUT = 60
PROBE_TIMEOUT = 30
POLL = 0.2
BOOTSTRAP_TIMEOUT = 1800


def state_dir():
    return common.HOME / "services"


def key(name, spec):
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", name)
    return f"{safe}-{hashlib.sha1(spec['health'].encode()).hexdigest()[:8]}"


def state_path(k):
    return state_dir() / f"{k}.json"


def healthy(spec, cwd):
    rc, _ = shell(spec["health"], cwd, timeout=PROBE_TIMEOUT)
    return rc == 0


def lock(k, wait):
    state_dir().mkdir(parents=True, exist_ok=True)
    handle = open(state_dir() / f"{k}.lock", "a")
    deadline = time.monotonic() + wait
    while True:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return handle
        except BlockingIOError:
            if time.monotonic() > deadline:
                handle.close()
                return None
            time.sleep(POLL)


def wait_healthy(spec, cwd):
    deadline = time.monotonic() + spec.get("health_timeout", HEALTH_TIMEOUT)
    while True:
        if healthy(spec, cwd):
            return True
        if time.monotonic() > deadline:
            return False
        time.sleep(POLL)


def start(name, spec, cwd):
    k = key(name, spec)
    wait = spec.get("timeout", UP_TIMEOUT) + spec.get("health_timeout", HEALTH_TIMEOUT) + 2 * PROBE_TIMEOUT
    handle = lock(k, wait)
    if handle is None:
        return f"service {name}: the start lock was busy for more than {wait} s"
    try:
        if healthy(spec, cwd):
            return None
        rc, text = shell(spec["up"], cwd, timeout=spec.get("timeout", UP_TIMEOUT))
        if rc != 0:
            return f"service {name}: up failed (exit {rc})\n{common.tail(text)}"
        common.save(state_path(k), {"name": name, "up": spec["up"], "health": spec["health"],
                                    "down": spec.get("down"), "timeout": spec.get("timeout", UP_TIMEOUT),
                                    "cwd": str(cwd), "started_at": common.now()})
        if not wait_healthy(spec, cwd):
            return f"service {name}: not healthy {spec.get('health_timeout', HEALTH_TIMEOUT)} s after up: {spec['health']}"
        return None
    finally:
        handle.close()


def ensure(ctx, check):
    specs = ctx["adapter"].get("services") or {}
    for name in check.get("services", []):
        spec = specs[name]
        if healthy(spec, ctx["root"]):
            continue
        problem = start(name, spec, ctx["root"])
        if problem:
            return problem
    return None


def when_matches(entry, files):
    return "when" not in entry or matches_any(files, entry["when"])


def should_run(entry, ctx):
    root = Path(ctx["root"])
    if entry.get("creates"):
        return not (root / entry["creates"]).exists() and when_matches(entry, tracked_files(root))
    return "when" in entry and matches_any(ctx.get("files", []), entry["when"])


def bootstrap(ctx):
    entries = ctx["adapter"].get("bootstrap") or []
    if isinstance(entries, dict):
        entries = [entries]
    for entry in entries:
        if not should_run(entry, ctx):
            continue
        rc, text = shell(entry["cmd"], ctx["root"], timeout=BOOTSTRAP_TIMEOUT)
        if rc != 0:
            return f"bootstrap {entry['cmd']} failed (exit {rc})\n{common.tail(text)}"
        if entry.get("creates") and not (Path(ctx["root"]) / entry["creates"]).exists():
            return f"bootstrap {entry['cmd']} did not create {entry['creates']}"
    return None


def read(path):
    try:
        data = common.load(path)
    except (OSError, ValueError):
        return None
    ok = isinstance(data, dict) and all(isinstance(data.get(f), str) for f in ("name", "health", "cwd", "started_at"))
    return data if ok else None


def started():
    paths = sorted(state_dir().glob("*.json")) if state_dir().exists() else []
    rows = [(p, read(p)) for p in paths]
    return [(p, s) for p, s in rows if s]


def cwd_of(state):
    return state["cwd"] if Path(state["cwd"]).is_dir() else str(common.HOME)


def stop_one(path, state):
    k = path.stem
    handle = lock(k, state.get("timeout", UP_TIMEOUT) + HEALTH_TIMEOUT + 2 * PROBE_TIMEOUT)
    if handle is None:
        return f"{state['name']}: the lock is busy"
    try:
        state = read(path)
        if state is None:
            return None
        if not state.get("down"):
            return f"{state['name']}: no down command; lng cannot stop it"
        rc, text = shell(state["down"], cwd_of(state), timeout=state.get("timeout", UP_TIMEOUT))
        if rc != 0:
            return f"{state['name']}: down failed (exit {rc})\n{common.tail(text)}"
        path.unlink(missing_ok=True)
        return None
    finally:
        handle.close()


def cmd_status(a):
    rows = started()
    for _, s in rows:
        up = "healthy" if healthy(s, cwd_of(s)) else "unhealthy"
        print(f"{s['name']}: started by lng at {s['started_at']}, {up}")
    if not rows:
        print("no services started by lng")
    return 0


def cmd_stop(a):
    rows = [(p, s) for p, s in started() if not a.name or s["name"] == a.name]
    if a.name and not rows:
        print(f"{a.name}: not started by lng, left alone")
        return 0
    failed = 0
    for path, state in rows:
        problem = stop_one(path, state)
        print(problem or f"{state['name']}: stopped")
        failed += bool(problem)
    return 1 if failed else 0


def register(sub):
    p = sub.add_parser("services", help="services started by lng")
    act = p.add_subparsers(dest="action", required=True)
    act.add_parser("status", help="list services lng started").set_defaults(func=cmd_status)
    s = act.add_parser("stop", help="stop services lng started")
    s.add_argument("--name")
    s.set_defaults(func=cmd_stop)
