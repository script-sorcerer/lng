"""The practice step of the gate (spec 13.5): the whole tree at the head against the unit's base.

`check(ctx)` runs after the structure checks and the lane, before test integrity and the adapter's checks, for
`lng:worker` and `lng:test-author` stops alike (and for `lng recheck`). It reads the rules from the run's copy
(`practice.load_run`), verifies an entry it has not seen pass, scans the head in the worker's worktree and the
base in a throwaway worktree (cached per base commit and catalog digest), and compares findings by key:
(entry id, path mapped base -> head through git rename detection, the line text with whitespace normalized, the
occurrence index of that text among the entry's findings in the file). A line number is not in the key, so
moved code is not new. A new key of a `severity: error` entry (or a malformed `lng-allow` marker) is red; `warn`
is only counted here: `ctx["practice_counts"]` feeds the ratchet of `practice_measures`. The verdict gets
`practice`, see `summary` below.
"""
import hashlib
import json
import time
from collections import Counter
from pathlib import Path

from . import integrity_run as irun
from . import integrity_static as static
from . import practice
from . import practice_engines as engines
from . import practice_scan
from . import common
from . import practice_suppress as suppress
from .common import load, save

SCHEMA = 1
# The stubs a tests unit writes into its interface files are the point of the split (spec 9.2), not a stub left
# behind: this entry's new findings there are not counted.
STUB_ID = "lng.stub-left"
SHOWN = 5
TEXT_MAX = 200
AFTER_LINES = 40  # as the contract cuts After (graph.AFTER_LINES)

MESSAGES = {
    "en": {
        "new": "practice: {id} at {file}:{line}: {text}{more}",
        "more": " (+{n} more)",
        "error": "practice: {id} could not be checked{where}: {reason}",
        "at_base": " at the base",
        "catalog": "practice: the run's catalog copy is invalid; the orchestrator re-runs lng plan",
        "git": "practice: could not read the trees to scan: {reason}",
        "problem": "Problem ({id}):",
        "after": "After:",
        "not_checked": "Not checked (catalog problems, not yours): {items}",
        "suppression": ("A suppression needs a known entry id and a reason on the same line or the line before: "
                        "`{mark} <id> <reason>`. Fix the marker, or fix the code and drop it."),
    },
    "ru": {
        "new": "practice: {id} в {file}:{line}: {text}{more}",
        "more": " (ещё {n})",
        "error": "practice: {id} не удалось проверить{where}: {reason}",
        "at_base": " на базе",
        "catalog": "practice: копия каталога в прогоне повреждена; оркестратор повторяет lng plan",
        "git": "practice: не удалось прочитать деревья для проверки: {reason}",
        "problem": "Проблема ({id}):",
        "after": "Как надо:",
        "not_checked": "Не проверено (проблемы каталога, не твои): {items}",
        "suppression": ("Подавление требует известный id записи и причину на той же строке или строкой выше: "
                        "`{mark} <id> <reason>`. Исправь отметку или исправь код и убери её."),
    },
}


def msg(lang, key, **kw):
    table = MESSAGES.get(lang) or MESSAGES["en"]
    return (table.get(key) or MESSAGES["en"][key]).format(**kw)


class Unreadable(Exception):
    pass


def _git(root, *args):
    r = irun.git(root, *args)
    if r.returncode:
        raise Unreadable(f"git {' '.join(args)}: {r.stderr.strip()}")
    return r.stdout


def tree_files(root, commit):
    """Every path of `commit`'s tree (git, not a walk). A git failure raises: an empty list would be a pass."""
    return sorted(p for p in _git(root, "ls-tree", "-r", "-z", "--name-only", commit).split("\0") if p)


def renames(root, base, head):
    """{base path: head path} from git rename detection."""
    parts = _git(root, "diff", "-M", "--name-status", "-z", base, head).split("\0")
    found, i = {}, 0
    while i < len(parts) and parts[i]:
        status = parts[i]
        if status[0] in "RC":
            if status[0] == "R":
                found[parts[i + 1]] = parts[i + 2]
            i += 3
        else:
            i += 2
    return found


def digest(entries, off_ids):
    """The catalog digest of the base cache: every run-copy entry, the off ids, engine versions, profiles."""
    key = json.dumps({"schema": SCHEMA, "entries": sorted((e["id"], e["hash"]) for e in entries),
                      "off": sorted(off_ids), "versions": engines.VERSIONS, "profiles": practice.profiles(),
                      "max_bytes": engines.MAX_BYTES}, sort_keys=True)
    return hashlib.sha256(key.encode()).hexdigest()[:20]


def base_cache_path(base, cat_digest):
    return common.HOME / "practice" / "base" / f"{base}-{cat_digest}.json"


def scan_base(ctx, entries, adapter, known, cat_digest):
    """({id: result} at the base, "hit"|"miss"). Only ok results are cached; a hit needs every scanned id."""
    root, base = ctx["root"], ctx["unit"]["base"]
    path = base_cache_path(base, cat_digest)
    cached = load(path) if path.exists() else None
    ids = {e["id"] for e in entries}
    if isinstance(cached, dict) and ids <= set(cached.get("results", {})):
        results = cached["results"]
        return {k: r for k, r in results.items() if k in ids or r.get("builtin")}, "hit"
    files = tree_files(root, base)
    try:
        # A detached worktree, not `git archive`: an archive drops export-ignore paths and expands
        # export-subst, so the base would differ from what a checkout of the head shows.
        with irun.scratch(root, base, with_git=True) as wt:
            results = practice_scan.scan_all(entries, wt, adapter, files=files, known_ids=known)
    except RuntimeError as e:
        raise Unreadable(f"a worktree at the base {base[:12]}: {e}")
    if all(r["status"] == "ok" for r in results.values()):
        save(path, {"base": base, "digest": cat_digest, "results": results})
    return results, "miss"


def norm(text):
    return " ".join(str(text).split())


def keyed(results, mapping=None):
    """{key: finding} for every unsuppressed finding; finding gets "id". The occurrence index counts the same
    normalized text among one entry's findings in one file, by line."""
    out = {}
    for uid, r in results.items():
        if r.get("status") != "ok":
            continue
        seen = Counter()
        for f in sorted(r.get("findings", []), key=lambda f: (f["file"], f["line"])):
            path = (mapping or {}).get(f["file"], f["file"])
            text = norm(f.get("text", ""))
            n = seen[(path, text)]
            seen[(path, text)] += 1
            out[(uid, path, text, n)] = dict(f, id=uid)
    return out


def _clip(text):
    text = str(text).strip()
    return text if len(text) <= TEXT_MAX else text[:TEXT_MAX - 3] + "..."


def _counts(findings):
    return dict(sorted(Counter(f["id"] for f in findings).items()))


def check(ctx):
    """None or a red problem; always leaves `practice` in ctx["verdict"] (when there is anything to say)."""
    head = ctx["head"]
    memo = ctx.get("practice_memo")
    if memo and memo["head"] == head:
        ctx["verdict"]["practice"] = memo["summary"]
        return memo["problem"]
    started = time.monotonic()
    summary, problem = {}, None
    ctx.pop("practice_counts", None)
    try:
        summary, problem = _check(ctx)
    except Unreadable as e:
        problem = {"reason": msg(ctx["lang"], "git", reason=_clip(e)), "evidence": str(e)[:3000]}
    if summary or problem:
        summary["seconds"] = round(time.monotonic() - started, 3)
        ctx["verdict"]["practice"] = summary
    ctx["practice_memo"] = {"head": head, "summary": summary, "problem": problem}
    return problem


def _check(ctx):
    lang, run_dir, adapter = ctx["lang"], Path(ctx["run_dir"]), ctx["adapter"]
    catalog, errors = practice.load_run(run_dir)
    if errors:
        return {"errors": errors}, {"reason": msg(lang, "catalog"), "evidence": "\n".join(errors)[:3000]}
    off = load(run_dir / "practice" / "off.json") or []
    off_ids = {o.get("id") for o in off if isinstance(o, dict)}
    off_ids |= {o.get("id") for o in ((adapter or {}).get("practice") or {}).get("off", []) if isinstance(o, dict)}
    off_ids.discard(None)
    entries, _ = practice.resolve(catalog, adapter)
    entries = [e for e in entries if e["id"] not in off_ids]
    if not entries:
        return {}, None
    known = {e["id"] for e in catalog} | off_ids
    # An entry that is a static rule of test integrity (`integrity`) is left to that step when it owns it.
    candidates = [e for e in entries if e["severity"] in ("error", "warn") and e["engine"] != "review"
                  and not static.owned(e, adapter)]
    need = practice.required(adapter)
    summary = {"new": {}, "base": {}, "fixed": {}, "suppressed": {}, "skipped": [], "unverified": []}
    results, _ = practice.verify(candidates, need) if candidates else ([], True)
    status = {r["id"]: r for r in results}
    scanned, failed = [], []
    for e in candidates:
        r = status[e["id"]]
        if r["status"] == "pass":
            scanned.append(e)
        elif r["status"] == "skipped":
            item = {"id": e["id"], "reason": r.get("reason", "skipped")}
            summary["skipped"].append(item)
            if e["engine"] in need:
                failed.append(dict(item, reason=f"engine {e['engine']} is required (practice.require): "
                                               f"{item['reason']}"))
        else:
            summary["unverified"].append({"id": e["id"], "reason": r.get("reason", r["status"])})
    if failed:
        return summary, {"reason": msg(lang, "error", id=failed[0]["id"], where="", reason=failed[0]["reason"]),
                         "evidence": "\n".join(f"{x['id']}: {x['reason']}" for x in failed)}
    root, head, base = ctx["root"], ctx["head"], ctx["unit"]["base"]
    cat_digest = digest(catalog, off_ids)
    at_head = practice_scan.scan_all(scanned, root, adapter, files=tree_files(root, head), known_ids=known)
    at_base, hit = scan_base(ctx, scanned, adapter, known, cat_digest)
    summary["base_cache"] = hit
    severity = {e["id"]: e["severity"] for e in scanned}
    by_id = {e["id"]: e for e in scanned}
    for where, res in (("", at_head), ("at_base", at_base)):
        for uid, r in sorted(res.items()):
            if r["status"] == "error":
                return summary, {"reason": msg(lang, "error", id=uid, where=msg(lang, where) if where else "",
                                               reason=_clip(r.get("reason", "error"))),
                                 "evidence": str(r.get("reason", ""))[:3000]}
            if r["status"] == "skipped" and not any(x["id"] == uid for x in summary["skipped"]):
                summary["skipped"].append({"id": uid, "reason": (msg("en", where) + ": " if where else "")
                                           + r.get("reason", "skipped")})
    head_keys = keyed(at_head)
    base_keys = keyed(at_base, renames(root, base, head))
    new = [f for k, f in head_keys.items() if k not in base_keys]
    stubs = test_stubs(ctx["unit"], new)
    if stubs:
        new = [f for f in new if f not in stubs]
        summary["stubs"] = len(stubs)
    summary["base"] = _counts([f for k, f in head_keys.items() if k in base_keys])
    summary["fixed"] = _counts([f for k, f in base_keys.items() if k not in head_keys])
    summary["suppressed"] = {uid: len(r["suppressed"]) for uid, r in sorted(at_head.items()) if r.get("suppressed")}
    ctx["practice_counts"] = ratchet_counts(head_keys, base_keys, at_head, at_base, severity)
    for f in new:
        sev = "error" if f["id"] == suppress.SUPPRESSION_ID else severity.get(f["id"], "error")
        slot = summary["new"].setdefault(f["id"], {"severity": sev, "count": 0})
        slot["count"] += 1
    red = sorted((f for f in new if summary["new"][f["id"]]["severity"] == "error"),
                 key=lambda f: (f["file"], f["line"], f["id"]))
    if not red:
        return summary, None
    return summary, {"reason": _reason(lang, red), "evidence": _evidence(lang, red, by_id, summary)}


def test_stubs(unit, findings):
    """The findings of STUB_ID in the interface files of a `kind: tests` unit: the stubs it is there to write."""
    if unit.get("kind") != "tests":
        return []
    files = {i.get("file") for i in unit.get("interface") or [] if isinstance(i, dict)}
    return [f for f in findings if f["id"] == STUB_ID and f["file"] in files]


def ratchet_counts(head_keys, base_keys, at_head, at_base, severity):
    """The numbers of the built-in measures (practice_measures, spec 13.8), for entries scanned ok on both sides:
    per `warn` entry its unsuppressed findings at the base and the head, and the suppressions (findings under a
    valid lng-allow, plus findings of the suppression entry itself)."""
    both = {uid for uid, r in at_head.items() if r.get("status") == "ok" and (at_base.get(uid) or {}).get("status") == "ok"}
    head_n = Counter(k[0] for k in head_keys if k[0] in both)
    base_n = Counter(k[0] for k in base_keys if k[0] in both)
    held = lambda res, n: sum(len(res[uid].get("suppressed", [])) for uid in both) + n[suppress.SUPPRESSION_ID]
    return {"warn": {uid: {"base": base_n[uid], "head": head_n[uid]}
                     for uid in sorted(both) if severity.get(uid) == "warn"},
            "suppressions": {"base": held(at_base, base_n), "head": held(at_head, head_n)}}


def _reason(lang, red):
    first = red[0]
    more = msg(lang, "more", n=len(red) - 1) if len(red) > 1 else ""
    return msg(lang, "new", id=first["id"], file=first["file"], line=first["line"], text=_clip(first["text"]),
               more=more)


def _evidence(lang, red, by_id, summary):
    shown = red[:SHOWN]
    lines = []
    for f in shown:
        note = f"  [{f['msg']}]" if f.get("msg") else ""
        lines.append(f"{f['id']} {f['file']}:{f['line']}: {_clip(f['text'])}{note}")
    if len(red) > SHOWN:
        lines.append(msg(lang, "more", n=len(red) - SHOWN).strip())
    for uid in dict.fromkeys(f["id"] for f in shown):
        entry = by_id.get(uid)
        lines += ["", msg(lang, "problem", id=uid)]
        if entry is None:
            lines.append(msg(lang, "suppression", mark=suppress.MARK))
            continue
        lines.append(entry["sections"]["Problem"].strip())
        if uid == suppress.SUPPRESSION_ID:
            lines.append(msg(lang, "suppression", mark=suppress.MARK))
        after = entry["sections"]["After"]
        if after:
            ex = after[0]
            body = ex["text"].rstrip("\n").split("\n")
            if len(body) > AFTER_LINES:
                body = body[:AFTER_LINES] + [f"... ({len(body) - AFTER_LINES} more lines)"]
            lines += [msg(lang, "after"), f"```{ex.get('lang') or ''} file={ex['file']}", *body, "```"]
    note = not_checked(summary, lang)
    if note:
        lines += ["", note]
    return "\n".join(lines)


def not_checked(practice_summary, lang="en"):
    """One line about entries the gate could not run (unverified or skipped), or "" when there are none."""
    items = [f"{x['id']} ({x['reason']})" for x in (practice_summary or {}).get("unverified", [])]
    items += [f"{x['id']} (skipped: {x['reason']})" for x in (practice_summary or {}).get("skipped", [])]
    return msg(lang, "not_checked", items="; ".join(items)) if items else ""
