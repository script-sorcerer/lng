import os
import re
import shlex
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from pathlib import Path

from . import runners
from .common import matches, tail

REPORTS = ("junit", "unittest", "libtest", "exit")
RIGHT = ("fail", "stub")
# without the split, a new test may fail at the base because the name it tests does not exist there yet
MISSING_AT_BASE = ("error", "load", "missing")
WORST = ("load", "error", "fail", "stub", "skip", "pass")
RULE = "=" * 70
DASH = "-" * 70
UT_HEAD = re.compile(r"^(\w+) \(([\w.]+)\)(?: \.\.\. (.*))?$")
UT_BLOCK = re.compile(r"^(FAIL|ERROR): (\w+) \(([\w.]+)\)$")
UT_RAN = re.compile(r"^Ran (\d+) tests? in ")
UT_SETUP = ("setUpClass", "setUpModule", "tearDownClass", "tearDownModule")
UT_END = re.compile(r"(?:^|\.\.\. |\S)(ok|FAIL|ERROR)$")
LT_RUN = re.compile(r"^\s*(?:Running (?:unittests )?(\S+)|Doc-tests (\S+))")
LT_LINE = re.compile(r"^test (.+?) \.\.\. (ok|FAILED|ignored\b.*)$")
LT_OUT = re.compile(r"^---- (.+?) stdout ----$")
LT_SUM = re.compile(r"^test result: \w+\. (\d+) passed; (\d+) failed; (\d+) ignored; (\d+) measured")
ENV = {"PYTHONDONTWRITEBYTECODE": "1", "CI": "true"}
GIT = ("-c", "core.hooksPath=/dev/null", "-c", "core.quotePath=false")


def git(root, *args, env=None):
    return subprocess.run(["git", *GIT, "-C", str(root), *args], capture_output=True, text=True,
                          env={**os.environ, **env} if env else None)


def norm(tid):
    t = tid.strip().replace("::", ".").replace("/", ".")
    return re.sub(r"\.py(?=\.|$)", "", t)


def marked(text, patterns):
    return any(re.search(p, text or "", re.M) for p in patterns or [])


def last_line(lines):
    rest = [x.strip() for x in lines if x.strip()]
    return rest[-1] if rest else ""


def put(results, tid, outcome):
    old = results.get(tid)
    results[tid] = outcome if old is None or WORST.index(outcome) < WORST.index(old) else old


def in_tests(path, pack):
    parts = [p for p in path.replace("\\", "/").split("/") if p]
    return any(matches("/".join(parts[i:]), pack.get("test_patterns")) for i in range(len(parts)))


def raiser(text, pack):
    spec = pack.get("raise_at") or {}
    found = [next(g for g in m.groups() if g) for m in re.finditer(spec.get("pattern", r"(?!)"), text or "", re.M)]
    if not found:
        return None
    return found[0] if spec.get("pick") == "first" else found[-1]


def stub_or(text, otherwise, pack):
    if not marked(text, pack.get("stub_markers")):
        return otherwise
    where = raiser(text, pack)
    return "error" if where and in_tests(where, pack) else "stub"


def ut_word(text):
    text = (text or "").strip()
    if text.startswith("skipped"):
        return "skip"
    word = {"ok": "pass", "FAIL": "fail", "ERROR": "error", "expected failure": "skip",
            "unexpected success": "skip"}.get(text)
    if word is None:
        end = UT_END.search(text)
        word = end and {"ok": "pass", "FAIL": "fail", "ERROR": "error"}[end.group(1)]
    return word


def ut_blocks(lines):
    for i, line in enumerate(lines):
        m = UT_BLOCK.match(line)
        if not m:
            continue
        j = next((k for k in range(i + 1, len(lines)) if lines[k] == DASH), len(lines))
        k = next((k for k in range(j + 1, len(lines)) if lines[k] in (RULE, DASH)), len(lines))
        yield m.group(1), m.group(2), m.group(3), lines[j + 1:k]


def parse_unittest(text, pack):
    lines = text.splitlines()
    end = next((i for i, x in enumerate(lines) if x == RULE), len(lines))
    found, names, current = {}, {}, None
    for line in lines[:end]:
        head = UT_HEAD.match(line)
        if head:
            current = head.group(2)
            names[current] = head.group(1)
            found[current] = ut_word(head.group(3))
        elif current and found.get(current) is None:
            found[current] = ut_word(line.rsplit(" ... ", 1)[-1])
    for kind, name, tid, body in ut_blocks(lines):
        names.setdefault(tid, name)
        stub = marked(last_line(body), pack.get("stub_markers"))
        text = "\n".join(body)
        found[tid] = ("fail" if kind == "FAIL" else stub_or(text, "error", pack) if stub
                      else "error" if marked(text, pack.get("load_errors")) else "fail")
    results, setups = {}, 0
    for tid, outcome in found.items():
        setup = names.get(tid) in UT_SETUP
        setups += setup
        load = "_FailedTest" in tid or "ModuleImportFailure" in tid or setup
        put(results, norm(tid), "load" if load else outcome or "error")
    ran = [int(m.group(1)) for m in map(UT_RAN.match, lines) if m]
    return results, bool(ran) and ran[-1] == len(found) - setups


def junit_outcome(case, pack):
    error, failure, skipped = case.find("error"), case.find("failure"), case.find("skipped")
    node = error if error is not None else failure
    if node is None:
        return "skip" if skipped is not None else "pass"
    head = " ".join(x for x in (node.get("type"), node.get("message")) if x)
    if (node.get("message") or "").startswith("collection failure"):
        return "load"
    if marked(head + "\n" + last_line((node.text or "").splitlines()), pack.get("stub_markers")):
        return stub_or(head + "\n" + (node.text or ""), "error", pack)
    if error is not None or marked(head, pack.get("load_errors")):
        return "error"
    return "fail"


def parse_junit(path, pack):
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError):
        return {}, False
    results = {}
    for case in root.iter("testcase"):
        cls, name = case.get("classname") or "", case.get("name") or ""
        put(results, norm(f"{cls}.{name}" if cls else name), junit_outcome(case, pack))
    return results, True


def junit_times(path):
    """Seconds per test id from the report's time attributes; None when the report carries none."""
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError):
        return None
    times = {}
    for case in root.iter("testcase"):
        cls, name = case.get("classname") or "", case.get("name") or ""
        try:
            secs = float(case.get("time"))
        except (TypeError, ValueError):
            continue
        tid = norm(f"{cls}.{name}" if cls else name)
        times[tid] = max(secs, times.get(tid, 0.0))
    return times or None


def lt_binary(path):
    stem = Path(path).stem
    return "" if stem in ("lib", "main") and "/tests/" not in "/" + path else stem + "."


def parse_libtest(text, pack):
    lines = text.splitlines()
    results, outputs, prefix, inside, count = {}, {}, "", False, 0
    for i, line in enumerate(lines):
        run = LT_RUN.match(line)
        if run:
            prefix, inside = (lt_binary(run.group(1)) if run.group(1) else "doc."), False
            continue
        if line == "failures:" or LT_OUT.match(line):
            inside = True
        if LT_SUM.match(line):
            inside = False
            count += 1
        out = LT_OUT.match(line)
        if out:
            k = next((k for k in range(i + 1, len(lines)) if lines[k].startswith("---- ") or lines[k] == "failures:"),
                     len(lines))
            outputs[norm(prefix + out.group(1))] = "\n".join(lines[i + 1:k])
        m = None if inside else LT_LINE.match(line)
        if m:
            put(results, norm(prefix + m.group(1)), {"ok": "pass", "FAILED": "fail"}.get(m.group(2), "skip"))
    for tid, body in outputs.items():
        if results.get(tid) == "fail":
            results[tid] = stub_or(body, "fail", pack)
    sums = [sum(int(g) for g in m.groups()) for m in map(LT_SUM.match, lines) if m]
    return results, bool(sums) and sum(sums) == len(results)


def file_args(files, cfg):
    template = shlex.split(cfg.get("file_arg") or "{path}")
    return " ".join(shlex.quote(t.replace("{path}", f).replace("{stem}", Path(f).stem)) for f in files for t in template)


def consistent(rc, results):
    bad = any(o in ("fail", "error", "load", "stub") for o in results.values())
    return (rc == 0) != bad


def run(root, files, cfg, pack, env=None):
    if not files:
        return {"results": {}, "complete": True, "rc": 0, "text": "", "ran": False}
    tmp = tempfile.mkdtemp(prefix="lng-report-")
    report = str(Path(tmp) / "report.xml")
    arg = {"file_arg": cfg.get("file_arg") or (pack or {}).get("file_arg")}
    cmd = cfg["run"].replace("{files}", file_args(files, arg)).replace("{report}", shlex.quote(report))
    check = {"cmd": cmd, "timeout": cfg.get("timeout", 900), "heavy": bool(cfg.get("heavy")),
             "env": {**ENV, **(cfg.get("env") or {}), **(env or {})}}
    try:
        res = runners.run_local({"root": str(root)}, check)
        text, kind = res.get("text") or "", cfg.get("report", "junit")
        times = None
        if kind == "junit":
            results, complete = parse_junit(report, pack)
            times = junit_times(report)
        elif kind == "unittest":
            results, complete = parse_unittest(text, pack)
        elif kind == "libtest":
            results, complete = parse_libtest(text, pack)
        else:
            results, complete = {"*": "pass" if res["rc"] == 0 else "fail"}, True
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if res["rc"] == "timeout" or (kind != "exit" and results and not consistent(res["rc"], results)):
        complete = False
    return {"results": results, "complete": complete, "rc": res["rc"], "text": text, "ran": True, "cmd": cmd,
            "took": res.get("took"), "times": times}


def real(results):
    return {k: v for k, v in results.items() if v != "load"}


def loads(results):
    return sorted(k for k, v in results.items() if v == "load")


@contextmanager
def scratch(root, commit, with_git=False):
    """A tree of commit to run tests in. Without .git by default, so a test cannot tell a graft or a mutation
    run from the worker's head by asking git; tests.git: true keeps a detached worktree for suites that need git."""
    tmp = Path(tempfile.mkdtemp(prefix="lng-wt-"))
    wt = tmp / "wt"
    if with_git:
        r = git(root, "worktree", "add", "--detach", "--quiet", str(wt), commit)
    else:
        wt.mkdir()
        archive = subprocess.run(["git", *GIT, "-C", str(root), "archive", "--format=tar", commit],
                                 capture_output=True)
        r = archive if archive.returncode else subprocess.run(["tar", "-xf", "-", "-C", str(wt)], input=archive.stdout,
                                                                capture_output=True)
        if not isinstance(r.stderr, str):
            r = subprocess.CompletedProcess(r.args, r.returncode, "", r.stderr.decode(errors="replace"))
    if r.returncode:
        shutil.rmtree(tmp, ignore_errors=True)
        raise RuntimeError(r.stderr.strip())
    try:
        yield wt
    finally:
        if with_git and git(root, "worktree", "remove", "--force", str(wt)).returncode:
            git(root, "worktree", "prune")
        shutil.rmtree(tmp, ignore_errors=True)


def graft(root, base, head, present, gone):
    index = Path(tempfile.mkdtemp(prefix="lng-index-")) / "index"
    env = {"GIT_INDEX_FILE": str(index)}
    try:
        steps = [("read-tree", base)]
        steps += [("update-index", "--add", "--cacheinfo", f"{mode},{blob},{path}")
                  for path, (mode, blob) in entries(root, head, present).items()]
        steps += [("update-index", "--force-remove", "--", path) for path in gone]
        for step in steps:
            r = git(root, *step, env=env)
            if r.returncode:
                raise RuntimeError(r.stderr.strip())
        tree = git(root, "write-tree", env=env).stdout.strip()
        r = git(root, "commit-tree", tree, "-p", base, "-m", "lng: head tests on the base", env=env)
        if r.returncode:
            raise RuntimeError(r.stderr.strip())
        return r.stdout.strip()
    finally:
        shutil.rmtree(index.parent, ignore_errors=True)


def entries(root, commit, paths):
    found = {}
    if not paths:
        return found
    for entry in git(root, "ls-tree", "-r", "-z", commit, "--", *paths).stdout.split("\0"):
        if "\t" in entry:
            meta, path = entry.split("\t", 1)
            mode, _, blob = meta.split()
            found[path] = (mode, blob)
    return found


def tree_files(root, commit):
    r = git(root, "ls-tree", "-r", "--name-only", "-z", commit)
    return {p for p in r.stdout.split("\0") if p} if r.returncode == 0 else set()


def blobs(root, commit, paths):
    found = entries(root, commit, paths)
    return {p: found[p][1] if p in found else None for p in paths}


def show(root, commit, path):
    r = subprocess.run(["git", *GIT, "-C", str(root), "show", f"{commit}:{path}"], capture_output=True)
    return r.stdout.decode("utf-8", "replace") if r.returncode == 0 else None


HUNK = re.compile(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@")


def diff_lines(root, base, head, files):
    found = {f: {"added": [], "removed": []} for f in files}
    if not files:
        return found
    r = git(root, "diff", "--no-renames", "--no-color", "-U0", base, head, "--", *files)
    current, before, old, new = None, None, 0, 0
    for line in r.stdout.splitlines():
        if line.startswith("diff --git "):
            current = before = None
        elif line.startswith("--- ") and current is None:
            before = line[6:] if line.startswith("--- a/") else None
        elif line.startswith("+++ ") and current is None:
            current = line[6:] if line.startswith("+++ b/") else before
        elif line.startswith("@@"):
            m = HUNK.match(line)
            old, new = int(m.group(1)), int(m.group(2))
        elif current in found and line.startswith("+"):
            found[current]["added"].append((new, line[1:]))
            new += 1
        elif current in found and line.startswith("-"):
            found[current]["removed"].append((old, line[1:]))
            old += 1
    return found


def output_tail(res):
    return tail((res or {}).get("text") or "", 20)
