import hashlib
import json
import re
from pathlib import Path

from . import adapter as adapters
from . import integrity_blind as blind
from . import integrity_budget as bud
from . import integrity_python as py
from . import integrity_review as review
from . import integrity_run as tr
from . import integrity_split as split
from . import integrity_static as st
from . import packs, services
from .common import load, matches, save

REPORTS = tr.REPORTS
STRICT = ("required", "mutation")
EMPTY = {"results": {}, "complete": True, "rc": 0, "text": "", "ran": False}

MESSAGES = {
    "en": {
        "tests_scope": "fix the tests inside the scope; never delete, skip or weaken a test to get green; ",
        "static": "static test rules failed: {rules}",
        "renamed": "; a renamed test counts as deleted: keep its name (its body may change with the behaviour) and "
                   "add the new case as a new test that fails at the base",
        "static_catalog": "the practice catalog that holds the static test rules is invalid; the orchestrator re-runs lng plan",
        "scratch": "could not build the throwaway worktree at the base",
        "bootstrap": "the throwaway worktree at the base could not be prepared",
        "incomplete": "could not read every test result ({where}, report {report}); fix the test command or its output",
        "load": "test modules fail to load at the head: {ids}",
        "no_tests_found": "no tests were found in {files}",
        "deleted": "tests that existed at the base are gone: {ids}",
        "p2p": "tests that passed at the base no longer pass: {ids}",
        "no_new": "tests {mode}: no new test; write at least one that fails before the change",
        "not_red": "new tests do not fail at the base, so they do not depend on the change (they pass or are "
                   "skipped there): {ids}. A done criterion that guards against a regression passes at the base by design: check "
                   "it inside a test that first asserts the new behaviour",
        "not_red_split": "new tests do not fail on the stubs for the right reason (an assertion or the stub's "
                         "not-implemented, not an import, collection or compile error): {ids}",
        "new_fail": "new tests do not pass at the head: {ids}",
        "base_load": "test modules do not load in the throwaway worktree at the base: {ids}; the adapter's "
                     "bootstrap must prepare a fresh worktree",
        "upstream_missing": "the tests unit {unit} has no handed-off head",
        "upstream_fail": "the tests from {units} do not pass: {ids}",
        "blind": "the test author read the implementation: {n} tool calls on blind paths",
        "blind_scope": "this transcript cannot be repaired: stop with `BLOCKED read blind paths`, the orchestrator "
                       "starts a new test author; ",
        "no_transcript": "the unit has blind paths but its transcript cannot be read: {path}",
        "strays": "a tests unit changes only test files, its interface stubs and {trace}: {files}",
        "stubs": "interface stubs must only raise not-implemented: {rules}",
        "trace_bad": "the trace file {path} is {why}",
        "trace_missing": "missing; this unit must write it",
        "trace_gaps": "the trace from done criteria to tests has gaps",
        "budget": "new tests are over the time budget, measured twice: {what}",
        "budget_run": "the run of the test files",
        "budget_scope": "make the tests fast: no sleeps or real waiting, no network, small fixtures built in memory, "
                        "no state shared between tests; if the scenario cannot be fast it is not a unit test: stop "
                        "with BLOCKED and say it belongs in a check marked final; ",
        "budget_returned": "the tests from {units} are over the time budget, measured twice: {what}; they went "
                           "back: lng retry --run {run} --unit {first}",
        "budget_tests_reason": "the implementation unit {unit} measured these tests over the time budget against "
                               "the real code, twice; make them fast, or stop with BLOCKED if the scenario cannot be",
        "budget_hold": "the tests of {units} are still over the time budget after their one return ({what}): the "
                       "implementation is the slow part, or the scenario cannot be fast; a person decides",
    },
    "ru": {
        "tests_scope": "исправь тесты внутри границ; никогда не удаляй, не пропускай и не ослабляй тест ради зелёного; ",
        "static": "статические правила тестов не прошли: {rules}",
        "renamed": "; переименованный тест считается удалённым: сохрани его имя (тело может меняться вместе с "
                   "поведением) и добавь новый случай новым тестом, который падает на базе",
        "static_catalog": "каталог practice со статическими правилами тестов повреждён; оркестратор повторяет lng plan",
        "scratch": "не удалось создать временный worktree на базе",
        "bootstrap": "не удалось подготовить временный worktree на базе",
        "incomplete": "не удалось прочитать все результаты тестов ({where}, отчёт {report}); исправь команду тестов или её вывод",
        "load": "тестовые модули не загружаются на head: {ids}",
        "no_tests_found": "в {files} не найдено ни одного теста",
        "deleted": "тесты, которые были на базе, пропали: {ids}",
        "p2p": "тесты, которые проходили на базе, больше не проходят: {ids}",
        "no_new": "тесты {mode}: нет нового теста; нужен хотя бы один, который падает до изменения",
        "not_red": "новые тесты не падают на базе, то есть не зависят от изменения (там они проходят или "
                   "пропускаются): {ids}. Критерий-страховка от регрессии на базе проходит по замыслу: проверь его внутри "
                   "теста, который сначала утверждает новое поведение",
        "not_red_split": "новые тесты не падают на заглушках по правильной причине (assertion или not-implemented "
                         "заглушки, а не ошибка импорта, сбора или компиляции): {ids}",
        "new_fail": "новые тесты не проходят на head: {ids}",
        "base_load": "тестовые модули не загружаются во временном worktree на базе: {ids}; bootstrap адаптера "
                     "должен готовить свежий worktree",
        "upstream_missing": "у единицы тестов {unit} нет переданного head",
        "upstream_fail": "тесты из {units} не проходят: {ids}",
        "blind": "автор тестов читал реализацию: {n} вызовов инструментов по скрытым путям",
        "blind_scope": "этот транскрипт не исправить: остановись с `BLOCKED read blind paths`, оркестратор "
                       "запустит нового автора тестов; ",
        "no_transcript": "у единицы есть скрытые пути, но её транскрипт не читается: {path}",
        "strays": "единица тестов меняет только тесты, заглушки интерфейса и {trace}: {files}",
        "stubs": "заглушки интерфейса должны только бросать not-implemented: {rules}",
        "trace_bad": "файл трассировки {path}: {why}",
        "trace_missing": "его нет; эта единица должна его написать",
        "trace_gaps": "в трассировке от критериев done к тестам есть пропуски",
        "budget": "новые тесты не укладываются в бюджет времени, измерено дважды: {what}",
        "budget_run": "прогон тестовых файлов",
        "budget_scope": "сделай тесты быстрыми: без sleep и реального ожидания, без сети, маленькие фикстуры в "
                        "памяти, без общего состояния между тестами; если сценарий не может быть быстрым, это не "
                        "модульный тест: остановись с BLOCKED и скажи, что ему место в проверке с пометкой final; ",
        "budget_returned": "тесты из {units} не укладываются в бюджет времени, измерено дважды: {what}; они "
                           "вернулись: lng retry --run {run} --unit {first}",
        "budget_tests_reason": "единица реализации {unit} дважды измерила эти тесты на настоящем коде: они не "
                               "укладываются в бюджет времени; сделай их быстрыми или остановись с BLOCKED, если "
                               "сценарий не может быть быстрым",
        "budget_hold": "тесты {units} всё ещё не укладываются в бюджет времени после своего единственного возврата ({what}): "
                       "медленная часть в реализации, или сценарий не может быть быстрым; решает человек",
    },
}


def msg(lang, key, **kw):
    table = MESSAGES.get(lang) or MESSAGES["en"]
    return (table.get(key) or MESSAGES["en"][key]).format(**kw)


def short(ids, limit=8):
    ids = list(ids)
    return ", ".join(ids[:limit]) + (f" (+{len(ids) - limit})" if len(ids) > limit else "")


def problem(ctx, key, evidence="", **kw):
    v = ctx.get("verdict") or {}
    return {"reason": msg(ctx["lang"], key, **kw), "evidence": evidence,
            "scope": msg(ctx["lang"], "tests_scope") + v.get("scope", "")}


def config(adapter):
    cfg = (adapter or {}).get("tests")
    return cfg if isinstance(cfg, dict) and cfg.get("run") else None


def pack_of(cfg):
    pack = packs.load_pack(cfg["static"]) if cfg.get("static") else None
    tests = dict((pack or {}).get("tests") or {})
    tests["stubs"] = list(tests.get("stubs", [])) + list(cfg.get("stubs", []))
    tests["test_patterns"] = cfg["patterns"]
    if cfg.get("runnable"):
        tests["runnable"] = cfg["runnable"]
    return tests


def survey(ctx, cfg, pack):
    root, base, head = ctx["root"], ctx["unit"]["base"], ctx["head"]
    at_base, at_head = tr.tree_files(root, base), tr.tree_files(root, head)
    tests = [f for f in ctx["files"] if matches(f, cfg["patterns"])]
    runnable = pack.get("runnable")

    def pick(files):
        return [f for f in files if not runnable or matches(f, runnable)]

    return {"root": root, "base": base, "head": head, "at_base": at_base, "at_head": at_head, "tests": tests,
            "old": pick([f for f in tests if f in at_base]), "new": pick([f for f in tests if f in at_head]),
            "gone": [f for f in tests if f not in at_head], "code": [f for f in ctx["files"] if f not in tests]}


def under_test(ctx, pack, info):
    unit = ctx["unit"]
    files = [i["file"] for i in unit.get("interface", [])] if unit.get("kind") == "tests" else info["code"]
    files = [f for f in files if f in info["at_head"]]
    if not packs.parses(pack):
        return {f: [] for f in files}
    return {f: py.top_symbols(tr.show(info["root"], info["head"], f)) for f in files}


def static_rules(ctx, cfg, pack, info):
    full = ctx["unit"]["tests"] in STRICT
    entries, errors = st.catalog(ctx.get("run_dir"), ctx.get("adapter"))
    if errors:
        return problem(ctx, "static_catalog", "\n".join(errors)[:3000])
    found = st.hits(info["root"], info["base"], info["head"], info["tests"], ctx["files"],
                    {"base": info["at_base"], "head": info["at_head"]}, under_test(ctx, pack, info), pack, full,
                    entries)
    if found:
        p = problem(ctx, "static", evidence(found), rules=", ".join(sorted({x[0] for x in found})))
        if any(x[0] == "deleted-test" for x in found):
            p["reason"] += msg(ctx["lang"], "renamed")
        return p
    return None


def outcomes(ids, results):
    return "\n".join(f"{i}: {results.get(i, 'missing')}" for i in ids)


class Unready(Exception):
    pass


def in_scratch(ctx, commit, groups, cfg, pack):
    if not any(groups):
        return [EMPTY for _ in groups]
    with tr.scratch(ctx["root"], commit, with_git=bool(cfg.get("git"))) as wt:
        boot = services.bootstrap({**ctx, "root": str(wt), "cwd": str(wt)})
        if boot:
            raise Unready(boot)
        return [tr.run(wt, files, cfg, pack) for files in groups]


def runnable(files, pack):
    return [f for f in files if not pack.get("runnable") or matches(f, pack["runnable"])]


def upstream(ctx, cfg, pack, info):
    unit = ctx["unit"]
    if not unit.get("tests_from"):
        return {}, []
    state = load(Path(ctx["run_dir"]) / "state.json") or {"units": {}}
    found, expected = {}, []
    for t in unit["tests_from"]:
        head = (state["units"].get(t) or {}).get("head")
        contract = load(Path(ctx["unit_dir"]) / f"{t}.json") or {}
        if not head or not contract.get("base"):
            raise Unready(msg(ctx["lang"], "upstream_missing", unit=t))
        names = tr.git(info["root"], "diff", "--no-renames", "--name-only", f"{contract['base']}...{head}").stdout.split("\n")
        found[t] = runnable([f for f in names if f and matches(f, cfg["patterns"]) and f in info["at_head"]], pack)
        expected += ((load(Path(ctx["unit_dir"]) / f"{t}.verdict.json") or {}).get("tests") or {}).get("new", [])
    return found, expected


def suite_files(ctx, cfg, pack, info, skip):
    unit = ctx["unit"]
    if unit.get("kind") == "tests":
        return []
    if cfg.get("compare_suite") is False:
        return []
    tests = [f for f in sorted(info["at_head"]) if matches(f, cfg["patterns"]) and f not in skip]
    return runnable(tests, pack)


def base_suite_path(ctx, cfg, base, files):
    """Where the suite run at the base is kept for this run. Every unit cut from the same base, and every retry,
    compares against the same run, so it runs once."""
    if not files or not ctx.get("run_dir"):
        return None
    key = json.dumps({"base": base, "files": files, "tests": cfg, "bootstrap": ctx["adapter"].get("bootstrap")},
                     sort_keys=True)
    return Path(ctx["run_dir"]) / "suite-base" / f"{hashlib.sha256(key.encode()).hexdigest()[:24]}.json"


def unclean(res):
    return res["ran"] and (not res["complete"] or any(o != "pass" for o in res["results"].values()))


def runs(ctx, cfg, pack, info):
    unit = ctx["unit"]
    split = unit.get("kind") == "tests"
    fresh = unit["tests"] in STRICT and not split and not unit.get("tests_from")
    try:
        up, expected = upstream(ctx, cfg, pack, info)
        up_files = sorted({f for fs in up.values() for f in fs})
        suite = suite_files(ctx, cfg, pack, info, set(info["new"]) | set(up_files))
        head, above, whole = in_scratch(ctx, info["head"], [info["new"], up_files, suite], cfg, pack)
        before = [f for f in suite if f in info["at_base"]]
        kept = base_suite_path(ctx, cfg, info["base"], before)
        whole_base = load(kept) if kept else None
        base, fresh_base = in_scratch(ctx, info["base"], [info["old"], [] if whole_base else before], cfg, pack)
        if not whole_base:
            whole_base = fresh_base
            if kept and fresh_base["ran"] and not unclean(fresh_base):
                save(kept, fresh_base)
        cross = None
        if fresh:
            present = [f for f in info["tests"] if f in info["at_head"]]
            graft = tr.graft(info["root"], info["base"], info["head"], present, info["gone"])
            cross = in_scratch(ctx, graft, [info["new"]], cfg, pack)[0]
    except Unready as e:
        return problem(ctx, "bootstrap", str(e))
    except RuntimeError as e:
        return problem(ctx, "scratch", str(e))
    table = {"base": base, "head": head, "tests at the base": cross, "upstream tests": above,
            "suite at the head": whole, "suite at the base": whole_base}
    for where, res in table.items():
        if res and res["ran"] and not res["complete"]:
            if where == "tests at the base" and tr.marked(res["text"], pack.get("load_errors")):
                continue  # the new tests do not build against the old code: that is red first in a compiled language
            return problem(ctx, "incomplete", tr.output_tail(res), where=where, report=cfg.get("report", "junit"))
    return (base_loads(ctx, base) or upstream_check(ctx, above, expected, up)
            or judge(ctx, info, base, cross, head, split, fresh) or suite_check(ctx, whole, whole_base)
            or budget(ctx, cfg, pack, info, head, base, above, expected, up))


def base_loads(ctx, base):
    broken = tr.loads(base["results"])
    return problem(ctx, "base_load", tr.output_tail(base), ids=short(broken)) if broken else None


def upstream_check(ctx, above, expected, up):
    if not up:
        return None
    results = above["results"]
    bad = sorted(i for i, o in results.items() if o != "pass") + sorted(i for i in expected if i not in results)
    if bad or not tr.real(results):
        return problem(ctx, "upstream_fail", outcomes(bad, results) + "\n" + tr.output_tail(above),
                       units=", ".join(up), ids=short(bad) or "-")
    return None


def suite_check(ctx, whole, whole_base):
    now = whole["results"]
    worse = sorted(i for i, o in tr.real(whole_base["results"]).items() if o == "pass" and now.get(i) != "pass")
    if worse:
        return problem(ctx, "p2p", outcomes(worse, now) + "\n" + tr.output_tail(whole), ids=short(worse))
    return None


def judge(ctx, info, base, cross, head, split, fresh):
    old, now = tr.real(base["results"]), tr.real(head["results"])
    broken = tr.loads(head["results"])
    if broken:
        return problem(ctx, "load", tr.output_tail(head), ids=short(broken))
    gone = sorted(set(old) - set(now))
    if gone:
        return problem(ctx, "deleted", "\n".join(gone[:40]), ids=short(gone))
    if info["new"] and head["ran"] and not now:
        return problem(ctx, "no_tests_found", tr.output_tail(head), files=short(info["new"]))
    worse = sorted(i for i, o in old.items() if o == "pass" and now.get(i) != "pass")
    if worse:
        return problem(ctx, "p2p", outcomes(worse, now) + "\n" + tr.output_tail(head), ids=short(worse))
    new = sorted(set(now) - set(old))
    first = (cross or EMPTY)["results"] if fresh else now
    ctx["verdict"]["tests"] = {"mode": ctx["unit"]["tests"], "files": info["tests"], "new": new,
                               "red_first": {i: first.get(i, "missing") for i in new}}
    if (split or fresh) and not new:
        return problem(ctx, "no_new", mode=ctx["unit"]["tests"])
    if split:
        bad = [i for i in new if now[i] not in tr.RIGHT]
        if bad:
            return problem(ctx, "not_red_split", outcomes(bad, now), ids=short(bad))
    if fresh:
        bad = [i for i in new if first.get(i, "missing") not in tr.RIGHT + tr.MISSING_AT_BASE]
        if bad:
            return problem(ctx, "not_red", outcomes(bad, first) + "\n" + tr.output_tail(cross), ids=short(bad))
        bad = [i for i in new if now[i] != "pass"]
        if bad:
            return problem(ctx, "new_fail", outcomes(bad, now) + "\n" + tr.output_tail(head), ids=short(bad))
    return None


def timed(ctx, cfg, pack, commit, files, where=None):
    """A fresh run of files at a commit, for the time budget. `where` names the run whose results must be
    readable; a run that is only timed (the base) need not be."""
    try:
        res = in_scratch(ctx, commit, [files], cfg, pack)[0]
    except Unready as e:
        return None, problem(ctx, "bootstrap", str(e))
    except RuntimeError as e:
        return None, problem(ctx, "scratch", str(e))
    if where and not res["complete"]:
        return None, problem(ctx, "incomplete", tr.output_tail(res), where=where, report=cfg.get("report", "junit"))
    return res, None


def budget_parts(ctx, cfg, info, head, base, above, up):
    """Who is judged, on which run. The unit's own new tests on its head run, with the base run of the same
    files as `before`. The new tests of each tests unit that is handed off, on the upstream run: a merged
    tests unit was judged by the implementation that merged with it, and its tests are not new here."""
    unit_dir = Path(ctx["unit_dir"])
    state = (load(Path(ctx["run_dir"]) / "state.json") or {}).get("units") or {}

    def passed(ids, res):
        return [i for i in ids if res["results"].get(i) == "pass"]

    own = passed(["*"] if cfg.get("report", "junit") == "exit" else ctx["verdict"]["tests"]["new"], head)
    parts = [{"owner": None, "res": head, "files": info["new"], "ids": own,
              "before": base.get("took") if base["ran"] else None}]
    for t in sorted(up):
        if (state.get(t) or {}).get("status") == "handed-off":
            new = ((load(unit_dir / f"{t}.verdict.json") or {}).get("tests") or {}).get("new") or []
            parts.append({"owner": t, "res": above, "files": up[t], "ids": passed(new, above), "before": None})
    return parts


def before_of(ctx, cfg, pack, info, part):
    """What a tests unit's files took before it touched them: a run, at its base, of those that existed there."""
    base = (load(Path(ctx["unit_dir"]) / f"{part['owner']}.json") or {}).get("base")
    old = sorted(set(part["files"]) & tr.tree_files(info["root"], base)) if base else []
    if not old:
        return None, None
    res, failed = timed(ctx, cfg, pack, base, old)
    return (res or {}).get("took"), failed


def budget(ctx, cfg, pack, info, head, base, above, expected, up):
    """Spec 9.9. New tests are judged where they pass. A tests unit is not judged: its tests fail on stubs."""
    lim = bud.limits(cfg)
    if not lim or ctx["unit"].get("kind") == "tests":
        return None
    report = cfg.get("report", "junit")
    parts = budget_parts(ctx, cfg, info, head, base, above, up)
    for part in parts:
        part["judged"] = bool(part["ids"]) and part["res"]["ran"]
        part["found"] = bud.measure(lim, part["res"], part["ids"], report, part["before"])
        if not bud.over(part["found"]):
            continue
        # the second run takes this part's files alone: the upstream run holds every tests unit's files
        second, failed = timed(ctx, cfg, pack, info["head"], part["files"], "the second run for the time budget")
        if not failed and part["owner"] and part["found"]["run"] is not None:
            part["before"], failed = before_of(ctx, cfg, pack, info, part)
        if failed:
            return failed
        part["again"] = True
        part["found"] = bud.both(part["found"], bud.measure(lim, second, part["ids"], report, part["before"]))
    ctx["verdict"]["tests"]["budget"] = bud.record(lim, parts)
    own = parts[0]["found"]
    if bud.over(own):
        found = problem(ctx, "budget", "\n".join(bud.lines(own, lim)), what=budget_what(ctx, own))
        found["scope"] = msg(ctx["lang"], "budget_scope") + (ctx.get("verdict") or {}).get("scope", "")
        return found
    owed = {p["owner"]: p["found"] for p in parts[1:] if bud.over(p["found"])}
    return budget_back(ctx, lim, owed) if owed else None


def budget_what(ctx, found):
    return short(sorted(found["test"])) if found["test"] else msg(ctx["lang"], "budget_run")


def budget_back(ctx, lim, owed):
    """The implementation cannot edit a tests unit's tests: the overrun goes back to that unit, as ids and seconds
    only, once. A slow implementation looks the same as a slow test, so a tests unit that has been through its
    gate again since its return and is still over is a person's question, not another return."""
    unit, lang, unit_dir = ctx["unit"], ctx["lang"], Path(ctx["unit_dir"])

    def waiting(t):
        back = (load(unit_dir / f"{t}.verdict.json") or {}).get("returned") or {}
        return "budget" in back

    def text(units):
        rows = [row for t in units for row in bud.lines(owed[t], lim)]
        what = "; ".join(budget_what(ctx, owed[t]) for t in units)
        return what, "\n".join(rows)

    # `frozen` runs before this and ends in waiting-tests unless every tests unit is handed off at a head the
    # implementation's base contains, so a tests unit that is owed here is always one that can take a return
    first = sorted(t for t in owed if split.returnable(ctx, t) and (waiting(t) or not bud.returned(unit_dir, t)))
    if not first:
        what, _ = text(sorted(owed))
        ctx["tests_hold"] = msg(lang, "budget_hold", units=", ".join(sorted(owed)), what=what)
        return None
    for t in first:
        split.give_back(ctx, t, msg(lang, "budget_tests_reason", unit=unit["id"]),
                        "\n".join(bud.lines(owed[t], lim)), {"budget": {k: owed[t][k] for k in bud.KEYS}})
        bud.remember(unit_dir, t, unit["id"])
    what, shown = text(first)
    found = problem(ctx, "budget_returned", shown, units=", ".join(first), what=what, run=unit["run"], first=first[0])
    found["verdict"] = "waiting-tests"
    return found


def evidence(found, limit=40):
    seen, lines = set(), []
    for rule, f, n, text in found:
        if (rule, f, n) not in seen:
            seen.add((rule, f, n))
            lines.append(f"{rule}: {f}:{n}: {text}"[:300])
    return "\n".join(lines[:limit])


def blind_audit(ctx, cfg, pack, info):
    masks = ctx["unit"].get("blind")
    if not masks:
        return None
    own = str(Path(ctx["unit_dir"]) / f"{ctx['unit']['id']}.json")
    hits = blind.audit(ctx.get("transcript"), info["root"], info["at_head"] | info["at_base"], masks, own)
    if hits is None:
        return problem(ctx, "no_transcript", path=str(ctx.get("transcript")))
    if hits:
        found = problem(ctx, "blind", "\n".join(hits[:40]), n=len(hits))
        found["scope"] = msg(ctx["lang"], "blind_scope") + (ctx.get("verdict") or {}).get("scope", "")
        return found
    return None


def author_scope(ctx, cfg, pack, info):
    trace = split.trace_path(cfg, ctx["unit"]["id"])
    stray = split.strays(ctx["unit"], info, trace)
    return problem(ctx, "strays", "\n".join(stray), trace=trace, files=short(stray)) if stray else None


def stubs(ctx, cfg, pack, info):
    found = split.stub_hits(info["root"], info["base"], info["head"], ctx["unit"], info, pack)
    return problem(ctx, "stubs", evidence(found), rules=", ".join(sorted({x[0] for x in found}))) if found else None


def trace_format(ctx, cfg, pack, info):
    path = split.trace_path(cfg, ctx["unit"]["id"])
    data, why = split.read_trace(info["root"], info["head"], path) if path in ctx["files"] else (
        None, msg(ctx["lang"], "trace_missing"))
    info["trace"] = data
    return problem(ctx, "trace_bad", path=path, why=why) if why else None


def trace_check(ctx, cfg, pack, info):
    red_first = (ctx["verdict"].get("tests") or {}).get("red_first", {})
    ctx["verdict"]["tests"]["trace"] = info["trace"]
    gaps = split.trace_gaps(info["trace"], ctx["unit"]["done"], red_first)
    known = "new tests: " + (", ".join(sorted(red_first)) or "-")
    return problem(ctx, "trace_gaps", "\n".join(gaps[:40] + [known])) if gaps else None


def steps(ctx):
    if ctx["unit"].get("kind") == "tests":
        return [blind_audit, author_scope, stubs, trace_format, static_rules, runs, trace_check]
    return ([frozen] if ctx["unit"].get("tests_from") else []) + [static_rules, runs]


def frozen(ctx, cfg, pack, info):
    return review.frozen(ctx, info["root"], info["head"])


def before_checks(ctx):
    cfg = config(ctx["adapter"])
    if cfg is None:
        return None
    pack = pack_of(cfg)
    info = survey(ctx, cfg, pack)
    for step in steps(ctx):
        found = step(ctx, cfg, pack, info)
        if found:
            return found
    return None


def after_checks(ctx, results):
    cfg = config(ctx["adapter"])
    unit = ctx["unit"]
    if cfg is None or unit["tests"] != "mutation" or unit.get("kind") == "tests":
        return None
    from . import mutation
    pack = pack_of(cfg)
    info = survey(ctx, cfg, pack)
    try:
        up, _ = upstream(ctx, cfg, pack, info)
    except Unready as e:
        return problem(ctx, "bootstrap", str(e))
    return mutation.check(ctx, cfg, pack, info, sorted(set(info["new"]) | {f for fs in up.values() for f in fs}))


def decide(ctx, v):
    return review.decide(ctx, v, ctx["unit"].get("tests"))


def strings(value):
    return isinstance(value, list) and all(isinstance(v, str) and v for v in value)


def rule_packs():
    return [n for n in packs.names() if (packs.load_pack(n) or {}).get("tests")]


def validate_tests(tests):
    errors = []
    run = tests.get("run") or ""
    report = tests.get("report", "junit")
    if report not in REPORTS:
        errors.append(f"tests.report: one of {', '.join(REPORTS)}")
    if report == "junit" and "{report}" not in run:
        errors.append("tests.run: report junit needs {report} in the command")
    if report == "unittest" and not re.search(r"(^|\s)(-v|--verbose)(\s|$)", run):
        errors.append("tests.run: report unittest needs -v, so every test is named")
    if "static" in tests and tests["static"] not in rule_packs():
        errors.append(f"tests.static: a pack with test rules ({', '.join(rule_packs())})")
    if "timeout" in tests and (not isinstance(tests["timeout"], int) or tests["timeout"] <= 0):
        errors.append("tests.timeout: a positive number of seconds")
    if "heavy" in tests and not isinstance(tests["heavy"], bool):
        errors.append("tests.heavy: true or false")
    if "env" in tests and not (isinstance(tests["env"], dict) and all(isinstance(v, str) for v in tests["env"].values())):
        errors.append("tests.env: an object of strings")
    if "runnable" in tests and not strings(tests["runnable"]):
        errors.append("tests.runnable: a list of masks for the test files the runner accepts")
    if "file_arg" in tests and not (isinstance(tests["file_arg"], str) and re.search(r"\{(path|stem)\}", tests["file_arg"])):
        errors.append("tests.file_arg: a template with {path} or {stem}")
    if "trace" in tests and not (isinstance(tests["trace"], str) and "{unit}" in tests["trace"]):
        errors.append("tests.trace: a path with {unit}")
    for flag in ("git", "compare_suite"):
        if flag in tests and not isinstance(tests[flag], bool):
            errors.append(f"tests.{flag}: true or false")
    if "author_model" in tests and not isinstance(tests["author_model"], str):
        errors.append("tests.author_model: a model name")
    from .mutation import validate
    return errors + bud.validate(tests) + validate(tests)


def validate_unit(unit, adapter):
    errors = []
    cfg = config(adapter) or {}
    mode, kind = unit.get("tests"), unit.get("kind", "impl")
    done = unit.get("done")
    if not isinstance(done, list) or not all(isinstance(d, str) and d.strip() for d in done) or len(set(done)) != len(done):
        errors.append("done must be a list of distinct non-empty strings")
    if kind == "tests" and mode not in STRICT:
        errors.append("a tests unit needs tests required or mutation")
    if kind == "tests" and cfg and unit.get("id"):
        trace = split.trace_path(cfg, unit["id"])
        scope = unit.get("scope") or []
        if not matches(trace, scope):
            errors.append(f"a tests unit writes its trace file {trace}: add it to scope")
        for f in split.interface_files(unit) if isinstance(unit.get("interface"), list) else []:
            if not matches(f, scope):
                errors.append(f"interface file {f} must be in scope: the tests unit writes its stub")
    if mode in STRICT and cfg:
        if cfg.get("report", "junit") == "exit":
            errors.append(f"tests {mode} needs a report that names each test (junit, unittest, libtest); "
                          "exit cannot tell a failure from an import error")
        if not cfg.get("static"):
            errors.append(f"tests {mode} needs tests.static: the pack whose static test rules apply")
    return errors


def register(sub):
    review.register(sub)


def approved(run_dir, unit_id, v):
    plan, adapter = load(Path(run_dir) / "plan.json") or {}, load(Path(run_dir) / "adapter.json") or {}
    root = plan.get("integration_worktree")
    return bool(root) and review.approved(run_dir, unit_id, v, root, adapter)
