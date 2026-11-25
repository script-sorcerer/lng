"""Derived SQLite index of the practice catalog and `lng practice search/index` (spec 13.9).

The markdown files stay the only source of truth. The index lives at $LNG_HOME/practice/<digest>.sqlite, where the
digest covers the source paths and content hashes of both layers and the schema version; a different digest is a
different file, so a changed entry always builds a new index. Without FTS5 (or with LNG_NO_FTS=1), or when the file
cannot be written or opened, the commands scan the loaded entries in memory and print a one-line notice on stderr.
"""
import hashlib
import json
import os
import re
import sys
import time
import unicodedata
from pathlib import Path

from . import common

try:
    import sqlite3
except ImportError:  # a Python built without the sqlite3 module
    sqlite3 = None

SCHEMA_VERSION = 1
NO_FTS_ENV = "LNG_NO_FTS"
TOKENIZE = "unicode61 remove_diacritics 2"
TOKEN_RE = re.compile(r"[^\W_]+")
FIELDS = ("id", "title", "languages", "paths", "exclude", "severity", "engine", "rule", "origin", "occurrences",
          "justification")


def digest(entries):
    """sha256 over the schema version and the sorted (source, hash) pairs of both layers."""
    pairs = sorted((e["source"], e["hash"]) for e in entries)
    return hashlib.sha256(json.dumps([SCHEMA_VERSION, pairs]).encode()).hexdigest()


def index_path(entries):
    return common.HOME / "practice" / f"{digest(entries)}.sqlite"


def fts_problem():
    """None when FTS5 is usable, else the reason."""
    if os.environ.get(NO_FTS_ENV) == "1":
        return f"{NO_FTS_ENV}=1"
    if sqlite3 is None:
        return "no sqlite3 module"
    try:
        con = sqlite3.connect(":memory:")
        try:
            con.execute(f"CREATE VIRTUAL TABLE t USING fts5(x, tokenize = '{TOKENIZE}')")
        finally:
            con.close()
    except sqlite3.Error as e:
        return f"no FTS5: {e}"
    return None


def _examples(entry):
    return "\n".join(ex["text"] for side in ("Before", "After") for ex in entry["sections"][side])


def _build(entries, path):
    """Writes the index to a temp file in the same dir, then renames it over `path`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{time.monotonic_ns()}.tmp")
    try:
        con = sqlite3.connect(tmp)
        try:
            con.executescript(f"""
                CREATE TABLE meta(schema_version INTEGER NOT NULL, digest TEXT NOT NULL);
                CREATE TABLE entries(id TEXT PRIMARY KEY, title TEXT, severity TEXT, engine TEXT, layer TEXT,
                                     source TEXT, hash TEXT, fields TEXT, problem TEXT, checklist TEXT,
                                     before TEXT, after TEXT);
                CREATE VIRTUAL TABLE entries_fts USING fts5(id UNINDEXED, title, problem, checklist, examples,
                                                            tokenize = '{TOKENIZE}');
            """)
            con.execute("INSERT INTO meta VALUES (?, ?)", (SCHEMA_VERSION, digest(entries)))
            for e in entries:
                s = e["sections"]
                con.execute("INSERT INTO entries VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (
                    e["id"], e["title"], e["severity"], e["engine"], e["layer"], e["source"], e["hash"],
                    json.dumps({k: e[k] for k in FIELDS if k in e}, ensure_ascii=False), s["Problem"],
                    s["Checklist"], json.dumps(s["Before"], ensure_ascii=False),
                    json.dumps(s["After"], ensure_ascii=False)))
                con.execute("INSERT INTO entries_fts VALUES (?, ?, ?, ?, ?)",
                            (e["id"], e["title"], s["Problem"], s["Checklist"], _examples(e)))
            con.commit()
        finally:
            con.close()
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def _fresh(path, want):
    """An open read-only connection when `path` holds the index for `want`, else None."""
    if not path.exists():
        return None
    try:
        con = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
    except sqlite3.Error:
        return None
    try:
        if con.execute("SELECT schema_version, digest FROM meta").fetchall() == [(SCHEMA_VERSION, want)]:
            con.execute("SELECT count(*) FROM entries_fts").fetchone()
            return con
    except sqlite3.Error:
        pass
    con.close()
    return None


def open_index(entries, force=False):
    """(connection, None) to the index of `entries`, built when missing, stale or forced; or (None, reason)."""
    problem = fts_problem()
    if problem:
        return None, problem
    path, want = index_path(entries), digest(entries)
    try:
        con = None if force else _fresh(path, want)
        if con is not None:
            return con, None
        _build(entries, path)
        con = _fresh(path, want)
    except (OSError, sqlite3.Error) as e:
        return None, f"cannot use {path}: {e}"
    return (con, None) if con is not None else (None, f"cannot open {path}")


def notice(reason):
    print(f"lng practice: no index ({reason}); scanning the catalog files in memory", file=sys.stderr)


def connect(entries, force=False):
    """open_index, printing the fallback notice when there is no index."""
    con, reason = open_index(entries, force)
    if con is None:
        notice(reason)
    return con


def catalog(entries):
    """The entries as the index stores them (frontmatter fields, layer, source, hash), or `entries` in the scan."""
    con = connect(entries)
    if con is None:
        return entries
    try:
        rows = con.execute("SELECT fields, layer, source, hash FROM entries ORDER BY id").fetchall()
    finally:
        con.close()
    return [dict(json.loads(f), layer=layer, source=source, hash=h) for f, layer, source, h in rows]


def _fold(text):
    """unicode61 with remove_diacritics 2, as far as the scan needs it: case folded, Latin diacritics removed."""
    out = []
    for ch in text.lower():
        if ord(ch) > 0x7f and "LATIN" in unicodedata.name(ch, ""):
            ch = "".join(c for c in unicodedata.normalize("NFD", ch) if not unicodedata.combining(c))
        out.append(ch)
    return "".join(out)


def terms(query):
    """The query's tokens. Each is a prefix term, and an entry must hold all of them."""
    return list(dict.fromkeys(TOKEN_RE.findall(_fold(query))))


def _fts_query(words):
    return " AND ".join(f'"{w}"*' for w in words)


def search_index(con, words):
    """Ids in bm25 order, then id."""
    if not words:
        return []
    rows = con.execute("SELECT id FROM entries_fts WHERE entries_fts MATCH ? ORDER BY bm25(entries_fts), id",
                       (_fts_query(words),)).fetchall()
    return [r[0] for r in rows]


def search_scan(entries, words):
    """Ids of the entries that hold every term as a token prefix, by total matched occurrences, then id."""
    if not words:
        return []
    scored = []
    for e in entries:
        text = "\n".join((e["title"], e["sections"]["Problem"], e["sections"]["Checklist"], _examples(e)))
        tokens = TOKEN_RE.findall(_fold(text))
        counts = [sum(t.startswith(w) for t in tokens) for w in words]
        if all(counts):
            scored.append((-sum(counts), e["id"]))
    return [uid for _, uid in sorted(scored)]


def search(entries, query):
    """Ids of the entries matching `query`, best first: FTS5 with bm25, or the scan."""
    words = terms(query)
    con = connect(entries)
    if con is None:
        return search_scan(entries, words)
    try:
        return search_index(con, words)
    finally:
        con.close()


def cmd_search(a):
    from . import practice
    entries, adapter = practice._context(a)
    on = {e["id"]: e for e in practice.resolve(entries, adapter)[0]}
    hits = [on[i] for i in search(entries, " ".join(a.query)) if i in on]
    if a.json:
        print(json.dumps([{k: e[k] for k in ("id", "title", "severity", "engine", "layer")} for e in hits],
                         ensure_ascii=False, indent=2))
    else:
        for e in hits:
            print(f"{e['severity']:<7} {e['id']}  {e['title']}")
    return 0


def cmd_index(a):
    from . import practice
    entries, _ = practice._context(a)
    con, reason = open_index(entries, force=True)
    if con is None:
        notice(reason)
        return 1
    con.close()
    print(f"index: {index_path(entries)}, {len(entries)} entries")
    return 0


def register(ps):
    s = ps.add_parser("search", help="full-text search over title, problem, checklist and examples (FTS5, bm25)")
    s.add_argument("query", nargs="+", help="words; each is a prefix, and an entry must hold all of them")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_search)
    s = ps.add_parser("index", help="rebuild the derived SQLite index of both layers")
    s.set_defaults(func=cmd_index)
