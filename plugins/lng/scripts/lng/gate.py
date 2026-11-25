import json
import os
import sys
from pathlib import Path

from . import adapter as adapters
from . import integrity, runners, services
from .common import (MAX_ATTEMPTS, UNIT_RE, WORKERS, changed_files, git, load, matches, msg, now, out,
                     save, trace)


def transcript_unit(path):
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
                found = UNIT_RE.search(text)
                if found:
                    return found.group(1)
    return None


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


def evaluate(ctx):
    unit = ctx["unit"]
    v = {"run": unit["run"], "unit": unit["id"], "kind": unit.get("kind", "impl"), "attempt": ctx["attempt"],
         "at": now(), "base": unit["base"]}

    def red(problem):
        v.update(verdict=problem.get("verdict", "red"), reason=problem["reason"],
                 evidence=problem.get("evidence", ""), scope=problem.get("scope") or v["scope"])
        return v

    problem = structure(ctx, v)
    if problem:
        return red(problem)
    v["lane"] = ctx["lane"] = adapters.lane(ctx["adapter"], ctx["files"])
    problem = services.bootstrap(ctx)
    if problem:
        return red({"reason": "bootstrap failed", "evidence": problem})
    problem = integrity.before_checks(ctx)
    if problem:
        return red(problem)
    checks = adapters.select_checks(ctx["adapter"], ctx["files"], unit.get("checks", []))
    results, failure = runners.run_checks(ctx, checks, ctx["unit_dir"] / f"{unit['id']}.attempt-{ctx['attempt']}.log",
                                          services=services.ensure)
    v["checks"] = results
    if failure:
        failed = results[-1]
        return red({"reason": msg(ctx["lang"], "check_failed", name=failed["name"], cmd=failed["cmd"], rc=failed["rc"]),
                    "evidence": failure["evidence"],
                    "scope": msg(ctx["lang"], "check_failed_scope") + v["scope"]})
    waiting = runners.pending(results)
    if waiting:
        v.update(verdict="manual-pending", reason=msg(ctx["lang"], "manual_pending", names=", ".join(waiting)))
        return v
    problem = integrity.after_checks(ctx, results)
    if problem:
        return red(problem)
    v["verdict"] = integrity.decide(ctx, v)
    v["reason"] = {"hold": msg(ctx["lang"], "hold"),
                   "tests-review": msg(ctx["lang"], "tests_review", lane=unit.get("planned_lane", v["lane"]))
                   }.get(v["verdict"], msg(ctx["lang"], "all_passed"))
    return v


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
            "cwd": event.get("cwd"), "background_tasks": event.get("background_tasks")}
    if event.get("agent_type") not in WORKERS:
        trace(decision="skip", why="not an lng agent", **seen)
        return 0
    if event.get("background_tasks"):
        trace(decision="skip", why="background tasks still running", **seen)
        return 0
    ref = transcript_unit(event.get("agent_transcript_path"))
    unit = load(ref) if ref else None
    if not unit:
        trace(decision="skip", why="no LNG-UNIT line or contract", ref=ref, **seen)
        return 0
    unit_dir = Path(ref).parent
    run_dir = unit_dir.parent
    adapter = run_adapter(run_dir)
    if adapter is None:
        trace(decision="skip", why="no adapter snapshot in the run", ref=ref, **seen)
        return 0
    lang = adapter.get("language", "en")
    attempts = unit_dir / f"{unit['id']}.attempts"
    attempt = int(attempts.read_text() or 0) + 1 if attempts.exists() else 1
    base_v = {"run": unit["run"], "unit": unit["id"], "attempt": attempt, "at": now(), "agent_id": event.get("agent_id")}
    said = str(event.get("last_assistant_message") or "").strip()
    if said.startswith("BLOCKED"):
        save(verdict_path(unit_dir, unit["id"]), {**base_v, "verdict": "blocked", "reason": said.splitlines()[0][:2000]})
        trace(decision="blocked", unit=unit["id"], **seen)
        return 0
    ctx = {"unit": unit, "adapter": adapter, "lang": lang, "attempt": attempt, "cwd": event.get("cwd") or os.getcwd(),
           "run_dir": run_dir, "unit_dir": unit_dir, "agent_type": event.get("agent_type"),
           "transcript": event.get("agent_transcript_path"), "event": event}
    try:
        v = evaluate(ctx)
    except runners.Busy:
        save(verdict_path(unit_dir, unit["id"]), {**base_v, "verdict": "busy",
                                                  "reason": msg(lang, "busy", secs=runners.LOCK_WAIT)})
        trace(decision="busy", unit=unit["id"], **seen)
        return 0
    v["agent_id"] = event.get("agent_id")
    if v["verdict"] == "red":
        attempts.write_text(str(attempt))
        if attempt >= MAX_ATTEMPTS:
            v["verdict"] = "exhausted"
            v["reason"] += msg(lang, "exhausted", n=MAX_ATTEMPTS)
    save(verdict_path(unit_dir, unit["id"]), v)
    trace(decision=v["verdict"], unit=unit["id"], attempt=attempt, reason=v.get("reason"), **seen)
    if v["verdict"] == "red":
        print(json.dumps({"decision": "block", "reason": return_text(v, lang)}, ensure_ascii=False))
    return 0


def register(sub):
    p = sub.add_parser("gate", help="SubagentStop hook: check a stopping worker")
    p.set_defaults(func=cmd_gate)
