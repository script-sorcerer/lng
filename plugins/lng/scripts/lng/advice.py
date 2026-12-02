import fcntl
import hashlib
import json
import os
import re
import secrets
import sys
from pathlib import Path

from . import process_ledger
from .common import HOME, MAX_ATTEMPTS, die, load, now, overlap, run_dir, save, trace

ADVISOR = "lng:advisor"
MODEL = "fable"
REQUEST_RE = re.compile(r"LNG-ADVISE:\s*(\S+)")
TEXT_LIMIT = 6000
ASK = "ASK THE PERSON"
REQUEST_NAME = re.compile(r"^([a-z0-9][a-z0-9-]{0,47})\.advice-request-([0-9a-f]{16})\.json$")
FALSY = {"", "0", "false", "no", "off"}


def enabled(adapter):
    """The advisor's part of the graph is on unless the adapter says `advisor: false`."""
    return (adapter or {}).get("advisor", True) is not False


def new_request_path(unit_dir, v):
    """A request file of its own for every `lng advise` call: the verdict key's hash plus a random part."""
    key = hashlib.sha1(json.dumps(verdict_key(v), sort_keys=True).encode()).hexdigest()[:8]
    return Path(unit_dir) / f"{v['unit']}.advice-request-{key}{secrets.token_hex(4)}.json"


def requests(unit_dir, uid):
    return [r for p in sorted(Path(unit_dir).glob(f"{uid}.advice-request-*.json"))
            if REQUEST_NAME.match(p.name) for r in [load(p)] if isinstance(r, dict)]


def started_for(unit_dir, v):
    """An advisor was started for exactly this verdict: a request names it."""
    return any(answers(r, v) for r in requests(unit_dir, v.get("unit")))


def owed_path(unit_dir, uid):
    return Path(unit_dir) / f"{uid}.advice-owed.json"


def entries_path(unit_dir, uid):
    return Path(unit_dir) / f"{uid}.advice.json"


def own_prefix(unit_dir, uid):
    """Every run-state file of one unit starts with this, spelled as the request prints it; the advisor may read
    those and nothing else there."""
    return str(Path(unit_dir) / f"{uid}.")


def verdict_key(v):
    return {"attempt": v.get("attempt"), "at": v.get("at"), "head": v.get("head"), "verdict": v.get("verdict")}


def answers(entry, v):
    """An entry answers one verdict: the same attempt, `at` and head."""
    f = (entry or {}).get("for") or {}
    return bool(v) and all(f.get(k) == v.get(k) for k in ("attempt", "at", "head"))


def entries(unit_dir, uid):
    found = load(entries_path(unit_dir, uid), [])
    if not isinstance(found, list):
        raise ValueError(f"{entries_path(unit_dir, uid)} is not a list of entries")
    return found


def entry_for(unit_dir, v):
    """The latest entry that answers this verdict, or None."""
    if not v:
        return None
    return next((e for e in reversed(entries(unit_dir, v.get("unit"))) if answers(e, v)), None)


def append(unit_dir, uid, entry):
    """Add an entry under a lock, so two advisors that stop at once both land. A corrupt file raises and stays."""
    path = entries_path(unit_dir, uid)
    with open(path.with_name(path.name + ".lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        save(path, entries(unit_dir, uid) + [entry])


def second_red(v):
    return bool(v) and v.get("verdict") == "red" and v.get("attempt") == MAX_ATTEMPTS - 1


def holds_return(adapter, v):
    """The hook does not block on this red: the return waits for the advisor's entry."""
    return enabled(adapter) and second_red(v)


def withheld(adapter, unit_dir, v):
    """A second red that has no entry yet: its return is not relayed."""
    return holds_return(adapter, v) and entry_for(unit_dir, v) is None


def owed(adapter, unit_dir, uid):
    """The latest red at attempt `MAX_ATTEMPTS - 1` has no entry. Only a new contract clears the debt."""
    key = load(owed_path(unit_dir, uid))
    return enabled(adapter) and isinstance(key, dict) and not any(answers(e, key) for e in entries(unit_dir, uid))


def count_red(adapter, unit_dir, uid, v):
    """Hold a red that would be the last attempt while advice is owed; a red at `MAX_ATTEMPTS - 1` becomes the debt."""
    if v["attempt"] >= MAX_ATTEMPTS and owed(adapter, unit_dir, uid):
        v["attempt"] = MAX_ATTEMPTS - 1
    if enabled(adapter) and v["attempt"] == MAX_ATTEMPTS - 1:
        save(owed_path(unit_dir, uid), {k: v.get(k) for k in ("attempt", "at", "head")})


def advise_command(run, uid):
    return f"lng advise --run {run} --unit {uid}"


def advise_steps(run, uid):
    return (f"Run {advise_command(run, uid)}, start the agent with exactly the printed parameters "
            f"(run_in_background: true, no worktree isolation), and after its task notification "
            f"lng collect --run {run} --unit {uid} again")


def next_step(run, uid, v, unit_dir):
    """Start the advisor, or, when one was already started for this verdict, wait or record why none came."""
    if not started_for(unit_dir, v):
        return f"{advise_steps(run, uid)}."
    return ("An advisor was already started for this verdict: wait for its task notification. If it has finished "
            "and this line is still printed, the hook left no entry: "
            f"{advise_command(run, uid)} --skip \"<what the advice- lines of ~/.cache/lng/gate.log say>\". "
            f"If no advisor was ever started for it (for example after a context compaction), run "
            f"{advise_command(run, uid)} again")


def withheld_line(run, uid, v, unit_dir):
    return (f"{uid}: red on attempt {v.get('attempt')} of {MAX_ATTEMPTS}; the return waits for the advisor. "
            f"{next_step(run, uid, v, unit_dir)}")


def verdict_line(adapter, unit_dir, run, uid, v):
    """`<unit>: <verdict>: <reason>`, except for a withheld red, whose reason waits for the advisor."""
    if withheld(adapter, unit_dir, v):
        return withheld_line(run, uid, v, unit_dir)
    return f"{uid}: {v['verdict']}: {v.get('reason', '')}"


def fenced(text):
    """Advice inside a `---` block: a line of its own `---` would end the block early."""
    return "\n".join("- - -" if line.strip() == "---" else line for line in text.splitlines())


def no_advice_line(uid, entry):
    why = entry.get("reason") or "-"
    return f"{uid}: no advice came ({entry.get('status')}: {why})."


def relay_red(run, uid, agent, returned, entry):
    """The red return for SendMessage, with the advisor's entry for this verdict when one exists."""
    head = (f"{uid}: red. Send the text between the lines to the same worker ({agent}) with SendMessage, "
            f"then lng started --run {run} --unit {uid} --agent {agent}")
    text = (entry or {}).get("text") or ""
    if entry and entry.get("status") == "given" and text.startswith(ASK):
        return (f"{head}\n---\n{returned}\n---\n{uid}: the advisor says only the person can decide: {text}\n"
                "Ask the person first and add their answer to the text you send.")
    if entry and entry.get("status") == "given":
        return f"{head}\n---\n{returned}\nADVICE (the advisor's; the gate still decides)\n{fenced(text)}\n---"
    tail = f"\n{no_advice_line(uid, entry)}" if entry else ""
    return f"{head}\n---\n{returned}\n---{tail}"


def blocked_line(run, uid, agent, v, adapter, unit_dir):
    question = v.get("reason", "")
    old = f"{uid}: the worker stopped with a question: {question}. Answer with SendMessage or ask the person"
    if not enabled(adapter) or "read blind paths" in question:
        return old
    entry = entry_for(unit_dir, v)
    if entry is None:
        return f"{uid}: the worker stopped with a question: {question}. {next_step(run, uid, v, unit_dir)}"
    text = entry.get("text") or ""
    if entry.get("status") != "given":
        return f"{old}\n{no_advice_line(uid, entry)}"
    if text.startswith(ASK):
        return (f"{uid}: the worker asked: {question}. The advisor says the question goes to the person:\n{text}\n"
                f"With their answer: SendMessage to the same worker ({agent}), then "
                f"lng started --run {run} --unit {uid} --agent {agent}")
    return (f"{uid}: the worker asked: {question}. Send the advisor's answer between the lines to the same worker "
            f"({agent}) with SendMessage, then lng started --run {run} --unit {uid} --agent {agent}\n---\n{fenced(text)}\n---")


def logs(unit_dir, uid):
    return sorted(str(p) for p in Path(unit_dir).glob(f"{uid}.attempt-*.log"))


AGENTS = Path(__file__).resolve().parent.parent.parent / "agents"


def rules(contract):
    """The worker's own agent file: the rules the advised agent works under."""
    return str(AGENTS / ("test-author.md" if contract.get("kind") == "tests" else "worker.md"))


def request(rd, plan, v, contract):
    """What the advisor reads. A tests unit's request names only its contract, its verdict and its blind masks."""
    uid = contract["id"]
    unit_dir = rd / "units"
    r = {"run": contract["run"], "unit": uid, "kind": contract.get("kind", "impl"), "for": verdict_key(v),
         "contract": str(unit_dir / f"{uid}.json"), "verdict_file": str(unit_dir / f"{uid}.verdict.json"),
         "rules": rules(contract)}
    if contract.get("kind") == "tests":
        r["blind"] = contract.get("blind") or []
        return r
    r.update(reason=v.get("reason", ""), worktree=v.get("worktree") or plan["integration_worktree"],
             base=contract["base"], head=v.get("head"), scope=contract["scope"], logs=logs(unit_dir, uid))
    return r


def diff_paths(contract):
    """The scope masks a tests unit's advisor may pass to git diff: none that meets a blind mask."""
    blind = contract.get("blind") or []
    return [m for m in contract["scope"] if not any(overlap(m, b) for b in blind)]


def start_parameters(path, uid, req, contract):
    lines = [f"LNG-ADVISE: {path}",
             f"Advise on unit {uid}: verdict {req['for']['verdict']}, attempt {req['for']['attempt']} of "
             f"{MAX_ATTEMPTS}. The request is in the file above.",
             f"The {'test author' if req['kind'] == 'tests' else 'worker'} works under the rules in {req['rules']}."]
    if req.get("blind"):
        safe = diff_paths(contract)
        diff = (f"When the verdict names a head, diff only these paths: git -C <worktree> diff <base>..<head> -- "
                f"{' '.join(safe)}" if safe else "Do not run git diff.")
        lines.append("This is a tests unit: never read, search, list or name paths that match "
                     f"{', '.join(req['blind'])}, in any checkout. The worktree and head are in the verdict file, "
                     f"the base and scope in the contract. Use absolute paths and give every search a path. {diff}")
    return {"unit": uid, "subagent_type": ADVISOR, "model": MODEL,
            "description": f"advise unit {uid}"[:60], "prompt": "\n".join(lines)}


def cmd_advise(a):
    from .graph import plan_and_state
    rd, plan, _ = plan_and_state(a.run, a.unit)
    if not enabled(load(rd / "adapter.json")):
        die(f"{a.unit}: the advisor is off in the adapter (advisor: false); go on without it")
    unit_dir = rd / "units"
    v = load(unit_dir / f"{a.unit}.verdict.json")
    verdict = (v or {}).get("verdict") or "none"
    if verdict not in ("red", "blocked"):
        die(f"{a.unit}: the verdict is {verdict}; the advisor answers only a red or blocked verdict")
    if a.skip is not None:
        reason = " ".join(a.skip.split())
        if not reason:
            die("--skip needs a reason: why the advisor cannot run here")
        append(unit_dir, a.unit, {"for": verdict_key(v), "status": "skipped", "model": None, "reason": reason,
                                  "at": now(), "agent_id": None})
        print(f"{a.unit}: advice skipped ({reason}). Next: lng collect --run {a.run} --unit {a.unit}")
        return 0
    contract = load(unit_dir / f"{a.unit}.json")
    if contract is None:
        die(f"{a.unit}: no contract in the run")
    req = request(rd, plan, v, contract)
    path = new_request_path(unit_dir, v)
    save(path, req)
    print(json.dumps(start_parameters(path, a.unit, req, contract), ensure_ascii=False, indent=2))
    return 0


def models(transcript):
    """The model ids of the advisor's own answers; synthetic entries (`<synthetic>`) are not answers."""
    found = []
    try:
        with open(transcript, errors="replace") as f:
            lines = f.readlines()
    except (OSError, TypeError):
        return found
    for line in lines:
        try:
            m = json.loads(line).get("message") or {}
        except (ValueError, AttributeError):
            continue
        model = m.get("model") if isinstance(m, dict) and m.get("role") == "assistant" else None
        if isinstance(model, str) and model and not model.startswith("<") and model not in found:
            found.append(model)
    return found


def request_of(ref):
    """`(unit id or None, units dir, request, why)` for the path an `LNG-ADVISE` line names; only
    `<home>/runs/<run>/units/<id>.advice-request-<token>.json` is a request."""
    path = Path(ref).resolve()
    runs = (HOME / "runs").resolve()
    name = REQUEST_NAME.match(path.name)
    uid = name.group(1) if name else None
    if not name or path.parent.name != "units" or path.parent.parent.parent != runs:
        return uid, None, None, f"not a request path under {runs}"
    req = load(path)
    if not isinstance(req, dict) or req.get("unit") != uid or req.get("run") != path.parent.parent.name:
        return uid, None, None, "the request is missing or names another unit or run"
    return uid, path.parent, req, None


def blind_hits(unit_dir, req, transcript):
    """The blind-path audit of a tests unit's test author, run on the advisor's transcript."""
    from . import integrity_blind as blind
    from .integrity_run import tree_files
    contract = load(Path(unit_dir) / f"{req['unit']}.json") or {}
    masks = contract.get("blind")
    if contract.get("kind") != "tests" or not masks:
        return []
    plan = load(Path(unit_dir).parent / "plan.json") or {}
    verdict = load(Path(unit_dir) / f"{req['unit']}.verdict.json") or {}
    root = verdict.get("worktree") or plan.get("integration_worktree")
    files = tree_files(root, contract["base"]) | (tree_files(root, verdict["head"]) if verdict.get("head") else set())
    return blind.audit(transcript, root, files, masks, own_prefix(run_dir(req["run"]) / "units", req["unit"]),
                       allowed=[req["rules"]] if req.get("rules") else [])


def judge(unit_dir, req, transcript, said):
    """`(status, model, text, reason)` for the advisor's stop."""
    seen = models(transcript)
    model = ", ".join(seen) or "unknown"
    other = [m for m in seen if MODEL not in m.lower()]
    if other:
        return "rejected", model, None, f"the advisor ran on {', '.join(other)}, not Fable"
    hits = blind_hits(unit_dir, req, transcript)
    if hits is None:
        return "rejected", model, None, "the advisor's transcript could not be audited"
    if hits:
        return "rejected", model, None, f"read {len(hits)} blind paths"
    if not said:
        return "rejected", model, None, "the advisor's last message is empty"
    return "given", model, said[:TEXT_LIMIT], None


def safe_trace(**fields):
    """A trace line that never fails the hook."""
    try:
        trace(**fields)
    except Exception:  # noqa: BLE001 - gate.log may be unwritable; the hook still exits 0
        pass


def cmd_advised(_):
    """The advisor's stop hook: it records at most one entry and trace lines, never a decision, and always exits 0."""
    known = {}
    try:
        event = json.load(sys.stdin)
        record(event if isinstance(event, dict) else {}, known)
    except Exception as e:  # noqa: BLE001 - the hook must let the advisor stop whatever went wrong
        why = f"{type(e).__name__}: {e}"
        if known.get("current") and not known.get("written"):
            try:
                append(known["unit_dir"], known["uid"], {
                    "for": known["for"], "status": "rejected", "model": None, "reason": f"the hook failed: {why}",
                    "at": now(), "agent_id": known.get("agent_id")})
            except Exception as again:  # noqa: BLE001 - a corrupt entries file stays as it is
                why = f"{why}; no entry written: {type(again).__name__}: {again}"
        safe_trace(decision="advice-error", why=why, advice_for=known.get("uid"))
    return 0


def record(event, known):
    """Write the entry for the advisor's stop; `known` tells the caller how far it got."""
    from .gate import last_word, transcript_unit
    seen = {"agent_type": event.get("agent_type"), "agent_id": event.get("agent_id"),
            "advisor_transcript": event.get("agent_transcript_path")}
    if event.get("agent_type") != ADVISOR:
        safe_trace(decision="advice-skip", why="not the lng advisor", **seen)
        return
    transcript = event.get("agent_transcript_path")
    ref = transcript_unit(transcript, REQUEST_RE)
    uid, unit_dir, req, why = request_of(ref) if ref else (None, None, None, "no LNG-ADVISE line")
    known["uid"] = uid
    if req is None:
        safe_trace(decision="advice-skip", why=why, request=ref, advice_for=uid, **seen)
        return
    v = load(Path(unit_dir) / f"{uid}.verdict.json")
    if not answers(req, v):
        safe_trace(decision="advice-stale", why="the unit's verdict changed after the request", advice_for=uid,
              request=ref, **seen)
        return
    known.update(current=True, unit_dir=unit_dir, agent_id=event.get("agent_id"), **{"for": req["for"]})
    status, model, text, reason = judge(unit_dir, req, transcript, last_word(event))
    entry = {"for": req["for"], "status": status, "model": model, "at": now(), "agent_id": event.get("agent_id")}
    entry.update({"text": text} if text is not None else {"reason": reason})
    append(unit_dir, uid, entry)
    known["written"] = True
    process_ledger.record_ask(unit_dir, uid, v, entry)
    safe_trace(decision=f"advice-{status}", advice_for=uid, run=req.get("run"), reason=reason, model=model, **seen)


def summary(rd, plan):
    """Every entry of the run, in plan order, for `lng final`."""
    rows = []
    for u in plan["units"]:
        for e in entries(Path(rd) / "units", u["id"]):
            f = e.get("for") or {}
            row = {"unit": u["id"], "attempt": f.get("attempt"), "verdict": f.get("verdict"),
                   "status": e.get("status"), "model": e.get("model")}
            if e.get("reason"):
                row["reason"] = e["reason"]
            rows.append(row)
    return rows


def summary_line(row):
    tail = f" ({row['reason']})" if row.get("reason") else ""
    return (f"advice: {row['unit']} attempt {row['attempt']} {row['verdict']}: {row['status']}, "
            f"model {row['model'] or '-'}{tail}")


def settings_model(root, env):
    user = Path(env.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    for path in (Path(root) / ".claude" / "settings.local.json", Path(root) / ".claude" / "settings.json",
                 user / "settings.json"):
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and "advisorModel" in data:
            return data["advisorModel"], path
    return None, None


def status_line(root, env=None):
    env = os.environ if env is None else env
    off = " Work goes on without it."
    try:
        adapter = json.loads((Path(root) / ".claude" / "lng.json").read_text())
    except (OSError, ValueError):
        adapter = None
    if isinstance(adapter, dict) and adapter.get("advisor") is False:
        return "advisor: off in the adapter (advisor: false in .claude/lng.json)." + off
    if str(env.get("CLAUDE_CODE_DISABLE_ADVISOR_TOOL", "")).strip().lower() not in FALSY:
        return "advisor: the tool is disabled by the environment (CLAUDE_CODE_DISABLE_ADVISOR_TOOL)." + off
    model, source = settings_model(root, env)
    if isinstance(model, str) and MODEL in model.lower():
        return f"advisor: {model} ({source})"
    named = f"the settings name {model!r} ({source}), not Fable" if model is not None else "no settings name it"
    return (f"advisor: not on, {named}. Turn it on with /advisor fable, or \"advisorModel\": \"fable\" in the "
            "settings; a session's /advisor is not visible to this check." + off)


def agent_line(plugin=None):
    """Whether the plugin this CLI runs from ships the advisor agent. The session's own list of agent types is not
    visible here: a session started before the plugin had it does not list `lng:advisor`."""
    plugin = Path(plugin or Path(__file__).resolve().parents[2])
    path = plugin / "agents" / "advisor.md"
    if not path.exists():
        return (f"agent lng:advisor: this lng ({plugin}) has no agents/advisor.md. Put \"advisor\": false in the plan "
                "so the run does not wait for advice.")
    return (f"agent lng:advisor: {path}. If the session's Agent tool does not list lng:advisor, the session loaded an "
            "older plugin: run /reload-plugins, or put \"advisor\": false in the plan.")


def cmd_advisor_status(a):
    print(status_line(a.root))
    print(agent_line())
    return 0


def register(sub):
    p = sub.add_parser("advise", help="start the advisor on a unit's red or blocked verdict")
    p.add_argument("--run", required=True)
    p.add_argument("--unit", required=True)
    p.add_argument("--skip", help="record that the advisor cannot run here, with the reason")
    p.set_defaults(func=cmd_advise)
    p = sub.add_parser("advised", help="SubagentStop hook: record the advisor's entry")
    p.set_defaults(func=cmd_advised)
    p = sub.add_parser("advisor", help="the advisor tool's state in the settings")
    s = p.add_subparsers(dest="advisor_cmd", required=True)
    q = s.add_parser("status")
    q.add_argument("--root", default=".")
    q.set_defaults(func=cmd_advisor_status)
