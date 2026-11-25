import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from . import packs
from .adapter import DEFAULT_PATH, dumps, validate
from .common import die, git, save
from .runners import shell

DOC_FILES = ("AGENTS.md", "README.md")
CI_DIRS = (".github/workflows", ".gitea/workflows")
BLOCK_MARKERS = ("|", "|-", "|+", ">", ">-", ">+")
CHECK_WORDS = re.compile(r"\b(test|tests|lint|clippy|fmt|build|check|typecheck|tsc|pytest|ruff|mypy|vitest|jest|eslint)\b")
NOISE = re.compile(r"^(sudo|apt|apt-get|brew|pip|pip3|curl|wget|echo|cd|rustup|mkdir|export|git|docker|source|set)\b"
                   r"|^(npm|pnpm|yarn)\s+(ci|install|i|add|publish)\b|^uv\s+(sync|pip|tool)\b|^(pipx|cargo\s+install)\b|\b(pip3?|pipx)\s+install\b|(?<![-\w])(publish|deploy|release|push)\b")
SUITE_WORDS = re.compile(r"\b(test|tests|pytest|jest|vitest)\b")
PLACEHOLDER = re.compile(r"^<.*>$")
HEADING = re.compile(r"^#+\s*(.*)$")
SECTION = re.compile(r"check|test|verif", re.I)
PKG_MANAGERS = ("npm", "pnpm", "yarn")


def stack_packs():
    found = []
    for name in packs.names():
        pack = packs.load_pack(name)
        if pack and "setup" in pack:
            found.append(pack["setup"])
    return found


def marker_hit(root, markers):
    for marker in markers:
        hits = sorted(root.glob(marker)) if "*" in marker else [root / marker]
        for hit in hits:
            if hit.exists():
                return hit.name
    return None


def package_scripts(root):
    try:
        data = json.loads((root / "package.json").read_text())
    except (OSError, ValueError):
        return {}
    scripts = data.get("scripts") if isinstance(data, dict) else None
    return scripts if isinstance(scripts, dict) else {}


def rule_ok(root, rule):
    if "script" in rule:
        text = package_scripts(root).get(rule["script"])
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
    uproject = sorted(root.glob("*.uproject"))
    out["project"] = uproject[0].stem if uproject else ""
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
        if rules and not any(rule_ok(root, r) for r in rules):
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
            found.append({"when": [manager["lock"], "package.json"], "cmd": manager["bootstrap"],
                          "creates": pack.get("bootstrap_creates", "node_modules")})
            break
    return found


def family(cmd):
    words = cmd.split()
    while words and "=" in words[0] and not words[0].startswith("-"):
        words = words[1:]
    for lead in (["uv", "run"], ["poetry", "run"], ["npx"], ["python3", "-m"], ["python", "-m"]):
        if words[:len(lead)] == lead:
            words = words[len(lead):]
    if len(words) > 1 and words[0] in PKG_MANAGERS and words[1] != "run":
        words = [words[0], "run"] + words[1:]
    keep = 3 if len(words) > 1 and words[0] in PKG_MANAGERS else 2
    head = []
    for w in words[:keep]:
        if w.startswith("-"):
            break
        head.append(w)
    return " ".join(head)


def is_check_command(cmd):
    return bool(cmd) and "${{" not in cmd and "<" not in cmd and bool(CHECK_WORDS.search(cmd)) and not NOISE.search(cmd)


def run_lines(text):
    lines = text.splitlines()
    found, i = [], 0
    while i < len(lines):
        line = lines[i]
        m = re.match(r"^(\s*)(- )?run:\s*(.*?)\s*$", line)
        i += 1
        if not m:
            continue
        key_indent = len(m.group(1)) + (2 if m.group(2) else 0)
        value = m.group(3)
        if value in BLOCK_MARKERS:
            folded = value.startswith(">")
            block = []
            while i < len(lines) and (not lines[i].strip() or len(lines[i]) - len(lines[i].lstrip()) > key_indent):
                block.append(lines[i].strip())
                i += 1
            lines_ = join_continuations(block)
            found += [" ".join(lines_)] if folded and lines_ else lines_
        elif value and not value.startswith("#"):
            found.append(clean_value(value))
    return found


def clean_value(value):
    value = re.sub(r"\s+#.*$", "", value).strip()
    if len(value) > 1 and value[0] == value[-1] and value[0] in "'\"":
        value = value[1:-1]
    return value


def join_continuations(lines):
    out, pending = [], ""
    for line in lines:
        if not line or line.startswith("#"):
            continue
        if line.endswith("\\"):
            pending += line[:-1].rstrip() + " "
            continue
        out.append(pending + line)
        pending = ""
    if pending:
        out.append(pending.strip())
    return out


def ci_commands(root):
    found = []
    for folder in CI_DIRS:
        for path in sorted((root / folder).glob("*.y*ml")):
            rel = path.relative_to(root).as_posix()
            found += [(c, f"ci:{rel}") for c in run_lines(path.read_text(errors="replace"))]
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
                if cmd and not cmd.startswith("#"):
                    found.append((cmd, f"docs:{name}"))
            elif not fenced and HEADING.match(line):
                section = HEADING.match(line).group(1)
    return found


def slug(cmd):
    return re.sub(r"[^a-z0-9]+", "-", cmd.lower()).strip("-")[:32].strip("-")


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


def propose(root):
    root = Path(root)
    checks, boot = {}, []
    lanes = {"hold": [], "wide": [], "exclusive": []}
    tests = {}
    templates = {}
    default_when = []
    fallback_when = ["**"]
    for pack in stack_packs():
        marker = marker_hit(root, pack.get("detect", {}).get("markers", []))
        if not marker:
            continue
        names = variables(root, pack)
        for name, check in pack_checks(root, pack, names, f"marker:{marker}").items():
            templates.setdefault(family(check.get("cmd", name)), (unique(name, pack["stack"], templates_names(templates)), check))
        merge_lists(default_when, pack.get("when", []))
        boot += pack_bootstrap(root, pack, names)
        for key in lanes:
            merge_lists(lanes[key], pack.get("lanes", {}).get(key, []))
        add_tests(tests, fill(pack.get("tests", {}), names))
    for cmd, source in ci_commands(root) + doc_commands(root):
        if is_check_command(cmd) and cmd not in [c.get("cmd") for c in checks.values()]:
            claim(checks, templates, cmd, source, default_when or fallback_when)
    for _, (name, check) in templates.items():
        checks[unique(name, "stack", checks)] = check
    adapter = {"version": 1, "language": "en", "always": [], "checks": checks}
    if boot:
        adapter["bootstrap"] = boot
    adapter["lanes"] = {k: v for k, v in lanes.items() if v}
    if tests.get("patterns") and tests.get("run"):
        adapter["tests"] = tests
    return adapter


def templates_names(templates):
    return {name for name, _ in templates.values()}


def add_tests(tests, extra):
    if not extra:
        return
    merge_lists(tests.setdefault("patterns", []), extra.get("patterns", []))
    for key in ("run", "report", "static"):
        if key in extra:
            tests.setdefault(key, extra[key])


def claim(checks, templates, cmd, source, default_when):
    fam = family(cmd)
    if fam in templates:
        name, template = templates.pop(fam)
        checks[unique(name, "stack", checks)] = dict(template, cmd=cmd, source=source)
        return
    check = {"cmd": cmd, "when": list(default_when), "timeout": 1800, "source": source}
    if SUITE_WORDS.search(cmd):
        check["suite"] = True
    checks[unique("ci-" + (slug(cmd) or "check"), "ci", checks)] = check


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


def calibrate_checks(root, checks, skip, heavy_secs, bootstrap=()):
    base = Path(tempfile.mkdtemp(prefix="lng-calibrate-"))
    wt = base / "wt"
    r = git(root, "worktree", "add", "--detach", str(wt), "HEAD")
    if r.returncode:
        shutil.rmtree(base, ignore_errors=True)
        die(f"cannot make a throwaway worktree at HEAD: {r.stderr.strip()}")
    results, hint = {}, runner_hint(root)
    try:
        failed = bootstrap_worktree(bootstrap, wt)
        if failed:
            print(failed)
        for name, check in checks.items():
            if name in skip:
                results[name] = {"kind": "skipped", "reason": "skipped by request"}
            elif not runs_here(check):
                results[name] = {"kind": "kept", "reason": f"not run here: runner {check.get('runner', 'local')}"}
            elif unset_env(check):
                results[name] = {"kind": "env", "reason": "env not filled: " + ", ".join(unset_env(check))}
            else:
                results[name] = judge(name, check, [measure(check, wt), measure(check, wt)], heavy_secs, hint)
    finally:
        git(root, "worktree", "remove", "--force", str(wt))
        shutil.rmtree(base, ignore_errors=True)
    return results


def finalize(adapter, results):
    final = json.loads(json.dumps(adapter))
    excluded = {}
    for name, res in results.items():
        if res["kind"] == "ok":
            if res["heavy"]:
                final["checks"][name]["heavy"] = True
        elif res["kind"] not in ("kept",):
            excluded[name] = dict(res, cmd=final["checks"].pop(name).get("cmd", ""))
    final["always"] = [n for n in final.get("always", []) if n in final["checks"]]
    if excluded:
        final["excluded"] = excluded
    return final


def report(results, final):
    lines = []
    for name, res in results.items():
        kind = res["kind"]
        if kind == "ok":
            lines.append(f"{name}: ok ({res['seconds']:.1f}s)" + (" heavy" if res["heavy"] else ""))
        elif kind == "kept":
            lines.append(f"{name}: kept, {res['reason']}")
        else:
            extra = f"; propose {res['propose_runner']}" if "propose_runner" in res else ""
            lines.append(f"{name}: excluded ({kind}): {res['reason']}{extra}")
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
    results = calibrate_checks(root, adapter["checks"], set(a.skip or []), a.heavy_secs,
                                boot_entries(adapter) if a.bootstrap else ())
    final = finalize(adapter, results)
    print("\n".join(report(results, final)))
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
    c = actions.add_parser("calibrate", help="run every check twice on a clean HEAD in a throwaway worktree")
    c.add_argument("--root", required=True)
    c.add_argument("--adapter", required=True)
    c.add_argument("--out")
    c.add_argument("--heavy-secs", type=float, default=60.0)
    c.add_argument("--skip", action="append")
    c.add_argument("--bootstrap", action="store_true", help="run the adapter's bootstrap commands in the throwaway worktree first (may touch the network)")
    c.add_argument("--write", action="store_true", help=f"write {DEFAULT_PATH} in the root")
    c.set_defaults(func=cmd_calibrate)
