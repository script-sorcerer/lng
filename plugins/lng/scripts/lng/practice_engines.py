"""Practice engines: rule shapes, the scan registry, verify and its cache (spec 13.3, 13.4)."""
import hashlib
import json
import re
import tempfile
from pathlib import Path

from . import common

ENGINES = ("pattern", "structural", "command", "review")
FLAGS = {"i": re.IGNORECASE, "m": re.MULTILINE, "s": re.DOTALL, "x": re.VERBOSE}


def _regex(where, value, flags=0, groups=()):
    if not isinstance(value, str) or not value:
        return [f"{where}: a non-empty regex"]
    try:
        compiled = re.compile(value, flags)
    except re.error as e:
        return [f"{where}: {e}"]
    missing = [g for g in groups if g not in compiled.groupindex]
    return [f"{where}: needs the named groups {', '.join(missing)}"] if missing else []


def _keys(rule, required, optional=()):
    if not isinstance(rule, dict):
        return ["rule: an object"]
    errors = [f"rule.{k}: required" for k in required if k not in rule]
    errors += [f"rule.{k}: unknown key" for k in sorted(set(rule) - set(required) - set(optional))]
    return errors


def _pattern_rule(rule):
    errors = _keys(rule, ("regex",), ("flags",))
    if errors:
        return errors
    flags = rule.get("flags", "")
    if not isinstance(flags, str) or set(flags) - set(FLAGS):
        return [f"rule.flags: letters from {''.join(FLAGS)}"]
    return _regex("rule.regex", rule["regex"], pattern_flags(flags))


def _structural_rule(rule):
    errors = _keys(rule, ("language", "rule"))
    if errors:
        return errors
    if not isinstance(rule["language"], str) or not rule["language"]:
        errors.append("rule.language: an ast-grep language name")
    if not isinstance(rule["rule"], dict) or not rule["rule"]:
        errors.append("rule.rule: an ast-grep rule as a JSON object")
    return errors


def _command_rule(rule):
    errors = _keys(rule, ("cmd", "parse"))
    if errors:
        return errors
    if not isinstance(rule["cmd"], str) or not rule["cmd"].strip():
        errors.append("rule.cmd: a non-empty command")
    return errors + _regex("rule.parse", rule["parse"], groups=("file", "line", "msg"))


def _review_rule(rule):
    return [] if rule is None else ["rule: a review entry has no rule"]


RULES = {"pattern": _pattern_rule, "structural": _structural_rule, "command": _command_rule, "review": _review_rule}


def validate_rule(engine, rule):
    return RULES[engine](rule)


def pattern_flags(letters):
    value = 0
    for c in letters:
        value |= FLAGS[c]
    return value


# The scan registry. A scanner is fn(entry, root, files, applies) -> {"status": "ok"|"skipped", "reason"?,
# "findings": [{"file", "line", "text"}]}. `files` are paths relative to `root` chosen by the caller (the
# examples for verify, the tracked files for the gate); `applies(entry, path)` filters them by paths,
# exclude and languages. Ticket 16 registers `structural` and `command` here and adds file skipping rules.
SCANNERS = {}
VERSIONS = {}


def register(engine, fn, version):
    SCANNERS[engine] = fn
    VERSIONS[engine] = version


def scan(entry, root, files, applies):
    fn = SCANNERS.get(entry["engine"])
    if fn is None:
        return {"status": "skipped", "reason": f"engine {entry['engine']} is not available", "findings": []}
    return fn(entry, Path(root), files, applies)


def _pattern(entry, root, files, applies):
    rule = entry["rule"]
    regex = re.compile(rule["regex"], pattern_flags(rule.get("flags", "")))
    findings = []
    for rel in files:
        path = root / rel
        if not applies(entry, rel) or path.is_symlink() or not path.is_file():
            continue
        text = path.read_bytes().decode("utf-8", errors="replace")
        for n, line in enumerate(text.splitlines(), 1):
            if regex.search(line):
                findings.append({"file": rel, "line": n, "text": line})
    return {"status": "ok", "findings": findings}


register("pattern", _pattern, 1)


def _cache_path(entry, profiles):
    key = json.dumps([entry["engine"], VERSIONS.get(entry["engine"]), entry["text"], profiles], sort_keys=True)
    return common.HOME / "practice" / "verify" / (hashlib.sha256(key.encode()).hexdigest() + ".json")


def verify_entry(entry, applies, profiles):
    """{"id", "status": pass|fail|skipped|review, "reason"?}. pass and fail are cached by content hash."""
    if entry["engine"] == "review":
        return {"id": entry["id"], "status": "review", "reason": "review entries are not verified"}
    if entry["engine"] not in SCANNERS:
        return {"id": entry["id"], "status": "skipped", "reason": f"engine {entry['engine']} is not available"}
    cache = _cache_path(entry, profiles)
    hit = common.load(cache)
    if hit and hit.get("status") in ("pass", "fail"):
        return dict(hit, id=entry["id"], cached=True)
    result = _run(entry, applies)
    if result["status"] in ("pass", "fail"):
        common.save(cache, {k: v for k, v in result.items() if k != "id"})
    return result


def verified(entry, profiles):
    """True when the cached verify result for this exact entry content is a pass (for the gate)."""
    hit = common.load(_cache_path(entry, profiles))
    return bool(hit) and hit.get("status") == "pass" and entry["engine"] in SCANNERS


def _run(entry, applies):
    uid = entry["id"]
    for section in ("Before", "After"):
        outside = [ex["file"] for ex in entry["sections"][section] if not applies(entry, ex["file"])]
        if outside:
            return {"id": uid, "status": "fail",
                    "reason": f"{section}: {', '.join(outside)} is outside the entry's paths, exclude or languages"}
    counts = {}
    for section in ("Before", "After"):
        with tempfile.TemporaryDirectory(prefix="lng-verify-") as tmp:
            root = Path(tmp)
            for ex in entry["sections"][section]:
                target = root / ex["file"]
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(ex["text"])
            r = scan(entry, root, [ex["file"] for ex in entry["sections"][section]], applies)
        if r["status"] != "ok":
            return {"id": uid, "status": "skipped", "reason": r.get("reason", "skipped")}
        counts[section] = r["findings"]
    if not counts["Before"]:
        return {"id": uid, "status": "fail", "reason": "Before: no finding (the rule does not catch its example)"}
    if counts["After"]:
        where = ", ".join(f"{f['file']}:{f['line']}" for f in counts["After"])
        return {"id": uid, "status": "fail", "reason": f"After: {len(counts['After'])} finding(s) at {where}"}
    return {"id": uid, "status": "pass"}
