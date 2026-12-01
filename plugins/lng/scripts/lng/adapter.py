import json
import re
import string
from pathlib import Path

from .common import die, load, matches, out

RUNNER_RE = re.compile(r"^(local|manual|remote:ssh:[A-Za-z0-9._-]+|remote:ci:[A-Za-z0-9._-]+)$")
MODES = ("none", "required", "mutation")
LANGS = ("en", "ru")
DEFAULT_PATH = ".claude/lng.json"
DEFAULT_HOLD = [DEFAULT_PATH, ".claude/lng/practice/**"]


def path_for(project_dir):
    return Path(project_dir) / DEFAULT_PATH


def load_adapter(path):
    data = load(path)
    if data is None:
        die(f"no adapter at {path}: run /lng:setup")
    errors = validate(data)
    if errors:
        die("invalid adapter " + str(path) + ":\n" + "\n".join(errors))
    return data


def _strings(value):
    return isinstance(value, list) and all(isinstance(v, str) and v for v in value)


def validate(a):
    errors = []
    if not isinstance(a, dict):
        return ["adapter: must be a JSON object"]
    if a.get("version") != 1:
        errors.append("version: must be 1")
    if a.get("language", "en") not in LANGS:
        errors.append(f"language: one of {', '.join(LANGS)}")
    checks = a.get("checks")
    if not isinstance(checks, dict) or not checks:
        errors.append("checks: a non-empty object of named checks")
        checks = {}
    services = a.get("services") or {}
    if not isinstance(services, dict):
        errors.append("services: an object")
        services = {}
    if "parallel" in a and (isinstance(a["parallel"], bool) or not isinstance(a["parallel"], int) or a["parallel"] < 1):
        errors.append("parallel: how many light checks may run at once, a whole number from 1")
    if "advisor" in a and not isinstance(a["advisor"], bool):
        errors.append("advisor: true or false; absent means on, and the advisor is always Fable")
    for name, c in checks.items():
        where = f"checks.{name}"
        if not isinstance(c, dict):
            errors.append(f"{where}: an object")
            continue
        runner = c.get("runner", "local")
        if not isinstance(runner, str) or not RUNNER_RE.match(runner):
            errors.append(f"{where}.runner: local, manual, remote:ssh:<host> or remote:ci:<name>")
        if runner == "manual":
            if not isinstance(c.get("ask"), str) or not c["ask"].strip():
                errors.append(f"{where}.ask: a manual check needs the question for the person")
        elif not isinstance(c.get("cmd"), str) or not c["cmd"].strip():
            errors.append(f"{where}.cmd: a non-empty command")
        if "when" in c and not _strings(c["when"]):
            errors.append(f"{where}.when: a list of path masks")
        if "timeout" in c and (not isinstance(c["timeout"], int) or c["timeout"] <= 0):
            errors.append(f"{where}.timeout: a positive number of seconds")
        for flag in ("heavy", "suite", "pure", "defer", "final"):
            if flag in c and not isinstance(c[flag], bool):
                errors.append(f"{where}.{flag}: true or false")
        if c.get("final") is True and runner != "local":
            errors.append(f"{where}.final: a final check runs locally in lng final, not through {runner}")
        if "inputs" in c and not _strings(c["inputs"]):
            errors.append(f"{where}.inputs: a list of path masks")
        if "covers" in c and not (_strings(c["covers"]) and all(n in checks and n != name for n in c["covers"])):
            errors.append(f"{where}.covers: a list of other check names")
        elif c.get("final") is not True:
            errors += [f"{where}.covers: {n} is final, and a check outside lng final cannot cover it: it would never run"
                       for n in c.get("covers", []) if isinstance(checks[n], dict) and checks[n].get("final") is True]
        if "env" in c and not (isinstance(c["env"], dict) and all(isinstance(v, str) for v in c["env"].values())):
            errors.append(f"{where}.env: an object of strings")
        for s in c.get("services", []):
            if s not in services:
                errors.append(f"{where}.services: unknown service {s}")
    for name in a.get("always", []):
        if name not in checks:
            errors.append(f"always: unknown check {name}")
    for name, s in services.items():
        if not isinstance(s, dict) or not isinstance(s.get("up"), str) or not isinstance(s.get("health"), str):
            errors.append(f"services.{name}: needs up and health commands")
            continue
        if "down" in s and (not isinstance(s["down"], str) or not s["down"].strip()):
            errors.append(f"services.{name}.down: a non-empty command")
        for field in ("timeout", "health_timeout"):
            if field in s and (not isinstance(s[field], int) or isinstance(s[field], bool) or s[field] <= 0):
                errors.append(f"services.{name}.{field}: a positive number of seconds")
        if "shared" in s and not isinstance(s["shared"], bool):
            errors.append(f"services.{name}.shared: true or false")
    boot = a.get("bootstrap", [])
    if isinstance(boot, dict):
        boot = [boot]
    if not isinstance(boot, list) or not all(isinstance(b, dict) and isinstance(b.get("cmd"), str) for b in boot):
        errors.append("bootstrap: a list of {when, cmd, creates}")
        boot = []
    for i, b in enumerate(boot):
        if "when" in b and not _strings(b["when"]):
            errors.append(f"bootstrap[{i}].when: a list of path masks")
        if "creates" not in b and "when" not in b:
            errors.append(f"bootstrap[{i}]: needs creates or when")
        c = b.get("creates")
        if "creates" in b and (not isinstance(c, str) or not c or c.startswith("/") or c == "." or ".." in c.split("/")):
            errors.append(f"bootstrap[{i}].creates: a path inside the worktree")
    lanes = a.get("lanes") or {}
    for key in ("hold", "wide", "exclusive"):
        if key in lanes and not _strings(lanes[key]):
            errors.append(f"lanes.{key}: a list of path masks")
    if "wide_files" in lanes and not isinstance(lanes["wide_files"], int):
        errors.append("lanes.wide_files: a number")
    tests = a.get("tests")
    if tests is not None:
        if not isinstance(tests, dict):
            errors.append("tests: an object")
        else:
            if not _strings(tests.get("patterns", [])) or not tests.get("patterns"):
                errors.append("tests.patterns: a non-empty list of masks for test files")
            if not isinstance(tests.get("run"), str) or "{files}" not in tests.get("run", ""):
                errors.append("tests.run: a command with {files}")
            from .integrity import validate_tests
            errors += validate_tests(tests)
            m = tests.get("mutation")
            if m is not None and not (isinstance(m, dict) and isinstance(m.get("threshold", 0.8), (int, float))
                                      and 0 <= m.get("threshold", 0.8) <= 1):
                errors.append("tests.mutation: {tool, threshold 0..1}")
            if "stubs" in tests and not _strings(tests["stubs"]):
                errors.append("tests.stubs: a list of stub body forms")
    errors += validate_remotes(a)
    from .practice import validate_adapter
    errors += validate_adapter(a.get("practice"))
    errors += validate_measures(a.get("measures"))
    return errors


MEASURE_KEYS = {"cmd", "parse", "better", "tolerance", "when", "timeout", "runner"}
MEASURE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
PERCENT = re.compile(r"^\s*\d+(?:\.\d+)?\s*%\s*$")


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def validate_measures(measures):
    """Errors of `measures: {name: {cmd, parse, better, tolerance?, when?, timeout?, runner?}}` (spec 13.8)."""
    if measures is None:
        return []
    if not isinstance(measures, dict):
        return ["measures: an object of named measures"]
    errors = []
    for name, m in measures.items():
        where = f"measures.{name}"
        if not MEASURE_NAME.match(name) or name == "suppressions":
            errors.append(f"{where}: a plain name (letters, digits, . _ -), not the built-in suppressions")
        if not isinstance(m, dict):
            errors.append(f"{where}: an object")
            continue
        errors += [f"{where}.{k}: unknown key" for k in sorted(set(m) - MEASURE_KEYS)]
        if not isinstance(m.get("cmd"), str) or not m["cmd"].strip():
            errors.append(f"{where}.cmd: a non-empty command")
        parse = m.get("parse")
        try:
            if not isinstance(parse, str) or "value" not in re.compile(parse).groupindex:
                errors.append(f"{where}.parse: a regex with a (?P<value>...) group")
        except re.error as e:
            errors.append(f"{where}.parse: not a valid regex: {e}")
        if m.get("better") not in ("lower", "higher"):
            errors.append(f"{where}.better: lower or higher")
        tol = m.get("tolerance", 0)
        if not ((_number(tol) and tol >= 0) or (isinstance(tol, str) and PERCENT.match(tol))):
            errors.append(f"{where}.tolerance: a number of at least 0, or a percent of the base such as \"5%\"")
        if m.get("when", "gate") not in ("gate", "final"):
            errors.append(f"{where}.when: gate or final")
        if "timeout" in m and not (_number(m["timeout"]) and m["timeout"] > 0):
            errors.append(f"{where}.timeout: a positive number of seconds")
        runner = m.get("runner", "local")
        if not isinstance(runner, str) or not RUNNER_RE.match(runner) or runner == "manual":
            errors.append(f"{where}.runner: local, remote:ssh:<host> or remote:ci:<name> (a manual check has no value)")
    return errors


def validate_remotes(a):
    errors = []
    remotes = a.get("remotes", {})
    if not isinstance(remotes, dict):
        return ["remotes: an object of ssh host names"]
    for host, r in remotes.items():
        if not re.match(r"^[A-Za-z0-9][A-Za-z0-9._-]*$", host):
            errors.append(f"remotes.{host}: a host name from ~/.ssh/config")
        elif not isinstance(r, dict):
            errors.append(f"remotes.{host}: an object")
        elif "fetch" in r and not (isinstance(r["fetch"], str) and r["fetch"].strip() and not r["fetch"].startswith("-")):
            errors.append(f"remotes.{host}.fetch: a git remote the host can reach")
    for name, c in (a.get("checks") or {}).items():
        runner = c.get("runner") if isinstance(c, dict) else None
        if isinstance(runner, str) and runner.startswith("remote:ssh:") and not runner[11:12].isalnum():
            errors.append(f"checks.{name}.runner: a host name from ~/.ssh/config, not an option")
    return errors + validate_ci(a.get("ci", {}))


def validate_ci(ci):
    if not isinstance(ci, dict):
        return ["ci: an object of ci names"]
    errors = []
    for name, c in ci.items():
        where = f"ci.{name}"
        if not isinstance(c, dict):
            errors.append(f"{where}: an object")
            continue
        if not re.match(r"^[A-Za-z0-9][A-Za-z0-9._-]*$", name):
            errors.append(f"{where}: a plain name")
        if not isinstance(c.get("allow_push"), bool):
            errors.append(f"{where}.allow_push: true or false (true lets lng push commits to the remote)")
        if not isinstance(c.get("remote"), str) or not re.match(r"^[A-Za-z0-9][A-Za-z0-9._-]*$", c["remote"]):
            errors.append(f"{where}.remote: the name of a git remote")
        for key in ("status", "log"):
            if key in c or key == "status":
                errors += _template(f"{where}.{key}", c.get(key))
        if "poll" in c and (isinstance(c["poll"], bool) or not isinstance(c["poll"], (int, float)) or c["poll"] <= 0):
            errors.append(f"{where}.poll: a positive number of seconds")
    return errors


def _template(where, value):
    if not isinstance(value, str) or not value.strip():
        return [f"{where}: a command template"]
    try:
        names = {n for _, n, _, _ in string.Formatter().parse(value) if n is not None}
    except ValueError:
        return [f"{where}: unbalanced braces"]
    bad = sorted(names - {"ref", "sha", "run", "unit", "job", "remote"})
    return [f"{where}: unknown placeholder {', '.join(bad)} (use ref, sha, run, unit, job, remote)"] if bad else []


def select_checks(adapter, files, extra=(), final=False):
    """The checks for these changed files. `final` checks are selected only for `lng final`, and are dropped
    before `covers` is applied, so a final suite does not take the suite it covers away from the gate."""
    names = list(adapter.get("always", []))
    for name, check in adapter["checks"].items():
        if name not in names and matches_any(files, check.get("when", [])):
            names.append(name)
    if not final:
        names = [n for n in names if not adapter["checks"][n].get("final")]
    covered = {c for n in names for c in adapter["checks"][n].get("covers", [])}
    checks = [dict(adapter["checks"][n], name=n) for n in names if n not in covered]
    checks.sort(key=lambda c: bool(c.get("heavy")))
    checks += [{"name": f"unit-{i + 1}", "cmd": c, "timeout": 1800} for i, c in enumerate(extra)]
    return checks


def matches_any(files, patterns):
    return any(matches(f, patterns) for f in files)


def hold_masks(adapter):
    return DEFAULT_HOLD + list((adapter.get("lanes") or {}).get("hold", []))


def lane(adapter, files):
    lanes = adapter.get("lanes") or {}
    if matches_any(files, hold_masks(adapter)):
        return 3
    if len(files) > lanes.get("wide_files", 25) or matches_any(files, lanes.get("wide", [])):
        return 2
    return 1


def planned_lane(adapter, unit):
    """The default hold paths plan lane 3 only for a scope that names `.claude/`: a wildcard scope such as `**/*.md`
    would otherwise overlap them in every project. The gate's `lane` still holds any real change to them."""
    from .common import literal_prefix, overlap
    lanes = adapter.get("lanes") or {}
    scope = unit.get("scope", [])
    hit = lambda masks, among=scope: any(overlap(s, p) for s in among for p in masks)
    named = [s for s in scope if literal_prefix(s).startswith(".claude/")]
    held = hit(list(lanes.get("hold", []))) or hit(DEFAULT_HOLD, named)
    value = 3 if held else 2 if hit(lanes.get("wide", [])) else 1
    if unit.get("risk") == "risky":
        value = max(value, 2)
    return value


def drift(adapter, tracked):
    stale = []
    for name, check in adapter["checks"].items():
        for mask in check.get("when", []):
            if not any(matches(f, [mask]) for f in tracked):
                stale.append(f"checks.{name}.when: {mask} matches no tracked file")
    return stale


def unguarded(adapter, files=None):
    """Paths that only `final` checks watch: units that change them reach the integration branch unchecked.
    With the project's files the answer is exact; without them two masks that overlap count as guarded."""
    from .common import overlap
    checks = adapter["checks"]
    gate = [c for c in checks.values() if not c.get("final")]
    gate_always = [n for n in adapter.get("always", []) if not checks[n].get("final")]
    if gate_always:
        return []
    gate_masks = [m for c in gate for m in c.get("when", [])]
    lines = []
    for name, check in checks.items():
        if not check.get("final"):
            continue
        if name in adapter.get("always", []):
            bare = None if files is None else [f for f in files if not matches(f, gate_masks)]
            if bare is None:
                lines.append(f"checks.{name}: final and always, and no gate check is in always")
            elif bare:
                lines.append(f"checks.{name}: final and always, and {len(bare)} files have no gate check "
                             f"(for example {bare[0]})")
        for mask in check.get("when", []):
            if files is None:
                if not any(overlap(mask, g) for g in gate_masks):
                    lines.append(f"checks.{name}.when: {mask} has no gate check, only this final one")
                continue
            bare = [f for f in files if matches(f, [mask]) and not matches(f, gate_masks)]
            if bare:
                lines.append(f"checks.{name}.when: {mask} has no gate check for {len(bare)} files, only this final one "
                             f"(for example {bare[0]})")
    return lines


def tracked_files(root):
    return [f for f in out(root, "ls-files").splitlines() if f]


GIT_CALL = re.compile(r"""["']git["']|\bgit\s+(?:init|commit|rev-parse|log|add|show|diff|status|worktree)\b""")


def git_tests(adapter, root, files):
    """Test files that call git. The gate runs the tests in a tree without .git unless `tests.git` is true."""
    cfg = adapter.get("tests") or {}
    if not isinstance(cfg, dict) or cfg.get("git") or not cfg.get("patterns"):
        return []
    hits = []
    for f in (f for f in files if matches(f, cfg["patterns"])):
        try:
            if GIT_CALL.search((Path(root) / f).read_text(errors="ignore")):
                hits.append(f)
        except OSError:
            continue
    if not hits:
        return []
    return [f"{len(hits)} test files call git ({', '.join(hits[:3])}): the gate runs tests in a tree without .git; "
            "if they need the repository, set tests.git: true"]


def cmd_check(a):
    data = load(a.path)
    if data is None:
        die(f"no file {a.path}")
    errors = validate(data)
    if errors:
        print("\n".join(errors))
        return 1
    from .practice import check_project
    entries, problems = check_project(Path(a.path).resolve().parent / "lng" / "practice", data)
    if problems:
        print("\n".join(problems))
        return 1
    root = Path(a.path).resolve().parent.parent
    files = tracked_files(root) if (root / ".git").exists() else None
    for line in drift(data, files) if files is not None else []:
        print("drift: " + line)
    for line in unguarded(data, files):
        print("warning: " + line)
    for line in git_tests(data, root, files or []):
        print("warning: " + line)
    project = sum(e["layer"] == "project" for e in entries)
    print(f"adapter ok: {len(data['checks'])} checks, practice {len(entries) - project} base and {project} project entries")
    return 0


def register(sub):
    p = sub.add_parser("adapter", help="validate an adapter")
    p.add_argument("action", choices=["check"])
    p.add_argument("path", nargs="?", default=DEFAULT_PATH)
    p.set_defaults(func=cmd_check)


def dumps(adapter):
    return json.dumps(adapter, ensure_ascii=False, indent=2) + "\n"
