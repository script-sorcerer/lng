"""Practice entry format: JSON frontmatter, sections, fenced examples, field rules, layer discovery (spec 13.2)."""
import hashlib
import json
import re
from pathlib import Path

from . import packs
from . import practice_engines as engines
from .common import matches, overlap

SCOPES = {"base": "lng.", "project": "project."}
ID_RE = re.compile(r"^(lng|project)\.[a-z0-9]+(?:-[a-z0-9]+)*$")
SEVERITY = ("error", "warn", "review")
REQUIRED = ("id", "title", "languages", "paths", "severity", "engine", "origin", "occurrences")
OPTIONAL = ("exclude", "rule", "justification", "integrity")
INTEGRITY_FILES = ("tests", "code", "harness")
RULE_NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
SECTIONS = ("Problem", "Before", "After", "Checklist")
FENCE_RE = re.compile(r"^(`{3,}|~{3,})(.*)$")
HEADING_RE = re.compile(r"^##\s+(\S.*?)\s*$")


def profiles():
    """{profile name: source masks} from the language profiles (packs with tests.sources)."""
    result = {}
    for name in packs.names():
        sources = ((packs.load_pack(name) or {}).get("tests") or {}).get("sources")
        if sources:
            result[name] = list(sources)
    return result


def _hit(path, mask):
    """A file is matched by the glob; a mask (with * or ?) only has to overlap it. A [ is literal in both."""
    return overlap(path, mask) if "*" in path or "?" in path else matches(path, [mask])


def languages_of(path, table=None):
    """Profile names whose source masks can match `path` (a file or a mask such as a unit scope)."""
    table = profiles() if table is None else table
    return {name for name, masks in table.items() if any(_hit(path, m) for m in masks)}


def applies(entry, path, table=None):
    if not any(_hit(path, p) for p in entry["paths"]) or matches(path, entry.get("exclude", [])):
        return False
    return entry["languages"] == ["any"] or bool(set(entry["languages"]) & languages_of(path, table))


def _strings(value):
    return isinstance(value, list) and bool(value) and all(isinstance(v, str) and v for v in value)


def _safe_file(rel):
    return (isinstance(rel, str) and rel and not rel.startswith("/") and "\\" not in rel
            and all(part not in ("", ".", "..") for part in rel.split("/")))


def _fences(text, section):
    examples, errors, lines, i = [], [], text.splitlines(), 0
    while i < len(lines):
        m = FENCE_RE.match(lines[i])
        if not m:
            i += 1
            continue
        mark, info = m.group(1), m.group(2).split()
        files = [t[5:] for t in info if t.startswith("file=")]
        body, i = [], i + 1
        while i < len(lines) and not (lines[i].strip().startswith(mark) and set(lines[i].strip()) == {mark[0]}):
            body.append(lines[i])
            i += 1
        if i == len(lines):
            errors.append(f"{section}: an unclosed fence")
        i += 1
        if len(files) != 1 or not _safe_file(files[0]):
            errors.append(f"{section}: every fence names one relative file, as ```py file=src/x.py")
            continue
        if any(ex["file"] == files[0] for ex in examples):
            errors.append(f"{section}: file {files[0]} appears twice")
        lang = next((t for t in info if "=" not in t), "")
        examples.append({"file": files[0], "lang": lang, "text": "\n".join(body) + ("\n" if body else "")})
    if not examples and not errors:
        errors.append(f"{section}: needs at least one fenced example with file=")
    return examples, errors


def _sections(body):
    found, errors, current, fence = {}, [], None, None
    for line in body.splitlines():
        m = FENCE_RE.match(line)
        if fence is None and m:
            fence = m.group(1)
        elif fence is not None and line.strip().startswith(fence) and set(line.strip()) == {fence[0]}:
            fence = None
        elif fence is None and HEADING_RE.match(line):
            current = HEADING_RE.match(line).group(1)
            if current not in SECTIONS:
                errors.append(f"section {current}: unknown (use {', '.join(SECTIONS)})")
            elif current in found:
                errors.append(f"section {current}: appears twice")
            found.setdefault(current, [])
            continue
        if current is not None:
            found[current].append(line)
    result = {}
    for name in SECTIONS:
        if name not in found:
            errors.append(f"section {name}: missing")
            continue
        text = "\n".join(found[name]).strip()
        if name in ("Before", "After"):
            result[name], more = _fences(text, name)
            errors += more
        elif not text:
            errors.append(f"section {name}: empty")
        else:
            result[name] = text
    return result, errors


def _fields(meta, layer, table):
    errors = [f"{k}: required" for k in REQUIRED if k not in meta]
    errors += [f"{k}: unknown field" for k in sorted(set(meta) - set(REQUIRED) - set(OPTIONAL))]
    uid = meta.get("id")
    if "id" in meta:
        if not isinstance(uid, str) or not ID_RE.match(uid):
            errors.append("id: lowercase kebab with a scope, as lng.name or project.name")
        elif not uid.startswith(SCOPES[layer]):
            errors.append(f"id: the {layer} layer takes only {SCOPES[layer]} ids")
    if "title" in meta and not (isinstance(meta["title"], str) and meta["title"].strip()):
        errors.append("title: a non-empty string")
    langs = meta.get("languages")
    if "languages" in meta and not (langs == ["any"] or (_strings(langs) and set(langs) <= set(table))):
        errors.append(f"languages: [\"any\"] or profile names ({', '.join(sorted(table))})")
    if "paths" in meta and not _strings(meta["paths"]):
        errors.append("paths: a non-empty list of globs")
    if "exclude" in meta and not (isinstance(meta["exclude"], list) and all(isinstance(e, str) and e for e in meta["exclude"])):
        errors.append("exclude: a list of globs")
    if "severity" in meta and meta["severity"] not in SEVERITY:
        errors.append(f"severity: one of {', '.join(SEVERITY)}")
    engine = meta.get("engine")
    if "engine" in meta and engine not in engines.ENGINES:
        errors.append(f"engine: one of {', '.join(engines.ENGINES)}")
    elif engine:
        if engine != "review" and "rule" not in meta:
            errors.append("rule: required for engine " + engine)
        else:
            errors += engines.validate_rule(engine, meta.get("rule"))
        if engine == "review" and meta.get("severity") != "review":
            errors.append("severity: a review entry has severity review")
        regex = (meta.get("rule") or {}).get("regex") if engine == "pattern" and isinstance(meta.get("rule"), dict) else None
        if isinstance(regex, dict):
            allowed = set(table) if langs == ["any"] else set(langs if _strings(langs) else [])
            errors += [f"rule.regex.{name}: not a profile in languages" for name in sorted(set(regex) - allowed)]
    if "integrity" in meta:
        errors += _integrity(meta["integrity"], engine)
    origin = meta.get("origin")
    if "origin" in meta and not ((isinstance(origin, str) and origin.strip()) or _strings(origin)):
        errors.append("origin: where the class was seen (a string or a list of strings)")
    n = meta.get("occurrences")
    if "occurrences" in meta:
        if not isinstance(n, int) or isinstance(n, bool) or n < 1:
            errors.append("occurrences: a positive count")
        elif n < 2 and not (isinstance(meta.get("justification"), str) and meta["justification"].strip()):
            errors.append("occurrences: a class is two occurrences; a single one needs a justification")
    return errors


def _integrity(value, engine):
    """`integrity: {files, name}`: the entry is also a static rule of test integrity (spec 9.4, 13.2)."""
    if not isinstance(value, dict) or set(value) != {"files", "name"}:
        return ["integrity: an object {files, name}"]
    errors = []
    if value["files"] not in INTEGRITY_FILES:
        errors.append(f"integrity.files: one of {', '.join(INTEGRITY_FILES)}")
    if not isinstance(value["name"], str) or not RULE_NAME_RE.match(value["name"]):
        errors.append("integrity.name: the rule name test integrity reports, lowercase kebab")
    if engine != "pattern":
        errors.append("integrity: only a pattern entry is a static rule of test integrity")
    return errors


def parse_entry(text, layer, source, table=None):
    """(entry, errors). The entry holds the frontmatter fields plus layer, source, text, hash and sections."""
    table = profiles() if table is None else table
    lines = text.lstrip("﻿").split("\n")
    if not lines or lines[0].strip() != "---":
        return None, [f"{source}: no frontmatter (a JSON object between --- lines)"]
    end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
    if end is None:
        return None, [f"{source}: the frontmatter has no closing ---"]
    try:
        meta = json.loads("\n".join(lines[1:end]))
    except ValueError as e:
        return None, [f"{source}: frontmatter is not JSON: {e}"]
    if not isinstance(meta, dict):
        return None, [f"{source}: frontmatter must be a JSON object"]
    sections, errors = _sections("\n".join(lines[end + 1:]))
    errors = [f"{source}: {e}" for e in _fields(meta, layer, table) + errors]
    if errors:
        return None, errors
    entry = dict(meta, layer=layer, source=source, text=text, sections=sections,
                 hash=hashlib.sha256(text.encode()).hexdigest())
    return entry, []


def discover(folder):
    """Entry files of a layer dir: every *.md except README.md and anything under a dir starting with _."""
    folder = Path(folder)
    if not folder.is_dir():
        return []
    return sorted(p for p in folder.rglob("*.md") if p.name != "README.md"
                  and not any(part.startswith("_") for part in p.relative_to(folder).parent.parts))


def load_layer(folder, layer, table=None):
    """(entries, errors) of one layer. An invalid file is an error, never skipped."""
    table = profiles() if table is None else table
    entries, errors = [], []
    for path in discover(folder):
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as e:
            errors.append(f"{layer}/{path.relative_to(folder)}: unreadable: {e}")
            continue
        entry, more = parse_entry(text, layer, f"{layer}/{path.relative_to(folder).as_posix()}", table)
        errors += more
        if entry:
            entries.append(entry)
    return entries, errors
