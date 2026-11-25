import tempfile
import time
from collections import Counter
from contextlib import contextmanager
from pathlib import Path

from . import integrity_run as tr
from . import mutation_gen as gen
from . import mutation_tools as tools
from . import runners, services
from .common import die, load, matches, now, run_dir, save, tail

THRESHOLD = 0.8
KILLED = ("killed", "timeout")
KINDS = ("boundary", "comparison", "equality", "logic", "arithmetic", "boolean", "constant", "return", "call", "other")

MESSAGES = {
    "en": {
        "boundary": "a boundary comparison changed",
        "comparison": "a comparison operator changed",
        "equality": "an equality check was inverted",
        "logic": "a logical and/or was swapped",
        "arithmetic": "an arithmetic operator was swapped",
        "boolean": "a boolean constant was flipped",
        "constant": "a numeric constant changed",
        "return": "the return value was replaced",
        "call": "a call was removed",
        "other": "the code was changed",
        "line": "`{old}` to `{new}` at {file}:{line} survived ({what}) [{id}]: {text}",
        "symbol_line": "{symbol}: {what}, and no test noticed",
        "weak": "mutation score {score} is below the threshold {threshold}: {n} of {total} mutants on changed "
                "lines survived",
        "weak_scope": "add or sharpen tests so that each surviving mutant fails one; do not bend the code around a "
                      "mutant; if a mutant cannot change behaviour, stop with BLOCKED and name its id and why; ",
        "returned": "the tests from {units} are too weak: {n} of {total} mutants survived (score {score}, threshold "
                    "{threshold}); they went back by symbol: lng retry --run {run} --unit {first}",
        "gap": "{n} surviving mutants lie outside every interface symbol of {units}: the interface in the plan is "
               "incomplete; extend it and re-plan, or mark the mutants equivalent",
        "tests_reason": "the implementation unit {unit} found weak tests: {n} mutants on the interface survived",
        "baseline": "the tests do not pass cleanly on the unmutated head in the throwaway worktree",
        "bootstrap": "the throwaway worktree for mutations could not be prepared",
        "scratch": "could not build the throwaway worktree for mutations",
        "unviable": "none of the {n} mutants on changed lines could run: the mutation tool cannot judge this change",
        "no_binding": "tests.mutation.tool {tool} has no cmd and outcomes binding in the adapter or the pack",
        "tool_output": "the mutation tool {tool} gave no readable result",
        "tool_timeout": "the mutation tool {tool} timed out",
    },
    "ru": {
        "boundary": "изменено граничное сравнение",
        "comparison": "изменён оператор сравнения",
        "equality": "проверка равенства обращена",
        "logic": "логические и/или переставлены",
        "arithmetic": "арифметический оператор заменён",
        "boolean": "логическая константа инвертирована",
        "constant": "изменена числовая константа",
        "return": "возвращаемое значение подменено",
        "call": "вызов удалён",
        "other": "код изменён",
        "line": "`{old}` на `{new}` в {file}:{line} выжил ({what}) [{id}]: {text}",
        "symbol_line": "{symbol}: {what}, и ни один тест этого не заметил",
        "weak": "оценка мутаций {score} ниже порога {threshold}: выжили {n} из {total} мутантов на изменённых строках",
        "weak_scope": "добавь или уточни тесты, чтобы каждый выживший мутант ронял хотя бы один; не подгоняй код "
                      "под мутанта; если мутант не меняет поведения, остановись с BLOCKED и назови его id и причину; ",
        "returned": "тесты из {units} слабые: выжили {n} из {total} мутантов (оценка {score}, порог {threshold}); "
                    "они возвращены по символам: lng retry --run {run} --unit {first}",
        "gap": "{n} выживших мутантов лежат вне всех символов интерфейса {units}: интерфейс в плане неполон; "
               "расширь его и перепланируй или отметь мутантов эквивалентными",
        "tests_reason": "единица реализации {unit} нашла слабые тесты: выжили {n} мутантов на интерфейсе",
        "baseline": "тесты не проходят чисто на немутированном head во временном worktree",
        "bootstrap": "не удалось подготовить временный worktree для мутаций",
        "scratch": "не удалось создать временный worktree для мутаций",
        "unviable": "ни один из {n} мутантов на изменённых строках не запустился: инструмент мутаций не может "
                    "оценить это изменение",
        "no_binding": "у tests.mutation.tool {tool} нет привязки cmd и outcomes ни в адаптере, ни в паке",
        "tool_output": "инструмент мутаций {tool} не дал читаемого результата",
        "tool_timeout": "инструмент мутаций {tool} не уложился во время",
    },
}


def msg(lang, key, **kw):
    table = MESSAGES.get(lang) or MESSAGES["en"]
    return (table.get(key) or MESSAGES["en"][key]).format(**kw)


class Stop(Exception):
    def __init__(self, key, evidence="", **kw):
        super().__init__(key)
        self.key, self.evidence, self.kw = key, evidence, kw


def settings(cfg, pack):
    own = dict(cfg.get("mutation") or {})
    base = dict(pack.get("mutation") or {})
    if own.get("tool") and own["tool"] != base.get("tool"):
        base = {}
    found = {**base, **own}
    found.setdefault("tool", "builtin")
    found.setdefault("threshold", THRESHOLD)
    return found


def validate(tests):
    m = tests.get("mutation")
    if not isinstance(m, dict):
        return []
    errors = []
    if "tool" in m and m["tool"] not in tools.TOOLS:
        errors.append(f"tests.mutation.tool: one of {', '.join(tools.TOOLS)}")
    for key in ("cmd", "outcomes"):
        if key in m and not (isinstance(m[key], str) and m[key].strip()):
            errors.append(f"tests.mutation.{key}: a non-empty string")
    if "timeout" in m and (not isinstance(m["timeout"], int) or m["timeout"] <= 0):
        errors.append("tests.mutation.timeout: a positive number of seconds")
    return errors


def problem(ctx, key, evidence="", scope=None, **kw):
    v = ctx.get("verdict") or {}
    return {"reason": msg(ctx["lang"], key, **kw), "evidence": evidence, "scope": (scope or "") + v.get("scope", "")}


def changed_lines(info, pack):
    code = [f for f in info["code"] if f in info["at_head"] and matches(f, pack.get("sources") or ["**"])
            and not matches(f, pack.get("harness"))]
    diffs = tr.diff_lines(info["root"], info["base"], info["head"], code)
    return {f: {n for n, _ in d["added"]} for f, d in diffs.items() if d["added"]}


@contextmanager
def scratch(ctx, commit):
    try:
        with tr.scratch(ctx["root"], commit) as wt:
            boot = services.bootstrap({**ctx, "root": str(wt), "cwd": str(wt)})
            if boot:
                raise Stop("bootstrap", boot)
            yield wt
    except RuntimeError as e:
        raise Stop("scratch", str(e))


def baseline(wt, cfg, pack, tests):
    started = time.monotonic()
    res = tr.run(wt, tests, cfg, pack)
    secs = time.monotonic() - started
    passing = sorted(k for k, v in res["results"].items() if v == "pass")
    if not res["complete"] or not passing or len(passing) != len(res["results"]):
        raise Stop("baseline", tr.output_tail(res))
    return passing, min(cfg.get("timeout", 900), max(30, int(secs * 10) + 10))


def outcome(res, passing, pack, checked):
    if res["rc"] == "timeout":
        return "timeout"
    results = res["results"]
    if not checked and (tr.loads(results) or not tr.real(results) or tr.marked(res["text"], pack.get("load_errors"))):
        return "unviable"
    if any(results.get(t) in ("fail", "error", "stub") for t in passing) or tr.loads(results):
        return "killed"
    return "survived" if tr.real(results) else "unviable"


def trial(wt, cfg, pack, tests, m, text, passing, limit):
    path = Path(wt) / m["file"]
    original = path.read_bytes()
    path.write_bytes(gen.apply(text, m).encode())
    try:
        res = tr.run(wt, tests, {**cfg, "timeout": limit}, pack)
    finally:
        path.write_bytes(original)
    return outcome(res, passing, pack, pack.get("ast") == "python" and m["file"].endswith(".py"))


def builtin(ctx, cfg, pack, changed, texts, tests):
    mutants = [m for f in sorted(changed) for m in gen.builtin(f, texts[f], changed[f], pack)]
    if not mutants or not tests:
        return [dict(m, status="survived") for m in mutants]
    with scratch(ctx, ctx["head"]) as wt:
        passing, limit = baseline(wt, cfg, pack, tests)
        for m in mutants:
            m["status"] = trial(wt, cfg, pack, tests, m, texts[m["file"]], passing, limit)
    return mutants


def touches(m, lines):
    return any(n in lines for n in range(m["start"][0], max(m["start"][0], m["end"][0]) + 1))


def external(ctx, cfg, pack, s, changed, texts, tests):
    if not s.get("cmd") or not s.get("outcomes"):
        raise Stop("no_binding", tool=s["tool"])
    root, base = ctx["root"], ctx["unit"]["base"]
    with scratch(ctx, ctx["head"]) as wt, tempfile.TemporaryDirectory(prefix="lng-mut-") as out:
        diff = Path(out) / "changes.diff"
        diff.write_text(tr.git(root, "diff", "--no-renames", base, ctx["head"], "--", *sorted(changed)).stdout)
        cmd = tools.command(s["cmd"], cfg, pack, changed, tests, diff, out)
        res = runners.run_local({"root": str(wt)}, {"cmd": cmd, "timeout": s.get("timeout", 3600),
                                                    "heavy": bool(cfg.get("heavy")),
                                                    "env": {**tr.ENV, **(cfg.get("env") or {})}})
        if res["rc"] == "timeout":
            raise Stop("tool_timeout", tail(res["text"]), tool=s["tool"])
        try:
            found = tools.parse(s["tool"], tools.report_path(s["outcomes"], wt, out), texts)
        except tools.Unreadable as e:
            raise Stop("tool_output", f"$ {cmd}\n{e}\n{tail(res['text'])}", tool=s["tool"])
    return [m for m in found if m["file"] in changed and touches(m, changed[m["file"]])]


def number(mutants):
    seen = Counter()
    for m in mutants:
        base = gen.ident(m)
        seen[base] += 1
        m["id"] = base if seen[base] == 1 else f"{base}-{seen[base]}"
    return mutants


def reused(ctx, key):
    old = (load(Path(ctx["unit_dir"]) / f"{ctx['unit']['id']}.verdict.json") or {}).get("mutation") or {}
    if all(old.get(k) == v for k, v in key.items()) and isinstance(old.get("mutants"), list):
        return [dict(m) for m in old["mutants"]]
    return None


def marks_path(unit_dir, uid):
    return Path(unit_dir) / f"{uid}.equivalent.json"


def describe(m, lang):
    return msg(lang, "line", old=m["old"], new=m["new"], file=m["file"], line=m["line"],
               what=msg(lang, m["kind"] if m["kind"] in KINDS else "other"), id=m["id"], text=m["text"])


def interfaces(ctx):
    found = []
    for t in ctx["unit"].get("tests_from") or []:
        contract = load(Path(ctx["unit_dir"]) / f"{t}.json") or {}
        for i in contract.get("interface") or []:
            if isinstance(i, dict) and isinstance(i.get("file"), str):
                found.append((t, i["file"], gen.names(i.get("signatures"))))
    return found


def owner(m, texts, ifaces, pack):
    for t, f, wanted in ifaces:
        if f == m["file"]:
            sym = gen.symbol(m, texts.get(f), wanted, pack)
            if sym:
                return t, sym
    return None


def hand_back(ctx, owned):
    unit, lang = ctx["unit"], ctx["lang"]
    by_unit = {}
    for m in owned:
        by_unit.setdefault(m["owner"], []).append((m["symbol"], m["kind"] if m["kind"] in KINDS else "other"))
    state = (load(Path(ctx["run_dir"]) / "state.json") or {}).get("units") or {}
    for t, items in by_unit.items():
        st = state.get(t) or {}
        if st.get("status") != "handed-off" or tr.git(ctx["root"], "merge-base", "--is-ancestor", st.get("head", ""),
                                                      ctx["head"]).returncode:
            continue
        path = Path(ctx["unit_dir"]) / f"{t}.verdict.json"
        v = load(path) or {"run": unit["run"], "unit": t}
        lines = [msg(lang, "symbol_line", symbol=s, what=msg(lang, k)) + (f" ({n})" if n > 1 else "")
                 for (s, k), n in sorted(Counter(items).items())]
        v.update(verdict="red", reason=msg(lang, "tests_reason", unit=unit["id"], n=len(items)),
                 evidence="\n".join(lines), returned={"by": unit["id"], "at": now(),
                                                      "survivors": [{"symbol": s, "kind": k} for s, k in items]})
        save(path, v)
    return sorted(by_unit)


def record(ctx, s, key, mutants, marks, score):
    counts = Counter(m["status"] for m in mutants)
    keep = ("id", "file", "line", "lead", "start", "end", "old", "new", "kind", "text", "status", "function",
            "owner", "symbol")
    ctx["verdict"]["mutation"] = {
        **key, "threshold": s["threshold"], "score": score, "at": now(),
        "counts": {k: counts.get(k, 0) for k in ("killed", "timeout", "survived", "unviable")},
        "equivalent": [dict(marks[m["id"]], what=describe(m, "en")) for m in mutants if m["id"] in marks],
        "mutants": [{k: m[k] for k in keep if k in m} for m in mutants]}


def route(ctx, s, mutants, survivors, total, score, texts, pack):
    lang, unit = ctx["lang"], ctx["unit"]
    shown = {"score": f"{score:.2f}", "threshold": f"{s['threshold']:.2f}", "n": len(survivors), "total": total}
    full = "\n".join(describe(m, lang) for m in survivors[:60])
    if not unit.get("tests_from"):
        return problem(ctx, "weak", full, scope=msg(lang, "weak_scope"), **shown)
    ifaces = interfaces(ctx)
    for m in survivors:
        found = owner(m, texts, ifaces, pack)
        if found:
            m["owner"], m["symbol"] = found
    owned = [m for m in survivors if m.get("owner")]
    outside = [m for m in survivors if not m.get("owner")]
    returned = hand_back(ctx, owned) if owned else []
    if outside:
        found = problem(ctx, "gap", "\n".join(describe(m, lang) for m in (outside + owned)[:60]),
                        n=len(outside), units=", ".join(unit["tests_from"]))
        found["verdict"] = "interface-gap"
        return found
    found = problem(ctx, "returned", full, units=", ".join(returned), run=unit["run"], first=returned[0], **shown)
    found["verdict"] = "waiting-tests"
    return found


def check(ctx, cfg, pack, info, tests):
    s = settings(cfg, pack)
    changed = changed_lines(info, pack)
    texts = {f: tr.show(info["root"], info["head"], f) or "" for f in changed}
    key = {"head": info["head"], "tool": s["tool"], "run_cmd": cfg["run"], "tests": sorted(tests),
           "files": sorted(changed)}
    try:
        mutants = reused(ctx, key)
        if mutants is None:
            mutants = number(builtin(ctx, cfg, pack, changed, texts, tests) if s["tool"] == "builtin"
                             else external(ctx, cfg, pack, s, changed, texts, tests))
    except Stop as e:
        return problem(ctx, e.key, e.evidence, **e.kw)
    marks = {m["id"]: m for m in load(marks_path(ctx["unit_dir"], ctx["unit"]["id"])) or []}
    counted = [m for m in mutants if m["status"] != "unviable" and m["id"] not in marks]
    killed = [m for m in counted if m["status"] in KILLED]
    survivors = [m for m in counted if m["status"] == "survived"]
    score = len(killed) / len(counted) if counted else 1.0
    found = None
    if mutants and all(m["status"] == "unviable" for m in mutants):
        found = problem(ctx, "unviable", "\n".join(describe(m, ctx["lang"]) for m in mutants[:20]), n=len(mutants))
    elif score + 1e-9 < s["threshold"]:
        found = route(ctx, s, mutants, survivors, len(counted), score, texts, pack)
    record(ctx, s, key, mutants, marks, round(score, 4))
    return found


def listing(unit_id, record_, marks):
    lines = [f"{unit_id}: mutation score {record_.get('score')} (threshold {record_.get('threshold')}), "
             f"tool {record_.get('tool')}"] if record_ else [f"{unit_id}: no mutation result in the last verdict"]
    for m in record_.get("mutants", []) if record_ else []:
        if m.get("status") == "survived":
            mark = marks.get(m["id"])
            lines.append(("  equivalent " if mark else "  survived   ") + describe(m, "en")
                         + (f" -- {mark['reason']}" if mark else ""))
    lines += [f"  mark {i}: {m['reason']} ({m['at']})" for i, m in marks.items()
              if not any(x["id"] == i for x in (record_ or {}).get("mutants", []))]
    return "\n".join(lines)


def cmd_equivalent(a):
    unit_dir = run_dir(a.run) / "units"
    if not (unit_dir / f"{a.unit}.json").exists():
        die(f"no unit {a.unit} in run {a.run}")
    found = (load(unit_dir / f"{a.unit}.verdict.json") or {}).get("mutation") or {}
    path = marks_path(unit_dir, a.unit)
    marks = {m["id"]: m for m in load(path) or []}
    if not a.mutant:
        print(listing(a.unit, found, marks))
        return 0
    if a.remove:
        marks.pop(a.mutant, None)
        save(path, list(marks.values()))
        print(f"{a.unit}: {a.mutant} is no longer marked equivalent. Next: lng recheck --run {a.run} --unit {a.unit}")
        return 0
    reason = " ".join((a.reason or "").split())
    if not reason:
        die("--reason: say why this mutant cannot change behaviour")
    known = {m["id"]: m for m in found.get("mutants", []) if m.get("status") == "survived"}
    if a.mutant not in known:
        die(f"{a.mutant}: not a surviving mutant in the last verdict of {a.unit}; "
            f"list them with lng equivalent --run {a.run} --unit {a.unit}")
    marks[a.mutant] = {"id": a.mutant, "reason": reason, "at": now(), "what": describe(known[a.mutant], "en")}
    save(path, list(marks.values()))
    print(f"{a.unit}: {a.mutant} marked equivalent. Next: lng recheck --run {a.run} --unit {a.unit}")
    return 0


def register(sub):
    p = sub.add_parser("equivalent", help="list surviving mutants of a unit, or mark one as not changing behaviour")
    p.add_argument("--run", required=True)
    p.add_argument("--unit", required=True)
    p.add_argument("--mutant")
    p.add_argument("--reason")
    p.add_argument("--remove", action="store_true")
    p.set_defaults(func=cmd_equivalent)
