import hashlib
import json
import shlex
import shutil
import time
from pathlib import Path

from . import adapter as adapters
from . import advice
from . import gate, integrity, practice, runners, services
from . import integrity_review as review
from . import practice_measures
from . import process_ledger
from .common import (ID_RE, MAX_ATTEMPTS, RUNNING, changed_files, die, git, load, matches, msg, now, out, overlap,
                     run_dir, save)

KINDS = ("impl", "tests")
MODELS = ("opus", "sonnet")
LESSONS = "docs/agents/lng-lessons.md"
PRACTICE_CAP = 24
AFTER_LINES = 40


def validate(plan, adapter=None, merged=()):
    errors = []
    units = plan.get("units") or []
    ids = [u.get("id") for u in units]
    if not ID_RE.match(plan.get("run") or ""):
        errors.append("run: an id of a-z, 0-9 and dashes")
    if not plan.get("integration_worktree"):
        errors.append("integration_worktree: path to the integration worktree")
    if not units:
        errors.append("units: empty")
    if len(set(ids)) != len(ids):
        errors.append("units: repeated ids")
    for u in units:
        uid = u.get("id")
        if not ID_RE.match(uid or ""):
            errors.append(f"{uid}: bad id")
        if not u.get("title"):
            errors.append(f"{uid}: no title")
        if not u.get("scope") or not all(isinstance(s, str) and s for s in u["scope"]):
            errors.append(f"{uid}: scope must be a non-empty list of masks")
        if not u.get("done"):
            errors.append(f"{uid}: done must list the criteria")
        if u.get("risk", "regular") not in ("regular", "risky"):
            errors.append(f"{uid}: risk is regular or risky")
        if u.get("model", "opus") not in MODELS:
            errors.append(f"{uid}: model is opus or sonnet")
        if u.get("tests") not in adapters.MODES:
            errors.append(f"{uid}: tests must be set explicitly: none, required or mutation")
        elif u["tests"] != "none" and adapter is not None and not adapter.get("tests"):
            errors.append(f"{uid}: tests {u['tests']} needs a tests section in the adapter")
        if u.get("kind", "impl") not in KINDS:
            errors.append(f"{uid}: kind is impl or tests")
        if u.get("kind") == "tests":
            iface = u.get("interface")
            if not isinstance(iface, list) or not iface or not all(
                    isinstance(i, dict) and isinstance(i.get("file"), str) and isinstance(i.get("signatures"), list)
                    and i["signatures"] for i in iface):
                errors.append(f"{uid}: a tests unit lists interface: [{{file, signatures}}]")
        if "blind" in u and not (isinstance(u["blind"], list) and all(isinstance(b, str) and b for b in u["blind"])):
            errors.append(f"{uid}: blind is a list of masks")
        errors += [f"{uid}: {e}" for e in integrity.validate_unit(u, adapter)]
    edges = plan.get("edges") or []
    for e in edges:
        if e.get("from") not in ids or e.get("to") not in ids or e.get("from") == e.get("to"):
            errors.append(f"edge {e.get('from')}->{e.get('to')}: unknown or the same unit")
        if not (e.get("carries") or "").strip():
            errors.append(f"edge {e.get('from')}->{e.get('to')}: carries is empty; name what crosses or drop the edge")
    kinds = {u.get("id"): u.get("kind", "impl") for u in units}
    for u in units:
        if u.get("kind") == "tests" and not any(e.get("from") == u["id"] and kinds.get(e.get("to")) == "impl"
                                                for e in edges):
            errors.append(f"{u['id']}: a tests unit needs an edge to the implementation unit that receives its tests")
    if errors:
        return errors
    reach = reachability(ids, edges)
    errors += [f"cycle through {i}" for i in ids if i in reach[i]]
    if errors:
        return errors
    by_id = {u["id"]: u for u in units}
    for n, a in enumerate(ids):
        for b in ids[n + 1:]:
            if b in reach[a] or a in reach[b] or a in merged or b in merged:
                continue
            shared = [(p, q) for p in by_id[a]["scope"] for q in by_id[b]["scope"] if overlap(p, q)]
            if shared:
                errors.append(f"{a} and {b} run in parallel but may edit the same files ({shared[0][0]} / {shared[0][1]}): "
                              "split the scopes or add an edge with carries")
    return errors


def reachability(ids, edges):
    after = {i: set() for i in ids}
    for e in edges:
        after[e["from"]].add(e["to"])

    def down(i, seen):
        for j in after[i]:
            if j not in seen:
                seen.add(j)
                down(j, seen)
        return seen

    return {i: down(i, set()) for i in ids}


def exclusive_hits(adapter, unit):
    masks = (adapter.get("lanes") or {}).get("exclusive", [])
    return sorted({m for m in masks for s in unit["scope"] if overlap(s, m)})


def serialized_pairs(plan):
    ids = [u["id"] for u in plan["units"]]
    reach = reachability(ids, plan.get("edges") or [])
    hits = plan.get("exclusive", {})
    pairs = []
    for n, a in enumerate(ids):
        for b in ids[n + 1:]:
            if b in reach[a] or a in reach[b]:
                continue
            common_masks = sorted(set(hits.get(a, [])) & set(hits.get(b, [])))
            if common_masks:
                pairs.append((a, b, common_masks))
    return pairs


def plan_and_state(run, unit=None):
    rd = run_dir(run)
    plan = load(rd / "plan.json")
    if plan is None:
        die(f"no plan {rd / 'plan.json'}: run lng plan first")
    state = load(rd / "state.json")
    if unit is not None and unit not in state["units"]:
        die(f"no unit {unit} in run {run}")
    return rd, plan, state


def unit_of(plan, uid):
    return next(u for u in plan["units"] if u["id"] == uid)


def cmd_plan(a):
    plan = load(a.file)
    if plan is None:
        die(f"no file {a.file}")
    integ = Path(plan.get("integration_worktree") or ".").resolve()
    adapter_path = Path(a.adapter or plan.get("adapter") or integ / adapters.DEFAULT_PATH)
    adapter = adapters.load_adapter(adapter_path)
    old = load(run_dir(plan["run"]) / "state.json") if ID_RE.match(plan.get("run") or "") else None
    merged = {i for i, st in ((old or {}).get("units") or {}).items() if st.get("status") == "merged"}
    errors = validate(plan, adapter, merged)
    if errors:
        print("\n".join(errors))
        return 1
    rd = run_dir(plan["run"])
    if plan.get("advisor") is False:
        adapter = {**adapter, "advisor": False}
    if out(integ, "rev-parse", "--show-toplevel") != str(integ):
        die(f"{integ} is not the root of a worktree")
    rules, problems = practice.check_project(integ / practice.PROJECT_DIR, adapter)
    if problems:
        print("\n".join(problems))
        return 1
    plan["integration_worktree"] = str(integ)
    plan["adapter"] = str(adapter_path.resolve())
    plan["exclusive"] = {u["id"]: exclusive_hits(adapter, u) for u in plan["units"]}
    plan["planned_lane"] = {u["id"]: adapters.planned_lane(adapter, u) for u in plan["units"]}
    state = load(rd / "state.json") or {"start": out(integ, "rev-parse", "HEAD"), "units": {}}
    for u in plan["units"]:
        state["units"].setdefault(u["id"], {"status": "pending"})
    for gone in sorted(set(state["units"]) - {u["id"] for u in plan["units"]}):
        status = state["units"][gone]["status"]
        if status != "merged":
            del state["units"][gone]
            if status != "pending":
                print(f"dropped {gone} (was {status}): stop its worker, its work will not be merged")
    save(rd / "plan.json", plan)
    save(rd / "adapter.json", adapter, readonly=True)
    practice.copy_to_run(rd, rules, adapter)
    save(rd / "state.json", state)
    for line in adapters.drift(adapter, adapters.tracked_files(integ)):
        print("drift: " + line + " (the adapter may be stale: run /lng:setup again)")
    for a_id, b_id, masks in serialized_pairs(plan):
        print(f"serialized: {a_id} and {b_id} share exclusive files ({', '.join(masks)})")
    lanes = ", ".join(f"{i}={n}" for i, n in plan["planned_lane"].items() if n > 1)
    tip = out(integ, "rev-parse", "HEAD")
    print(f"plan {plan['run']}: {len(plan['units'])} units, {len(plan.get('edges') or [])} edges, "
          f"base {state['start'][:12]}" + (f", new units start at {tip[:12]}" if tip != state["start"] else "")
          + (f", planned lanes {lanes}" if lanes else ""))
    return 0


def contract(plan, unit, base):
    c = {
        "run": plan["run"], "id": unit["id"], "title": unit["title"], "goal": unit.get("goal", ""),
        "done": unit["done"], "scope": unit["scope"], "checks": unit.get("checks", []),
        "risk": unit.get("risk", "regular"), "tests": unit["tests"], "kind": unit.get("kind", "impl"),
        "base": base, "planned_lane": lane_with_users(plan, unit),
        "inputs": [{"from": e["from"], "carries": e["carries"]} for e in plan.get("edges") or [] if e["to"] == unit["id"]],
        "forbidden_roots": [plan["integration_worktree"]],
    }
    for key in ("interface", "blind"):
        if key in unit:
            c[key] = unit[key]
    tests_from = [e["from"] for e in plan.get("edges") or []
                  if e["to"] == unit["id"] and unit_of(plan, e["from"]).get("kind") == "tests"]
    if tests_from:
        c["tests_from"] = tests_from
    budget = ((load(run_dir(plan["run"]) / "adapter.json") or {}).get("tests") or {}).get("budget")
    if budget:
        c["budget"] = budget
    c["practice"] = practice_brief(run_dir(plan["run"]), unit["scope"])
    return c


def run_rules(rd):
    """The run's copy of the catalog (practice.off already applied); a broken copy stops the command."""
    entries, errors = practice.load_run(rd)
    if errors:
        die("the run's practice copy is invalid, run lng plan again:\n" + "\n".join(errors))
    return entries


def practice_brief(rd, scope):
    """The catalog entries for a scope, as the worker reads them before it writes code (spec 13.9)."""
    hits = practice.entries_for(run_rules(rd), scope)

    def after(e):
        lines = e["sections"]["After"][0]["text"].splitlines()
        cut = lines[:AFTER_LINES] + ([f"... ({len(lines) - AFTER_LINES} more lines)"] if len(lines) > AFTER_LINES else [])
        return "\n".join(cut) + "\n"

    return {"entries": [{"id": e["id"], "title": e["title"], "severity": e["severity"], "after": after(e)}
                        for e in hits[:PRACTICE_CAP]],
            "more": [e["id"] for e in hits[PRACTICE_CAP:]]}


def checklists(rd, files):
    """{id, severity, title, checklist} of every run entry that applies to one of `files`, by id."""
    hits = practice.entries_for(run_rules(rd), files)
    return [{"id": e["id"], "severity": e["severity"], "title": e["title"], "checklist": e["sections"]["Checklist"]}
            for e in sorted(hits, key=lambda e: e["id"])]


def lane_with_users(plan, unit):
    lanes = plan.get("planned_lane", {})
    own = lanes.get(unit["id"], 1)
    if unit.get("kind") != "tests":
        return own
    users = [e["to"] for e in plan.get("edges") or [] if e["from"] == unit["id"]]
    return max([own] + [lanes.get(u, 1) for u in users])


def write_contract(rd, plan, unit, base, keep_attempts=False):
    path = rd / "units" / f"{unit['id']}.json"
    save(path, contract(plan, unit, base), readonly=True)
    if not keep_attempts:
        (rd / "units" / f"{unit['id']}.attempts").unlink(missing_ok=True)
        (rd / "units" / f"{unit['id']}.budget-returned.json").unlink(missing_ok=True)
        advice.owed_path(rd / "units", unit["id"]).unlink(missing_ok=True)
    (rd / "units" / f"{unit['id']}.verdict.json").unlink(missing_ok=True)
    return path


def dispatch(unit, path, adapter):
    tests = unit.get("kind") == "tests"
    risky = unit.get("risk") == "risky"
    model = unit.get("model") or (((adapter.get("tests") or {}).get("author_model") or "opus") if tests
                                  else ("opus" if risky else "sonnet"))
    return {"unit": unit["id"], "subagent_type": "lng:test-author" if tests else "lng:worker",
            "model": model, "effort": "high" if risky or tests or model == "opus" else "medium",
            "description": f"unit {unit['id']}: {unit['title']}"[:60],
            "prompt": f"LNG-UNIT: {path}\nUnit {unit['id']}: {unit['title']}. The contract is in the file above."}


def satisfied(plan, units, uid):
    status = units[uid]["status"]
    return status == "merged" or (status == "handed-off" and unit_of(plan, uid).get("kind") == "tests")


def handed_tests(plan, units, unit):
    return [e["from"] for e in plan.get("edges") or []
            if e["to"] == unit["id"] and units[e["from"]]["status"] == "handed-off"]


def base_for(plan, state, unit, tip):
    integ = plan["integration_worktree"]
    base = tip
    for t_id in handed_tests(plan, state["units"], unit):
        head = state["units"][t_id]["head"]
        if git(integ, "merge-base", "--is-ancestor", base, head).returncode == 0:
            base = head
            continue
        if git(integ, "merge-base", "--is-ancestor", head, base).returncode == 0:
            continue
        tree = git(integ, "merge-tree", "--write-tree", base, head)
        if tree.returncode:
            raise ValueError(f"the tests of {t_id} conflict with the integration tip; lng retry --unit {t_id}")
        base = out(integ, "commit-tree", tree.stdout.split()[0], "-p", base, "-p", head,
                   "-m", f"lng base for {unit['id']}: {t_id} on {tip[:12]}")
        out(integ, "update-ref", f"refs/lng/{plan['run']}/{unit['id']}-base", base)
    return base


def active(status):
    return status not in ("pending", "merged")


def cmd_next(a):
    rd, plan, state = plan_and_state(a.run)
    adapter = load(rd / "adapter.json")
    tip = out(plan["integration_worktree"], "rev-parse", "HEAD")
    units = state["units"]
    ids = [u["id"] for u in plan["units"]]
    busy = [i for i in ids if units[i]["status"] in RUNNING]
    edges = plan.get("edges") or []
    hits = plan.get("exclusive", {})
    holders = {i: set(hits.get(i, [])) for i in ids if active(units[i]["status"])}
    ready, held = [], []
    for u in plan["units"]:
        if units[u["id"]]["status"] != "pending":
            continue
        inputs = [e["from"] for e in edges if e["to"] == u["id"]]
        if not all(satisfied(plan, units, i) for i in inputs):
            continue
        own_tests = {i for i in inputs if units[i]["status"] == "handed-off"}
        blocking = set().union(*(m for i, m in holders.items() if i not in own_tests))
        if set(hits.get(u["id"], [])) & blocking:
            held.append(u["id"])
            continue
        ready.append(u)
        holders[u["id"]] = set(hits.get(u["id"], []))
    picked = ready[:max(0, a.max - len(busy))]
    if a.peek:
        print(json.dumps({"ready": [u["id"] for u in ready], "would_start": [u["id"] for u in picked],
                          "exclusive_wait": held, "busy": busy},
                         ensure_ascii=False, indent=2))
        return 0
    result = []
    for u in picked:
        try:
            base = base_for(plan, state, u, tip)
        except (ValueError, SystemExit) as e:
            print(f"{u['id']}: {e}", file=__import__("sys").stderr)
            continue
        units[u["id"]].update(status="working", base=base, dispatched=now())
        units[u["id"]].setdefault("first_dispatched", units[u["id"]]["dispatched"])
        result.append(dispatch(u, write_contract(rd, plan, u, base), adapter))
        save(rd / "state.json", state)
    save(rd / "state.json", state)
    print(json.dumps({"dispatch": result, "waiting": len(ready) - len(picked), "exclusive_wait": held, "busy": busy,
                      "done": all(units[i]["status"] == "merged" for i in ids)}, ensure_ascii=False, indent=2))
    return 0


def cmd_wait(a):
    """Block until no gate checks the unit, then print what `lng collect` prints. For the orchestrator's background
    shell: its task notification is the wake-up, so nothing polls in the model."""
    rd = run_dir(a.run)
    deadline = time.monotonic() + a.timeout
    while gate.gate_running(rd / "units", a.unit):
        if time.monotonic() > deadline:
            print(f"{a.unit}: the gate still runs after {a.timeout} s; run lng wait again")
            return 3
        time.sleep(2)
    return cmd_collect(a)


def cmd_started(a):
    rd, _, state = plan_and_state(a.run, a.unit)
    state["units"][a.unit].update(agent=a.agent, status="working")
    save(rd / "state.json", state)
    return 0


def after_verdict(v):
    """The worktree's HEAD when the worker committed after the gate checked its verdict's head, else None."""
    if not v or not v.get("worktree") or not v.get("head") or not Path(v["worktree"]).is_dir():
        return None
    head = git(v["worktree"], "rev-parse", "HEAD")
    now = head.stdout.strip() if head.returncode == 0 else ""
    return now if now and now != v["head"] else None


def cmd_collect(a):
    rd, plan, state = plan_and_state(a.run, a.unit)
    st = state["units"][a.unit]
    running = gate.gate_running(rd / "units", a.unit)
    v = load(rd / "units" / f"{a.unit}.verdict.json")
    moved = after_verdict(v)
    if running:
        line = (f"{a.unit}: the gate is still checking. Run in the background: lng wait --run {a.run} --unit {a.unit}; "
                "it ends with the verdict and the next step.")
    elif moved and st["status"] not in SETTLED:
        line = (f"{a.unit}: the worker committed {moved[:12]} after the gate checked {v['head'][:12]}. "
                f"Run in the background: lng recheck --run {a.run} --unit {a.unit}")
    elif not v and gate_died(rd / "units", a.unit):
        st["status"] = "no-verdict"
        process_ledger.record_dead(rd / "units", a.unit)
        line = (f"{a.unit}: the gate began and stopped without a verdict (killed or crashed, see ~/.cache/lng/gate.log). "
                f"Run in the background: lng recheck --run {a.run} --unit {a.unit}")
    elif not v:
        st["status"] = "no-verdict"
        line = (f"{a.unit}: no verdict, the gate did not run (see ~/.cache/lng/gate.log). "
                "Tell the worker once: finish: commit and stop, the gate will check.")
    elif st["status"] in SETTLED:
        line = settled_line(a, st)
    else:
        st["status"] = v["verdict"]
        lines = {
            "green": lambda: f"{a.unit}: green, {v['head'][:12]}, lane {v.get('lane')}. Next: lng merge --run {a.run} --unit {a.unit}",
            "hold": lambda: (f"{a.unit}: checks passed, but a person decides ({v['reason']}; "
                             f"{', '.join(held_first(load(rd / 'adapter.json') or {}, v.get('files', []))[:5])}). After their "
                             f"yes: lng merge --run {a.run} --unit {a.unit} --approved --quote \"<their words>\""),
            "tests-review": lambda: (f"{a.unit}: {v['reason']}. Run lng review --run {a.run} --unit {a.unit} and show its output to the person; after their explicit yes: "
                                     f"lng approve --run {a.run} --unit {a.unit} --quote \"<their words>\", then lng merge"),
            "interface-gap": lambda: (f"{a.unit}: mutants survived outside the tests unit's interface ({v['reason']}). "
                                      f"Extend the interface in the plan, lng plan, then lng retry --run {a.run} --unit <tests unit>"),
            "manual-pending": lambda: pending_line(a, v),
            "waiting-tests": lambda: f"{a.unit}: waiting for its tests unit to be green again: {v['reason']}",
            "exhausted": lambda: (f"{a.unit}: {MAX_ATTEMPTS} attempts without green: {v['reason']}. "
                                  "Rewrite the unit in the plan (scope, split), lng plan, then lng retry"),
            "red": lambda: red_line(a, rd, v, st),
            "busy": lambda: f"{a.unit}: the heavy-check lock was busy: {v['reason']}. Later tell the worker: finish again, the gate re-checks",
            "deferred": lambda: (f"{a.unit}: the quick checks passed; {', '.join(v.get('deferred', []))} are too long for the "
                                 f"stop hook. Run in the background, then collect again: lng recheck --run {a.run} --unit {a.unit}"),
            "error": lambda: (f"{a.unit}: the gate failed, not the worker: {v['reason']} (traceback in the verdict "
                              f"file). Repair the cause (the adapter, the environment), then lng recheck --run {a.run} "
                              f"--unit {a.unit} in the background; when lng itself is at fault, tell the person."),
            "blocked": lambda: advice.blocked_line(a.run, a.unit, st.get("agent") or v.get("agent_id") or "<agent id>", v,
                                                   load(rd / "adapter.json"), rd / "units"),
        }
        line = lines.get(v["verdict"], lambda: f"{a.unit}: {v['verdict']}: {v.get('reason', '')}")()
        from .practice_gate import not_checked
        note = not_checked(v.get("practice"))
        if note:
            line += f"\n{a.unit}: practice: {note}"
    save(rd / "state.json", state)
    print(line)
    return 0


def gate_died(unit_dir, uid):
    """A gate took the unit's lock after its contract was last written, and no gate holds it now."""
    lock, contract = Path(unit_dir) / f"{uid}.gate.lock", Path(unit_dir) / f"{uid}.json"
    return lock.exists() and contract.exists() and lock.stat().st_mtime >= contract.stat().st_mtime


def held_first(adapter, files):
    """The files that put the unit in the hold lane, then the rest."""
    held = [f for f in files if matches(f, adapters.hold_masks(adapter))]
    return held + [f for f in files if f not in held]


def red_line(a, rd, v, st):
    """The hook's block does not resume a background worker, so the orchestrator relays the return text."""
    from .gate import return_text, run_adapter
    if v.get("fresh"):
        kind = "lng:test-author" if v.get("kind") == "tests" else "lng:worker"
        return (f"{a.unit}: red: {v['reason']}. The worker's transcript keeps those calls, so this worker cannot get "
                f"green. Stop it, run lng retry --run {a.run} --unit {a.unit}, and start a fresh {kind} (isolation "
                "worktree) with the retry output as its prompt; add: read the contract only with the Read tool and "
                "name no path under ~/.cache/lng in any shell or Python command.")
    adapter = run_adapter(rd) or {}
    if advice.withheld(adapter, rd / "units", v):
        return advice.withheld_line(a.run, a.unit, v, rd / "units")
    agent = st.get("agent") or v.get("agent_id") or "<agent id>"
    entry = advice.entry_for(rd / "units", v) if advice.enabled(adapter) else None
    return advice.relay_red(a.run, a.unit, agent, return_text(v, adapter.get("language", "en")), entry)


SETTLED = {"merged", "handed-off", "integration-red", "conflict"}


def settled_line(a, st):
    if st["status"] == "merged":
        return f"{a.unit}: already merged at {st.get('merge', '')[:12]}"
    if st["status"] == "handed-off":
        return f"{a.unit}: tests handed off at {st.get('head', '')[:12]}; they merge with their implementation unit"
    reason = (st.get("integration") or {}).get("reason") or "merge conflict with the integration branch"
    return f"{a.unit}: {st['status']}: {reason}. Next: lng retry --run {a.run} --unit {a.unit}"


def pending_line(a, v):
    lines = [f"{a.unit}: {v['reason']}."]
    for r in v.get("checks") or []:
        if r.get("status") != "pending":
            continue
        if r.get("runner", "local") == "manual":
            lines.append(f"  {r['name']}: ask the person: {r.get('cmd')}; with their answer: lng evidence --run {a.run} "
                         f"--unit {a.unit} --check {r['name']} --pass|--fail --note \"...\"")
        else:
            lines.append(f"  {r['name']}: {r.get('note') or r.get('cmd')}")
    lines.append(f"  Then: lng recheck --run {a.run} --unit {a.unit}")
    return "\n".join(lines)


def tests_problem(plan, state, unit, v):
    for e in plan.get("edges") or []:
        t_id = e["from"]
        if e["to"] != unit["id"] or unit_of(plan, t_id).get("kind") != "tests":
            continue
        t = state["units"][t_id]
        if t["status"] not in ("handed-off", "merged"):
            return f"its tests unit {t_id} is {t['status']}: wait until it is handed off again, then lng retry --unit {unit['id']}"
        if t["status"] == "handed-off" and git(plan["integration_worktree"], "merge-base", "--is-ancestor",
                                               t["head"], v["head"]).returncode:
            return (f"the tests of {t_id} changed after this unit was checked ({t['head'][:12]} is not in "
                    f"{v['head'][:12]}): lng retry --unit {unit['id']}")
    return None


def input_key(integ, head, masks, memo):
    """What a pure check reads: the whole tree, or only the files its `inputs` masks name."""
    masks = tuple(masks or ())
    if masks not in memo:
        if not masks:
            memo[masks] = out(integ, "rev-parse", f"{head}^{{tree}}")
        else:
            lines = [x for x in out(integ, "ls-tree", "-r", head).splitlines() if matches(x.split("\t", 1)[-1], masks)]
            memo[masks] = hashlib.sha1("\n".join(lines).encode()).hexdigest()
    return memo[masks]


def tree_passes(rd, integ, head, adapter):
    """Passes of `pure` checks recorded for what they read at this commit."""
    seen, memo, hits = load(rd / "tree-passes.json") or {}, {}, {}
    for name, check in adapter["checks"].items():
        if check.get("pure") and name in seen:
            hit = seen[name].get(input_key(integ, head, check.get("inputs"), memo))
            if hit:
                hits[name] = hit
    return hits


def record_tree_passes(rd, integ, head, adapter, results):
    seen, memo, added = load(rd / "tree-passes.json") or {}, {}, False
    for r in results or []:
        check = adapter["checks"].get(r["name"]) or {}
        if r.get("status") == "pass" and r.get("runner", "local") == "local" and check.get("pure"):
            key = input_key(integ, head, check.get("inputs"), memo)
            seen.setdefault(r["name"], {})[key] = {k: r[k] for k in ("name", "cmd", "runner", "rc", "status", "secs") if k in r}
            added = True
    if added:
        save(rd / "tree-passes.json", seen)


def check_tree(rd, integ, head):
    """The run's own detached worktree at `head`, where merge and final run their checks. The integration worktree
    is never written by a check, so edits there survive a merge or a final run. Ignored files (build caches, the
    bootstrap's output) stay between uses."""
    wt = Path(rd) / "check"
    if (wt / ".git").exists() and git(wt, "checkout", "-q", "--force", "--detach", head).returncode == 0:
        git(wt, "clean", "-fdq")
        return wt
    shutil.rmtree(wt, ignore_errors=True)
    git(integ, "worktree", "prune")
    r = git(integ, "worktree", "add", "--force", "--detach", str(wt), head)
    if r.returncode:
        raise SystemExit(f"could not make the check worktree {wt}: {r.stderr.strip()}")
    return wt


def drop_check_tree(rd, integ):
    wt = Path(rd) / "check"
    if wt.exists() and git(integ, "worktree", "remove", "--force", str(wt)).returncode:
        shutil.rmtree(wt, ignore_errors=True)
        git(integ, "worktree", "prune")


def integration_checks(plan, rd, adapter, unit, files, head, log):
    integ = plan["integration_worktree"]
    wt = check_tree(rd, integ, head)
    ctx = {"root": str(wt), "head": head, "unit": unit, "adapter": adapter, "run_dir": rd, "files": files}
    checks = [c for c in adapters.select_checks(adapter, files, (unit or {}).get("checks", []) if unit else
                                                [c for u in plan["units"] for c in u.get("checks", [])],
                                                final=unit is None)
              if c.get("runner", "local") == "local"]
    problem = services.bootstrap(ctx)
    if problem:
        return [{"name": "bootstrap", "cmd": "bootstrap", "rc": "bootstrap", "status": "fail"}], {
            "name": "bootstrap", "evidence": problem}
    try:
        results, failure = runners.run_checks(ctx, checks, log, services=services.ensure,
                                              cache=tree_passes(rd, integ, head, adapter) or None)
        record_tree_passes(rd, integ, head, adapter, results)
        return results, failure
    finally:
        git(wt, "reset", "-q", "--hard", head)
        git(wt, "clean", "-fdq")


def environment_problem(results, failure):
    """What stopped the checks when it was the environment (the bootstrap, a service) and not a check; else None."""
    if not failure or results[-1]["rc"] not in ("bootstrap", "service"):
        return None
    if results[-1]["rc"] == "bootstrap":
        return "the worktree could not be prepared, so no check ran"
    return f"a service of {results[-1]['name']} did not start, so the check did not run"


def mergeable(rd, unit_id, v, approved_flag):
    if v["verdict"] == "green":
        return True
    if v["verdict"] == "hold":
        return approved_flag
    if v["verdict"] == "tests-review":
        return integrity.approved(rd, unit_id, v)
    return False


def cmd_merge(a):
    rd, plan, state = plan_and_state(a.run, a.unit)
    st = state["units"][a.unit]
    unit = unit_of(plan, a.unit)
    v = load(rd / "units" / f"{a.unit}.verdict.json")
    if not v:
        die("no verdict")
    if v["verdict"] == "hold" and a.approved and not (a.quote or "").strip():
        die(f"{a.unit}: --approved needs --quote \"<the person's words>\"; lng records who said yes and how")
    if not mergeable(rd, a.unit, v, a.approved):
        die(f"verdict {v['verdict']}: not mergeable" + (" (needs --approved after the person's yes)" if v["verdict"] == "hold" else ""))
    integ = plan["integration_worktree"]
    if st["status"] == "merged":
        die(f"{a.unit}: already merged")
    blocker = tests_problem(plan, state, unit, v) if unit.get("kind") != "tests" else None
    if blocker:
        die(f"{a.unit}: not merged: {blocker}")
    if unit.get("kind") == "tests":
        st.update(status="handed-off", head=v["head"], handed=now())
        save(rd / "state.json", state)
        users = [e["to"] for e in plan.get("edges") or [] if e["from"] == a.unit]
        print(f"{a.unit}: tests handed off at {v['head'][:12]}; they reach the integration branch with "
              f"{', '.join(users) or 'the implementation'}. Next: lng next --run {a.run}")
        return 0
    if out(integ, "status", "--porcelain"):
        die(f"{integ}: uncommitted changes")
    before = out(integ, "rev-parse", "HEAD")
    r = git(integ, "merge", "--no-ff", "-m", f"Merge {a.unit}: {unit['title']}", v["head"])
    if r.returncode:
        git(integ, "merge", "--abort")
        st["status"] = "conflict"
        save(rd / "state.json", state)
        print(f"{a.unit}: merge conflict with {before[:12]}. Next: lng retry --run {a.run} --unit {a.unit}")
        return 2
    merged_at = out(integ, "rev-parse", "HEAD")
    adapter = load(rd / "adapter.json")
    files = changed_files(integ, before, merged_at)
    record_tree_passes(rd, integ, v["head"], adapter, v.get("checks"))

    def undo():
        return out(integ, "rev-parse", "HEAD") == merged_at and git(integ, "reset", "-q", "--keep", before).returncode == 0

    try:
        results, failure = integration_checks(plan, rd, adapter, unit, files, merged_at,
                                              rd / "units" / f"{a.unit}.integration.log")
    except runners.Busy:
        if not undo():
            die(f"{a.unit}: the heavy-check lock was busy and {integ} moved from {merged_at[:12]}: "
                "the merge is NOT undone, check the integration branch by hand", 4)
        print(f"{a.unit}: the heavy-check lock was busy; merge undone, try lng merge again later")
        return 3
    except BaseException:
        undo()
        raise
    broken = environment_problem(results, failure)
    if broken:
        if not undo():
            die(f"{a.unit}: {broken}:\n{failure['evidence']}\nThat is the environment, not the unit, but {integ} "
                f"moved from {merged_at[:12]}: the merge is NOT undone, check the integration branch by hand", 4)
        again = f"lng merge --run {a.run} --unit {a.unit}" + (f" --approved --quote {shlex.quote(a.quote)}" if a.approved and a.quote else "")
        print(f"{a.unit}: merge undone, {broken}:\n{failure['evidence']}\n"
              f"That is the environment, not the unit: its status and attempts are unchanged. "
              f"Repair it and run {again} again.")
        return 6
    if failure:
        failed = results[-1]
        st.update(status="integration-red", integration={
            "reason": f"after the merge {failed['name']} failed: {failed['cmd']} (exit {failed['rc']})",
            "evidence": failure["evidence"]})
        save(rd / "state.json", state)
        if not undo():
            die(f"{a.unit}: {st['integration']['reason']}, and {integ} moved from {merged_at[:12]}: "
                "the merge is NOT undone, check the integration branch by hand", 4)
        print(f"{a.unit}: merge undone, {st['integration']['reason']}. Next: lng retry --run {a.run} --unit {a.unit}")
        return 5
    st.update(status="merged", merge=merged_at, approved=bool(a.approved) or None)
    if v["verdict"] == "hold" and a.approved:
        record = load(review.approval_path(rd, a.unit)) or {"run": a.run, "unit": a.unit, "approvals": []}
        record["approvals"].append({"kind": "hold", "quote": a.quote.strip(), "at": now(), "head": v["head"],
                                    "files": held_first(adapter or {}, v.get("files", []))})
        save(review.approval_path(rd, a.unit), record)
    for t_id in handed_tests(plan, state["units"], unit):
        state["units"][t_id].update(status="merged", merge=merged_at)
    save(rd / "state.json", state)
    print(f"{a.unit}: merged {merged_at[:12]}")
    for e in (v.get("mutation") or {}).get("equivalent") or []:
        print(f"  equivalent {e['id']}: {e['reason']}")
    return 0


def cmd_retry(a):
    rd, plan, state = plan_and_state(a.run, a.unit)
    st = state["units"][a.unit]
    unit = unit_of(plan, a.unit)
    adapter = load(rd / "adapter.json") or {}
    lang = adapter.get("language", "en")
    v = load(rd / "units" / f"{a.unit}.verdict.json") or {}
    if advice.withheld(adapter, rd / "units", v) and not v.get("fresh"):
        die(advice.withheld_line(a.run, a.unit, v, rd / "units") + " lng retry waits until then.")
    reason, evidence = v.get("reason", ""), v.get("evidence", "")
    if st["status"] == "integration-red":
        reason, evidence = st["integration"]["reason"], st["integration"]["evidence"]
    elif st["status"] == "conflict":
        reason, evidence = "merge conflict with the integration branch", ""
    if st["status"] == "merged":
        die(f"{a.unit}: already merged; a fix is a new unit in the plan")
    old = load(rd / "units" / f"{a.unit}.json") or {}
    tip = base_for(plan, state, unit, out(plan["integration_worktree"], "rev-parse", "HEAD"))
    derived = ("base", "practice", "budget")  # practice and budget follow from the run's catalog and adapter copies
    changed = {k: x for k, x in contract(plan, unit, tip).items() if k not in derived} != {
        k: x for k, x in old.items() if k not in derived}
    if v.get("verdict") == "exhausted" and not changed:
        die(f"{a.unit}: exhausted; rewrite the unit in the plan (scope, split, inputs) and lng plan before lng retry")
    path = write_contract(rd, plan, unit, tip, keep_attempts=not changed)
    st.update(status="working", base=tip, retried=now())
    save(rd / "state.json", state)
    print("\n".join([
        f"LNG-UNIT: {path}", f"UNIT {a.unit}", f"VERDICT {v.get('verdict') or st['status']}", f"REASON {reason}",
        "EVIDENCE", evidence or "-",
        f"SCOPE {msg(lang, 'scope_line', masks=', '.join(unit['scope']))}",
        f"The contract is updated: {path}. Re-read it, run git merge {tip}, fix the cause, commit and finish.",
    ]))
    return 0


def cmd_final(a):
    rd, plan, state = plan_and_state(a.run)
    adapter = load(rd / "adapter.json")
    open_units = [u["id"] for u in plan["units"] if state["units"][u["id"]]["status"] != "merged"]
    integ = plan["integration_worktree"]
    if out(integ, "status", "--porcelain"):
        die(f"{integ}: uncommitted changes")
    head = out(integ, "rev-parse", "HEAD")
    files = changed_files(integ, state["start"], head)
    try:
        results, failure = integration_checks(plan, rd, adapter, None, files, head, rd / "final.log")
    except runners.Busy:
        print("final: the heavy-check lock was busy; run lng final again later")
        return 3
    present = [f for f in files if (Path(integ) / f).is_file()]
    measured, measure_red = practice_measures.final(integ, state["start"], head, adapter, rd, plan["run"])
    report = {"at": now(), "head": head, "open": open_units, "lane": adapters.lane(adapter, files),
              "checks": results, "verdict": "green" if failure is None and not open_units and not measure_red else "red",
              "evidence": failure and failure["evidence"], "checklists": checklists(rd, present)}
    rows = advice.summary(rd, plan)
    if rows or advice.enabled(adapter):
        report["advice"] = rows
    if measured:
        report["measures"] = measured
        if measure_red and not failure:
            report["evidence"] = measure_red["reason"]
    save(rd / "final.json", report)
    if report["verdict"] == "green":
        drop_check_tree(rd, integ)
    print(f"final: {report['verdict']}, lane {report['lane']}, open {len(open_units)}, log {rd / 'final.log'}")
    broken = environment_problem(results, failure)
    if broken:
        print(f"final: {broken}:\n{failure['evidence']}\n"
              f"That is the environment, not a unit: repair it and run lng final --run {a.run} again.")
    elif failure:
        failed = results[-1]
        print(f"final: {failed['name']} failed: {failed['cmd']} (exit {failed['rc']})\n{failure['evidence']}\n"
              f"Merged units are not reopened: add a unit that fixes it to the plan, with an edge from each merged "
              f"implementation unit whose files it edits (never from a tests unit: that edge freezes its tests for "
              f"the fix), then lng plan, lng next, and lng final --run {a.run} again.")
    if measured:
        print(f"\nmeasures, run base {state['start'][:12]} against head {head[:12]}:")
        print("\n".join(practice_measures.table(measured)))
        if measure_red:
            print(measure_red["reason"])
    if rows:
        print("\n" + "\n".join(advice.summary_line(row) for row in rows))
    if report["checklists"]:
        print(f"\nchecklists for the {len(present)} changed files, for the person's review:")
    for c in report["checklists"]:
        print(f"\n{c['severity']:<7} {c['id']}  {c['title']}\n{c['checklist']}")
    return 0 if report["verdict"] == "green" else 1


def cmd_lesson(a):
    _, plan, _ = plan_and_state(a.run, a.unit)
    integ = plan["integration_worktree"]
    path = Path(integ) / LESSONS
    text = " ".join(a.text.split())
    if not text:
        die("empty lesson")
    if out(integ, "status", "--porcelain"):
        die(f"{integ}: uncommitted changes")
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as f:
        f.write(f"- {text} ({a.run}/{a.unit}, {time.strftime('%Y-%m-%d')})\n")
    out(integ, "add", "--", str(path))
    out(integ, "commit", "-qm", f"lng lesson {a.run}: {a.unit}", "--", str(path))
    print(f"lesson written and committed: {path}")
    return 0


def cmd_status(a):
    rd, plan, state = plan_and_state(a.run)
    for u in plan["units"]:
        st = state["units"][u["id"]]
        attempts = rd / "units" / f"{u['id']}.attempts"
        tries = attempts.read_text() if attempts.exists() else "0"
        contract = rd / "units" / f"{u['id']}.json"
        where = f"  contract {contract}" if st["status"] in RUNNING and contract.exists() else ""
        print(f"{u['id']:<20} {st['status']:<16} red {tries}  agent {st.get('agent', '-')}  {u['title']}{where}")
    return 0


def register(sub):
    s = sub.add_parser("plan", help="validate a plan and start or update a run")
    s.add_argument("file")
    s.add_argument("--adapter")
    s.set_defaults(func=cmd_plan)
    for name, fn in (("next", cmd_next), ("status", cmd_status), ("final", cmd_final)):
        s = sub.add_parser(name)
        s.add_argument("--run", required=True)
        if name == "next":
            s.add_argument("--max", type=int, default=4)
            s.add_argument("--peek", action="store_true", help="list the ready units; dispatch and mark nothing")
        s.set_defaults(func=fn)
    s = sub.add_parser("wait", help="wait until the unit's gate ends, then print what collect prints")
    s.add_argument("--run", required=True)
    s.add_argument("--unit", required=True)
    s.add_argument("--timeout", type=int, default=3600)
    s.set_defaults(func=cmd_wait)
    for name, fn in (("started", cmd_started), ("collect", cmd_collect), ("merge", cmd_merge),
                     ("retry", cmd_retry), ("lesson", cmd_lesson)):
        s = sub.add_parser(name)
        s.add_argument("--run", required=True)
        s.add_argument("--unit", required=True)
        if name == "started":
            s.add_argument("--agent", required=True)
        if name == "merge":
            s.add_argument("--approved", action="store_true")
            s.add_argument("--quote", help="the person's words of approval for a hold")
        if name == "lesson":
            s.add_argument("--text", required=True)
        s.set_defaults(func=fn)
