"""lng's own process failures and the cost of each verdict in the ledger, and `lng practice propose --process`
(spec 13.13).

The gate, `lng collect` and `lng advised` add `process` rows (a gate that raised, a gate that died, an advisor that
could only ask the person) and `gate.finish` adds one `costs` row per verdict. Like `practice_ledger.record`, every
write here never raises. `propose --process` only reads the ledger, across every project, and writes only the draft
issue the person asked for: lng never changes itself.
"""
import json
import re
import time
from datetime import datetime
from pathlib import Path

from . import common
from . import practice_ledger as ledger

DEAD_TEXT = "the gate began and stopped without a verdict"
ASK = "ASK THE PERSON"
TIME_FORMAT = "%Y-%m-%dT%H:%M:%S%z"
EVENT_COLUMNS = ("project", "run", "unit", "attempt", "kind", "key", "signature", "hash", "example", "evidence", "at")
COST_COLUMNS = ("project", "run", "unit", "attempt", "verdict", "agent_id", "gate_secs", "tokens_in",
                "tokens_cached", "tokens_out", "at")
TOKEN_FIELDS = ("tokens_in", "tokens_cached", "tokens_out")
KNOWN_RE = re.compile(r"^lng-process:\s*(\S+)\s*$", re.M)
DATED_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})")
PROJECT_SHOWN = 12
EVIDENCE_LINES = 12
KIND_TEXT = {"red": "a process red", "error": "the gate raised", "dead": "a gate stopped without a verdict",
             "ask": "the advisor could only ask the person"}
clock = time.time


def default_known():
    """The `docs/issues` folder of the repository the plugin runs from, when the plugin sits in one."""
    path = Path(__file__).resolve().parents[4] / "docs" / "issues"
    return path if path.is_dir() else None


def event_row(project, run, unit, attempt, kind, text, evidence, at, key=None, group_text=None):
    """A `process` row. Its signature is of `group_text` (the red an `ask` was about), else of `text`."""
    sig = ledger.signature(group_text if group_text is not None else text) or kind
    h = ledger.sig_hash(sig)
    return {"project": project, "run": run, "unit": unit, "attempt": int(attempt or 0), "kind": kind,
            "key": key or ("dead" if kind == "dead" else f"{kind}:{h}"), "signature": sig, "hash": h,
            "example": ledger._clip(text, ledger.EXAMPLE_MAX), "evidence": _tail(evidence, ledger.EVIDENCE_MAX),
            "at": at}


def cost_row(project, run, unit, attempt, verdict, agent_id, gate_secs, toks, at):
    toks = toks or (None, None, None)
    return {"project": project, "run": run, "unit": unit, "attempt": int(attempt or 0), "verdict": verdict,
            "agent_id": agent_id or "", "gate_secs": gate_secs, "tokens_in": toks[0], "tokens_cached": toks[1],
            "tokens_out": toks[2], "at": at}


def ask_key(reason):
    """The group of an `ask`: the process red's name when the red asked about is one, else its signature hash."""
    sig = ledger.signature(reason)
    return f"ask:{ledger.process_name(sig) or ledger.sig_hash(sig)}"


def _tail(text, n):
    text = str(text or "").strip()
    return text if len(text) <= n else "..." + text[-(n - 3):]


def tokens(path):
    """(input with cache writes, cache reads, output) of an agent's transcript, each assistant message counted once
    by its id (the transcript repeats a message per content block; the last usage wins), or None without usage."""
    try:
        lines = Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
    except (OSError, TypeError):
        return None
    usage = {}
    for i, line in enumerate(lines):
        try:
            d = json.loads(line)
        except ValueError:
            continue
        m = d.get("message") if isinstance(d, dict) else None
        if d.get("type") != "assistant" or not isinstance(m, dict) or not isinstance(m.get("usage"), dict):
            continue
        usage[m.get("id") or d.get("requestId") or i] = m["usage"]

    def total(*names):
        return sum(int(u.get(n) or 0) for u in usage.values() for n in names)
    if not usage:
        return None
    return (total("input_tokens", "cache_creation_input_tokens"), total("cache_read_input_tokens"),
            total("output_tokens"))


def _secs(started):
    try:
        return round(clock() - datetime.strptime(started, TIME_FORMAT).timestamp(), 3)
    except (TypeError, ValueError):
        return None


def _next_attempt(unit_dir, uid):
    path = Path(unit_dir) / f"{uid}.attempts"
    try:
        return int(path.read_text() or 0) + 1 if path.exists() else 1
    except (OSError, ValueError):
        return 0


def _safe(uid, fn):
    """Runs a write; a failure is one gate.log line and changes nothing else."""
    try:
        return fn()
    except Exception as e:  # noqa: BLE001 - the ledger must never change a verdict, a collect line or an entry
        try:
            common.trace(ledger="error", unit=uid, why=f"{type(e).__name__}: {e}")
        except Exception:  # noqa: BLE001
            pass
        return 0


def record_cost(ctx, v, base_v):
    """One `costs` row for a verdict of `gate.finish`."""
    def write():
        unit = ctx["unit"]
        project = ledger.unit_project(unit, ctx.get("root") or ctx.get("cwd"))
        toks = tokens(ctx["transcript"]) if ctx.get("transcript") else None
        row = cost_row(project, unit["run"], unit["id"], v.get("attempt") or ctx.get("attempt"), v.get("verdict"),
                       base_v.get("agent_id"), _secs(base_v.get("at")), toks, v.get("at") or common.now())
        return ledger.insert("costs", COST_COLUMNS, [row])
    return _safe((ctx.get("unit") or {}).get("id"), write)


def record_error(unit_dir, base_v, v):
    """An `error` row and its `costs` row for a gate that raised (spec 8)."""
    uid = base_v.get("unit")

    def write():
        unit = common.load(Path(unit_dir) / f"{uid}.json")
        if not unit:
            raise RuntimeError(f"no contract for {uid} in {unit_dir}")
        project = ledger.unit_project(unit)
        attempt = _next_attempt(unit_dir, uid)
        at = v.get("at") or common.now()
        n = ledger.insert("process", EVENT_COLUMNS, [event_row(project, unit["run"], uid, attempt, "error",
                                                               v.get("reason"), v.get("evidence"), at)])
        ledger.insert("costs", COST_COLUMNS, [cost_row(project, unit["run"], uid, attempt, "error",
                                                       base_v.get("agent_id"), _secs(base_v.get("at")), None, at)])
        return n
    return _safe(uid, write)


def record_dead(unit_dir, uid):
    """A `dead` row for a gate that began and left no verdict. The lock's time is the row's, so collecting the
    same dead gate again adds nothing."""
    def write():
        unit = common.load(Path(unit_dir) / f"{uid}.json")
        if not unit:
            raise RuntimeError(f"no contract for {uid} in {unit_dir}")
        lock = Path(unit_dir) / f"{uid}.gate.lock"
        at = time.strftime(TIME_FORMAT, time.localtime(lock.stat().st_mtime))
        evidence = f"the gate lock was taken at {at}; no gate holds it and the unit has no verdict"
        return ledger.insert("process", EVENT_COLUMNS, [event_row(ledger.unit_project(unit), unit["run"], uid,
                                                                  _next_attempt(unit_dir, uid), "dead", DEAD_TEXT,
                                                                  evidence, at)])
    return _safe(uid, write)


def record_ask(unit_dir, uid, v, entry):
    """An `ask` row when a given advisor entry starts with ASK THE PERSON, grouped by the red it was about; every
    ask about a worker's own BLOCKED question is one group, `ask:blocked`, since each question is worded anew."""
    text = (entry.get("text") or "").strip()
    if entry.get("status") != "given" or not text.startswith(ASK):
        return 0

    def write():
        unit = common.load(Path(unit_dir) / f"{uid}.json")
        if not unit:
            raise RuntimeError(f"no contract for {uid} in {unit_dir}")
        reason = (v or {}).get("reason") or ""
        blocked = (v or {}).get("verdict") == "blocked"
        row = event_row(ledger.unit_project(unit), unit["run"], uid, (entry.get("for") or {}).get("attempt"), "ask",
                        text, reason, entry.get("at") or common.now(), key="ask:blocked" if blocked else ask_key(reason),
                        group_text="blocked" if blocked else reason)
        return ledger.insert("process", EVENT_COLUMNS, [row])
    return _safe(uid, write)


def read_all(path=None):
    """Every project's red observations, process rows and cost rows, oldest first."""
    path = Path(path or ledger.ledger_path())
    data = {"reds": [], "events": [], "costs": []}
    if not path.exists():
        return data
    con = ledger.connect(path)
    try:
        con.row_factory = ledger.sqlite3.Row
        for name, sql in (("reds", "SELECT * FROM observations WHERE kind = 'red' ORDER BY at, run, unit, attempt"),
                          ("events", "SELECT * FROM process ORDER BY at, run, unit, attempt"),
                          ("costs", "SELECT * FROM costs ORDER BY at, run, unit, attempt")):
            data[name] = [dict(r) for r in con.execute(sql).fetchall()]
    finally:
        con.close()
    return data


def known_marks(folder):
    """{key: the latest date} of the issue files in `folder` whose name starts with a date and that name the key
    in an `lng-process: <key>` line."""
    marks = {}
    if not folder or not Path(folder).is_dir():
        return marks
    for path in sorted(Path(folder).glob("*.md")):
        day = DATED_RE.match(path.name)
        if not day:
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for key in KNOWN_RE.findall(text):
            marks[key] = max(marks.get(key, ""), day.group(1))
    return marks


def unit_name(r):
    return f"{r['project'][:PROJECT_SHOWN]}/{r['run']}/{r['unit']}"


def unit_costs(costs):
    """{unit name: cost}: the highest attempt, the summed gate seconds, and per token field the largest value of
    each agent summed over the unit's agents (a transcript holds the agent's whole history)."""
    out = {}
    for c in costs:
        u = out.setdefault(unit_name(c), {"attempts": 0, "gate_secs": 0.0, "agents": {}})
        u["attempts"] = max(u["attempts"], int(c["attempt"] or 0))
        u["gate_secs"] += float(c["gate_secs"] or 0)
        if c["tokens_in"] is not None:
            seen = u["agents"].setdefault(c["agent_id"], [0, 0, 0])
            for i, field in enumerate(TOKEN_FIELDS):
                seen[i] = max(seen[i], int(c[field] or 0))
    return out


def group_cost(by_unit, units):
    total = {"attempts": 0, "gate_secs": 0.0, **{f: 0 for f in TOKEN_FIELDS}, "units_with_cost": 0,
             "units_with_tokens": 0}
    for name in units:
        u = by_unit.get(name)
        if not u:
            continue
        total["units_with_cost"] += 1
        total["attempts"] += u["attempts"]
        total["gate_secs"] = round(total["gate_secs"] + u["gate_secs"], 3)
        if u["agents"]:
            total["units_with_tokens"] += 1
            for i, field in enumerate(TOKEN_FIELDS):
                total[field] += sum(a[i] for a in u["agents"].values())
    return total


def _examples(rows):
    """Up to SHOWN examples from distinct units, one from each of the newest runs first, in ledger order."""
    picked, units, runs = [], set(), set()
    for want_new_run in (True, False):
        for i, r in reversed(list(enumerate(rows))):
            name = unit_name(r)
            if len(picked) >= ledger.SHOWN or name in units or (want_new_run and r["run"] in runs):
                continue
            units.add(name)
            runs.add(r["run"])
            picked.append(i)
    return [{"unit": unit_name(r), "attempt": r["attempt"], "at": r["at"], "reason": r["example"],
             "evidence": r["evidence"]} for r in (rows[i] for i in sorted(picked))]


def groups(reds, events, costs, minimum=2, since=None, known=None):
    """Process failures grouped by key, kept when they span `minimum` distinct units, by unit count (descending),
    then key. Check reds never enter: only reds whose signature is a process message's count."""
    heads = ledger.process_heads()
    named = ((r, ledger.process_name(r["signature"], heads)) for r in reds)
    rows = [dict(r, kind="red", key=f"red:{name}") for r, name in named if name]
    rows += [dict(e) for e in events]
    known = known or {}

    def kept(r):
        day = str(r["at"])[:10]
        return not (since and day < since) and not (r["key"] in known and day <= known[r["key"]])
    buckets = {}
    for r in rows:
        if kept(r):
            buckets.setdefault(r["key"], []).append(r)
    by_unit = unit_costs(costs)
    out = []
    for key, rs in buckets.items():
        units = list(dict.fromkeys(unit_name(r) for r in rs))
        if len(units) < minimum:
            continue
        out.append({"key": key, "kind": rs[0]["kind"], "signature": rs[0]["signature"], "count": len(rs),
                    "units": units, "runs": list(dict.fromkeys(r["run"] for r in rs)),
                    "projects": list(dict.fromkeys(r["project"][:PROJECT_SHOWN] for r in rs)),
                    "first": min(r["at"] for r in rs), "last": max(r["at"] for r in rs),
                    "examples": _examples(rs), "cost": group_cost(by_unit, units)})
    return sorted(out, key=lambda g: (-len(g["units"]), g["key"]))


def cost_text(c, units):
    if not c["units_with_cost"]:
        return f"not recorded for these {units} units (their rows are older than cost recording)"
    toks = (f"{c['tokens_in']} input (with cache writes), {c['tokens_cached']} cache reads and {c['tokens_out']} "
            f"output tokens in {c['units_with_tokens']} of them, a lower bound"
            if c["units_with_tokens"] else "no tokens recorded")
    return (f"{c['attempts']} attempts and {c['gate_secs']:g} gate seconds in the {c['units_with_cost']} of "
            f"{units} units with cost rows; {toks}")


def _quote(text, indent, most=None):
    lines = str(text).strip().splitlines() or [""]
    if most and len(lines) > most:
        lines = lines[:most] + [f"... ({len(lines) - most} more lines)"]
    return "\n".join(f"{indent}> {line}" if line else f"{indent}>" for line in lines)


def draft_text(found, today):
    """A draft issue in the shape of the hand-written ones in docs/issues: what happened, how often, what it cost,
    and FILL for what only the person can say."""
    runs = list(dict.fromkeys(r for g in found for r in g["runs"]))
    projects = list(dict.fromkeys(p for g in found for p in g["projects"]))
    first, last = min(g["first"] for g in found)[:10], max(g["last"] for g in found)[:10]
    out = [f"# FILL: what lng's own process showed (draft of {today})", "",
           f"Source: the lng ledger, runs {', '.join(f'`{r}`' for r in runs)} in {len(projects)} projects "
           f"({', '.join(projects)}), {first} to {last}. Drafted by `lng practice propose --process`; lng changes "
           "nothing in itself. Each item says what happened, how often and what it cost. The person fills every "
           "FILL: the workaround, what a fix should make true, and whether the fix touches the policy (agent files, "
           "the graph skill, return texts) or the mechanism (the gate, the verdicts, the ledger), which needs a spec "
           "section and a ticket. Keep each `lng-process` line: it retires its group up to this file's date.", "",
           "## Defects", ""]
    for n, g in enumerate(found, 1):
        out += [f"### {n}. FILL: a title (`{g['key']}`)", "",
                f"- **Observed:** {KIND_TEXT[g['kind']]}, {g['count']} times in {len(g['units'])} units "
                f"({', '.join(g['units'])}), {g['first'][:10]} to {g['last'][:10]}. Signature: `{g['signature']}`.",
                ""]
        for ex in g["examples"]:
            out += [f"  {ex['unit']}, attempt {ex['attempt']}, {ex['at']}:", "", _quote(ex["reason"], "  ")]
            if ex["evidence"]:
                out += ["  >", _quote(ex["evidence"], "  ", EVIDENCE_LINES)]
            out.append("")
        out += [f"- **Cost:** {cost_text(g['cost'], len(g['units']))}.", "- **Workaround:** FILL",
                "- **Fix should make true:** FILL", "- **Touches:** FILL: policy or mechanism", "",
                f"lng-process: {g['key']}", ""]
    return "\n".join(out)


def cmd_process(a):
    if a.since and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", a.since):
        common.die(f"{a.since}: --since takes a date, YYYY-MM-DD")
    known = Path(a.known) if a.known else default_known()
    found = groups(**read_all(), minimum=a.min, since=a.since, known=known_marks(known))
    if a.out:
        out = Path(a.out)
        if out.exists() and not a.force:
            common.die(f"{out}: exists (--force replaces it)")
        if not found:
            print(f"propose --process: no process failure in {a.min} or more units; no draft written")
            return 0
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(draft_text(found, time.strftime("%Y-%m-%d")), encoding="utf-8")
        print(f"draft: {out}, {len(found)} items. Fill every FILL, then move it to docs/issues of the lng "
              "repository; a fix is a spec section, a ticket and a branch")
        return 0
    if a.json:
        print(json.dumps(found, ensure_ascii=False, indent=2))
        return 0
    if not found:
        print(f"propose --process: no process failure in {a.min} or more units")
        return 0
    for g in found:
        print(f"{g['key']}  {len(g['units'])} units in {len(g['runs'])} runs, {g['count']} rows, "
              f"{g['first'][:10]} to {g['last'][:10]}: {g['signature']}")
        for ex in g["examples"]:
            print(f"  e.g. {ex['unit']}#{ex['attempt']}: {ex['reason']}")
        print(f"  cost: {cost_text(g['cost'], len(g['units']))}")
    print(f"\npropose --process: {len(found)}; write the draft issue with: "
          "lng practice propose --process --out <file>")
    return 0
