import fcntl
import json
import os
import re
import select
import sys
import traceback
import time
from datetime import datetime
from pathlib import Path

from . import adapter as adapters
from . import advice
from . import integrity, practice_gate, runners, services
from . import practice_measures
from . import integrity_blind as blind
from . import practice_ledger
from . import process_ledger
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


def said_in_order(path):
    """`(kind, text)` for each non-empty assistant text block and `SubagentHandback` message, in transcript order."""
    if not path:
        return []
    said = []
    try:
        with open(path, errors="ignore") as f:
            lines = f.readlines()
    except OSError:
        return []
    for line in lines:
        try:
            m = json.loads(line).get("message") or {}
        except (ValueError, AttributeError):
            continue
        if not isinstance(m, dict) or m.get("role") != "assistant":
            continue
        content = m.get("content")
        for b in [{"type": "text", "text": content}] if isinstance(content, str) else content or []:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "text" and isinstance(b.get("text"), str) and b["text"].strip():
                said.append(("text", b["text"]))
            elif b.get("type") == "tool_use" and b.get("name") == "SubagentHandback":
                message = b.get("input", {}).get("message") if isinstance(b.get("input"), dict) else None
                if isinstance(message, str) and message.strip():
                    said.append(("handback", message))
    return said


def last_word(event):
    """The agent's last word: the payload's `last_assistant_message` when the transcript holds no word equal to it
    (the transcript may be behind the stop); otherwise the later of the transcript's last text block and last
    hand-back message."""
    said = said_in_order(event.get("agent_transcript_path"))
    payload = event.get("last_assistant_message")
    payload = payload.strip() if isinstance(payload, str) else ""
    if payload and payload not in {text.strip() for _, text in said}:
        return payload
    return said[-1][1].strip() if said else payload


def own_background(event):
    """Running background work of the stopping agent itself. The payload lists the whole session's tasks: the
    orchestrator's shells and monitors, and every subagent, the stopping one included. Subagents never count. A shell
    or monitor counts when the agent's own transcript names its id (the tool result that started it does); when the
    transcript cannot be read, every running one counts."""
    tasks = event.get("background_tasks") or []
    if not isinstance(tasks, list):
        return bool(tasks)
    odd = [t for t in tasks if not isinstance(t, dict)]
    running = [t for t in tasks if isinstance(t, dict) and t.get("type") != "subagent"
               and t.get("id") != event.get("agent_id") and t.get("status", "running") == "running"]
    if not running:
        return odd
    try:
        with open(event.get("agent_transcript_path") or "", errors="ignore") as f:
            text = f.read()
    except OSError:
        return odd + running
    return odd + [t for t in running if not t.get("id") or re.search(
        rf"(?<![A-Za-z0-9]){re.escape(str(t['id']))}(?![A-Za-z0-9])", text)]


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
    foreign = older_than_unit(ctx, root, base)
    if foreign:
        return red("foreign", "\n".join(foreign[:20]), msg(lang, "foreign_scope", full=base) + scope_line,
                   n=len(foreign), sample=foreign[0][:60], base=base[:12])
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


def older_than_unit(ctx, root, base):
    """Commits after the base whose committer time is before the unit was first dispatched: the worktree began at
    another commit (the main clone's HEAD) and carries its history, so the worker did not start from the base."""
    st = ((load(Path(ctx["run_dir"]) / "state.json") or {}).get("units") or {}).get(ctx["unit"]["id"]) or {}
    since = st.get("first_dispatched") or st.get("dispatched")
    try:
        since = datetime.strptime(since, "%Y-%m-%dT%H:%M:%S%z").timestamp()
    except (TypeError, ValueError):
        return []
    rows = (line.split(" ", 2) for line in out(root, "log", "--format=%ct %h %s", f"{base}..HEAD").splitlines())
    return [f"{h} {subject}" for ct, h, subject in (r for r in rows if len(r) == 3) if int(ct) < since]


def new_run_state_hits(ctx):
    """Run-state hits no earlier red of this unit reported. A read that was reported once is not reported again:
    the transcript keeps the call for good and the worker cannot undo it. A write is reported every time, because
    what it changed stays changed; a retry starts clean."""
    unit_dir, uid = Path(ctx["unit_dir"]), ctx["unit"]["id"]
    seen_path = unit_dir / f"{uid}.run-state-seen.json"
    seen = set(load(seen_path) or [])
    found = blind.run_state_hits(ctx.get("transcript"), str(unit_dir / f"{uid}.json"))
    hits = [(f"{n}:{text}", kind, text) for n, kind, text in found]
    new = [text for key, kind, text in hits if kind == "write" or key not in seen]
    reads = {key for key, kind, _ in hits if kind == "read"}
    if reads - seen:
        save(seen_path, sorted(seen | reads))
    return new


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
        if problem.get("fresh"):
            v["fresh"] = True
        if "not a git repository" in (v["evidence"] or "") and not (ctx["adapter"].get("tests") or {}).get("git"):
            v["reason"] += msg(ctx["lang"], "needs_git")
        return v

    problem = structure(ctx, v)
    if problem:
        return red(problem)
    touched = new_run_state_hits(ctx)
    if touched:
        return red({"reason": msg(ctx["lang"], "run_state", n=len(touched)), "evidence": "\n".join(touched[:20]),
                        "fresh": True})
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
        msg(lang, "stop_for_fresh" if v.get("fresh") else "fix_and_stop"),
    ])


def verdict_path(unit_dir, uid):
    return Path(unit_dir) / f"{uid}.verdict.json"


HOOK_WAIT = float(os.environ.get("LNG_HOOK_WAIT") or 420)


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
    decision = within_hook(event, seen)
    if decision:
        print(json.dumps(decision, ensure_ascii=False))
    return 0


def within_hook(event, seen, wait=None):
    """The gate runs in a child process in a session of its own; the hook waits for it at most `wait` seconds. The
    harness ends an agent whose stop hook stays silent for about ten minutes, and a gate inside the hook would die
    with it. A longer gate goes on detached and writes its verdict, which `lng wait` and `lng collect` find."""
    wait = HOOK_WAIT if wait is None else wait
    r, w = os.pipe()
    pid = os.fork()
    if pid == 0:
        os.close(r)
        try:
            os.setsid()
            null = os.open(os.devnull, os.O_RDWR)
            for fd in (0, 1, 2):
                os.dup2(null, fd)
            hand_back(w, json.dumps(run_event(event, seen)).encode())
        except BaseException as e:  # noqa: BLE001 - the child must never return into the hook's code
            try:
                trace(decision="error", why=f"the gate failed: {type(e).__name__}: {e}"[:300], **seen)
            except BaseException:  # noqa: BLE001 - nothing is left to tell
                pass
        finally:
            os._exit(0)
    os.close(w)
    with os.fdopen(r, "rb") as pipe:
        ready, _, _ = select.select([pipe], [], [], wait)
        if not ready:
            trace(decision="detached", why=f"the gate takes longer than {wait:g} s; it goes on and writes the verdict",
                  **seen)
            return None
        data = pipe.read()
    os.waitpid(pid, 0)
    try:
        return json.loads(data) if data else None
    except ValueError:
        return None


def hand_back(w, data):
    """Hands the gate's decision to the hook that is still waiting. A hook that detached has closed the pipe: the
    verdict is already on disk, so there is no one to hand the decision to and nothing has failed."""
    try:
        while data:
            data = data[os.write(w, data):]
    except BrokenPipeError:
        return


def gate_lock(unit_dir, uid, wait=2.0):
    """The unit's gate lock, held while a gate checks it; None when another gate holds it. It waits a moment, so a
    look by `gate_running` at the same instant does not cost the stop its gate."""
    unit_dir.mkdir(parents=True, exist_ok=True)
    handle = open(Path(unit_dir) / f"{uid}.gate.lock", "a+")
    end = time.monotonic() + wait
    while True:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except BlockingIOError:
            if time.monotonic() >= end:
                handle.close()
                return None
            time.sleep(0.05)
    handle.seek(0)
    handle.truncate()
    handle.write(json.dumps({"pid": os.getpid(), "at": now()}))
    handle.flush()
    return handle


def gate_running(unit_dir, uid):
    path = Path(unit_dir) / f"{uid}.gate.lock"
    if not path.exists():
        return False
    with open(path) as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(handle, fcntl.LOCK_UN)
    return False


def failed(unit_dir, base_v, error):
    """A gate that raised: the verdict `error` names it. No attempt is spent: the worker did not cause it."""
    v = {**base_v, "verdict": "error", "reason": f"the gate failed: {type(error).__name__}: {error}"[:600],
         "evidence": "".join(traceback.format_exception(type(error), error, error.__traceback__))[-3000:]}
    save(verdict_path(unit_dir, base_v["unit"]), v)
    process_ledger.record_error(unit_dir, base_v, v)
    return v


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
    lock = gate_lock(unit_dir, unit["id"])
    if lock is None:
        trace(decision="skip", why="a gate for this unit is already running; it writes the verdict", unit=unit["id"],
              **seen)
        return None
    base_v = {"run": unit["run"], "unit": unit["id"], "at": now(), "agent_id": event.get("agent_id")}
    try:
        return checked(event, seen, unit, unit_dir, run_dir, adapter, base_v)
    except (Exception, SystemExit) as e:  # noqa: BLE001 - any failure becomes a verdict, never a silent exit
        v = failed(unit_dir, base_v, e)
        trace(decision="error", unit=unit["id"], reason=v["reason"], **seen)
        return None
    finally:
        lock.close()


def checked(event, seen, unit, unit_dir, run_dir, adapter, base_v):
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
    base_v["attempt"] = attempt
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
    process_ledger.record_cost(ctx, v, base_v)
    save(verdict_path(unit_dir, unit["id"]), v)
    return v


def resume(run_dir, unit_id):
    run_dir = Path(run_dir)
    unit_dir = run_dir / "units"
    unit = load(unit_dir / f"{unit_id}.json")
    if unit is not None and gate_running(unit_dir, unit_id):
        die(f"{unit_id}: a gate is checking this unit now; wait for it: lng wait --run {unit['run']} --unit {unit_id}")
    old = load(verdict_path(unit_dir, unit_id))
    if unit is not None and (old is None or old.get("verdict") == "error"):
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
    lock = gate_lock(unit_dir, unit_id)
    if lock is None:
        die(f"{unit_id}: a gate is checking this unit now; wait for it: lng wait --run {unit['run']} --unit {unit_id}")
    try:
        v = finish(ctx, base_v, cache)
    except (Exception, SystemExit) as e:  # noqa: BLE001 - a failure is a verdict the orchestrator can act on
        v = failed(unit_dir, base_v, e)
    finally:
        lock.close()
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
