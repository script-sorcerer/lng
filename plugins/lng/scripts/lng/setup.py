import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import ci, packs, runners
from . import practice_measures
from .adapter import DEFAULT_PATH, dumps, tracked_files, validate
from .common import die, git, matches, save
from .runners import shell

DOC_FILES = ("AGENTS.md", "README.md")
CI_DIRS = (".github/workflows", ".gitea/workflows")
# Generic command words; each language profile adds its own tools in setup.json "command_forms".
CHECK_WORDS = ("test", "tests", "lint", "fmt", "build", "check", "typecheck")
SUITE_WORDS = ("test", "tests")
NOISE = (r"^(sudo|apt|apt-get|brew|curl|wget|echo|cd|mkdir|export|git|docker|source|set)\b",
         r"(?<![-\w])(publish|deploy|release|push|upload)\b", r"installer|appimage|nsis|packag")
SKIP_DIRS = ("dist", "build", "vendor", "docs", "tests", "test")
INTERPRETERS = ("bash", "sh")
PLACEHOLDER = re.compile(r"^<.*>$")
HEADING = re.compile(r"^#+\s*(.*)$")
SECTION = re.compile(r"check|test|verif", re.I)
_FORMS = None


def stack_packs():
    found = []
    for name in packs.names():
        pack = packs.load_pack(name)
        if pack and "setup" in pack:
            found.append(pack["setup"])
    return found


def words_re(words, edge=(r"(?<![A-Za-z0-9])", r"(?![A-Za-z0-9])")):
    return re.compile(edge[0] + "(" + "|".join(re.escape(w) for w in words) + ")" + edge[1])


def forms():
    """How commands look, from every installed profile (not only the detected ones): CI and docs of a project
    without a detected stack are read the same way."""
    global _FORMS
    if _FORMS is None:
        got = {"check_words": list(CHECK_WORDS), "suite_words": list(SUITE_WORDS), "noise": list(NOISE),
               "skip_dirs": list(SKIP_DIRS), "interpreters": list(INTERPRETERS), "wrappers": [], "script_runners": []}
        for pack in stack_packs():
            for key, values in (pack.get("command_forms") or {}).items():
                merge_lists(got.setdefault(key, []), values)
        _FORMS = {"checks": words_re(got["check_words"]), "suites": words_re(got["suite_words"], (r"\b", r"\b")),
                  "noise": re.compile("|".join(got["noise"])), "skip_dirs": set(got["skip_dirs"]),
                  "interpreters": set(got["interpreters"]), "wrappers": [w.split() for w in got["wrappers"]],
                  "script_runners": tuple(got["script_runners"])}
    return _FORMS


def marker_hit(root, markers):
    for marker in markers:
        hits = sorted(root.glob(marker)) if "*" in marker else [root / marker]
        for hit in hits:
            if hit.exists():
                return hit.name
    return None


def manifest_scripts(root, pack):
    """Named scripts of a JSON manifest that the profile points at: detect.scripts = {file, key}."""
    where = pack.get("detect", {}).get("scripts") or {}
    if not where.get("file"):
        return {}
    try:
        data = json.loads((root / where["file"]).read_text())
    except (OSError, ValueError):
        return {}
    scripts = data.get(where.get("key", "scripts")) if isinstance(data, dict) else None
    return scripts if isinstance(scripts, dict) else {}


def rule_ok(root, rule, pack):
    if "script" in rule:
        text = manifest_scripts(root, pack).get(rule["script"])
        return isinstance(text, str) and rule.get("not_contains", "\0") not in text
    path = root / rule["file"]
    if not path.exists():
        return False
    if "contains" not in rule:
        return True
    try:
        return rule["contains"] in path.read_text(errors="replace")
    except OSError:
        return False


def variables(root, pack):
    out = {"prefix": "", "run": pack.get("default_run", "")}
    for lock, prefix in (pack.get("prefixes") or {}).items():
        if (root / lock).exists():
            out["prefix"] = prefix
            break
    for manager in pack.get("managers", []):
        if (root / manager["lock"]).exists():
            out["run"] = manager["run"]
            break
    return out


def fill(value, names):
    if isinstance(value, str):
        for key, text in names.items():
            value = value.replace("{" + key + "}", text)
        return value
    if isinstance(value, list):
        return [fill(v, names) for v in value]
    if isinstance(value, dict):
        return {k: fill(v, names) for k, v in value.items()}
    return value


def pack_checks(root, pack, names, source):
    found = {}
    for name, template in pack.get("checks", {}).items():
        rules = template.get("detect")
        if rules and not any(rule_ok(root, r, pack) for r in rules):
            continue
        check = fill({k: v for k, v in template.items() if k != "detect"}, names)
        check.setdefault("when", list(pack.get("when", [])))
        check["source"] = source
        found[name] = check
    return found


def pack_bootstrap(root, pack, names):
    found = []
    for entry in pack.get("bootstrap", []):
        if "if" in entry and not (root / entry["if"]).exists():
            continue
        found.append(fill({k: v for k, v in entry.items() if k != "if"}, names))
    for manager in pack.get("managers", []):
        if (root / manager["lock"]).exists():
            if manager.get("bootstrap"):
                found.append(fill(dict(manager["bootstrap"]), names))
            break
    return found


def family(cmd):
    words = cmd.split()
    while words and "=" in words[0] and not words[0].startswith("-"):
        words = words[1:]
    f = forms()
    stripped = True
    while stripped:
        stripped = False
        for lead in f["wrappers"]:
            if lead and words[:len(lead)] == lead:
                words, stripped = words[len(lead):], True
                while words and words[0].startswith("-"):
                    words = words[1:]
    runners = f["script_runners"]
    if len(words) > 1 and words[0] in runners and words[1] != "run":
        words = [words[0], "run"] + words[1:]
    keep = 3 if len(words) > 1 and words[0] in runners else 2
    head = []
    for k, w in enumerate(words[:keep]):
        if k and not re.match(r"^[A-Za-z][\w:.-]*$", w):
            break
        head.append(w)
    return " ".join(head)


def is_check_command(cmd):
    f = forms()
    return bool(cmd) and "${{" not in cmd and "<" not in cmd and bool(f["checks"].search(cmd)) and not f["noise"].search(cmd)


def ci_commands(root):
    found = []
    for folder in CI_DIRS:
        for path in sorted((root / folder).glob("*.y*ml")):
            rel = path.relative_to(root).as_posix()
            found += ci.workflow_commands(path.read_text(errors="replace"), rel)
    return found


def doc_commands(root):
    found = []
    for name in DOC_FILES:
        path = root / name
        if not path.is_file():
            continue
        section, fenced = "", False
        for line in path.read_text(errors="replace").splitlines():
            if line.lstrip().startswith("```"):
                fenced = not fenced
            elif fenced and SECTION.search(section):
                cmd = line.strip().removeprefix("$ ").strip()
                m = ci.CD.match(cmd)
                where = ci.resolve_dir("", m.group(1)) if m else ""
                if cmd and not cmd.startswith("#") and where is not None:
                    found.append((where, m.group(2) if m else cmd, f"docs:{name}"))
            elif not fenced and HEADING.match(line):
                section = HEADING.match(line).group(1)
    return found


def slug(text, limit=32):
    text = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    if len(text) <= limit:
        return text
    return text[:limit].strip("-") if text[limit] == "-" else text[:limit].rsplit("-", 1)[0]


def unique(name, stack, taken):
    if name not in taken:
        return name
    named = f"{stack}-{name}"
    while named in taken:
        named += "-2"
    return named


def merge_lists(target, extra):
    for item in extra:
        if item not in target:
            target.append(item)


def pack_dirs(root, pack):
    markers = pack.get("detect", {}).get("markers", [])
    hit = marker_hit(root, markers)
    if hit:
        return [("", root, hit)]
    found = []
    for d in sorted(root.iterdir()):
        if d.is_dir() and not d.name.startswith(".") and d.name not in forms()["skip_dirs"]:
            sub = marker_hit(d, markers)
            if sub:
                found.append((d.name, d, f"{d.name}/{sub}"))
    return found


def scope_cmd(cmd, rel):
    return f"cd {rel} && {cmd}" if rel else cmd


def scope_mask(mask, rel):
    return mask if not rel or mask.startswith((".github", ".gitea")) else f"{rel}/{mask}"


def scope_check(check, rel):
    if not rel:
        return check
    out = dict(check, when=[f"{rel}/**"])
    if "cmd" in out:
        out["cmd"] = scope_cmd(out["cmd"], rel)
    return out


def scope_boot(entry, rel):
    if not rel:
        return entry
    return dict(entry, when=[scope_mask(m, rel) for m in entry.get("when", [])], cmd=scope_cmd(entry["cmd"], rel),
                **({"creates": f"{rel}/{entry['creates']}"} if "creates" in entry else {}))


def propose(root):
    root = Path(root)
    state = {"checks": {}, "always": [], "templates": {}, "tool_when": {}, "default_when": []}
    boot, lanes, tests = [], {"hold": [], "wide": [], "exclusive": []}, {}
    for pack in stack_packs():
        for word in pack.get("commands", []):
            state["tool_when"].setdefault(word, pack.get("when", []))
        for rel, path, marker in pack_dirs(root, pack):
            names = variables(path, pack)
            for name, check in pack_checks(path, pack, names, f"marker:{marker}").items():
                key = (rel, family(check.get("cmd", name)))
                label = unique(f"{slug(rel)}-{name}" if rel else name, pack["stack"], {n for n, _ in state["templates"].values()})
                state["templates"].setdefault(key, (label, check))
            if not rel:
                merge_lists(state["default_when"], pack.get("when", []))
            boot += [scope_boot(b, rel) for b in pack_bootstrap(path, pack, names)]
            for key in lanes:
                merge_lists(lanes[key], [scope_mask(m, rel) for m in pack.get("lanes", {}).get(key, [])])
            add_tests(tests, fill(pack.get("tests", {}), names), rel)
    found = ci_commands(root) + doc_commands(root)
    seen = set()
    for rel, cmd, source in found:
        if is_check_command(cmd) and ci.plausible(cmd) and (rel, cmd) not in seen:
            seen.add((rel, cmd))
            claim(state, rel, cmd, source)
    checks = state["checks"]
    for (rel, _), (name, check) in state["templates"].items():
        checks[unique(name, "stack", checks)] = scope_check(check, rel)
    adapter = {"version": 1, "language": "en", "always": state["always"], "checks": checks}
    if boot:
        adapter["bootstrap"] = boot
    adapter["lanes"] = {k: v for k, v in lanes.items() if v}
    if tests.get("patterns") and tests.get("run"):
        adapter["tests"] = tests
    measures = practice_measures.propose()
    if measures:
        adapter["measures"] = measures
    return adapter


def add_tests(tests, extra, rel=""):
    if not extra:
        return
    merge_lists(tests.setdefault("patterns", []), [scope_mask(m, rel) for m in extra.get("patterns", [])])
    for key in ("run", "report", "static"):
        if key in extra:
            tests.setdefault(key, scope_cmd(extra[key], rel) if key == "run" else extra[key])


def claim(state, rel, cmd, source):
    checks = state["checks"]
    key = (rel, family(cmd))
    if key in state["templates"]:
        name, template = state["templates"].pop(key)
        checks[unique(name, "stack", checks)] = dict(scope_check(template, rel), cmd=scope_cmd(cmd, rel), source=source)
        return
    name, check, guard = ci_check(state, rel, cmd, source)
    name = unique(name, "ci", checks)
    checks[name] = check
    if guard:
        state["always"].append(name)


def ci_check(state, rel, cmd, source):
    check = {"cmd": scope_cmd(cmd, rel), "timeout": 1800, "source": source}
    script = ci.script_path(cmd, forms()["interpreters"])
    scope = ci.tools_scope(script) if script else None
    tool = family(cmd).split(" ")[0]
    guard = False
    if rel:
        check["when"] = [f"{rel}/**"]
    elif scope == "":
        guard = True
    elif scope:
        check["when"] = [f"{scope}/**"]
    elif tool in state["tool_when"]:
        check["when"] = list(state["tool_when"][tool])
    else:
        check["when"] = list(state["default_when"]) or ["**"]
    if forms()["suites"].search(cmd):
        check["suite"] = True
    name = Path(script).stem.replace("_", "-") if script else "ci-" + (slug(family(cmd).replace(" run ", " ")) or "check")
    return name, check, guard


def first_binary(cmd):
    for word in cmd.split():
        if "=" not in word.split("/")[0]:
            return word
    return cmd


def unset_env(check):
    return sorted(k for k, v in (check.get("env") or {}).items() if PLACEHOLDER.match(v))


def tail_line(text):
    lines = [x for x in (text or "").strip().splitlines() if x.strip()]
    return lines[-1][:200] if lines else ""


def runner_hint(root):
    if (root / ".gitea/workflows").is_dir():
        return "remote:ci:gitea"
    if (root / ".github/workflows").is_dir():
        return "remote:ci:github"
    return "remote:ssh:<host from ~/.ssh/config>"


def measure(check, cwd):
    started = time.monotonic()
    rc, text = shell(check["cmd"], cwd, check.get("env"), check.get("timeout", 600))
    return rc, text, time.monotonic() - started


def judge(name, check, runs, heavy_secs, hint):
    (rc1, text1, t1), (rc2, text2, t2) = runs
    if 127 in (rc1, rc2):
        return {"kind": "requires", "reason": f"command not found: {first_binary(check['cmd'])}",
                "requires": first_binary(check["cmd"]), "propose_runner": hint}
    if rc1 != rc2:
        return {"kind": "flaky", "reason": f"flaky: exit {rc1} then {rc2} on the same clean HEAD"}
    if rc1 != 0:
        why = "timed out" if rc1 == "timeout" else f"exit {rc1}"
        return {"kind": "fails", "reason": f"fails on a clean HEAD ({why}): {tail_line(text2 or text1)}"}
    return {"kind": "ok", "seconds": max(t1, t2), "heavy": max(t1, t2) > heavy_secs}


def runs_here(check):
    return check.get("runner", "local") == "local" and "cmd" in check


def bootstrap_worktree(entries, wt):
    for entry in entries:
        rc, text = shell(entry["cmd"], wt, None, 1800)
        if rc != 0:
            return f"bootstrap failed ({entry['cmd']}, exit {rc}): {tail_line(text)}"
    return None


def calibrate_checks(root, checks, skip, heavy_secs, bootstrap=(), keep=()):
    base = Path(tempfile.mkdtemp(prefix="lng-calibrate-"))
    made = []

    def fresh(name):
        wt = base / name
        r = git(root, "worktree", "add", "--detach", str(wt), "HEAD")
        if r.returncode:
            die(f"cannot make a throwaway worktree at HEAD: {r.stderr.strip()}")
        made.append(wt)
        failed = bootstrap_worktree(bootstrap, wt)
        if failed:
            print(failed)
        return wt

    results, first, together, hint = {}, {}, None, runner_hint(root)
    try:
        wt = fresh("wt")
        for name, check in checks.items():
            if name in skip:
                results[name] = {"kind": "skipped", "reason": "skipped by request"}
            elif name in keep:
                results[name] = {"kind": "kept", "reason": "kept by request, not calibrated"}
            elif not runs_here(check):
                results[name] = {"kind": "kept", "reason": f"not run here: runner {check.get('runner', 'local')}"}
            elif unset_env(check):
                results[name] = {"kind": "env", "reason": "env not filled: " + ", ".join(unset_env(check))}
            else:
                first[name] = measure(check, wt)
            if name in results:
                print(f"calibrated {name}: {results[name]['kind']}", file=sys.stderr, flush=True)
        names = [n for n, (rc, _, secs) in first.items() if rc == 0 and secs <= heavy_secs and runners.light(checks[n])]
        second, together = ({}, None) if len(names) < 2 else together_runs(checks, names, fresh("together"), wt)
        for name, run in first.items():
            results[name] = judge(name, checks[name], [run, second.get(name) or measure(checks[name], wt)],
                                  heavy_secs, hint)
            if name in second and results[name]["kind"] == "ok":
                results[name].update(seconds=run[2], heavy=False)  # the time alone: beside others it is inflated
            print(f"calibrated {name}: {results[name]['kind']}", file=sys.stderr, flush=True)
    finally:
        for wt in made:
            git(root, "worktree", "remove", "--force", str(wt))
        shutil.rmtree(base, ignore_errors=True)
    return {n: results[n] for n in checks if n in results}, together


def together_runs(checks, names, clean, used):
    """The second run of the light checks, all at once, as the gate would run them: the proof that `parallel`
    is safe here. It runs in a worktree no check has touched: in the used one a check would find what another
    left there and pass for that alone. A check that fails runs alone once more in the used worktree, where it
    passed before: a pass means the checks disturb or need each other, a second failure is flaky and says
    nothing about the others."""
    with ThreadPoolExecutor(max_workers=len(names)) as pool:
        runs = dict(zip(names, pool.map(lambda n: measure(checks[n], clean), names)))
    failed = [n for n in names if runs[n][0] != 0]
    for name in failed:
        runs[name] = measure(checks[name], used)
    return runs, {"names": names, "disturbed": [n for n in failed if runs[n][0] == 0]}


def finalize(adapter, results, files=(), final_secs=None, hook_secs=None, together=None):
    final = json.loads(json.dumps(adapter))
    excluded = {}
    for name, res in results.items():
        if res["kind"] == "ok":
            if res["heavy"]:
                final["checks"][name]["heavy"] = True
        elif res["kind"] not in ("kept",):
            excluded[name] = dict(res, cmd=final["checks"].pop(name).get("cmd", ""))
    final["always"] = [n for n in final.get("always", []) if n in final["checks"]]
    place(final, {n: r["seconds"] for n, r in results.items() if r["kind"] == "ok"}, list(files), final_secs, hook_secs)
    final.pop("parallel", None)  # set only by the proof below, whatever the proposal carried
    if together:
        proven = [n for n in together["names"] if n in final["checks"] and runners.light(final["checks"][n])]
        if not together["disturbed"] and not unproven(final, together) and min(len(proven), os.cpu_count() or 1) > 1:
            final["parallel"] = min(len(proven), os.cpu_count() or 1)
    if excluded:
        final["excluded"] = excluded
    return final


def unproven(final, together):
    """Light checks that stay in the adapter without having run beside the others (kept by request): the gate
    would run them together, so `parallel` waits for them."""
    return [n for n, c in final["checks"].items() if runners.light(c) and n not in together["names"]]


def place(final, timed, files, final_secs, hook_secs):
    """Place each check by its measured time (spec 7), so the person does not sort checks by hand. A flag the
    proposal already carries stays: calibration only adds."""
    checks, always = final["checks"], set(final.get("always", []))

    def watched(name):
        return files if name in always else [f for f in files if matches(f, checks[name].get("when", []))]

    if final_secs is not None:
        added = set()
        for name in sorted(timed, key=timed.get):
            mine = watched(name)
            if timed[name] <= final_secs or checks[name].get("final") or not mine:
                continue
            faster = [n for n in timed if n != name and timed[n] < timed[name] and not checks[n].get("final")]
            masks = [m for n in faster for m in checks[n].get("when", [])]
            if any(n in always for n in faster) or all(matches(f, masks) for f in mine):
                checks[name]["final"] = True
                added.add(name)
        while True:  # a check that stays outside lng final cannot cover a final one: that one would never run
            back = {c for n, check in checks.items() if not check.get("final")
                    for c in check.get("covers", []) if c in added and checks[c].get("final")}
            if not back:
                break
            for name in back:
                del checks[name]["final"]
    if hook_secs is not None:
        gate = [n for n in timed if not checks[n].get("final") and not checks[n].get("defer")]
        while gate and sum(timed[n] for n in gate) > hook_secs:
            longest = max(gate, key=timed.get)
            checks[longest]["defer"] = True
            gate.remove(longest)


def placed(check, parallel=False):
    where = "final" if check.get("final") else "deferred" if check.get("defer") else "gate"
    return where + (", heavy" if check.get("heavy") else "") + (
        ", parallel" if parallel and runners.light(check) else "")


def report(results, final, together=None):
    lines = []
    for name, res in results.items():
        kind = res["kind"]
        if kind == "ok":
            lines.append(f"{name}: ok ({res['seconds']:.1f}s) {placed(final['checks'][name], 'parallel' in final)}")
        elif kind == "kept":
            lines.append(f"{name}: kept, {res['reason']}")
        else:
            extra = f"; propose {res['propose_runner']}" if "propose_runner" in res else ""
            lines.append(f"{name}: excluded ({kind}): {res['reason']}{extra}")
    if together and "parallel" in final:
        lines.append(f"parallel: {final['parallel']} (the light checks passed while running together)")
    elif together and together["disturbed"]:
        lines.append(f"parallel: off ({', '.join(together['disturbed'])} passed alone and not while the others ran)")
    elif together and unproven(final, together):
        lines.append(f"parallel: off ({', '.join(unproven(final, together))} did not run here beside the others)")
    lines.append(f"final adapter: {len(final['checks'])} checks, {len(final.get('excluded', {}))} excluded")
    return lines


def read_adapter(path):
    try:
        data = json.loads(Path(path).read_text())
    except (OSError, ValueError) as e:
        die(f"cannot read adapter {path}: {e}")
    errors = validate(data)
    if errors:
        die("invalid adapter " + str(path) + ":\n" + "\n".join(errors))
    return data


def boot_entries(adapter):
    boot = adapter.get("bootstrap", [])
    return [boot] if isinstance(boot, dict) else boot


def cmd_detect(a):
    adapter = propose(a.root)
    errors = validate(adapter)
    if errors:
        print("\n".join(errors), file=sys.stderr)
        print(dumps(adapter), end="")
        return 1
    print(dumps(adapter), end="")
    return 0


def cmd_calibrate(a):
    root = Path(a.root).resolve()
    adapter = read_adapter(a.adapter)
    results, together = calibrate_checks(root, adapter["checks"], set(a.skip or []), a.heavy_secs,
                                          boot_entries(adapter) if a.bootstrap else (), set(a.keep or []))
    final = finalize(adapter, results, tracked_files(root), a.final_secs, a.hook_secs, together)
    measured = practice_measures.calibrate(root, adapter.get("measures") or {}, set(a.skip or []))
    final = practice_measures.finalize(final, measured)
    print("\n".join(report(results, final, together) + practice_measures.report(measured)))
    errors = validate(final)
    if errors:
        print("final adapter is not valid:\n" + "\n".join(errors), file=sys.stderr)
        return 1
    if a.out:
        save(a.out, final)
    else:
        print("adapter:")
        print(dumps(final), end="")
    if a.write:
        save(root / DEFAULT_PATH, final)
        print(f"wrote {root / DEFAULT_PATH}")
    return 0


def register(sub):
    p = sub.add_parser("setup", help="propose and calibrate an adapter")
    actions = p.add_subparsers(dest="setup_action", required=True)
    d = actions.add_parser("detect", help="print a proposed adapter as JSON")
    d.add_argument("--root", default=".")
    d.set_defaults(func=cmd_detect)
    c = actions.add_parser("calibrate", help="run every check and measure twice on a clean HEAD in a throwaway worktree")
    c.add_argument("--root", required=True)
    c.add_argument("--adapter", required=True)
    c.add_argument("--out")
    c.add_argument("--heavy-secs", type=float, default=60.0, help="a check slower than this takes the machine-wide heavy lock")
    c.add_argument("--final-secs", type=float, default=300.0,
                   help="a check slower than this runs only in lng final, when faster checks watch every path it watches")
    c.add_argument("--hook-secs", type=float, default=300.0,
                   help="the gate checks together fit this, or the longest of them are deferred to lng recheck")
    c.add_argument("--skip", action="append")
    c.add_argument("--keep", action="append", help="keep this check as a gate without running it here")
    c.add_argument("--bootstrap", action="store_true", help="run the adapter's bootstrap commands in the throwaway worktree first (may touch the network)")
    c.add_argument("--write", action="store_true", help=f"write {DEFAULT_PATH} in the root")
    c.set_defaults(func=cmd_calibrate)
