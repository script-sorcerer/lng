"""Practice engines: rule shapes, the scanners, file skipping, verify and its cache (spec 13.3, 13.4)."""
import hashlib
import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from . import common, runners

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
    regex = rule["regex"]
    if isinstance(regex, dict):
        # Per-profile forms: {profile: regex}. The names are checked against the entry's languages by
        # practice_format, which knows the profile table.
        if not regex:
            return ["rule.regex: a non-empty regex, or an object of profile name -> regex"]
        return [e for name, value in sorted(regex.items())
                for e in _regex(f"rule.regex.{name}", value, pattern_flags(flags))]
    return _regex("rule.regex", regex, pattern_flags(flags))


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
    errors = _keys(rule, ("cmd", "parse"), ("timeout",))
    if errors:
        return errors
    if not isinstance(rule["cmd"], str) or not rule["cmd"].strip():
        errors.append("rule.cmd: a non-empty command")
    t = rule.get("timeout", 600)
    if not isinstance(t, (int, float)) or isinstance(t, bool) or t <= 0:
        errors.append("rule.timeout: a positive number of seconds")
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


# The scan registry. A scanner is fn(entry, root, files, applies) -> {"status": "ok"|"skipped"|"error",
# "reason"?, "findings": [{"file", "line", "text", "msg"?}]}. `scan` hands it only the eligible files: those
# the caller chose (the examples for verify, the tracked files for the gate) that `applies(entry, path)`
# accepts and that are not skipped (symlinks, binary, over MAX_BYTES). `text` is the source line at
# file:line, which is what a finding key and a suppression look at; `msg` is the tool's message.
SCANNERS = {}
VERSIONS = {}
MAX_BYTES = 1 << 20


def register(engine, fn, version):
    SCANNERS[engine] = fn
    VERSIONS[engine] = version


def classify(root, files):
    """(readable, skipped) of `files` under `root`. Skipped: symlinks, files over 1 MiB, files with a NUL byte.
    A path that is missing or not a regular file (a submodule) is in neither list."""
    root = Path(root)
    readable, skipped = [], []
    for rel in files:
        path = root / rel
        if path.is_symlink():
            skipped.append(rel)
            continue
        if not path.is_file():
            continue
        try:
            if path.stat().st_size > MAX_BYTES:
                skipped.append(rel)
                continue
            data = path.read_bytes()
        except OSError:
            skipped.append(rel)
            continue
        (skipped if b"\0" in data else readable).append(rel)
    return readable, skipped


def scan(entry, root, files, applies, classified=None):
    """Runs the entry's scanner over the eligible files. `classified` is a (readable, skipped) pair from
    `classify` when the caller shares one across entries. The result carries `skipped_files`: the skipped
    files the entry applies to."""
    root = Path(root)
    readable, skipped = classified if classified is not None else classify(root, files)
    count = sum(1 for rel in skipped if applies(entry, rel))
    fn = SCANNERS.get(entry["engine"])
    if fn is None:
        return {"status": "skipped", "reason": f"engine {entry['engine']} is not available", "findings": [],
                "skipped_files": count}
    result = fn(entry, root, [rel for rel in readable if applies(entry, rel)], applies)
    result.setdefault("findings", [])
    result["skipped_files"] = count
    return result


def split_lines(text):
    """Lines split on \\n only (a trailing \\r dropped), as compilers and linters count them; str.splitlines
    would also split on form feed and U+2028 and shift every later line number."""
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return [line[:-1] if line.endswith("\r") else line for line in lines]


def _read_lines(root, rel):
    return split_lines((Path(root) / rel).read_bytes().decode("utf-8", errors="replace"))


def pattern_regexes(rule, path, languages_of=None):
    """The compiled regexes of a pattern rule for one file: the one regex, or with per-profile forms
    ({profile: regex}) those of the profiles whose sources match the file (none for a file of no profile)."""
    flags = pattern_flags(rule.get("flags", ""))
    regex = rule["regex"]
    if not isinstance(regex, dict):
        return [re.compile(regex, flags)]
    if languages_of is None:
        from .practice_format import languages_of  # practice_format imports this module
    return [re.compile(regex[name], flags) for name in sorted(languages_of(path)) if name in regex]


def _pattern(entry, root, files, applies):
    rule = entry["rule"]
    per_profile = isinstance(rule["regex"], dict)
    if per_profile:
        from .practice_format import languages_of, profiles
        table = profiles()
        regexes = None
    else:
        regexes = pattern_regexes(rule, None)
    findings = []
    for rel in files:
        found = pattern_regexes(rule, rel, lambda p: languages_of(p, table)) if per_profile else regexes
        if not found:
            continue
        for n, line in enumerate(_read_lines(root, rel), 1):
            if any(rx.search(line) for rx in found):
                findings.append({"file": rel, "line": n, "text": line})
    return {"status": "ok", "findings": findings}


def _relative(root, reported):
    """A tool's file path as a root-relative posix path, or None when it points outside the root."""
    reported = reported.strip()
    path = Path(reported)
    if path.is_absolute():
        try:
            return path.resolve().relative_to(Path(root).resolve()).as_posix()
        except ValueError:
            return None
    parts = [p for p in reported.replace("\\", "/").split("/") if p not in ("", ".")]
    return "/".join(parts) if parts and ".." not in parts else None


class _Lines:
    """Source lines of eligible files, read once each, for the `text` of a tool's finding."""

    def __init__(self, root):
        self.root, self.cache = root, {}

    def at(self, rel, n, fallback):
        if rel not in self.cache:
            try:
                self.cache[rel] = _read_lines(self.root, rel)
            except OSError:
                self.cache[rel] = []
        lines = self.cache[rel]
        return lines[n - 1] if 1 <= n <= len(lines) else fallback


def parse_command(output, root, files, parse):
    """(findings, parsed): every output line that `parse` matches with a numeric line; findings keep only
    the eligible `files`. `parsed` counts the matches before that filter."""
    regex = re.compile(parse) if isinstance(parse, str) else parse
    eligible, lines = set(files), _Lines(root)
    findings, parsed = [], 0
    for raw in output.splitlines():
        m = regex.search(raw)
        if not m:
            continue
        try:
            n = int(m.group("line"))
        except (TypeError, ValueError):
            continue
        parsed += 1
        rel = _relative(root, m.group("file") or "")
        if rel in eligible:
            msg = (m.group("msg") or "").strip()
            findings.append({"file": rel, "line": n, "text": lines.at(rel, n, msg), "msg": msg})
    return findings, parsed


def _command(entry, root, files, applies):
    rule = entry["rule"]
    timeout = rule.get("timeout", 600)
    try:
        rc, output = runners.shell(rule["cmd"], str(root), timeout=timeout)
    except OSError as e:
        return {"status": "skipped", "reason": f"command cannot start: {e}", "findings": []}
    except UnicodeDecodeError as e:
        return {"status": "error", "reason": f"command output is not text: {e}", "findings": []}
    output = output or ""
    if rc == "timeout":
        return {"status": "error", "reason": f"command timed out after {timeout} s: {common.tail(output, 5)}",
                "findings": []}
    findings, parsed = parse_command(output, root, files, rule["parse"])
    if rc in (126, 127) and not parsed:
        return {"status": "skipped", "reason": f"command cannot start (exit {rc}): {common.tail(output, 5)}",
                "findings": []}
    if rc != 0 and not parsed:
        shown = common.tail(output, 5).strip() or "no output"
        return {"status": "error", "reason": f"command exit {rc} with no parsable finding: {shown}",
                "findings": []}
    return {"status": "ok", "findings": findings}


def ast_grep():
    """The ast-grep binary, or None. `sg` counts only when `--version` names ast-grep: on Linux `sg` is
    usually shadow-utils' switch-group command."""
    found = shutil.which("ast-grep")
    if found:
        return found
    found = shutil.which("sg")
    if not found:
        return None
    try:
        r = subprocess.run([found, "--version"], capture_output=True, text=True, timeout=10,
                           stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    return found if "ast-grep" in (r.stdout + r.stderr).lower() else None


def parse_structural(output, root, files, rule_id=None):
    """Findings from ast-grep's `--json=stream` output (one JSON match per line). ast-grep's line numbers
    are 0-based. Raises ValueError on a line that is not a JSON match object."""
    eligible, lines = set(files), _Lines(root)
    findings = []
    for raw in output.splitlines():
        if not raw.strip():
            continue
        item = json.loads(raw)
        if not isinstance(item, dict) or "file" not in item or "range" not in item:
            raise ValueError(f"not an ast-grep match: {raw[:200]}")
        if rule_id and item.get("ruleId") not in (None, rule_id):
            continue
        rel = _relative(root, item["file"])
        if rel not in eligible:
            continue
        n = int(item["range"]["start"]["line"]) + 1
        spanned = (item.get("lines") or item.get("text") or "").splitlines()
        msg = item.get("message") or item.get("text") or ""
        findings.append({"file": rel, "line": n, "text": lines.at(rel, n, spanned[0] if spanned else msg),
                         "msg": msg})
    return findings


AST_GREP_CHUNK = 200
AST_GREP_TIMEOUT = 600


def _structural(entry, root, files, applies):
    binary = ast_grep()
    if binary is None:
        return {"status": "skipped", "reason": "ast-grep not installed", "findings": []}
    rule = entry["rule"]
    # JSON is YAML, so the rule goes inline as JSON. Severity warning keeps the exit code 0 on matches.
    inline = json.dumps({"id": entry["id"], "language": rule["language"], "severity": "warning",
                         "message": entry.get("title", entry["id"]), "rule": rule["rule"]})
    findings = []
    for i in range(0, len(files), AST_GREP_CHUNK):
        chunk = files[i:i + AST_GREP_CHUNK]
        try:
            r = subprocess.run([binary, "scan", "--inline-rules", inline, "--json=stream", *chunk], cwd=root,
                               capture_output=True, text=True, errors="replace", timeout=AST_GREP_TIMEOUT,
                               stdin=subprocess.DEVNULL)
        except OSError as e:
            return {"status": "skipped", "reason": f"ast-grep cannot start: {e}", "findings": []}
        except subprocess.TimeoutExpired:
            return {"status": "error", "reason": f"ast-grep timed out after {AST_GREP_TIMEOUT} s", "findings": []}
        try:
            found = parse_structural(r.stdout, root, chunk, entry["id"])
        except (ValueError, KeyError, TypeError) as e:
            return {"status": "error", "reason": f"ast-grep output: {e}: {common.tail(r.stderr, 5)}",
                    "findings": []}
        if r.returncode != 0 and not found:
            shown = common.tail(r.stderr or r.stdout, 5).strip() or "no output"
            return {"status": "error", "reason": f"ast-grep exit {r.returncode}: {shown}", "findings": []}
        findings += found
    return {"status": "ok", "findings": findings}


register("pattern", _pattern, 3)
register("structural", _structural, 1)
register("command", _command, 1)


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
    if result["status"] in ("pass", "fail") and not result.pop("transient", False):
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
        if r["status"] == "error":
            # A scanner error is never a pass. It may be transient (a timeout), so it is not cached.
            return {"id": uid, "status": "fail", "reason": f"{section}: {r.get('reason', 'error')}",
                    "transient": True}
        if r["status"] != "ok":
            return {"id": uid, "status": "skipped", "reason": r.get("reason", "skipped")}
        counts[section] = r["findings"]
    if not counts["Before"]:
        return {"id": uid, "status": "fail", "reason": "Before: no finding (the rule does not catch its example)"}
    if counts["After"]:
        where = ", ".join(f"{f['file']}:{f['line']}" for f in counts["After"])
        return {"id": uid, "status": "fail", "reason": f"After: {len(counts['After'])} finding(s) at {where}"}
    return {"id": uid, "status": "pass"}
