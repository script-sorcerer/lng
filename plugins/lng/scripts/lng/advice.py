import json
import os
import re
import sys
from pathlib import Path

from .common import HOME, ID_RE, MAX_ATTEMPTS, die, load, now, overlap, run_dir, save, trace

ADVISOR = "lng:advisor"
MODEL = "fable"
REQUEST_RE = re.compile(r"LNG-ADVISE:\s*(\S+)")
TEXT_LIMIT = 6000
ASK = "ASK THE PERSON"
FALSY = {"", "0", "false", "no", "off"}


def enabled(adapter):
    """The advisor's part of the graph is on unless the adapter says `advisor: false`."""
    return (adapter or {}).get("advisor", True) is not False


def request_path(unit_dir, uid):
    return Path(unit_dir) / f"{uid}.advice-request.json"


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
    return found if isinstance(found, list) else []


def entry_for(unit_dir, v):
    """The latest entry that answers this verdict, or None."""
    if not v:
        return None
    return next((e for e in reversed(entries(unit_dir, v.get("unit"))) if answers(e, v)), None)


def append(unit_dir, uid, entry):
    save(entries_path(unit_dir, uid), entries(unit_dir, uid) + [entry])


def second_red(v):
    return bool(v) and v.get("verdict") == "red" and v.get("attempt") == MAX_ATTEMPTS - 1


def holds_return(adapter, v):
    """The hook does not block on this red: the return waits for the advisor's entry."""
    return enabled(adapter) and second_red(v)


def withheld(adapter, unit_dir, v):
    """A second red that has no entry yet: its return is not relayed and the next red does not spend an attempt."""
    return holds_return(adapter, v) and entry_for(unit_dir, v) is None


def advise_command(run, uid):
    return f"lng advise --run {run} --unit {uid}"


def advise_steps(run, uid):
    return (f"Run {advise_command(run, uid)}, start the agent with exactly the printed parameters "
            f"(run_in_background: true, no worktree isolation), and after its task notification "
            f"lng collect --run {run} --unit {uid} again")


def withheld_line(run, uid, v):
    return (f"{uid}: red on attempt {v.get('attempt')} of {MAX_ATTEMPTS}; the return waits for the advisor. "
            f"{advise_steps(run, uid)}.")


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
        return f"{head}\n---\n{returned}\nADVICE (the advisor's; the gate still decides)\n{text}\n---"
    tail = f"\n{no_advice_line(uid, entry)}" if entry else ""
    return f"{head}\n---\n{returned}\n---{tail}"


def blocked_line(run, uid, agent, v, adapter, unit_dir):
    question = v.get("reason", "")
    old = f"{uid}: the worker stopped with a question: {question}. Answer with SendMessage or ask the person"
    if not enabled(adapter) or "read blind paths" in question:
        return old
    entry = entry_for(unit_dir, v)
    if entry is None:
        return f"{uid}: the worker stopped with a question: {question}. {advise_steps(run, uid)}."
    text = entry.get("text") or ""
    if entry.get("status") != "given":
        return f"{old}\n{no_advice_line(uid, entry)}"
    if text.startswith(ASK):
        return (f"{uid}: the worker asked: {question}. The advisor says the question goes to the person:\n{text}\n"
                f"With their answer: SendMessage to the same worker ({agent}), then "
                f"lng started --run {run} --unit {uid} --agent {agent}")
    return (f"{uid}: the worker asked: {question}. Send the advisor's answer between the lines to the same worker "
            f"({agent}) with SendMessage, then lng started --run {run} --unit {uid} --agent {agent}\n---\n{text}\n---")


def logs(unit_dir, uid):
    return sorted(str(p) for p in Path(unit_dir).glob(f"{uid}.attempt-*.log"))


def request(rd, plan, v, contract):
    """What the advisor reads. A tests unit's request names only its contract, its verdict and its blind masks."""
    uid = contract["id"]
    unit_dir = rd / "units"
    r = {"run": contract["run"], "unit": uid, "kind": contract.get("kind", "impl"), "for": verdict_key(v),
         "contract": str(unit_dir / f"{uid}.json"), "verdict_file": str(unit_dir / f"{uid}.verdict.json")}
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
             f"{MAX_ATTEMPTS}. The request is in the file above."]
    if "blind" in req:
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
    path = request_path(unit_dir, a.unit)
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
    """The request a valid `LNG-ADVISE` path names: `<home>/runs/<run>/units/<id>.advice-request.json`."""
    path = Path(ref).resolve()
    runs = (HOME / "runs").resolve()
    uid = path.name[:-len(".advice-request.json")] if path.name.endswith(".advice-request.json") else ""
    if path.parent.name != "units" or path.parent.parent.parent != runs or not ID_RE.match(uid):
        return None, None, f"not a request path under {runs}"
    req = load(path)
    if not isinstance(req, dict) or req.get("unit") != uid or req.get("run") != path.parent.parent.name:
        return None, None, "the request is missing or names another unit or run"
    return path.parent, req, None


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
    hits = blind.audit(transcript, root, files, masks, own_prefix(run_dir(req["run"]) / "units", req["unit"]))
    return ["the advisor's transcript cannot be read, so the blind audit could not run"] if hits is None else hits


def judge(unit_dir, req, transcript, said):
    """`(status, model, text, reason)` for the advisor's stop."""
    seen = models(transcript)
    model = ", ".join(seen) or "unknown"
    other = [m for m in seen if MODEL not in m.lower()]
    if other:
        return "rejected", model, None, f"the advisor ran on {', '.join(other)}, not Fable"
    hits = blind_hits(unit_dir, req, transcript)
    if hits:
        return "rejected", model, None, f"the advisor of a tests unit reached blind paths: {'; '.join(hits[:5])}"
    if not said:
        return "rejected", model, None, "the advisor's last message is empty"
    return "given", model, said[:TEXT_LIMIT], None


def cmd_advised(_):
    """The advisor's stop hook: it records an entry or a trace line, never a decision, and always exits 0."""
    try:
        event = json.load(sys.stdin)
    except ValueError:
        trace(decision="advice-skip", why="stdin is not JSON")
        return 0
    try:
        record(event if isinstance(event, dict) else {})
    except Exception as e:  # noqa: BLE001 - the hook must let the advisor stop whatever went wrong
        trace(decision="advice-error", why=f"{type(e).__name__}: {e}")
    return 0


def record(event):
    from .gate import last_said, transcript_unit
    seen = {"agent_type": event.get("agent_type"), "agent_id": event.get("agent_id"),
            "advisor_transcript": event.get("agent_transcript_path")}
    if event.get("agent_type") != ADVISOR:
        trace(decision="advice-skip", why="not the lng advisor", **seen)
        return
    transcript = event.get("agent_transcript_path")
    ref = transcript_unit(transcript, REQUEST_RE)
    unit_dir, req, why = request_of(ref) if ref else (None, None, "no LNG-ADVISE line")
    if req is None:
        trace(decision="advice-skip", why=why, request=ref, **seen)
        return
    uid = req["unit"]
    v = load(Path(unit_dir) / f"{uid}.verdict.json")
    if not answers({"for": req.get("for")}, v):
        trace(decision="advice-stale", why="the unit's verdict changed after the request", advice_for=uid,
              request=ref, **seen)
        return
    said = str(event.get("last_assistant_message") or last_said(transcript) or "").strip()
    status, model, text, reason = judge(unit_dir, req, transcript, said)
    entry = {"for": req["for"], "status": status, "model": model, "at": now(), "agent_id": event.get("agent_id")}
    entry.update({"text": text} if text is not None else {"reason": reason})
    append(unit_dir, uid, entry)
    trace(decision=f"advice-{status}", advice_for=uid, run=req.get("run"), reason=reason, model=model, **seen)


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


def cmd_advisor_status(a):
    print(status_line(a.root))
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
