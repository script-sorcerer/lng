"""Time budget for new tests (spec 9.9): what one run says, and what two runs agree on."""
import math
from pathlib import Path

from .common import load, now, save

KEYS = ("test", "run")


def limits(cfg):
    found = (cfg or {}).get("budget")
    return found if isinstance(found, dict) and found else None


def validate(tests):
    if "budget" not in tests:
        return []
    found = tests["budget"]
    if not isinstance(found, dict) or not found or any(k not in KEYS for k in found):
        return ["tests.budget: an object with test and run, seconds for one new test and for the run of the unit's test files"]
    return [f"tests.budget.{k}: a positive number of seconds" for k, v in found.items()
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v <= 0]


def measure(lim, res, ids, report, before=None):
    """One run against the budget: the new tests over `test`, the run's seconds when over `run`, and what the
    run cannot say. `before` is what the same files took at the base: when that was over the limit already,
    only a run that adds more than the limit on top is the unit's doing."""
    found = {"test": {}, "run": None, "skipped": {}}
    if not ids or not res.get("ran"):
        return found
    if "test" in lim:
        times = res.get("times")
        if times is None:
            found["skipped"]["test"] = f"the {report} report carries no time per test"
        else:
            found["test"] = {i: times[i] for i in ids if times.get(i, 0) > lim["test"]}
            missing = [i for i in ids if i not in times]
            if missing:
                found["skipped"]["test"] = "the report has no time for " + ", ".join(missing[:8])
    took = res.get("took")
    if "run" in lim and took is not None and took > lim["run"]:
        if before is None or before <= lim["run"] or took - before > lim["run"]:
            found["run"] = took
    return found


def over(found):
    return bool(found["test"]) or found["run"] is not None


def both(first, second):
    """An overrun counts only when a fresh second run repeats it: timing is noisy on a loaded machine."""
    return {"test": {i: [t, second["test"][i]] for i, t in first["test"].items() if i in second["test"]},
            "run": [first["run"], second["run"]] if first["run"] is not None and second["run"] is not None else None,
            "skipped": first["skipped"]}


def lines(found, lim):
    rows = [f"{i}: {a:.2f} s and {b:.2f} s (budget {lim['test']} s)" for i, (a, b) in sorted(found["test"].items())]
    if found["run"]:
        rows.append("the run of the test files: {:.1f} s and {:.1f} s (budget {} s)".format(*found["run"], lim["run"]))
    return rows


def record(lim, parts):
    """The verdict's `tests.budget`: per key the limit and `pass`, `over`, `skipped` (with the reason) or `none`
    when no new passing test was there to judge. A key that could not be judged is never `pass`."""
    judged = any(p["judged"] for p in parts)
    out = {}
    for key in KEYS:
        if key not in lim:
            continue
        row = {"limit": lim[key]}
        hit = [p["found"][key] for p in parts if p["found"][key]]
        why = [p["found"]["skipped"][key] for p in parts if key in p["found"]["skipped"]]
        if hit:
            row.update(status="over", over=hit[0] if key == "run" else {i: t for h in hit for i, t in h.items()})
        elif why:
            row.update(status="skipped", reason="; ".join(sorted(set(why))))
        else:
            row["status"] = "pass" if judged else "none"
        out[key] = row
    if any(p.get("again") for p in parts):
        out["remeasured"] = True
    return out


def returned_path(unit_dir, tests_unit):
    return Path(unit_dir) / f"{tests_unit}.budget-returned.json"


def returned(unit_dir, tests_unit):
    """The one return a tests unit gets for the budget, whichever implementation sent it."""
    return load(returned_path(unit_dir, tests_unit))


def remember(unit_dir, tests_unit, by):
    save(returned_path(unit_dir, tests_unit), {"by": by, "at": now()})
