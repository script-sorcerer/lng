import os
import re
import shlex
import subprocess
import time
from pathlib import Path

from . import advice, gate
from .common import ID_RE, die, git, load, now, run_dir, save, tail

WAITING = ("pending", "running", "queued", "waiting", "in_progress")
PASSED = ("success", "passed", "pass")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def fail(rc, text):
    return {"rc": rc, "text": text, "status": "fail"}


def allow_path(rd):
    return Path(rd) / "ci-allow.json"


def allowed(rd):
    try:
        data = load(allow_path(rd))
    except ValueError:
        return False
    return isinstance(data, dict) and bool((data.get("quote") or "").strip())


def render(template, values):
    return template.format(**{k: shlex.quote(str(v)) for k, v in values.items()})


def exec_text(cmd, cwd, env, timeout):
    try:
        r = subprocess.run(cmd, shell=True, cwd=cwd, env={**os.environ, **(env or {})}, text=True,
                           capture_output=True, stdin=subprocess.DEVNULL, timeout=max(timeout, 1))
    except subprocess.TimeoutExpired:
        return "timeout", ""
    return r.returncode, r.stdout + (r.stderr if r.returncode else "")


def push(root, remote, head, ref):
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    try:
        r = subprocess.run(["git", "-C", str(root), "push", "-q", remote, f"+{head}:{ref}"], env=env, text=True,
                           capture_output=True, stdin=subprocess.DEVNULL, timeout=300)
    except subprocess.TimeoutExpired:
        return "push timed out"
    return None if r.returncode == 0 else (r.stderr.strip() or "push failed")


def first_line(text):
    return next((line for line in text.splitlines() if line.strip()), "")


def state_of(text):
    for line in text.splitlines():
        if line.strip():
            return line.strip().split()[0].lower()
    return ""


def wait(conf, values, check, ctx, deadline):
    poll = conf.get("poll", 15)
    while True:
        left = deadline - time.monotonic()
        if left <= 0:
            return "timeout", ""
        rc, text = exec_text(render(conf["status"], values), ctx["root"], check.get("env"), min(left, 120))
        if rc != 0:
            return "status", f"status command failed ({rc}): {tail(text)}"
        state = state_of(text)
        if state in WAITING:
            time.sleep(min(poll, max(deadline - time.monotonic(), 0)))
            continue
        return state, text


def run(ctx, check):
    name = check.get("runner", "").split(":", 2)[2] if check.get("runner", "").count(":") >= 2 else ""
    conf = (ctx["adapter"].get("ci") or {}).get(name)
    if not NAME_RE.match(name) or not isinstance(conf, dict):
        return fail("config", f"no ci.{name} section in the adapter")
    if conf.get("allow_push") is not True:
        return fail("config", f"ci.{name}.allow_push is not true: the adapter does not allow pushing the commit")
    remote = conf.get("remote")
    if not isinstance(remote, str) or not NAME_RE.match(remote) or git(ctx["root"], "remote", "get-url", remote).returncode:
        return fail("config", f"ci.{name}.remote is not a git remote of the worktree")
    head, unit, rd = ctx["head"], ctx["unit"], ctx["run_dir"]
    ref = f"refs/lng/ci/{unit['run']}/{unit['id']}"
    if not allowed(rd):
        note = (f"waiting for the person's yes to push {head[:12]} to {remote} as {ref}: "
                f"lng ci-allow --run {unit['run']} --quote \"<their words>\"")
        return {"rc": "pending", "text": note, "status": "pending", "note": note}
    values = {"ref": ref, "sha": head, "run": unit["run"], "unit": unit["id"], "job": check.get("cmd", ""), "remote": remote}
    try:
        render(conf["status"], values)
        render(conf.get("log") or "", values)
    except (KeyError, IndexError, ValueError, AttributeError, TypeError):
        return fail("config", f"ci.{name}.status or log is not a valid command template")
    problem = push(ctx["root"], remote, head, ref)
    if problem:
        return fail("push", problem)
    state, text = wait(conf, values, check, ctx, time.monotonic() + check.get("timeout", 1800))
    if state == "timeout":
        return fail("timeout", f"the pipeline for {head[:12]} gave no result in time")
    if state == "status":
        return fail("status", text)
    log = ""
    if conf.get("log"):
        rc, log = exec_text(render(conf["log"], values), ctx["root"], check.get("env"), 120)
        log = log if rc == 0 else f"(log command failed: {rc})\n{log}"
    body = f"pipeline {state} for {head[:12]}\n{log or text}"
    if state in PASSED and head not in first_line(text).split():
        return fail("sha", f"the status output does not name the checked commit {head[:12]}\n{text}")
    if state in PASSED:
        return {"rc": 0, "text": body, "status": "pass"}
    return fail(state or "empty", body)


def pending_units(rd, only):
    found = []
    for path in sorted((Path(rd) / "units").glob("*.verdict.json")):
        v = load(path)
        if not v or v.get("verdict") != "manual-pending" or (only and v.get("unit") != only):
            continue
        if any(c.get("status") == "pending" and str(c.get("runner", "")).startswith("remote:ci:")
               for c in v.get("checks", [])):
            found.append(v["unit"])
    return found


def cmd_allow(a):
    rd = run_dir(a.run)
    if not rd.exists():
        die(f"no run {a.run}")
    if not a.quote.strip():
        die("the person's own words are required (--quote)")
    if a.unit and not ID_RE.match(a.unit):
        die("bad unit id")
    save(allow_path(rd), {"quote": a.quote.strip(), "at": now()})
    for unit_id in pending_units(rd, a.unit):
        try:
            v = gate.resume(rd, unit_id)
        except SystemExit:
            print(f"{unit_id}: could not resume, run lng recheck after fixing the worktree")
            continue
        print(advice.verdict_line(load(rd / "adapter.json"), rd / "units", a.run, unit_id, v))
    print(f"run {a.run}: CI pushes allowed")
    return 0


def register(sub):
    p = sub.add_parser("ci-allow", help="record the person's yes to the first CI push of a run")
    p.add_argument("--run", required=True)
    p.add_argument("--quote", required=True)
    p.add_argument("--unit")
    p.set_defaults(func=cmd_allow)
