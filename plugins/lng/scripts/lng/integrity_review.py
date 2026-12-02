from pathlib import Path

from . import integrity_run as tr
from . import integrity_split as split
from . import packs
from .common import die, load, matches, now, run_dir, save

MESSAGES = {
    "en": {
        "why_tests": "lane {lane}: the tests are reviewed by a person before the implementation",
        "why_own": "lane {lane} without a tests unit: a person reviews this unit's tests",
        "why_none": "planned lane {lane} without tests: a person decides",
        "why_hard": "lane 3: hard to reverse, a person decides",
        "frozen": "the tests of {units} changed after their review: {files}",
        "deleted": "deleted", "changed": "changed",
        "frozen_scope": "do not change the tests of a tests unit; if they are wrong, stop with BLOCKED and say why; ",
        "not_review": "{unit}: verdict {verdict}, approve needs tests-review",
        "no_quote": "--quote: the person's own words of approval",
        "approved": "{unit}: tests approved at {head}: {n} test files. Next: lng merge --run {run} --unit {unit}",
        "stale": "{unit}: the tests changed since the last approval",
        "review_head": "UNIT {unit} tests at {head}, against {since}",
        "why_unreviewed": "lane {lane}: the tests of {units} were not reviewed by a person",
        "waiting": "the tests unit {units} is reopened; wait until it is handed off again",
        "no_head": "{unit}: the verdict has no head to review",
        "not_shown": "{unit}: the person has not seen these tests; run lng review --run {run} --unit {unit} first",
        "approve_hint": "After the person's explicit yes: lng approve --run {run} --unit {unit} --quote \"<their words>\"",
        "gone": "removed since the last approval: {files}",
        "sections": ["WHY", "TRACE", "RED FIRST", "EQUIVALENT"],
    },
    "ru": {
        "why_tests": "полоса {lane}: тесты проверяет человек до реализации",
        "why_own": "полоса {lane} без единицы тестов: тесты этой единицы проверяет человек",
        "why_none": "плановая полоса {lane} без тестов: решает человек",
        "why_hard": "полоса 3: трудно откатить, решает человек",
        "frozen": "тесты {units} изменены после их одобрения: {files}",
        "deleted": "удалён", "changed": "изменён",
        "frozen_scope": "не меняй тесты единицы тестов; если они неверны, остановись с BLOCKED и объясни; ",
        "not_review": "{unit}: вердикт {verdict}, approve нужен tests-review",
        "no_quote": "--quote: собственные слова человека об одобрении",
        "approved": "{unit}: тесты одобрены на {head}: файлов тестов {n}. Дальше: lng merge --run {run} --unit {unit}",
        "stale": "{unit}: тесты изменены после последнего одобрения",
        "review_head": "UNIT {unit} тесты на {head}, против {since}",
        "why_unreviewed": "полоса {lane}: тесты {units} не проверены человеком",
        "waiting": "единица тестов {units} переоткрыта; жди, пока её снова передадут",
        "no_head": "{unit}: у вердикта нет head для проверки",
        "not_shown": "{unit}: человек не видел эти тесты; сначала lng review --run {run} --unit {unit}",
        "approve_hint": "После явного «да» человека: lng approve --run {run} --unit {unit} --quote \"<его слова>\"",
        "gone": "удалены после последнего одобрения: {files}",
        "sections": ["ПОЧЕМУ", "ТРАССИРОВКА", "КРАСНЫЕ СНАЧАЛА", "ЭКВИВАЛЕНТНЫЕ"],
    },
}


def msg(lang, key, **kw):
    text = MESSAGES.get(lang, MESSAGES["en"]).get(key, MESSAGES["en"][key])
    return text.format(**kw) if isinstance(text, str) else text


def load_plan(rd):
    return load(Path(rd) / "plan.json") or {}


def effective_lane(ctx, v):
    plan = load_plan(ctx["run_dir"])
    lanes = plan.get("planned_lane") or {}
    unit = ctx["unit"]
    own = [lanes.get(unit["id"], unit.get("planned_lane", 1)), v.get("lane") or 1]
    if unit.get("kind") == "tests":
        own += [lanes.get(e["to"], 1) for e in plan.get("edges") or [] if e.get("from") == unit["id"]]
    return max(own)


def unreviewed(ctx):
    rd = Path(ctx["run_dir"])
    state = load(rd / "state.json") or {"units": {}}
    return [t for t in ctx["unit"].get("tests_from") or []
            if not matching(rd, t, (state["units"].get(t) or {}).get("head"))]


def decide(ctx, v, mode):
    unit, lane = ctx["unit"], effective_lane(ctx, v)
    missing = unreviewed(ctx) if unit.get("tests_from") and lane >= 2 and unit.get("kind") != "tests" else []
    if unit.get("kind") == "tests":
        choice = ("tests-review", "why_tests") if lane >= 2 else ("green", None)
    elif v.get("lane") == 3:
        choice = ("hold", "why_hard")
    elif lane >= 2 and mode in (None, "none"):
        choice = ("hold", "why_none")
    elif lane >= 2 and (not unit.get("tests_from") or missing):
        choice = ("tests-review", "why_unreviewed" if missing else "why_own")
    else:
        choice = ("green", None)
    if choice[1]:
        v["why"] = msg(ctx["lang"], choice[1], lane=lane, units=", ".join(missing))
    return choice[0]


def approval_path(rd, uid):
    return Path(rd) / "units" / f"{uid}.approval.json"


def approvals(rd, uid):
    """The approvals of a unit's tests; a hold's approval sits in the same record with kind "hold"."""
    return [x for x in (load(approval_path(rd, uid)) or {}).get("approvals") or [] if x.get("kind") != "hold"]


def matching(rd, uid, head):
    return next((a for a in reversed(approvals(rd, uid)) if head and a.get("head") == head), None)


def masks(adapter):
    cfg = (adapter or {}).get("tests") or {}
    pack = (packs.load_pack(cfg["static"]) or {}).get("tests") or {} if cfg.get("static") else {}
    return list(cfg.get("patterns") or []) + list(pack.get("harness") or [])


def frozen_blobs(root, head, test_masks):
    files = sorted(f for f in tr.tree_files(root, head) if matches(f, test_masks))
    return {p: b for p, b in tr.blobs(root, head, files).items() if b}


def extra_blobs(root, head, contract, trace):
    files = sorted(set(split.interface_files(contract)) | {trace})
    return {p: b for p, b in tr.blobs(root, head, files).items() if b}


def snapshot(rd, uid, v, root, adapter):
    contract = load(Path(rd) / "units" / f"{uid}.json") or {}
    trace = split.trace_path((adapter or {}).get("tests"), uid)
    return {"tests": frozen_blobs(root, v["head"], masks(adapter)), "extra": extra_blobs(root, v["head"], contract, trace),
            "done": contract.get("done")}


def same(a, b):
    return all(a.get(k) == b.get(k) for k in ("tests", "extra", "done"))


def approved(rd, uid, v, root, adapter):
    last = approvals(rd, uid)
    return bool(last) and bool(v.get("head")) and last[-1].get("head") == v["head"] and same(
        last[-1], snapshot(rd, uid, v, root, adapter))


def frozen(ctx, root, head):
    rd = Path(ctx["run_dir"])
    state = load(rd / "state.json") or {"units": {}}
    base, lang = ctx["unit"]["base"], ctx["lang"]
    froms = ctx["unit"].get("tests_from") or []
    heads = {t: (state["units"].get(t) or {}).get("head") for t in froms}
    reopened = [t for t in froms if (state["units"].get(t) or {}).get("status") not in ("handed-off", "merged")
                or not heads[t] or tr.git(root, "merge-base", "--is-ancestor", heads[t], base).returncode]
    if reopened:
        return {"reason": msg(lang, "waiting", units=", ".join(reopened)), "verdict": "waiting-tests"}
    expect = frozen_blobs(root, base, masks(ctx["adapter"]))
    owner = {}
    for t in froms:
        found = matching(rd, t, heads[t])
        contract = load(rd / "units" / f"{t}.json") or {}
        mine = set(tr.git(root, "diff", "--no-renames", "--name-only", f"{contract.get('base', heads[t])}...{heads[t]}").stdout.split())
        for p, b in ((found or {}).get("tests") or {}).items():
            if p in mine:
                expect[p], owner[p] = b, t
    now_at = tr.blobs(root, head, sorted(expect))
    bad = [p for p, b in expect.items() if now_at.get(p) != b]
    if not bad:
        return None
    units = sorted({owner.get(p, ", ".join(froms)) for p in bad})
    return {"reason": msg(lang, "frozen", units=", ".join(units), files=", ".join(bad[:8])),
            "evidence": "\n".join(f"{p}: {msg(lang, 'deleted' if not now_at.get(p) else 'changed')}" for p in bad[:40]),
            "scope": msg(lang, "frozen_scope") + (ctx.get("verdict") or {}).get("scope", "")}


def context(run, uid):
    rd = run_dir(run)
    plan = load(rd / "plan.json")
    if plan is None:
        die(f"no plan {rd / 'plan.json'}: run lng plan first")
    adapter = load(rd / "adapter.json") or {}
    v = load(rd / "units" / f"{uid}.verdict.json")
    if not v:
        die(f"{uid}: no verdict")
    lang = adapter.get("language", "en")
    if not v.get("head"):
        die(msg(lang, "no_head", unit=uid))
    return rd, plan, adapter, v, lang


def shown_path(rd, uid):
    return Path(rd) / "units" / f"{uid}.reviewed.json"


def cmd_approve(a):
    rd, plan, adapter, v, lang = context(a.run, a.unit)
    if v.get("verdict") != "tests-review":
        die(msg(lang, "not_review", unit=a.unit, verdict=v.get("verdict")))
    if not (a.quote or "").strip():
        die(msg(lang, "no_quote"))
    snap = snapshot(rd, a.unit, v, plan["integration_worktree"], adapter)
    shown = load(shown_path(rd, a.unit)) or {}
    if shown.get("head") != v["head"] or not same(shown, snap):
        die(msg(lang, "not_shown", unit=a.unit, run=a.run))
    record = load(approval_path(rd, a.unit)) or {"run": a.run, "unit": a.unit, "approvals": []}
    record["approvals"].append({"quote": a.quote.strip(), "at": now(), "head": v["head"], **snap})
    save(approval_path(rd, a.unit), record)
    print(msg(lang, "approved", unit=a.unit, head=v["head"][:12], n=len([f for f in v.get("files") or [] if matches(f, masks(adapter))]), run=a.run))
    return 0


def marks(rd, uid):
    found = load(Path(rd) / "units" / f"{uid}.equivalent.json") or []
    found = found.get("marks") or [] if isinstance(found, dict) else found
    return [m for m in found if isinstance(m, dict)]


def cmd_review(a):
    rd, plan, adapter, v, lang = context(a.run, a.unit)
    root = plan["integration_worktree"]
    last = approvals(rd, a.unit)
    since = last[-1]["head"] if last else v.get("base")
    snap = snapshot(rd, a.unit, v, root, adapter)
    before = set((last[-1].get("tests") or {}) | (last[-1].get("extra") or {})) if last else set()
    files = sorted(set(snap["tests"]) | set(snap["extra"]) | before)
    if last and not same(last[-1], snap):
        print(msg(lang, "stale", unit=a.unit))
    gone = sorted(before - set(snap["tests"]) - set(snap["extra"]))
    if gone:
        print(msg(lang, "gone", files=", ".join(gone)))
    print(msg(lang, "review_head", unit=a.unit, head=v["head"][:12], since=(since or "-")[:12]))
    if files and since:
        print(tr.git(root, "diff", "--no-color", f"{since}..{v['head']}", "--", *files).stdout.rstrip() or "-")
    why, trace_h, red_h, eq_h = msg(lang, "sections")
    tests = v.get("tests") or {}
    from . import advice
    held = advice.withheld(adapter, rd / "units", v)
    print(f"{why}\n- {advice.verdict_line(adapter, rd / 'units', a.run, a.unit, v) if held else v.get('why') or v.get('reason', '')}")
    print(trace_h)
    for criterion, ids in (tests.get("trace") or {}).items():
        print(f"- {criterion}: {', '.join(ids)}")
    print(red_h)
    for tid, outcome in sorted((tests.get("red_first") or {}).items()):
        print(f"- {tid}: {outcome}")
    shown = marks(rd, a.unit)
    if shown:
        print(eq_h)
        for m in shown:
            print(f"- {m.get('id', '?')}: {m.get('reason', '')}")
    save(shown_path(rd, a.unit), {"head": v["head"], "at": now(), **snap})
    print(msg(lang, "approve_hint", unit=a.unit, run=a.run))
    return 0


def register(sub):
    s = sub.add_parser("approve", help="record the person's approval of a unit's tests")
    s.add_argument("--run", required=True)
    s.add_argument("--unit", required=True)
    s.add_argument("--quote", required=True)
    s.set_defaults(func=cmd_approve)
    s = sub.add_parser("review", help="show a unit's tests for the person's review")
    s.add_argument("--run", required=True)
    s.add_argument("--unit", required=True)
    s.set_defaults(func=cmd_review)
