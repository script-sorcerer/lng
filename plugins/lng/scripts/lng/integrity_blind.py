import json
import os
import re
import shlex
from pathlib import Path

from . import common
from . import integrity_run as tr
from .common import matches

READS = {"Read": "file_path", "NotebookRead": "notebook_path", "NotebookEdit": "notebook_path",
         "Edit": "file_path", "MultiEdit": "file_path", "Write": "file_path"}
AREAS = ("Grep", "Glob", "LS")
QUIET = {"TodoWrite", "TodoRead", "BashOutput", "KillShell", "KillBash", "ToolSearch", "SubagentHandback"}
WILD = re.compile(r"[*?\[{]")
PARTS = re.compile(r"[:=,()'\"<>|;&`]")
OPS = {"|", "||", "&&", ";", "&", "(", ")", ";;", "|&"}
SEARCHERS = {"rg", "ag", "ack", "grep", "egrep", "fgrep", "find", "fd", "tree"}
VALUED = {"-g", "--glob", "-t", "--type", "-T", "--type-not", "-A", "-B", "-C", "-m", "--max-count", "-e", "--regexp",
          "-f", "--file", "--max-depth", "-d", "-M", "-name", "-iname", "-path", "-ipath", "-type", "-maxdepth",
          "-mindepth", "-newer", "-size", "-mtime", "-E", "--exclude", "--exclude-dir", "--include"}
FILTERS = {"-g", "--glob", "-name", "-iname", "--include"}
COPIERS = {"cp", "rsync", "tar", "zip", "ditto", "scp", "cpio"}
GIT_CONTENT = {"log", "whatchanged", "show", "diff", "archive"}
NO_PATCH = {"--stat", "--name-only", "--name-status", "--no-patch", "-s", "--shortstat", "--numstat", "--summary",
            "--oneline", "--format", "--pretty"}
COMMIT_MESSAGE = re.compile(r"""(\bgit\s+commit\b[^|;&]*?\s-[a-zA-Z]*m\s*)("[^"$`\\]*"|'[^']*')""")
WRAPPERS = {"sudo", "env", "time", "nice", "command", "xargs", "nohup", "exec"}
TRANSCRIPTS = "/.claude/projects/"
GIT_VALUED = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--attr-source"}
GIT_JOINED = ("--git-dir=", "--work-tree=", "--namespace=", "--attr-source=", "--config-env=", "--exec-path=")
GIT_FLAGS = {"--no-pager", "-P", "-p", "--paginate", "--no-optional-locks", "--literal-pathspecs", "--glob-pathspecs",
             "--noglob-pathspecs", "--icase-pathspecs", "--no-replace-objects", "--no-lazy-fetch", "--no-advice",
             "--bare", "--exec-path"}
GIT_DIRS = ("-C", "--work-tree")
UNRESOLVED = re.compile(r"[$`()]")
REV_PATH = re.compile(r"^[^-:/][^:]*:(.+)$")


def tool_calls(path):
    try:
        with open(path, errors="replace") as f:
            lines = f.readlines()
    except OSError:
        return None
    calls = []
    for line in lines:
        try:
            m = json.loads(line).get("message") or {}
        except (ValueError, AttributeError):
            continue
        content = m.get("content") if isinstance(m, dict) else None
        for block in content if isinstance(content, list) else []:
            if isinstance(block, dict) and block.get("type") == "tool_use":
                calls.append((str(block.get("name") or ""), block.get("input") or {}))
    return calls


def first_commit(root):
    return tr.git(root, "rev-list", "--max-parents=0", "HEAD").stdout.split()


def roots(root):
    found = {str(Path(root).resolve())}
    for line in tr.git(root, "worktree", "list", "--porcelain").stdout.splitlines():
        if line.startswith("worktree "):
            found.add(str(Path(line[9:]).resolve()))
    return sorted(found, key=len, reverse=True)


def resolve(path):
    m = WILD.search(path)
    if not m:
        return str(Path(path).resolve())
    head, tail = os.path.split(path[:m.start()])
    return os.path.join(str(Path(head or "/").resolve()), tail + path[m.start():])


def absolute(path, cwd):
    return os.path.normpath(os.path.join(cwd, os.path.expanduser(str(path))))


class Scope:
    def __init__(self, root, hidden, blind):
        self.root, self.hidden, self.blind = str(Path(root).resolve()), hidden, blind
        self.tops, self.origin, self.seen = roots(root), first_commit(root), {}

    def checkout(self, path):
        d = path if os.path.isdir(path) else os.path.dirname(path)
        while d and d != os.path.dirname(d):
            if d in self.seen:
                return self.seen[d]
            if os.path.exists(os.path.join(d, ".git")):
                self.seen[d] = d if set(first_commit(d)) & set(self.origin) else None
                return self.seen[d]
            d = os.path.dirname(d)
        return None

    def tops_for(self, path):
        extra = self.checkout(path) if not WILD.search(path) else None
        return self.tops + ([extra] if extra and extra not in self.tops else [])

    def files(self, path):
        return [f"{t}/{h}" for t in self.tops_for(path) for h in self.hidden]

    def read(self, path, cwd):
        full = absolute(path, cwd)
        for p in {full, resolve(full)}:
            for top in self.tops_for(p):
                if p.startswith(top + os.sep) and matches(p[len(top) + 1:], self.blind):
                    return p[len(top) + 1:]
        return None

    def area(self, masks, where):
        files = self.files(where)
        return next((f.split("/", 1)[-1] for f in files for m in masks if matches(f, [m])), None)


def braces(mask):
    m = re.search(r"\{([^{}]*)\}", mask)
    if not m:
        return [mask]
    return [y for alt in m.group(1).split(",") for y in braces(mask[:m.start()] + alt + mask[m.end():])]


def area_masks(where, pattern=None, recursive=True):
    d = resolve(where).rstrip("/")
    if pattern:
        tail = pattern if "/" in pattern else "**/" + pattern
        return braces(tail if os.path.isabs(tail) else f"{d}/{tail}")
    return [d, f"{d}/**"] if recursive else [d, f"{d}/*"]


def tool_area(scope, name, args, cwd):
    where = absolute(args.get("path") or cwd, cwd)
    if name == "Glob":
        pattern = str(args.get("pattern") or "**")
        masks = braces(resolve(absolute(pattern, where))) if "/" in pattern else area_masks(where, pattern)
    elif name == "LS":
        masks = area_masks(where, recursive=False)
    else:
        masks = area_masks(where, str(args.get("glob") or "") or None)
    return scope.area(masks, where)


def commands(text, home, cwd):
    text = re.sub(r"\$\{?PWD\}?", cwd, re.sub(r"\$\{?HOME\}?", home, text))
    lex = shlex.shlex(text, posix=True, punctuation_chars=True)
    lex.whitespace_split = True
    try:
        words = list(lex)
    except ValueError:
        words = text.split()
    current = []
    for w in words + [";"]:
        if w in OPS:
            if current:
                yield current
            current = []
        else:
            current.append(w)


def git_globals(words, cwd):
    """`git` without its global options, and the directories its paths may be read against: the one `-C` and
    `--work-tree` lead to, plus the command's own cwd while a value cannot be resolved here (`$W`, `$(pwd)`)."""
    i, here, unresolved = 1, cwd, False
    while i < len(words):
        w = words[i]
        name, value = (w.split("=", 1) if w.startswith(GIT_JOINED) else (w, None))
        if w in GIT_VALUED and i + 1 < len(words):
            value, i = words[i + 1], i + 2
        elif value is not None or w in GIT_FLAGS:
            i += 1
        else:
            break
        if name in GIT_DIRS and value is not None:
            unresolved |= bool(UNRESOLVED.search(value))
            here = absolute(value, here)
    return ["git"] + words[i:], [here] + ([cwd] if unresolved and here != cwd else [])


def xargs_command(words):
    """The command xargs runs: its options dropped, and the value of a `-C` with its option."""
    kept, skip = [], False
    for w in words[1:]:
        if skip:
            skip = False
        elif w.startswith("-"):
            skip = w == "-C"
        else:
            kept.append(w)
    return kept


def program(words, cwd):
    """The command's words with env assignments, wrappers and git's global options dropped, and the directories
    its relative paths are read against."""
    words = [w for w in words if not re.match(r"^\w+=", w)]
    while words and os.path.basename(words[0]) in WRAPPERS:
        words = xargs_command(words) if words[0] == "xargs" else words[1:]
    dirs = [cwd]
    if words and os.path.basename(words[0]) == "git":
        words, dirs = git_globals(words, cwd)
    if len(words) > 1 and words[0] == "git" and (words[1] == "grep" or words[1] in GIT_CONTENT):
        return [f"git-{words[1]}"] + words[2:], dirs
    return words, dirs


def rev_path_hit(scope, words):
    """`<rev>:<path>` names a path from the repository top, wherever the command runs."""
    for w in words[1:]:
        m = REV_PATH.match(w)
        if m:
            where = absolute(m.group(1), scope.root)
            found = scope.read(m.group(1), scope.root) or scope.area(area_masks(where), where)
            if found:
                return found
    return None


def searched(words):
    name, args = os.path.basename(words[0]), words[1:]
    flags = [a for a in args if a.startswith("-")]
    recursive = name != "grep" and name not in ("egrep", "fgrep") or any(
        f in ("--recursive", "-R") or (re.match(r"^-[a-zA-Z]+$", f) and set(f) & {"r", "R"}) for f in flags)
    if name[4:] in GIT_CONTENT and name.startswith("git-"):
        patch = name in ("git-show", "git-diff", "git-archive") or any(
            f in ("-p", "--patch", "-u", "--patch-with-stat", "--patch-with-raw", "--cc", "-c")
            or re.match(r"^(-U\d*|--unified(=\d+)?)$", f) for f in flags)
        quiet = any(f.split("=", 1)[0] in NO_PATCH for f in flags) and not any(
            f in ("-p", "--patch", "--patch-with-stat") for f in flags)
        if not patch or quiet:
            return None
        if "--" in args:
            return [(x, None) for x in args[args.index("--") + 1:]] or ("**", None)
        revs = [x for x in args if not x.startswith("-")]
        return None if revs and all(":" in x for x in revs) else ("**", None)
    if name in COPIERS:
        return [(x, None) for x in args if not x.startswith("-")]
    if name not in SEARCHERS and name != "git-grep" or not recursive:
        return None
    paths, pattern, skip, expression = [], None, False, False
    for i, a in enumerate(args):
        if skip:
            skip = False
            continue
        if a in VALUED or any(a.startswith(f + "=") for f in VALUED if f.startswith("--")):
            if a in FILTERS:
                pattern = args[i + 1] if i + 1 < len(args) else None
            elif a.startswith("--include="):
                pattern = a.split("=", 1)[1]
            skip = a in VALUED
            expression |= name == "find"
        elif a.startswith("-") or a in ("!", "(", ")"):
            expression |= name == "find"
        elif not expression:
            paths.append(a)
    needs_pattern = name in ("rg", "ag", "ack", "grep", "egrep", "fgrep", "git-grep") and not any(
        a in ("-e", "--regexp", "-f", "--file") for a in args)
    paths = paths[1:] if needs_pattern else paths
    return [(p, pattern) for p in paths or ["."]]


def bash_hit(scope, command, cwd):
    home = os.path.expanduser("~")
    command = COMMIT_MESSAGE.sub(r"\1''", command)
    for h in scope.hidden:
        if re.search(r"(?<![\w.-])" + re.escape(h) + r"(?![\w-])", command):
            return h
    for words in commands(command, home, cwd):
        words, dirs = program(words, cwd)
        if not words:
            continue
        if words[0] == "cd" and len(words) > 1:
            cwd = absolute(words[1], cwd)
            continue
        found = (words[0].startswith("git") and rev_path_hit(scope, words)) or next(
            (f for here in dirs for f in [words_hit(scope, words, here)] if f), None)
        if found:
            return found
    return None


def words_hit(scope, words, here):
    """The first blind path one command reaches when its relative paths are read against `here`."""
    areas = searched(words)
    for where, pattern in ([] if areas is None else [("**", None)] if areas == ("**", None) else areas):
        found = scope.area(["**"], here) if where == "**" else scope.area(
            area_masks(absolute(where, here), pattern), absolute(where, here))
        if found:
            return found
    for w in words[1:]:
        for part in [w] + PARTS.split(w):
            if not part or part.startswith("-") or part in (".", "/"):
                continue
            found = scope.read(part, here) or (WILD.search(part) and scope.area(
                braces(resolve(absolute(part, here))), absolute(part, here)))
            if found:
                return found
    return None


def strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from strings(v)


def run_state(s, own):
    rest = s.replace(own, "") if own else s
    return str(common.HOME / "runs") in rest or ".cache/lng/runs" in rest


def hit(scope, name, args, transcript=None, own=None):
    cwd = scope.root
    text = json.dumps(args, ensure_ascii=False)[:200]
    if any(TRANSCRIPTS in s or (transcript and transcript in s) for s in strings(args)):
        return f"{name} {text} touches agent transcripts"
    if any(run_state(s, own) for s in strings(args)):
        return f"{name} {text} touches the run state of other units"
    if name in QUIET:
        return None
    if name in READS:
        found = scope.read(args.get(READS[name]) or "", cwd)
        return found and f"{name} {args.get(READS[name])}"
    if name in AREAS:
        found = tool_area(scope, name, args, cwd)
        return found and f"{name} {text} reaches {found}"
    if name == "Bash":
        found = bash_hit(scope, str(args.get("command") or ""), cwd)
        return found and f"Bash {str(args.get('command'))[:200]} reaches {found}"
    return f"{name} {text}: only Read, Grep, Glob, LS, Bash and file edits can be audited while paths are blind"


def audit(transcript, root, files, blind, own=None):
    calls = tool_calls(transcript) if transcript else None
    if calls is None:
        return None
    scope = Scope(root, sorted(f for f in files if matches(f, blind)), blind)
    return [h for name, args in calls if isinstance(args, dict) for h in [hit(scope, name, args, transcript, own)] if h]


WRITES = re.compile(r"\bchmod\b|\bchown\b|>|\btee\b|\bsed\s+-i|\b(?:cp|mv|rm|ln|touch|install|dd|truncate|rsync)\b"
                    r"|\b(?:perl|ruby|node|bash|sh|zsh)\b")
PYTHON = re.compile(r"\bpython3?\b")
PYTHON_WRITES = re.compile(r"write|\.dump\(|unlink|remove|rename|replace\(|shutil|chmod|mkdir|rmtree|subprocess|os\.system|exec\("
                           r"|open\([^)]*,\s*['\"][wax+]|python3?\s+(?!-c\b)")
ORCHESTRATOR = re.compile(r"(?:^|[\s;&|(`$])(?:lng|lng_cli\.py)\s+(?!adapter\b|--help\b|-h\b)[a-z][\w-]*")


def run_state_hits(transcript, own):
    """Tool calls of a worker that touch lng run state (contracts, verdicts, approvals, marks) or run lng commands
    that only the orchestrator runs. Reading its own contract is fine. Best effort: a script can still hide it."""
    calls = tool_calls(transcript) if transcript else None
    found = []
    for name, args in calls or []:
        if not isinstance(args, dict):
            continue
        texts = list(strings(args))
        text = json.dumps(args, ensure_ascii=False)[:200]
        command = args.get("command") if name == "Bash" and isinstance(args.get("command"), str) else ""
        if command and ORCHESTRATOR.search(command):
            found.append(f"{name} {text} runs an orchestrator command")
            continue
        own_only = not any(run_state(t, own) for t in texts)
        touched = any(run_state(t, None) for t in texts)
        if touched and not (own_only and (name in READS or name in AREAS or (command and not WRITES.search(command) and not (PYTHON.search(command) and PYTHON_WRITES.search(command))))):
            found.append(f"{name} {text} touches lng run state")
    return found
