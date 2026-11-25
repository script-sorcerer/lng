import json
import os
import shlex
import xml.etree.ElementTree as ET
from pathlib import Path

from . import integrity_run as tr
from .mutation_gen import classify, core, mutant

TOOLS = ("builtin", "cargo-mutants", "stryker", "mutmut")
CARGO = {"CaughtMutant": "killed", "MissedMutant": "survived", "Unviable": "unviable", "Timeout": "timeout"}
STRYKER = {"Killed": "killed", "Timeout": "timeout", "CompileError": "unviable", "RuntimeError": "unviable"}


class Unreadable(Exception):
    pass


def ranges(changed):
    found = []
    for f in sorted(changed):
        start = prev = None
        for n in sorted(changed[f]):
            if start is not None and n == prev + 1:
                prev = n
                continue
            if start is not None:
                found.append(f"{f}:{start}-{prev}")
            start = prev = n
        if start is not None:
            found.append(f"{f}:{start}-{prev}")
    return found


def command(template, cfg, pack, changed, tests, diff, out):
    arg = {"file_arg": cfg.get("file_arg") or pack.get("file_arg")}
    runner = cfg["run"].replace("{files}", tr.file_args(tests, arg)).replace("{report}", os.devnull)
    values = {"{diff}": shlex.quote(str(diff)), "{out}": shlex.quote(str(out)),
              "{files}": shlex.quote(",".join(sorted(changed))), "{ranges}": shlex.quote(",".join(ranges(changed))),
              "{tests}": tr.file_args(tests, arg), "{runner}": shlex.quote(runner)}
    for key, value in values.items():
        template = template.replace(key, value)
    return template


def report_path(template, wt, out):
    return Path(wt) / template.replace("{out}", str(out))


def segment(lines, start, end):
    if not (0 < start[0] <= len(lines)):
        return ""
    if start[0] == end[0]:
        return lines[start[0] - 1][start[1]:end[1]]
    return lines[start[0] - 1][start[1]:]


def position(loc, key):
    return loc[key]["line"], max(0, loc[key]["column"] - 1)


def cargo(data, texts):
    found = []
    for o in data["outcomes"]:
        scenario = o["scenario"]
        if not isinstance(scenario, dict):
            if o.get("summary") != "Success":
                raise Unreadable(f"cargo-mutants baseline: {o.get('summary')}")
            continue
        m, status = scenario["Mutant"], CARGO.get(o.get("summary"), "survived")
        lines = (texts.get(m["file"]) or "").splitlines()
        start, end = position(m["span"], "start"), position(m["span"], "end")
        old, new = segment(lines, start, end), m.get("replacement", "")
        kind = "return" if m.get("genre") == "FnValue" else classify(old, new)
        found.append({**mutant(m["file"], lines, start, end, old[:60], new[:60], kind), "status": status,
                      "function": (m.get("function") or {}).get("function_name", "")})
    return found


def stryker(data, texts):
    found = []
    for path, f in data["files"].items():
        lines = (texts.get(path) or "").splitlines()
        for m in f.get("mutants", []):
            status = STRYKER.get(m.get("status"), "survived")
            start, end = position(m["location"], "start"), position(m["location"], "end")
            old, new = segment(lines, start, end), m.get("replacement") or m.get("mutatorName", "")
            found.append({**mutant(path, lines, start, end, old[:60], new[:60], classify(old, new)),
                          "status": status})
    return found


def diff_pair(text):
    minus = [x[1:] for x in (text or "").splitlines() if x.startswith("-") and not x.startswith("---")]
    plus = [x[1:] for x in (text or "").splitlines() if x.startswith("+") and not x.startswith("+++")]
    return core(minus[0], plus[0]) if minus and plus else ("", "")


def mutmut(text, texts):
    found = []
    for case in ET.fromstring(text).iter("testcase"):
        failure, error, skipped = case.find("failure"), case.find("error"), case.find("skipped")
        status = "survived" if failure is not None or skipped is not None else "timeout" if error is not None else "killed"
        path, line = case.get("file") or "", int(case.get("line") or 0)
        old, new = diff_pair((failure if failure is not None else error).text if status != "killed" else "")
        lines = (texts.get(path) or "").splitlines()
        found.append({**mutant(path, lines, (line, 0), (line, 0), old[:60], new[:60], classify(old, new)),
                      "status": status})
    return found


def relative(path, wt):
    p = str(path).replace("\\", "/")
    for prefix in (str(Path(wt).resolve()) + "/", str(wt) + "/", "./"):
        p = p[len(prefix):] if p.startswith(prefix) else p
    return p


def parse(tool, path, texts, wt="."):
    try:
        text = Path(path).read_text()
        if tool == "mutmut":
            found = mutmut(text, {**texts, **{str(Path(wt) / f): t for f, t in texts.items()}})
        else:
            data = json.loads(text)
            if tool == "stryker":
                data["files"] = {relative(f, wt): v for f, v in data["files"].items()}
            found = cargo(data, texts) if tool == "cargo-mutants" else stryker(data, texts)
        for m in found:
            m["file"] = relative(m["file"], wt)
        return found
    except (OSError, ValueError, KeyError, TypeError, AttributeError, ET.ParseError) as e:
        raise Unreadable(f"{path}: {e}")
