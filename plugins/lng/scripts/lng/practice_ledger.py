"""The ledger of repeated findings and `lng practice propose/draft`, `verify --file` (spec 13.10).

`record(ctx, v)` is the one call in `gate.finish`: it writes the red reason and the new practice findings of a
verdict to $LNG_HOME/ledger.sqlite and never raises, so a ledger problem cannot change a verdict. The project key
is the integration repository's oldest root commit (the last line of `git rev-list --max-parents=0 <base>`), so
every worktree, every run and a fresh clone of the same repository share one key, and a moved checkout keeps it.
"""
import hashlib
import json
import re
import time
from pathlib import Path

from . import common
from . import practice_index

try:
    import sqlite3
except ImportError:  # a Python built without the sqlite3 module
    sqlite3 = None

LEDGER = "ledger.sqlite"
BUSY_MS = 3000
RETRY_SECS = 6
EXAMPLE_MAX = 500
EVIDENCE_MAX = 1500
HASH_LEN = 12
SHOWN = 3
SIMILAR = 3
SCHEMA = """
CREATE TABLE IF NOT EXISTS observations(
    project TEXT NOT NULL, run TEXT NOT NULL, unit TEXT NOT NULL, attempt INTEGER NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('red', 'finding')), signature TEXT NOT NULL, hash TEXT NOT NULL,
    example TEXT NOT NULL, evidence TEXT NOT NULL DEFAULT '', entry_id TEXT NOT NULL DEFAULT '',
    count INTEGER NOT NULL DEFAULT 1, at TEXT NOT NULL,
    UNIQUE (project, run, unit, attempt, kind, hash, entry_id));
CREATE INDEX IF NOT EXISTS observations_by_hash ON observations(project, hash);
CREATE TABLE IF NOT EXISTS process(
    project TEXT NOT NULL, run TEXT NOT NULL, unit TEXT NOT NULL, attempt INTEGER NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('error', 'dead', 'ask')), key TEXT NOT NULL, signature TEXT NOT NULL,
    hash TEXT NOT NULL, example TEXT NOT NULL, evidence TEXT NOT NULL DEFAULT '', at TEXT NOT NULL,
    UNIQUE (project, run, unit, kind, hash, at));
CREATE TABLE IF NOT EXISTS costs(
    project TEXT NOT NULL, run TEXT NOT NULL, unit TEXT NOT NULL, attempt INTEGER NOT NULL, verdict TEXT NOT NULL,
    agent_id TEXT NOT NULL DEFAULT '', gate_secs REAL, tokens_in INTEGER, tokens_cached INTEGER,
    tokens_out INTEGER, at TEXT NOT NULL, UNIQUE (project, run, unit, attempt, verdict, at));
"""
OBSERVATION_COLUMNS = ("project", "run", "unit", "attempt", "kind", "signature", "hash", "example", "evidence",
                       "entry_id", "count", "at")
OBSERVATION_DEFAULTS = {"evidence": "", "entry_id": "", "count": 1}

# Red reasons about the work's shape, not its code (structure checks, run state, a moved tree, services): no
# catalog entry can catch them, so `propose` leaves them out and `propose --process` counts them (spec 13.13).
PROCESS_KEYS = ("not_git", "in_integration", "no_base", "dirty", "no_commits", "outside", "run_state",
                "tree_moved")
PROCESS_TEXTS = ("bootstrap failed",)

# The signature rules, applied in this order.
QUOTED_RE = re.compile(r"`[^`\n]*`|(?<!\w)'[^'\n]*'(?!\w)|\"[^\"\n]*\"|«[^»\n]*»|“[^”\n]*”|‘[^’\n]*’")
URL_RE = re.compile(r"\b[a-z][a-z0-9+.-]*://\S+", re.I)
PATH_RE = re.compile(r"(?<![\w/\\.~-])(?:[A-Za-z]:)?[\w.@~+-]*[/\\][\w.@~+/\\-]*(?::\d+)*"
                     r"|(?<![\w.-])[\w-]+(?:\.[\w-]+)*\.[A-Za-z][A-Za-z0-9]{0,7}(?![\w-])(?::\d+)*")
UUID_RE = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I)
HEX_RE = re.compile(r"\b(?:0x)?(?=[0-9a-f]*\d)[0-9a-f]{7,64}\b", re.I)
NUMBER_RE = re.compile(r"\d+")
LEDGER_ORIGIN_RE = re.compile(r"ledger:([0-9a-f]{%d})\b" % HASH_LEN)
PRACTICE_RED_RE = re.compile(r"^practice: (\S+) ")
MEASURE = "measure:"


def signature(text):
    """The text without quoted strings and identifiers, URLs, paths (with :line), UUIDs, hex hashes and
    numbers, whitespace collapsed. Deterministic: the same failure in other files or lines gives the same text."""
    text = str(text or "")
    for pattern in (QUOTED_RE, URL_RE, PATH_RE, UUID_RE, HEX_RE, NUMBER_RE):
        text = pattern.sub(" ", text)
    return " ".join(text.split())


def sig_hash(sig):
    return hashlib.sha256(sig.encode()).hexdigest()[:HASH_LEN]


def ledger_path():
    return common.HOME / LEDGER


def connect(path=None, deadline=None):
    """A connection in autocommit mode with WAL and a busy timeout; the schema is created on first use."""
    if sqlite3 is None:
        raise RuntimeError("no sqlite3 module")
    path = Path(path or ledger_path())
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path), timeout=BUSY_MS / 1000, isolation_level=None)
    try:
        con.execute(f"PRAGMA busy_timeout = {BUSY_MS}")
        deadline = deadline or time.monotonic() + RETRY_SECS
        _retry(lambda: con.execute("PRAGMA journal_mode = WAL"), deadline)
        _retry(lambda: con.executescript(SCHEMA), deadline)
    except BaseException:
        con.close()
        raise
    return con


def _retry(fn, deadline):
    """Runs fn, retrying "database is locked" until the monotonic `deadline`: creating the file and switching to
    WAL can race the busy handler. One deadline per write bounds the hook's wait on a stuck writer."""
    i = 0
    while True:
        try:
            return fn()
        except sqlite3.OperationalError as e:
            i += 1
            if "locked" not in str(e) and "busy" not in str(e) or time.monotonic() >= deadline:
                raise
            time.sleep(min(0.05 * i, 0.5))


def write(rows, path=None):
    """Inserts observation rows (dicts with the table's columns) in one IMMEDIATE transaction; duplicates are
    ignored."""
    return insert("observations", OBSERVATION_COLUMNS, [{**OBSERVATION_DEFAULTS, **r} for r in rows], path)


def insert(table, columns, rows, path=None):
    """Inserts rows into `table` (a name from SCHEMA) in one IMMEDIATE transaction; duplicates are ignored."""
    if not rows:
        return 0
    sql = f"INSERT OR IGNORE INTO {table}({', '.join(columns)}) VALUES ({', '.join('?' for _ in columns)})"
    deadline = time.monotonic() + RETRY_SECS
    con = connect(path, deadline)
    try:
        def tx():
            con.execute("BEGIN IMMEDIATE")
            try:
                n = 0
                for r in rows:
                    n += con.execute(sql, tuple(r[c] for c in columns)).rowcount
                con.execute("COMMIT")
                return n
            except BaseException:
                con.execute("ROLLBACK")
                raise
        return _retry(tx, deadline)
    finally:
        con.close()


def project_key(where, rev="HEAD"):
    """The oldest root commit of `rev` in the repository at `where`, or None when git cannot tell."""
    r = common.git(where, "rev-list", "--max-parents=0", rev)
    roots = r.stdout.split() if r.returncode == 0 else []
    return roots[-1] if roots else None


def _clip(text, n):
    text = str(text or "").strip()
    return text if len(text) <= n else text[:n - 3] + "..."


def _rule_red(ctx, v):
    """What existing rule gave the red: the entry id when the reason is the practice step's (spec 13.5),
    `measure:<name>` when it is a ratchet row's of `v["measures"]` (spec 13.8), else ""."""
    reason = v.get("reason") or ""
    memo = (ctx.get("practice_memo") or {}).get("problem") or {}
    m = PRACTICE_RED_RE.match(reason)
    if m and memo.get("reason") == reason:
        return m.group(1)
    rows = v.get("measures") if isinstance(v.get("measures"), dict) else {}
    hits = sorted(name for name, r in rows.items() if isinstance(r, dict) and r.get("status") in ("worse", "skipped")
                  and r.get("reason") and str(r["reason"]) in reason)
    return f"{MEASURE}{hits[0]}" if hits else ""


def rows_of(ctx, v, project):
    """The ledger rows of one verdict: its red reason, and one row per entry with new practice findings."""
    unit = ctx["unit"]
    common_fields = {"project": project, "run": unit["run"], "unit": unit["id"], "attempt": int(ctx["attempt"]),
                     "at": v.get("at") or common.now()}
    rows = []
    if v.get("verdict") == "red":
        sig = signature(v.get("reason"))
        if sig:
            rows.append(dict(common_fields, kind="red", signature=sig, hash=sig_hash(sig),
                             example=_clip(v.get("reason"), EXAMPLE_MAX),
                             evidence=_clip(v.get("evidence"), EVIDENCE_MAX), entry_id=_rule_red(ctx, v)))
    new = ((v.get("practice") or {}).get("new") or {})
    for uid, slot in sorted(new.items()):
        sig = f"practice: {uid}"
        rows.append(dict(common_fields, kind="finding", signature=sig, hash=sig_hash(sig), entry_id=uid,
                         example=f"practice: {uid}: {slot.get('count', 1)} new ({slot.get('severity', '')})",
                         count=int(slot.get("count", 1))))
    return rows


def record(ctx, v):
    """Writes the verdict's observations. Never raises: a failure goes to gate.log and the verdict stays as is."""
    try:
        if v.get("verdict") != "red" and not (v.get("practice") or {}).get("new"):
            return 0
        project = unit_project(ctx["unit"], ctx.get("root") or ctx.get("cwd"))
        return write(rows_of(ctx, v, project))
    except Exception as e:  # noqa: BLE001 - the ledger must never change a verdict
        try:
            common.trace(ledger="error", unit=(ctx.get("unit") or {}).get("id"), why=f"{type(e).__name__}: {e}")
        except Exception:  # noqa: BLE001
            pass
        return 0


def read(project, path=None):
    """Every observation of `project`, oldest first, as dicts."""
    path = Path(path or ledger_path())
    if not path.exists():
        return []
    con = connect(path)
    try:
        con.row_factory = sqlite3.Row
        rows = con.execute("SELECT * FROM observations WHERE project = ? ORDER BY at, run, unit, attempt",
                           (project,)).fetchall()
    finally:
        con.close()
    return [dict(r) for r in rows]


def covered(entries, rows):
    """Hashes no proposal may name: a signature of a practice finding of an existing entry, a measure's red (the
    measure already holds it), or one an entry was drafted from (`ledger:<hash>` in its origin)."""
    ids = {e["id"] for e in entries}
    hashes = {r["hash"] for r in rows if r["entry_id"] and (r["entry_id"] in ids or r["entry_id"].startswith(MEASURE))}
    for e in entries:
        origin = e.get("origin")
        for o in [origin] if isinstance(origin, str) else origin or []:
            hashes.update(LEDGER_ORIGIN_RE.findall(str(o)))
    return hashes


def process_heads():
    """{signature of a process message's first clause (up to its first `;`): name} in every language. The name is
    the message key of PROCESS_KEYS, or the first word of a PROCESS_TEXTS text; both languages share it."""
    fill = {"base": "0" * 12, "full": "0" * 40, "masks": "src/x", "n": 0, "secs": 0}
    named = {signature(t): t.split()[0] for t in PROCESS_TEXTS}
    for table in common.MESSAGES.values():
        for key in PROCESS_KEYS:
            named[signature(table[key].format(**fill).split(";")[0])] = key
    return {head: name for head, name in named.items() if head}


def process_name(sig, heads=None):
    """The name of the process red with signature `sig`, or None. It is known by its first clause, so a message
    whose advice after the `;` was reworded keeps its older rows."""
    for head, name in (heads or process_heads()).items():
        if sig == head or sig.startswith(head) and sig[len(head)] in " ;:,.":
            return name
    return None


def unit_project(unit, where=None):
    """The project key of a contract: from its integration worktree, else from `where`."""
    where = next(iter(unit.get("forbidden_roots") or []), None) or where
    project = project_key(where, unit["base"]) if where else None
    if project is None:
        raise RuntimeError(f"no root commit of {unit['base'][:12]} in {where}")
    return project


def proposals(entries, rows, minimum=2):
    """Red signatures seen in at least `minimum` distinct units (run, unit) that nothing covers, by unit count
    (descending), then hash. Each: {hash, signature, count, units, examples}."""
    skip = covered(entries, rows)
    heads = process_heads()
    groups = {}
    for r in rows:
        if r["kind"] == "red" and r["hash"] not in skip and not process_name(r["signature"], heads):
            groups.setdefault(r["hash"], []).append(r)
    out = []
    for h, rs in groups.items():
        units = list(dict.fromkeys(f"{r['run']}/{r['unit']}" for r in rs))
        if len(units) < minimum:
            continue
        examples, seen = [], set()
        for r in rs:
            if r["example"] not in seen and len(examples) < SHOWN:
                seen.add(r["example"])
                examples.append({"unit": f"{r['run']}/{r['unit']}", "attempt": r["attempt"], "reason": r["example"],
                                 "evidence": r["evidence"]})
        out.append({"hash": h, "signature": rs[0]["signature"], "count": len(rs), "units": units,
                    "examples": examples})
    return sorted(out, key=lambda p: (-len(p["units"]), p["hash"]))


def similar(entries, text, n=SIMILAR):
    """Up to n entry ids like `text`: each term of it searched alone (practice search ANDs its terms), the
    entries scored by the number of terms they hold, then by their summed rank, then id."""
    words = [w for w in practice_index.terms(text) if len(w) >= 3][:16]
    if not words or not entries:
        return []
    con, reason = practice_index.open_index(entries)
    if con is None:
        practice_index.notice(reason)
    score = {}
    try:
        for w in words:
            ids = practice_index.search_index(con, [w]) if con else practice_index.search_scan(entries, [w])
            for rank, uid in enumerate(ids):
                hits, ranks = score.get(uid, (0, 0))
                score[uid] = (hits + 1, ranks + rank)
    finally:
        if con is not None:
            con.close()
    return [uid for uid, _ in sorted(score.items(), key=lambda kv: (-kv[1][0], kv[1][1], kv[0]))[:n]]


def _project_of(a):
    root = Path(a.root).resolve()
    project = project_key(root)
    if project is None:
        common.die(f"{root}: not a git repository with a commit; --root names the project")
    return project


def cmd_propose(a):
    if a.process:
        from . import process_ledger
        return process_ledger.cmd_process(a)
    if a.out or a.since or a.known:
        common.die("propose: --out, --since and --known go with --process")
    from . import practice
    entries, adapter = practice._context(a)
    rows = read(_project_of(a))
    found = proposals(entries, rows, a.min)
    on = practice.resolve(entries, adapter)[0]
    titles = {e["id"]: e["title"] for e in on}
    for p in found:
        p["similar"] = [{"id": i, "title": titles[i]} for i in similar(on, p["signature"]) if i in titles]
    if a.json:
        print(json.dumps(found, ensure_ascii=False, indent=2))
        return 0
    if not found:
        print(f"propose: no uncovered red reason in {a.min} or more units")
        return 0
    for p in found:
        print(f"{p['hash']}  {len(p['units'])} units, {p['count']} reds: {p['signature']}")
        print(f"  units: {', '.join(p['units'])}")
        for ex in p["examples"]:
            print(f"  e.g. {ex['unit']}#{ex['attempt']}: {ex['reason']}")
        if p["similar"]:
            print("  similar: " + ", ".join(f"{s['id']} ({s['title']})" for s in p["similar"]))
    print(f"\npropose: {len(found)}; draft one with: lng practice draft <hash> --out <file>")
    return 0


def _quote(text):
    return "\n".join("> " + line if line else ">" for line in str(text).strip().splitlines()) or ">"


def draft_text(p):
    """A skeleton project entry: it parses, but its rule never matches, so `verify` fails until it is filled."""
    meta = {
        "id": f"project.ledger-{p['hash']}",
        "title": f"FILL: what is wrong (from: {_clip(p['signature'], 80)})",
        "languages": ["any"],
        "paths": ["**"],
        "severity": "error",
        "engine": "pattern",
        "rule": {"regex": "(?!)FILL: a line regex that matches Before and not After"},
        "origin": [f"ledger:{p['hash']}", *p["units"]],
        "occurrences": p["count"],
    }
    seen = "\n\n".join(f"{ex['unit']}, attempt {ex['attempt']}:\n\n{_quote(ex['reason'])}"
                       + (f"\n>\n{_quote(ex['evidence'])}" if ex.get("evidence") else "") for ex in p["examples"])
    return ("---\n" + json.dumps(meta, ensure_ascii=False, indent=2) + "\n---\n\n"
            "## Problem\n\n"
            "FILL: why this is wrong, in one or two sentences. Then delete the quotes below.\n\n"
            f"Seen {p['count']} times in {len(p['units'])} units with the signature `{p['signature']}`:\n\n"
            f"{seen}\n\n"
            "## Before\n\n```text file=src/FILL-before-example.txt\nFILL: code that the rule must find\n```\n\n"
            "## After\n\n```text file=src/FILL-before-example.txt\nFILL: the same code done right\n```\n\n"
            "## Checklist\n\n- FILL: what a reviewer checks\n")


def cmd_draft(a):
    from . import practice
    entries, _ = practice._context(a)
    rows = read(_project_of(a))
    if not re.fullmatch(r"[0-9a-f]{%d}" % HASH_LEN, a.hash):
        common.die(f"{a.hash}: a signature hash from lng practice propose ({HASH_LEN} hex characters)")
    found = next((p for p in proposals(entries, rows, 1) if p["hash"] == a.hash), None)
    if found is None:
        if any(r["hash"] == a.hash for r in rows):
            common.die(f"{a.hash}: already covered by an entry, or not a red reason")
        common.die(f"{a.hash}: no such signature in the ledger of this project")
    out = Path(a.out)
    if out.exists() and not a.force:
        common.die(f"{out}: exists (--force replaces it)")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(draft_text(found), encoding="utf-8")
    print(f"draft: {out}. Fill every FILL, rename the id, then: lng practice verify --file {out}")
    return 0


def verify_file(a):
    """`lng practice verify --file`: the file parses as a project entry, its id is free, and verify passes."""
    from . import practice
    entries, adapter = practice._context(a)
    path = Path(a.file).resolve()
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        print(f"{path}: unreadable: {e}")
        return 1
    entry, errors = practice.parse_entry(text, "project", f"project/{path.name}")
    if errors:
        print("\n".join(f"refused: {e}" for e in errors))
        return 1
    layer = (Path(a.root).resolve() / practice.PROJECT_DIR).resolve()
    rel = path.relative_to(layer).as_posix() if path.is_relative_to(layer) else None
    clash = [e for e in entries if e["id"] == entry["id"] and e["source"] != f"project/{rel}"]
    if clash:
        print(f"refused: id {entry['id']} is already used by {clash[0]['source']}")
        return 1
    results, ok = practice.verify([entry], practice.required(adapter))
    r = results[0]
    print(f"{r['status']:<8} {r['id']}" + (f"  {r['reason']}" if r.get("reason") else ""))
    if not ok or r["status"] not in ("pass", "review"):
        print(f"refused: {path} does not pass verify")
        return 1
    return 0


def register(ps):
    s = ps.add_parser("propose", help="red reasons repeated in several units that no entry covers (the ledger)")
    s.add_argument("--min", type=int, default=2, help="distinct units a signature needs (default 2)")
    s.add_argument("--json", action="store_true")
    s.add_argument("--process", action="store_true",
                   help="lng's own process failures across every project, for a draft issue (spec 13.13)")
    s.add_argument("--since", help="with --process: leave out rows before this date (YYYY-MM-DD)")
    s.add_argument("--known", help="with --process: issue files whose lng-process lines retire their keys "
                                   "(default: docs/issues of the repository the plugin runs from)")
    s.add_argument("--out", help="with --process: write the draft issue to this file")
    s.add_argument("--force", action="store_true", help="with --out: replace an existing file")
    s.set_defaults(func=cmd_propose)
    s = ps.add_parser("draft", help="write a skeleton project entry from a proposal, to fill and verify")
    s.add_argument("hash", help="the signature hash from lng practice propose")
    s.add_argument("--out", required=True, help="the entry file to write")
    s.add_argument("--force", action="store_true", help="replace an existing file")
    s.set_defaults(func=cmd_draft)
