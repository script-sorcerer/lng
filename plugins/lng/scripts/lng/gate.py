import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

from . import adapter as adapters
from . import advice
from . import integrity, practice_gate, runners, services
from . import practice_measures
from . import integrity_blind as blind
from . import practice_ledger
from .common import (MAX_ATTEMPTS, UNIT_RE, WORKERS, changed_files, die, git, load, matches, msg, now, out,
                     save, trace)


DEDUPE_SECS = float(os.environ.get("LNG_DEDUPE_SECS", "15"))


def transcript_unit(path, pattern=UNIT_RE):
    if not path or not Path(path).exists():
        return None
    with open(path, errors="ignore") as f:
        for line in f:
            try:
                m = json.loads(line).get("message") or {}
            except (ValueError, AttributeError):
                continue
            if not isinstance(m, dict) or m.get("role") != "user":
                continue
            content = m.get("content")
            texts = [content] if isinstance(content, str) else [
                b.get("text", "") for b in content or [] if isinstance(b, dict) and b.get("type") == "text"]
            for text in texts:
                found = pattern.search(text)
                if found:
                    return found.group(1)
    return None


def last_said(path):
    """The worker's last text, for hook payloads without last_assistant_message."""
    if not path or not Path(path).exists():
        return None
    said = None
    with open(path, errors="ignore") as f:
        for line in f:
            try:
                m = json.loads(line).get("message") or {}
            except (ValueError, AttributeError):
                continue
            if not isinstance(m, dict) or m.get("role") != "assistant":
                continue
            content = m.get("content")
            texts = [content] if isinstance(content, str) else [
                b.get("text", "") for b in content or [] if isinstance(b, dict) and b.get("type") == "text"]
            said = next((t for t in reversed(texts) if t.strip()), said)
    return said


def handback(path):
    """The `message` of the agent's last `SubagentHandback` tool call: how a desktop session delivers a final report."""
    if not path or not Path(path).exists():
        return None
    found = None
    with open(path, errors="ignore") as f:
        for line in f:
            try:
                m = json.loads(line).get("message") or {}
            except (ValueError, AttributeError):
                continue
            content = m.get("content") if isinstance(m, dict) and m.get("role") == "assistant" else None
            for b in content if isinstance(content, list) else []:
                if isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name") == "SubagentHandback":
                    message = (b.get("input") or {}).get("message") if isinstance(b.get("input"), dict) else None
                    found = message if isinstance(message, str) else found
    return found


def last_word(event):
    """The agent's last word: its last hand-back message, else the payload's last message, else its last text."""
    path = event.get("agent_transcript_path")
    return str(handback(path) or event.get("last_assistant_message") or last_said(path) or "").strip()


def own_background(event):
    """Running background work that may be the stopping agent's own. The payload lists the whole session's
    tasks: the stopping agent itself and its sibling subagents are there as "running", so subagents never count."""
    tasks = event.get("background_tasks") or []
    if not isinstance(tasks, list):
        return bool(tasks)
    return [t for t in tasks if not isinstance(t, dict) or (
        t.get("type") != "subagent" and t.get("id") != event.get("agent_id") and t.get("status", "running") == "running")]


def run_adapter(run_dir):
    return load(Path(run_dir) / "adapter.json")


def structure(ctx, v):
    unit, lang = ctx["unit"], ctx["lang"]
    scope_line = msg(lang, "scope_line", masks=", ".join(unit["scope"]))
    v["scope"] = scope_line

    def red(key, evidence="", scope=None, **kw):
        return {"reason": msg(lang, key, **kw), "evidence": evidence, "scope": scope or scope_line}

    top = git(ctx["cwd"], "rev-parse", "--show-toplevel")
    if top.returncode:
        return red("not_git", top.stderr.strip(), msg(lang, "not_git_scope"))
    root = top.stdout.strip()
    ctx["root"] = v["worktree"] = root
    if Path(root).resolve() in {Path(p).resolve() for p in unit.get("forbidden_roots", [])}:
        return red("in_integration", root, msg(lang, "in_integration_scope"))
    ctx["head"] = v["head"] = out(root, "rev-parse", "HEAD")
    v["branch"] = out(root, "rev-parse", "--abbrev-ref", "HEAD")
    base = unit["base"]
    if git(root, "merge-base", "--is-ancestor", base, "HEAD").returncode:
        return red("no_base", "", msg(lang, "no_base_scope", full=base), base=base[:12])
    dirty = out(root, "status", "--porcelain")
    if dirty:
        return red("dirty", dirty[:3000], msg(lang, "dirty_scope"))
    files = changed_files(root, base)
    ctx["files"] = v["files"] = files
    if not files:
        return red("no_commits", "", msg(lang, "no_commits_scope"))
    outside = [f for f in files if not matches(f, unit["scope"])]
    if outside:
        return red("outside", "\n".join(outside), msg(lang, "outside_scope", base=base[:12]) + scope_line)
    return None


def gate_checks(ctx):
    unit = ctx["unit"]
    checks = adapters.select_checks(ctx["adapter"], ctx["files"], unit.get("checks", []))
    if unit.get("kind") == "tests":
        checks = [c for c in checks if not c.get("suite")]
    return checks


def evaluate(ctx, cache=None):
    unit = ctx["unit"]
    v = {"run": unit["run"], "unit": unit["id"], "kind": unit.get("kind", "impl"), "attempt": ctx["attempt"],
         "at": now(), "base": unit["base"]}
    ctx["verdict"] = v

    def red(problem):
        v.update(verdict=problem.get("verdict", "red"), reason=problem["reason"],
                 evidence=problem.get("evidence", ""), scope=problem.get("scope") or v["scope"])
        return v

    problem = structure(ctx, v)
    if problem:
        return red(problem)
    touched = blind.run_state_hits(ctx.get("transcript"), str(Path(ctx["unit_dir"]) / f"{unit['id']}.json"))
    if touched:
        return red({"reason": msg(ctx["lang"], "run_state", n=len(touched)), "evidence": "\n".join(touched[:20])})
    v["lane"] = ctx["lane"] = adapters.lane(ctx["adapter"], ctx["files"])
    problem = practice_gate.check(ctx)
    if problem:
        return red(problem)
    problem = practice_measures.check(ctx)
    if problem:
        return red(problem)
    problem = services.bootstrap(ctx)
    if problem:
        return red({"reason": "bootstrap failed", "evidence": problem})
    problem = integrity.before_checks(ctx)
    if problem:
        return red(problem)
    if cache and cache.get("head") != ctx["head"]:
        cache = None
    selected = gate_checks(ctx)
    later = [c["name"] for c in selected if c.get("defer")] if ctx.get("in_hook") else []
    try:
        results, failure = runners.run_checks(ctx, [c for c in selected if c["name"] not in later],
                                              ctx["unit_dir"] / f"{unit['id']}.attempt-{ctx['attempt']}.log",
                                              services=services.ensure, cache=cache and cache["passed"])
    except runners.Busy as busy:
        v["checks"] = busy.results
        raise
    v["checks"] = results
    if failure:
        failed = results[-1]
        return red({"reason": msg(ctx["lang"], "check_failed", name=failed["name"], cmd=failed["cmd"], rc=failed["rc"]),
                    "evidence": failure["evidence"],
                    "scope": msg(ctx["lang"], "check_failed_scope") + v["scope"]})
    if later:
        v.update(verdict="deferred", deferred=later, reason=msg(ctx["lang"], "deferred", names=", ".join(later)))
        return v
    waiting = runners.pending(results)
    if waiting:
        v.update(verdict="manual-pending", reason=msg(ctx["lang"], "manual_pending", names=", ".join(waiting)))
        return v
    problem = integrity.after_checks(ctx, results)
    if problem and problem.get("verdict") != "hold":
        return red(problem)
    v["verdict"] = integrity.decide(ctx, v)
    held = "; ".join(x for x in (ctx.get("practice_hold"), ctx.get("tests_hold")) if x)
    if v["verdict"] == "green" and held:
        v.update(verdict="hold", why=held)
    elif ctx.get("tests_hold") and v["verdict"] in ("hold", "tests-review"):
        v["why"] = "; ".join(x for x in (v.get("why"), ctx["tests_hold"]) if x)  # the person sees both questions
    if problem:
        if v["verdict"] != "tests-review":
            return red(problem)
        v["why"] = f"{v.get('why')}; {problem['reason']}"
        v["evidence"] = problem.get("evidence", "")
    if not tree_unchanged(ctx):
        return red({"reason": msg(ctx["lang"], "tree_moved"), "evidence": out(ctx["root"], "status", "--porcelain")[:3000]})
    v["reason"] = v.get("why") or {"hold": msg(ctx["lang"], "hold"),
                   "tests-review": msg(ctx["lang"], "tests_review", lane=unit.get("planned_lane", v["lane"]))
                   }.get(v["verdict"], msg(ctx["lang"], "all_passed"))
    return v


def tree_unchanged(ctx):
    root = ctx["root"]
    return (out(root, "rev-parse", "HEAD") == ctx["head"]
            and not out(root, "status", "--porcelain", "--untracked-files=no"))


def return_text(v, lang):
    return "\n".join([
        f"UNIT {v['unit']} ({msg(lang, 'attempt', n=v['attempt'], max=MAX_ATTEMPTS)})",
        f"VERDICT {v['verdict']}",
        f"REASON {v['reason']}",
        "EVIDENCE",
        v.get("evidence") or "-",
        f"SCOPE {v['scope']}",
        msg(lang, "fix_and_stop"),
    ])


def verdict_path(unit_dir, uid):
    return Path(unit_dir) / f"{uid}.verdict.json"


def cmd_gate(_):
    try:
        event = json.load(sys.stdin)
    except ValueError:
        trace(decision="skip", why="stdin is not JSON")
        return 0
    seen = {"keys": sorted(event), "agent_type": event.get("agent_type"), "agent_id": event.get("agent_id"),
            "cwd": event.get("cwd"), "transcript": event.get("agent_transcript_path"),
            "background_tasks": event.get("background_tasks")}
    if event.get("agent_type") not in WORKERS:
        trace(decision="skip", why="not an lng agent", **seen)
        return 0
    if own_background(event):
        trace(decision="skip", why="background tasks still running", **seen)
        return 0
    decision = run_event(event, seen)
    if decision:
        print(json.dumps(decision, ensure_ascii=False))
    return 0


def checked_just_now(old, event, secs=None):
    """One finish can fire SubagentStop twice; the second must not spend an attempt on the same head."""
    if not old or old.get("agent_id") != event.get("agent_id") or old.get("verdict") in (None, "busy", "blocked"):
        return False
    head = git(event.get("cwd") or os.getcwd(), "rev-parse", "HEAD")
    try:
        age = time.time() - datetime.strptime(old["at"], "%Y-%m-%dT%H:%M:%S%z").timestamp()
    except (KeyError, ValueError):
        return False
    secs = DEDUPE_SECS if secs is None else secs
    return head.returncode == 0 and head.stdout.strip() == old.get("head") and 0 <= age < secs


def run_event(event, seen):
    ref = transcript_unit(event.get("agent_transcript_path"))
    unit = load(ref) if ref else None
    if not unit:
        trace(decision="skip", why="no LNG-UNIT line or contract", ref=ref, **seen)
        return None
    unit_dir = Path(ref).parent
    run_dir = unit_dir.parent
    adapter = run_adapter(run_dir)
    if adapter is None:
        trace(decision="skip", why="no adapter snapshot in the run", ref=ref, **seen)
        return None
    lang = adapter.get("language", "en")
    if not seen.get("replayed"):
        trace(decision="start", why="the gate began; a later line gives the verdict", unit=unit["id"], **seen)
    old = load(verdict_path(unit_dir, unit["id"]))
    if checked_just_now(old, event):
        trace(decision="skip", why="same head checked seconds ago", unit=unit["id"], **seen)
        held = advice.holds_return(adapter, old)
        return {"decision": "block", "reason": return_text(old, lang)} if old["verdict"] == "red" and not held else None
    attempts = unit_dir / f"{unit['id']}.attempts"
    attempt = int(attempts.read_text() or 0) + 1 if attempts.exists() else 1
    base_v = {"run": unit["run"], "unit": unit["id"], "attempt": attempt, "at": now(), "agent_id": event.get("agent_id")}
    said = last_word(event)
    if said.startswith("BLOCKED"):
        save(verdict_path(unit_dir, unit["id"]), {**base_v, "verdict": "blocked", "reason": said.splitlines()[0][:2000]})
        trace(decision="blocked", unit=unit["id"], **seen)
        return None
    ctx = {"unit": unit, "adapter": adapter, "lang": lang, "attempt": attempt, "cwd": event.get("cwd") or os.getcwd(),
           "run_dir": run_dir, "unit_dir": unit_dir, "agent_type": event.get("agent_type"),
           "transcript": event.get("agent_transcript_path"), "event": event, "in_hook": not seen.get("replayed")}
    v = finish(ctx, base_v)
    trace(decision=v["verdict"], unit=unit["id"], attempt=v["attempt"], reason=v.get("reason"), **seen)
    if v["verdict"] != "red" or advice.holds_return(adapter, v):
        return None
    return {"decision": "block", "reason": return_text(v, lang)}


def last_stop(agent_id):
    """The last stop of this agent that gate.log recorded, rebuilt as a hook event."""
    from .common import HOME
    path = HOME / "gate.log"
    lines = path.read_text(errors="replace").splitlines() if path.exists() else []
    for line in reversed(lines):
        try:
            x = json.loads(line)
        except ValueError:
            continue
        if x.get("agent_id") == agent_id and x.get("cwd") and x.get("transcript") and x.get("agent_type") in WORKERS:
            return {"agent_id": agent_id, "agent_type": x["agent_type"], "cwd": x["cwd"],
                    "agent_transcript_path": x["transcript"]}
    return None


def replay(run_dir, unit_id):
    state = load(Path(run_dir) / "state.json") or {"units": {}}
    agent = (state["units"].get(unit_id) or {}).get("agent")
    event = last_stop(agent) if agent else None
    if event is None:
        die(f"{unit_id}: no verdict, and gate.log has no stop of its agent {agent or '-'}: "
            "tell the worker once: finish: commit and stop, the gate will check")
    decision = run_event(event, {"agent_id": agent, "cwd": event["cwd"], "replayed": True})
    v = load(verdict_path(Path(run_dir) / "units", unit_id))
    if v is None:
        die(f"{unit_id}: the replayed stop gave no verdict; see ~/.cache/lng/gate.log")
    if decision:
        v["return"] = decision["reason"]
    return v


def finish(ctx, base_v, cache=None):
    unit, unit_dir, lang = ctx["unit"], ctx["unit_dir"], ctx["lang"]
    try:
        v = evaluate(ctx, cache)
    except runners.Busy:
        partial = ctx.get("verdict") or {}
        v = {**base_v, "verdict": "busy", "reason": msg(lang, "busy", secs=runners.LOCK_WAIT),
             **{k: partial[k] for k in ("worktree", "head", "files", "lane", "checks", "kind") if k in partial},
             **({"transcript": ctx["transcript"]} if ctx.get("transcript") else {})}
        save(verdict_path(unit_dir, unit["id"]), v)
        return v
    if v["verdict"] == "red":
        advice.count_red(ctx.get("adapter"), unit_dir, unit["id"], v)
        ctx["attempt"] = v["attempt"]
    practice_ledger.record(ctx, v)
    v["agent_id"] = base_v.get("agent_id")
    if ctx.get("transcript"):
        v["transcript"] = ctx["transcript"]
    if v["verdict"] == "red":
        (unit_dir / f"{unit['id']}.attempts").write_text(str(v["attempt"]))
        if v["attempt"] >= MAX_ATTEMPTS:
            v["verdict"] = "exhausted"
            v["reason"] += msg(lang, "exhausted", n=MAX_ATTEMPTS)
    save(verdict_path(unit_dir, unit["id"]), v)
    return v


def resume(run_dir, unit_id):
    run_dir = Path(run_dir)
    unit_dir = run_dir / "units"
    unit = load(unit_dir / f"{unit_id}.json")
    old = load(verdict_path(unit_dir, unit_id))
    if unit is not None and old is None:
        return replay(run_dir, unit_id)
    if unit is None or old is None or not old.get("worktree"):
        die(f"{unit_id}: no verdict with a checked worktree to resume")
    root = old["worktree"]
    moved = git(root, "rev-parse", "HEAD").stdout.strip() != old.get("head")
    if moved:
        if git(root, "status", "--porcelain").stdout.strip():
            die(f"{unit_id}: the worktree {root} moved from {str(old.get('head'))[:12]} and has uncommitted changes; "
                "tell the worker to finish again")
    adapter = run_adapter(run_dir)
    attempts = unit_dir / f"{unit_id}.attempts"
    attempt = int(attempts.read_text() or 0) + 1 if attempts.exists() else 1
    ctx = {"unit": unit, "adapter": adapter, "lang": adapter.get("language", "en"), "attempt": attempt, "cwd": root,
           "run_dir": run_dir, "unit_dir": unit_dir,
           "agent_type": "lng:test-author" if unit.get("kind") == "tests" else "lng:worker",
           "transcript": old.get("transcript"), "event": {}}
    cache = None if moved else {"head": old["head"], "passed": {
        r["name"]: r for r in old.get("checks", []) if r.get("status") == "pass" and r.get("runner", "local") != "manual"}}
    base_v = {"run": unit["run"], "unit": unit_id, "attempt": attempt, "at": now(), "agent_id": old.get("agent_id")}
    v = finish(ctx, base_v, cache)
    trace(decision=v["verdict"], unit=unit_id, attempt=v["attempt"], reason=v.get("reason"), resumed=True)
    return v


def cmd_recheck(a):
    from .common import run_dir
    rd = run_dir(a.run)
    v = resume(rd, a.unit)
    adapter = run_adapter(rd)
    print(advice.verdict_line(adapter, rd / "units", a.run, a.unit, v))
    if v.get("return") and not advice.withheld(adapter, rd / "units", v):
        print(f"The worker did not get this return; send it with SendMessage, then lng started:\n{v['return']}")
    return 0


def register(sub):
    p = sub.add_parser("gate", help="SubagentStop hook: check a stopping worker")
    p.set_defaults(func=cmd_gate)
    p = sub.add_parser("recheck", help="re-run the gate tail for a unit at its checked head, reusing passed checks")
    p.add_argument("--run", required=True)
    p.add_argument("--unit", required=True)
    p.set_defaults(func=cmd_recheck)
