"""Practice catalog: the two layers, practice.off, verify, the run copy and `lng practice` (spec 13)."""
import json
import shutil
from pathlib import Path

from . import practice_engines as engines
from . import practice_index
from . import practice_ledger
from .common import load
from .practice_format import (SEVERITY, applies, discover, languages_of, load_layer, parse_entry,  # noqa: F401
                              profiles)

BASE_DIR = Path(__file__).resolve().parent.parent.parent / "practice"
PROJECT_DIR = ".claude/lng/practice"


def load_layers(project_dir=None, base_dir=None):
    """(entries, errors) of the base layer and, when given, the project layer dir. Ids are unique."""
    table = profiles()
    entries, errors = load_layer(base_dir or BASE_DIR, "base", table)
    if project_dir is not None:
        more, more_errors = load_layer(project_dir, "project", table)
        entries, errors = entries + more, errors + more_errors
    seen = {}
    for e in entries:
        if e["id"] in seen:
            errors.append(f"{e['source']}: id {e['id']} is already used by {seen[e['id']]}")
        seen.setdefault(e["id"], e["source"])
    return entries, errors


def validate_adapter(section):
    """Errors of the adapter's `practice` section: off [{id, reason}] with base ids, require [engines]."""
    if section is None:
        return []
    if not isinstance(section, dict):
        return ["practice: an object with off and require"]
    errors = [f"practice.{k}: unknown key" for k in sorted(set(section) - {"off", "require"})]
    off = section.get("off", [])
    if not isinstance(off, list):
        return errors + ["practice.off: a list of {id, reason}"]
    base_ids = None
    for i, item in enumerate(off):
        where = f"practice.off[{i}]"
        if not isinstance(item, dict) or set(item) - {"id", "reason"}:
            errors.append(f"{where}: an object {{id, reason}}")
            continue
        if not isinstance(item.get("reason"), str) or not item["reason"].strip():
            errors.append(f"{where}.reason: required: why this base entry does not fit the project")
        if base_ids is None:
            base, base_errors = load_layer(BASE_DIR, "base")
            base_ids = {e["id"] for e in base}
            errors += [f"practice: base catalog: {e}" for e in base_errors]
        if not isinstance(item.get("id"), str) or item["id"] not in base_ids:
            errors.append(f"{where}.id: {item.get('id')!r} is not a base entry")
    require = section.get("require", [])
    mechanical = [e for e in engines.ENGINES if e != "review"] + ["measures"]
    if not isinstance(require, list) or not all(r in mechanical for r in require):
        errors.append(f"practice.require: a list of engines from {', '.join(mechanical)}")
    return errors


def resolve(entries, adapter):
    """(entries that are on, the off list). practice.off removes base entries only."""
    off = ((adapter or {}).get("practice") or {}).get("off", [])
    ids = {o["id"] for o in off if isinstance(o, dict)}
    return [e for e in entries if not (e["layer"] == "base" and e["id"] in ids)], off


def required(adapter):
    return set(((adapter or {}).get("practice") or {}).get("require", []))


def verify(entries, require=()):
    """(results, ok). ok is False on a fail, or a skipped entry whose engine is required."""
    table = profiles()
    results = [engines.verify_entry(e, lambda en, p: applies(en, p, table), table) for e in entries]
    by_id = {e["id"]: e for e in entries}
    ok = not any(r["status"] == "fail" or (r["status"] == "skipped" and by_id[r["id"]]["engine"] in require)
                 for r in results)
    return results, ok


def verified(entry):
    return engines.verified(entry, profiles())


def check_project(project_dir, adapter):
    """(entries on, errors) for adapter check and plan: both layers valid, the project layer verified."""
    entries, errors = load_layers(project_dir)
    if errors:
        return [], errors
    entries, _ = resolve(entries, adapter)
    need = required(adapter)
    results, _ = verify([e for e in entries if e["layer"] == "project"], need)
    engine = {e["id"]: e["engine"] for e in entries}
    errors = [f"practice verify: {r['id']}: {r['status']}: {r.get('reason', '')}" for r in results
              if r["status"] == "fail" or (r["status"] == "skipped" and engine[r["id"]] in need)]
    return entries, errors


def copy_to_run(run_dir, entries, adapter):
    """Writes runs/<run>/practice/{base,project}/... read-only, plus off.json, replacing an older copy."""
    target = Path(run_dir) / "practice"
    if target.exists():
        for p in [target, *target.rglob("*")]:
            p.chmod(0o755 if p.is_dir() else 0o644)
        shutil.rmtree(target)
    for e in entries:
        layer, rel = e["source"].split("/", 1)
        path = target / layer / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(e["text"], encoding="utf-8")
        path.chmod(0o444)
    _, off = resolve([], adapter)
    (target / "off.json").parent.mkdir(parents=True, exist_ok=True)
    (target / "off.json").write_text(json.dumps(off, ensure_ascii=False, indent=2) + "\n")
    (target / "off.json").chmod(0o444)
    return target


def load_run(run_dir):
    """(entries, errors) from the run's copy: the rules a worker of this run is checked by."""
    target = Path(run_dir) / "practice"
    return load_layers(target / "project", base_dir=target / "base")


def entries_for(entries, paths):
    """Entries whose paths, exclude and languages match any of `paths` (files or masks), by severity, then id."""
    table = profiles()
    hits = [e for e in entries if any(applies(e, p, table) for p in paths)]
    return sorted(hits, key=lambda e: (SEVERITY.index(e["severity"]), e["id"]))


def _context(a):
    root = Path(a.root).resolve()
    adapter = load(root / ".claude" / "lng.json")
    errors = validate_adapter((adapter or {}).get("practice")) if isinstance(adapter, dict) else []
    if errors:
        print("\n".join(f"{root / '.claude' / 'lng.json'}: {e}" for e in errors))
        raise SystemExit(1)
    entries, errors = load_layers(root / PROJECT_DIR)
    if errors:
        print("\n".join(errors))
        raise SystemExit(1)
    return entries, adapter


def cmd_show(a):
    entries, adapter = _context(a)
    entry = next((e for e in entries if e["id"] == a.id), None)
    if entry is None:
        print(f"no entry {a.id}")
        return 1
    off = {o.get("id"): o.get("reason") for o in resolve([], adapter)[1] if isinstance(o, dict)}
    note = f", off: {off[a.id]}" if entry["layer"] == "base" and a.id in off else ""
    print(f"# {entry['source']}{note}\n")
    print(entry["text"].rstrip())
    return 0


def cmd_for(a):
    entries, adapter = _context(a)
    hits = entries_for(resolve(practice_index.catalog(entries), adapter)[0], a.paths)
    if a.json:
        print(json.dumps([{k: e[k] for k in ("id", "title", "severity", "engine", "layer")} for e in hits],
                         ensure_ascii=False, indent=2))
    else:
        for e in hits:
            print(f"{e['severity']:<7} {e['id']}  {e['title']}")
    return 0


def cmd_verify(a):
    if a.file:
        return practice_ledger.verify_file(a)
    entries, adapter = _context(a)
    results, ok = verify(entries, required(adapter))
    for r in results:
        print(f"{r['status']:<8} {r['id']}" + (f"  {r['reason']}" if r.get("reason") else ""))
    counts = {s: sum(r["status"] == s for r in results) for s in ("pass", "fail", "skipped", "review")}
    print("verify: " + ", ".join(f"{n} {s}" for s, n in counts.items()))
    return 0 if ok else 1


def register(sub):
    p = sub.add_parser("practice", help="the anti-pattern catalog")
    ps = p.add_subparsers(dest="practice_cmd", required=True)
    s = ps.add_parser("show", help="print one entry")
    s.add_argument("id")
    s.set_defaults(func=cmd_show)
    s = ps.add_parser("for", help="entries that apply to paths or masks, by severity then id")
    s.add_argument("paths", nargs="+")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_for)
    s = ps.add_parser("verify", help="Before must give a finding and After none, for every mechanical entry")
    s.add_argument("--file", help="verify one entry file (a draft) as a project entry instead of the layers")
    s.set_defaults(func=cmd_verify)
    practice_index.register(ps)
    practice_ledger.register(ps)
    for s in ps.choices.values():
        s.add_argument("--root", default=".", help="the project root holding .claude/lng/practice")
