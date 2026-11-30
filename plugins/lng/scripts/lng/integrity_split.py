import json
import re
from pathlib import Path

from . import integrity_python as py
from . import packs
from . import integrity_run as tr
from .common import load, now, save
from .integrity_static import code_part

TRACE = ".lng/trace/{unit}.json"


def trace_path(cfg, unit_id):
    return ((cfg or {}).get("trace") or TRACE).replace("{unit}", unit_id)


def interface_files(unit):
    return [i["file"] for i in unit.get("interface") or [] if isinstance(i, dict) and isinstance(i.get("file"), str)]


def signatures(unit, path):
    return [" ".join(s.split()) for i in unit.get("interface") or [] if isinstance(i, dict) and i.get("file") == path
            for s in i.get("signatures") or [] if isinstance(s, str)]


def strays(unit, info, trace):
    allowed = set(interface_files(unit)) | {trace}
    return [f for f in info["code"] if f not in allowed]


def blank(text, patterns):
    for rx in patterns:
        text = re.sub(rx, lambda m: "\n" * m.group().count("\n"), text, flags=re.M)
    return text


def pieces(lines, quotes):
    buf, nums = [], set()
    for n, line in enumerate(lines, 1):
        quote, prev = None, ""
        for c in line:
            if quote:
                quote = None if c == quote and prev != "\\" else quote
            elif c in quotes:
                quote = c
            elif c in "{};":
                yield " ".join("".join(buf).split()), nums, c
                buf, nums, prev = [], set(), c
                continue
            buf.append(c)
            nums |= set() if c.isspace() else {n}
            prev = c
        buf.append(" ")
    yield " ".join("".join(buf).split()), nums, ""


def stub_form(form):
    rx = re.escape(" ".join(form.split()))
    return re.compile(rx.replace(r"\(\)", r"\((?:\"[^\"]*\"|'[^']*')?\)") + r"\s*;?")


def prefixes(text, pack):
    for rx in pack.get("prefixes", []):
        text = re.sub(rx, "", text)
    return text.strip()


def generic_stub_hits(text, diff, sigs, pack):
    rx = {k: [re.compile(x) for x in pack.get(k, [])] for k in ("functions", "containers", "records", "declarations",
                                                                 "empty", "computed")}
    forms = [stub_form(f) for f in pack.get("stubs", [])]
    any_of = lambda key, line: any(r.search(line) for r in rx[key]) or (key == "functions" and any(s in line for s in sigs))
    added = {n for n, _ in diff["added"]}
    hits = [("stub-changes-existing", n, t.strip()) for n, t in diff["removed"]
            if code_part(t, pack.get("comment")).strip()]
    code = blank(blank(text or "", [r"(?s)/\*.*?\*/"]) if pack.get("comment") == "//" else text or "", pack.get("erase", []))
    lines = [code_part(x, pack.get("comment")) for x in code.splitlines()]
    raw = (text or "").splitlines()
    stack = [{"kind": "top"}]

    def red(nums, why="stub-has-logic"):
        n = min(nums)
        hits.append((why, n, raw[n - 1].strip() if n <= len(raw) else ""))

    for piece, nums, delim in pieces(lines, pack.get("quotes", "\"'")):
        line, frame, new = prefixes(piece, pack), stack[-1], bool(nums & added)
        if frame["kind"] in ("fn", "body"):
            if line and any(f.fullmatch(line) for f in forms) and delim != "{":
                frame["stub"] = True
            elif (line or delim == "{") and new:
                red(nums or {frame.get("line", 1)})
            if delim == "{":
                stack.append({"kind": "body", "line": min(nums or {frame.get("line", 1)})})
        elif delim == "{":
            kind = ("fn" if any_of("functions", line) else "container" if any_of("containers", line)
                    else "record" if frame["kind"] == "record" or any_of("records", line) else None)
            if kind is None and new:
                red(nums)
            stack.append({"kind": kind or "body", "line": min(nums or {1}), "new": new, "stub": False,
                          "empty": any_of("empty", line)})
        elif line and new and (any_of("computed", line) if frame["kind"] == "record" else not any_of("declarations", line)):
            red(nums)
        if delim == "}" and len(stack) > 1:
            done = stack.pop()
            if done["kind"] == "fn" and done["new"] and not done["stub"] and not done["empty"]:
                red({done["line"]})
    return hits


def stub_hits(root, base, head, unit, info, pack):
    files = [f for f in interface_files(unit) if f in info["code"] and f in info["at_head"]]
    found = []
    diffs = tr.diff_lines(root, base, head, files)
    for f in files:
        text = tr.show(root, head, f)
        if packs.parses(pack, f):
            before = tr.show(root, base, f)
            sides = {False: text.splitlines(), True: (before or "").splitlines()}
            for rule, n in py.stub_hits(text, before, pack.get("stubs", [])):
                lines = sides[rule == "stub-removes-existing"]
                found.append((rule, f, n, lines[n - 1].strip() if 0 < n <= len(lines) else ""))
        else:
            found += [(rule, f, n, t) for rule, n, t in generic_stub_hits(text, diffs[f], signatures(unit, f), pack)]
    return found


def read_trace(root, head, path):
    text = tr.show(root, head, path)
    if text is None:
        return None, "missing"
    try:
        data = json.loads(text)
    except ValueError as e:
        return None, f"not JSON: {e}"
    if not isinstance(data, dict) or not all(isinstance(k, str) and isinstance(v, list)
                                             and all(isinstance(x, str) for x in v) for k, v in data.items()):
        return None, "an object of done criterion → list of test ids"
    return {k: [tr.norm(x) for x in v] for k, v in data.items()}, None


def trace_gaps(trace, done, red_first):
    gaps = []
    done = [d for d in done if isinstance(d, str)]
    owners = {}
    for criterion in done:
        for tid in set(trace.get(criterion) or []):
            owners[tid] = owners.get(tid, 0) + 1
    for criterion in done:
        ids = trace.get(criterion) or []
        if ids and all(owners[t] > 1 for t in ids):
            gaps.append(f"{criterion}: needs a test of its own; its tests also cover other criteria")
        if not ids:
            gaps.append(f"no test for: {criterion}")
        for tid in ids:
            if tid not in red_first:
                gaps.append(f"{criterion}: {tid} is not a new test of this unit")
            elif red_first[tid] not in tr.RIGHT:
                gaps.append(f"{criterion}: {tid} does not fail on the base ({red_first[tid]})")
    gaps += [f"not a done criterion: {k}" for k in trace if k not in done]
    return gaps


def returnable(ctx, t):
    """A tests unit takes a red back from an implementation only while it is handed off at a head the
    implementation contains: otherwise its tests have moved on, and the finding is about old ones."""
    st = ((load(Path(ctx["run_dir"]) / "state.json") or {}).get("units") or {}).get(t) or {}
    return st.get("status") == "handed-off" and not tr.git(ctx["root"], "merge-base", "--is-ancestor",
                                                           st.get("head", ""), ctx["head"]).returncode


def give_back(ctx, t, reason, evidence, returned):
    """Write the red into the tests unit's verdict; `lng retry` on that unit then carries it to its worker."""
    path = Path(ctx["unit_dir"]) / f"{t}.verdict.json"
    v = load(path) or {"run": ctx["unit"]["run"], "unit": t}
    v.update(verdict="red", reason=reason, evidence=evidence,
             returned={"by": ctx["unit"]["id"], "at": now(), **returned})
    save(path, v)
