"""`lng-allow: <id> <reason>` suppressions (spec 13.6), applied after the scanners.

A finding is suppressed when its own line or the line before carries `lng-allow:` with a known entry id and
a non-empty reason. A marker that breaks either rule suppresses nothing and is itself a finding of
SUPPRESSION_ID. Foreign suppressions without a reason (`noqa` and the like) are found by that base entry's
pattern, not by this module; `practice_scan.scan_all` limits the malformed markers to the files the entry
applies to when it is scanned.
"""
from pathlib import Path

from .practice_engines import split_lines

SUPPRESSION_ID = "lng.suppression-without-reason"
MARK = "lng-allow:"
CLOSERS = ("*/", "-->", "#}", "%}", "}}", "*)")


def _reason(text):
    text = text.strip()
    changed = True
    while changed:
        changed = False
        for closer in CLOSERS:
            if text.endswith(closer):
                text, changed = text[:-len(closer)].rstrip(), True
    return text


def parse_line(line, known):
    """(ids this line allows, problems): one problem text per malformed marker on the line."""
    allowed, problems = set(), []
    for part in line.split(MARK)[1:]:
        words = _reason(part).split(None, 1)
        uid = words[0] if words else ""
        reason = words[1].strip() if len(words) > 1 else ""
        if not uid:
            problems.append("lng-allow names no entry id")
        elif uid not in known:
            problems.append(f"lng-allow names an unknown entry {uid}")
        elif not reason:
            problems.append(f"lng-allow: {uid} has no reason")
        else:
            allowed.add(uid)
    return allowed, problems


def collect(root, files, known):
    """({file: {line: {ids}}}, malformed findings) over `files` (readable, root-relative)."""
    allows, malformed = {}, []
    for rel in files:
        data = (Path(root) / rel).read_bytes()
        if MARK.encode() not in data:
            continue
        for n, line in enumerate(split_lines(data.decode("utf-8", errors="replace")), 1):
            if MARK not in line:
                continue
            ids, problems = parse_line(line, known)
            if ids:
                allows.setdefault(rel, {})[n] = ids
            if problems:
                malformed.append({"file": rel, "line": n, "text": line, "msg": "; ".join(problems)})
    return allows, malformed


def allowed(allows, uid, finding):
    lines = allows.get(finding["file"], {})
    return uid in lines.get(finding["line"], ()) or uid in lines.get(finding["line"] - 1, ())


def apply(results, allows):
    """Moves suppressed findings of each result into its `suppressed` list, in place."""
    for uid, result in results.items():
        kept, gone = [], []
        for f in result.get("findings", []):
            (gone if allowed(allows, uid, f) else kept).append(f)
        result["findings"], result["suppressed"] = kept, result.get("suppressed", []) + gone
    return results
