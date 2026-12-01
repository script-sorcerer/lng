import re
import shutil
from pathlib import Path

from . import advice, gate
from .common import ID_RE, die, load, now, run_dir, save

NAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")


def evidence_dir(rd, unit_id):
    return Path(rd) / "units" / f"{unit_id}.evidence"


def evidence_path(rd, unit_id, check, head):
    return evidence_dir(rd, unit_id) / f"{check}.{head}.json"


def read(rd, unit_id, check, head):
    try:
        data = load(evidence_path(rd, unit_id, check, head))
    except ValueError:
        return None
    if isinstance(data, dict) and data.get("head") == head and data.get("result") in ("pass", "fail"):
        return data
    return None


def run(ctx, check):
    ev = read(ctx["run_dir"], ctx["unit"]["id"], check["name"], ctx["head"])
    if ev is None:
        ask = check.get("ask") or check["name"]
        return {"rc": "pending", "text": ask, "status": "pending", "note": ask}
    text = ev.get("note") or ""
    files = ev.get("files") or []
    if files:
        text += "\nfiles: " + ", ".join(files)
    return {"rc": 0 if ev["result"] == "pass" else 1, "text": text,
            "status": "pass" if ev["result"] == "pass" else "fail"}


def copy_files(paths, target):
    names = []
    for p in paths:
        src = Path(p)
        if not src.is_file():
            die(f"evidence file {p} is not a file")
        name = src.name
        while name in names:
            name = "_" + name
        names.append(name)
        target.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, target / name)
    return names


def cmd_evidence(a):
    rd = run_dir(a.run)
    if not ID_RE.match(a.unit) or not NAME_RE.match(a.check):
        die("bad unit or check name")
    adapter = load(rd / "adapter.json")
    check = ((adapter or {}).get("checks") or {}).get(a.check)
    if not isinstance(check, dict) or check.get("runner") != "manual":
        die(f"{a.check}: not a manual check of run {a.run}")
    if load(rd / "units" / f"{a.unit}.json") is None:
        die(f"{a.unit}: no such unit in run {a.run}")
    v = load(rd / "units" / f"{a.unit}.verdict.json")
    head = (v or {}).get("head")
    if not head:
        die(f"{a.unit}: no verdict with a checked commit; evidence is tied to it")
    base = evidence_path(rd, a.unit, a.check, head)
    files = copy_files(a.file or [], base.with_suffix(".files"))
    save(base, {"check": a.check, "head": head, "result": "pass" if a.passed else "fail",
                "note": a.note, "files": files, "at": now()})
    for c in v.get("checks", []):
        if c.get("name") == a.check:
            c["status"] = "stale"
    save(rd / "units" / f"{a.unit}.verdict.json", v)
    nv = gate.resume(rd, a.unit)
    print(advice.verdict_line(adapter, rd / "units", a.run, a.unit, nv))
    return 0


def register(sub):
    p = sub.add_parser("evidence", help="record the person's answer to a manual check for the checked commit")
    p.add_argument("--run", required=True)
    p.add_argument("--unit", required=True)
    p.add_argument("--check", required=True)
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--pass", dest="passed", action="store_true")
    mode.add_argument("--fail", dest="passed", action="store_false")
    p.add_argument("--note", default="")
    p.add_argument("--file", action="append")
    p.set_defaults(func=cmd_evidence)
