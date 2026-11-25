import re
from pathlib import Path

from . import integrity_python as py
from . import packs
from . import practice
from . import practice_engines as engines
from .common import load, matches
from .integrity_run import diff_lines, show

# The static line rules live in the practice catalog (spec 13.11): an entry with `integrity: {files, name}` is a
# rule of the file class `files` (tests: the unit's test sources; code: its other changed files; harness: its
# harness files and test sources), reported under `name`, with the regex of the adapter's tests.static profile.


def catalog(run_dir=None, adapter=None):
    """(entries, errors): the run's catalog copy over the base layer. An id is dropped only when it is in the
    copy's off.json or the adapter's practice.off, so a copy planned before an entry existed still has it."""
    base, errors = practice.load_layers()
    if errors:
        return [], errors
    entries = {e["id"]: e for e in base}
    off = {o.get("id") for o in practice.resolve([], adapter)[1] if isinstance(o, dict)}
    copy = Path(run_dir) / "practice" if run_dir else None
    if copy is not None and copy.is_dir():
        run, errors = practice.load_run(run_dir)
        if errors:
            return [], errors
        entries.update({e["id"]: e for e in run})
        off |= {o.get("id") for o in load(copy / "off.json") or [] if isinstance(o, dict)}
    return [e for uid, e in sorted(entries.items()) if uid not in off], []


def owned(entry, adapter):
    """True when test integrity owns the entry, so the whole-tree practice step leaves it out: an entry for the
    code or harness class always (only the adapter's tests.patterns tell those from tests), a tests-class
    entry when the adapter names a tests.static profile."""
    spec = entry.get("integrity")
    if not spec:
        return False
    return spec["files"] != "tests" or bool(((adapter or {}).get("tests") or {}).get("static"))


def rules_for(pack, files, entries=None):
    """[(name, compiled regex)] of the catalog's static rules of the file class `files` for the pack's profile."""
    if entries is None:
        entries, errors = catalog()
        if errors:
            raise ValueError("practice catalog: " + "; ".join(errors))
    profile = pack.get("profile")
    found = []
    for e in entries:
        spec, rule = e.get("integrity"), e.get("rule") or {}
        if not spec or spec["files"] != files or e["engine"] != "pattern":
            continue
        regex = rule["regex"]
        if isinstance(regex, dict):
            regex = regex.get(profile)
        elif e["languages"] != ["any"] and profile not in e["languages"]:
            regex = None
        if regex:
            found.append((spec["name"], re.compile(regex, engines.pattern_flags(rule.get("flags", "")))))
    return found


def modules(paths, style):
    names = set()
    for p in paths:
        parts = [x for x in str(Path(p).with_suffix("")).split("/") if x]
        if style == "dotted":
            parts = parts[:-1] if parts and parts[-1] == "__init__" else parts
            names |= {".".join(parts[i:]) for i in range(len(parts))}
        elif style == "basename" and parts:
            names.add(parts[-1])
    return sorted(n for n in names if n)


def expand(template, module, symbols):
    t = template.replace("{module}", re.escape(module))
    return [t.replace("{symbol}", re.escape(s)) for s in symbols] if "{symbol}" in t else [t]


def mock_rules(pack, under_test):
    return [("mock-under-test", re.compile(p)) for path, symbols in under_test.items()
            for n in modules([path], pack.get("module")) for t in pack.get("mock", []) for p in expand(t, n, symbols)]


def code_part(line, prefix):
    if not prefix:
        return line
    quote, i = None, 0
    while i < len(line):
        c = line[i]
        if quote:
            quote = None if c == quote else quote
            i += 2 if c == "\\" else 1
            continue
        if line.startswith(prefix, i):
            return line[:i]
        quote = c if c in "'\"`" else None
        i += 1
    return line


def line_rules(pack, under_test, entries=None):
    return rules_for(pack, "tests", entries) + mock_rules(pack, under_test)


def deleted(diffs, pack):
    rx = re.compile(pack.get("test_def") or r"(?!)")
    removed = [(f, n, m) for f, d in diffs.items() for n, t in d["removed"] for m in [rx.search(t)] if m]
    added = [m for d in diffs.values() for _, t in d["added"] for m in [rx.search(t)] if m]
    if "name" not in rx.groupindex:
        extra = len(removed) - len(added)
        return [("deleted-test", f, n, m.string.strip()) for f, n, m in removed[:max(0, extra)]]
    kept = {m.group("name") for m in added}
    return [("deleted-test", f, n, m.string.strip()) for f, n, m in removed if m.group("name") not in kept]


def blocks(lines, start):
    starts = [i for i, line in enumerate(lines) if start.search(line)]
    return [(i, starts[k + 1] if k + 1 < len(starts) else len(lines)) for k, i in enumerate(starts)]


def generic_assertions(f, text, added, pack):
    start, check = re.compile(pack.get("test_start") or r"(?!)"), re.compile(pack.get("assertion") or r"(?!)")
    lines = [code_part(x, pack.get("comment")) for x in text.splitlines()]
    touched = {n for n, _ in added}
    return [("no-assertion", f, i + 1, lines[i].strip()) for i, j in blocks(lines, start)
            if touched & set(range(i + 1, j + 1)) and not any(check.search(x) for x in lines[i:j])]


def assertions(root, base, head, files, diffs, pack):
    found = []
    for f in files:
        text = show(root, head, f)
        if text is None:
            continue
        if packs.parses(pack):
            lines = text.splitlines()
            found += [(rule, f, n, lines[n - 1].strip() if n <= len(lines) else "")
                      for rule, n in py.test_hits(text, show(root, base, f), pack)]
        else:
            found += generic_assertions(f, text, diffs[f]["added"], pack) + weakened(f, diffs[f], pack)
    return found


def weakened(f, diff, pack):
    check = re.compile(pack.get("assertion") or r"(?!)")
    gone = [(n, t) for n, t in diff["removed"] if check.search(code_part(t, pack.get("comment")))]
    kept = [t for _, t in diff["added"] if check.search(code_part(t, pack.get("comment")))]
    return [("weakened-test", f, gone[0][0], gone[0][1].strip())] if len(gone) > len(kept) else []


def snapshots(changed, at_base, at_head, pack):
    snap = pack.get("snapshots") or {}
    updated = [f for f in changed if f in at_base and matches(f, snap.get("patterns"))]
    found = [("deleted-snapshot", f, 0, "snapshot file deleted") for f in updated if f not in at_head]
    if len(updated) > snap.get("max_updated", 3):
        found += [("mass-snapshot", f, 0, f"{len(updated)} snapshot files updated") for f in updated]
    return found


def code_hits(root, base, head, code, pack, entries=None):
    harness = [f for f in code if matches(f, pack.get("harness"))]
    plain = [f for f in code if f not in harness and matches(f, pack.get("sources") or ["**"])]
    found = []
    for files, key in ((plain, "code"), (harness, "harness")):
        rules = rules_for(pack, key, entries)
        if not rules:
            continue
        for f, d in diff_lines(root, base, head, files).items():
            for n, text in d["added"]:
                part = code_part(text, pack.get("comment"))
                found += [(rid, f, n, text.strip()) for rid, rx in rules if rx.search(part)]
    return found


def hits(root, base, head, tests, changed, sets, under_test, pack, full, entries=None):
    if entries is None:
        entries, errors = catalog()
        if errors:
            raise ValueError("practice catalog: " + "; ".join(errors))
    sources = [f for f in tests if matches(f, pack.get("sources") or ["**"])]
    diffs = diff_lines(root, base, head, sources)
    code = [f for f in changed if (f not in tests or matches(f, pack.get("harness"))) and f in sets["head"]]
    found = deleted(diffs, pack) + code_hits(root, base, head, code, pack, entries)
    patching = rules_for(pack, "harness", entries)
    for f in sources:
        for n, text in diffs[f]["added"]:
            part = code_part(text, pack.get("comment"))
            found += [(rid, f, n, text.strip()) for rid, rx in patching if rx.search(part)]
    if not full:
        return found + snapshots(changed, sets["base"], sets["head"], pack)
    rules = line_rules(pack, under_test, entries)
    for f in sources:
        for n, text in diffs[f]["added"]:
            part = code_part(text, pack.get("comment"))
            found += [(rid, f, n, text.strip()) for rid, rx in rules if rx.search(part)]
    found += assertions(root, base, head, [f for f in sources if diffs[f]["added"] or diffs[f]["removed"]], diffs, pack)
    return found + snapshots(changed, sets["base"], sets["head"], pack)
