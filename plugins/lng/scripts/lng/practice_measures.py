"""Measures with a ratchet (spec 13.8): a number at the base against the same number at the head.

Adapter measures (`measures: {name: {cmd, parse, better, tolerance, when, timeout?, runner?}}`) run their
command at the base, in a throwaway worktree (the value is cached per base commit and measure definition), and at
the head (the worker's worktree in the gate, the integration worktree in `lng final`). `parse` is a regex with a
`value` group; the first match is the value, a float. A head worse than the base by more than `tolerance` is red.
A command that fails, times out or prints no value is `skipped`, never a pass, and red when `practice.require`
lists `measures`.

Built-in measures need no tool and no scan of their own: the practice step leaves `ctx["practice_counts"]`
(per `warn` entry the finding count at the base and the head, and the suppressions), and they are always on in
the gate with tolerance 0, better lower.

`check(ctx)` is the gate step (measures with `when: gate`, right after `practice_gate.check`); `final(...)` is
the `lng final` step (`when: final`); `propose()` and `calibrate(...)` serve `lng setup`.
"""
import hashlib
import json
import math
import re
import shutil
import tempfile
from pathlib import Path

from . import common, practice, runners
from . import integrity_run as irun
from .common import load, save

SCHEMA = 1
DEFAULT_TIMEOUT = 600
SUPPRESSIONS = "suppressions"
WARN = "warn:"
PCT = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*%\s*$")
RESERVED = (SUPPRESSIONS,)

# External measures setup proposes when the tool is on PATH (spec 13.8). Not run against the real tools here:
# the commands and the parse regexes follow their documented console output.
TOOLS = {
    # lizard's summary row: Total nloc, Avg.NLOC, AvgCCN, Avg.token, Fun Cnt, Warning cnt, ... The value is the
    # warning count: functions over lizard's thresholds (cyclomatic complexity 15 and the rest). `-i -1` keeps
    # the exit code 0 whatever the count.
    "complexity": ("lizard", {"cmd": "lizard -i -1 -x './.git/*' -x './.hg/*' -x './.svn/*' -x './node_modules/*' -x './__pycache__/*' -x './.venv/*' -x './venv/*' -x './.tox/*' -x './.mypy_cache/*' -x './.pytest_cache/*' -x './.ruff_cache/*' -x './target/*' -x './dist/*' -x './build/*' -x './vendor/*' .",
                              "parse": r"Total nloc[^\n]*\n-+\n\s*(?:\S+\s+){5}(?P<value>\d+)",
                              "better": "lower", "tolerance": 0, "when": "final", "timeout": 1800}),
    # jscpd's console table: the first percentage of the Total row is the share of duplicated lines.
    "duplication": ("jscpd", {"cmd": "jscpd --gitignore --reporters console .",
                              "parse": r"Total:[^\n]*?(?P<value>\d+(?:\.\d+)?)\s*%",
                              "better": "lower", "tolerance": 0.1, "when": "final", "timeout": 1800}),
}

MESSAGES = {
    "en": {
        "worse": "measure {name}: {base} → {head} (better: {better}, tolerance {tolerance})",
        "skipped": "measure {name} could not be measured, and practice.require lists measures: {reason}",
        "more": " (+{n} more)",
        "lower": "lower", "higher": "higher",
    },
    "ru": {
        "worse": "measure {name}: {base} → {head} (лучше: {better}, допуск {tolerance})",
        "skipped": "measure {name} не удалось измерить, а practice.require требует measures: {reason}",
        "more": " (ещё {n})",
        "lower": "меньше", "higher": "больше",
    },
}


def msg(lang, key, **kw):
    table = MESSAGES.get(lang) or MESSAGES["en"]
    return (table.get(key) or MESSAGES["en"][key]).format(**kw)


def fmt(value):
    return "-" if value is None else f"{value:g}"


def tolerance_text(tol):
    return str(tol).strip() if isinstance(tol, str) else fmt(tol)


def allowance(tol, base):
    """How far the head may be worse. A number is absolute; "5%" is 5 percent of |base|, so at base 0 it is 0."""
    if isinstance(tol, str):
        m = PCT.match(tol)
        return abs(base) * float(m.group(1)) / 100
    return float(tol or 0)


def worse(m, base, head):
    room = allowance(m.get("tolerance", 0), base)
    if m.get("better", "lower") == "higher":
        return head < base - room
    return head > base + room


def compare(name, m, base, head, lang="en"):
    """A row {base, head, status: pass|worse, ...} for two values."""
    row = {"base": base, "head": head, "status": "pass"}
    if worse(m, base, head):
        row["status"] = "worse"
        row["reason"] = msg(lang, "worse", name=name, base=fmt(base), head=fmt(head),
                            better=msg(lang, m.get("better", "lower")),
                            tolerance=tolerance_text(m.get("tolerance", 0)))
    return row


def parse_value(pattern, text):
    """(value, None) or (None, reason): the `value` group of the first match, as a float."""
    found = re.search(pattern, text or "", re.M)
    if not found:
        return None, "no value in the output"
    try:
        value = float(found.group("value"))
    except (TypeError, ValueError):
        value = None
    if value is None or not math.isfinite(value):
        return None, f"the value {found.group('value')!r} is not a number"
    return value, None


def last_line(text):
    lines = [x for x in (text or "").strip().splitlines() if x.strip()]
    return lines[-1].strip()[:200] if lines else ""


def as_check(name, m):
    return {"name": f"measure-{name}", "cmd": m["cmd"], "timeout": m.get("timeout", DEFAULT_TIMEOUT),
            "runner": m.get("runner", "local")}


def run(ctx, name, m):
    """(value, None, text) or (None, reason, text) for one run of a measure at ctx["root"] / ctx["head"]."""
    check = as_check(name, m)
    try:
        res = runners.run_one(ctx, check)
    except runners.Busy:
        return None, "the heavy lock was busy", ""
    text = res.get("text") or ""
    if res.get("status") == "pending":
        return None, f"pending: {res.get('note') or 'the runner waits'}", text
    rc = res.get("rc")
    if rc == "timeout":
        return None, f"timed out after {check['timeout']} s", text
    if rc != 0 or res.get("status") != "pass":
        why = "command not found" if rc == 127 else f"exit {rc}"
        line = last_line(text)
        return None, f"{why}: {line}" if line else why, text
    value, why = parse_value(m["parse"], text)
    return value, why, text


def digest(m):
    key = json.dumps({"schema": SCHEMA, "cmd": m["cmd"], "parse": m["parse"], "runner": m.get("runner", "local"),
                      "timeout": m.get("timeout", DEFAULT_TIMEOUT)}, sort_keys=True)
    return hashlib.sha256(key.encode()).hexdigest()[:20]


def cache_path(base, m):
    return common.HOME / "practice" / "measures" / f"{base}-{digest(m)}.json"


def selected(adapter, when):
    return {n: m for n, m in sorted(((adapter or {}).get("measures") or {}).items())
            if isinstance(m, dict) and m.get("when", "gate") == when}


def required(adapter):
    return "measures" in practice.required(adapter)


def measure_pair(ctx, base, measures, lang, local_only=False):
    """{name: row} for the adapter measures: base first (cached, or one throwaway worktree for all misses),
    then the head at ctx["root"] for the measures with a base value."""
    rows, at_base, misses = {}, {}, []
    for name, m in measures.items():
        if local_only and m.get("runner", "local") != "local":
            rows[name] = {"base": None, "head": None, "status": "skipped",
                          "reason": f"runner {m['runner']} is not run here (lng final runs local measures only)"}
            continue
        hit = load(cache_path(base, m)) if cache_path(base, m).exists() else None
        if isinstance(hit, dict) and isinstance(hit.get("value"), (int, float)):
            at_base[name] = (hit["value"], "hit")
        else:
            misses.append(name)
    if misses:
        try:
            with irun.scratch(ctx["root"], base, with_git=True) as wt:
                bctx = dict(ctx, root=str(wt), head=base)
                for name in misses:
                    value, why, _ = run(bctx, name, measures[name])
                    if value is None:
                        rows[name] = {"base": None, "head": None, "status": "skipped", "reason": f"at the base: {why}"}
                        continue
                    save(cache_path(base, measures[name]), {"base": base, "measure": measures[name], "value": value})
                    at_base[name] = (value, "miss")
        except RuntimeError as e:
            for name in misses:
                rows.setdefault(name, {"base": None, "head": None, "status": "skipped",
                                       "reason": f"no worktree at the base {base[:12]}: {last_line(str(e))}"})
    for name, (value, hit) in at_base.items():
        head, why, _ = run(ctx, name, measures[name])
        if head is None:
            rows[name] = {"base": value, "head": None, "status": "skipped", "reason": f"at the head: {why}"}
        else:
            rows[name] = compare(name, measures[name], value, head, lang)
        rows[name]["base_cache"] = hit
    return dict(sorted(rows.items()))


def builtin_rows(counts, lang):
    """The always-on measures from the practice step's counts: one per warn entry, and the suppressions."""
    if not counts:
        return {}
    rule = {"better": "lower", "tolerance": 0}
    rows = {}
    for uid, c in sorted((counts.get("warn") or {}).items()):
        rows[WARN + uid] = dict(compare(WARN + uid, rule, c["base"], c["head"], lang), builtin=True)
    s = counts.get("suppressions")
    if s:
        rows[SUPPRESSIONS] = dict(compare(SUPPRESSIONS, rule, s["base"], s["head"], lang), builtin=True)
    return rows


def problem_of(rows, adapter, lang):
    """None, or a red problem: every worse row, and every skipped row when measures are required."""
    bad = [(n, r["reason"]) for n, r in rows.items() if r["status"] == "worse"]
    if required(adapter):
        bad += [(n, msg(lang, "skipped", name=n, reason=r["reason"])) for n, r in rows.items()
                if r["status"] == "skipped"]
    if not bad:
        return None
    bad.sort()
    more = msg(lang, "more", n=len(bad) - 1) if len(bad) > 1 else ""
    return {"reason": bad[0][1] + more, "evidence": "\n".join(table(rows))}


def table(rows):
    """Lines of a table: name, base, head, verdict (and the reason of a skipped row)."""
    width = max([len("name")] + [len(n) for n in rows])
    lines = [f"{'name':<{width}}  {'base':>10}  {'head':>10}  verdict"]
    for name, r in rows.items():
        note = f"  ({r['reason']})" if r["status"] == "skipped" else ""
        lines.append(f"{name:<{width}}  {fmt(r['base']):>10}  {fmt(r['head']):>10}  {r['status']}{note}")
    return lines


def check(ctx):
    """The gate step: None or a red problem; leaves `measures` in ctx["verdict"] when there is any."""
    lang, adapter = ctx["lang"], ctx["adapter"]
    rows = builtin_rows(ctx.get("practice_counts"), lang)
    measures = selected(adapter, "gate")
    if measures:
        rows.update(measure_pair(ctx, ctx["unit"]["base"], measures, lang))
    if not rows:
        return None
    ctx["verdict"]["measures"] = rows
    held = rows.get(SUPPRESSIONS)
    if held and held["status"] == "worse":
        # a reasoned new suppression is a decision for the person, not a defect: the gate turns green into hold
        ctx["practice_hold"] = held["reason"]
    return problem_of({n: r for n, r in rows.items() if n != SUPPRESSIONS}, adapter, lang)


def final(root, base, head, adapter, run_dir, run):
    """(rows, problem) for the `when: final` measures of `lng final`: the run's start against the integration
    head. Local runners only, as the integration checks; the worktree is reset and cleaned after the head runs."""
    measures = selected(adapter, "final")
    if not measures:
        return {}, None
    lang = (adapter or {}).get("language", "en")
    ctx = {"root": str(root), "head": head, "adapter": adapter, "run_dir": run_dir,
           "unit": {"run": run, "id": "final"}}
    try:
        rows = measure_pair(ctx, base, measures, lang, local_only=True)
    finally:
        common.git(root, "reset", "-q", "--hard", "HEAD")
        common.git(root, "clean", "-fdq")
    return rows, problem_of(rows, adapter, lang)


# Setup

def propose(which=shutil.which):
    """The external measures whose tool is on PATH, all `when: final`."""
    return {name: dict(m) for name, (tool, m) in TOOLS.items() if which(tool)}


def calibrate(root, measures, skip=()):
    """{name: {kind, reason?, value?}}: every measure twice on a clean HEAD in a throwaway worktree, as the checks.
    Different values or outcomes between the runs are `flaky`; a failing, missing or valueless measure is excluded."""
    results = {}
    if not measures:
        return results
    tmp = Path(tempfile.mkdtemp(prefix="lng-calibrate-m-"))
    try:
        with irun.scratch(root, "HEAD", with_git=True) as wt:
            ctx = {"root": str(wt), "head": "HEAD", "adapter": {}, "run_dir": tmp, "unit": {"run": "setup", "id": "setup"}}
            for name, m in measures.items():
                if name in skip:
                    results[name] = {"kind": "skipped", "reason": "skipped by request"}
                    continue
                if m.get("runner", "local") != "local":
                    results[name] = {"kind": "kept", "reason": f"not run here: runner {m['runner']}"}
                    continue
                (v1, why1, _), (v2, why2, _) = run(ctx, name, m), run(ctx, name, m)
                results[name] = judge(m, (v1, why1), (v2, why2))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return results


def judge(m, first, second):
    (v1, why1), (v2, why2) = first, second
    if any(w and w.startswith("command not found") for w in (why1, why2)):
        word = m["cmd"].split()[0]
        return {"kind": "requires", "reason": f"command not found: {word}", "requires": word}
    if (v1 is None) != (v2 is None) or (v1 is not None and v1 != v2):
        return {"kind": "flaky", "reason": f"flaky: {fmt(v1) if v1 is not None else why1} then "
                                           f"{fmt(v2) if v2 is not None else why2} on the same clean HEAD"}
    if v1 is None:
        return {"kind": "fails", "reason": f"no value on a clean HEAD: {why1}"}
    return {"kind": "ok", "value": v1}


def finalize(final, results):
    """Move excluded measures from final["measures"] to final["excluded_measures"]."""
    excluded = {}
    for name, res in results.items():
        if res["kind"] not in ("ok", "kept"):
            excluded[name] = dict(res, cmd=final["measures"].pop(name).get("cmd", ""))
    if "measures" in final and not final["measures"]:
        del final["measures"]
    if excluded:
        final["excluded_measures"] = excluded
    return final


def report(results):
    lines = []
    for name, res in results.items():
        if res["kind"] == "ok":
            lines.append(f"measure {name}: ok (value {fmt(res['value'])})")
        elif res["kind"] == "kept":
            lines.append(f"measure {name}: kept, {res['reason']}")
        else:
            lines.append(f"measure {name}: excluded ({res['kind']}): {res['reason']}")
    return lines
