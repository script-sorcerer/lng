import fnmatch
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
VALUED_ONLY_FOR = {"-E": {"rg", "fd"}, "-M": {"rg"}, "-T": {"rg"}, "--type-not": {"rg"}}
FILTERS = {"-g", "--glob", "-name", "-iname", "--include"}
COPIERS = {"cp", "rsync", "tar", "zip", "ditto", "scp", "cpio"}
GIT_CONTENT = {"log", "whatchanged", "show", "diff", "archive", "stash-show"}
GIT_REV_READERS = GIT_CONTENT | {"cat-file", "grep"}
GIT_TEXT_VALUED = {"--grep", "--author", "--committer", "-S", "-G", "-e", "-f", "--format", "--pretty", "--date"}
FALSE = {"", "0", "false", "no", "off"}
TOP_PATHSPEC = re.compile(r"^:(?:/|\(([^)]*)\))(.*)$")
NO_PATCH = {"--stat", "--name-only", "--name-status", "--no-patch", "-s", "--shortstat", "--numstat", "--summary",
            "--oneline", "--format", "--pretty"}
COMMIT_MESSAGE = re.compile(r"""(\bgit\s+commit\b[^|;&]*?\s-[a-zA-Z]*m\s*)("[^"$`\\]*"|'[^']*')""")
WRAPPERS = {"sudo", "env", "time", "nice", "command", "xargs", "nohup", "exec", "timeout", "stdbuf"}
WRAPPER_VALUED = {"env": {"-u", "--unset", "-C", "--chdir", "-S", "--split-string", "-P", "-a", "--argv0"},
                  "nice": {"-n", "--adjustment"},
                  "time": {"-o", "--output", "-f", "--format"},
                  "sudo": {"-u", "--user", "-g", "--group", "-h", "--host", "-p", "--prompt", "-C", "--close-from",
                           "-D", "--chdir", "-r", "--role", "-t", "--type", "-U", "--other-user", "-T",
                           "--command-timeout", "-a", "--auth-type", "-c", "--login-class", "-R", "--chroot"},
                  "exec": {"-a"},
                  "xargs": {"-C", "-E", "-I", "-J", "-L", "-n", "--max-args", "-P", "--max-procs", "-R", "-S", "-s",
                            "--max-chars", "-a", "--arg-file", "-d", "--delimiter", "--process-slot-var"},
                  "timeout": {"-s", "--signal", "-k", "--kill-after"},
                  "stdbuf": {"-i", "-o", "-e", "--input", "--output", "--error"}}
WRAPPER_ASSIGNMENTS = {"env", "sudo", "time"}
SHELLS = {"bash", "sh", "zsh", "dash"}
KEYWORDS = {"do", "then", "else", "elif", "if", "while", "until", "!", "{"}
SHELL_VALUED = {"-o", "+o", "-O", "+O", "--rcfile", "--init-file"}
HEREDOC = re.compile(r"<<(-?)[ \t]*(?:'([^'\n]*)'|\"([^\"\n]*)\"|([^\s;&|<>()'\"]+))")
NESTING = 4
BRACE_LIMIT = 256
BRACE_GROUPS = 64
ARCHIVE_VALUED = {"-o", "--output", "--format", "--prefix", "--remote", "--exec", "--add-file", "--add-virtual-file",
                  "--mtime"}
PATHSPEC_FLAGS = {"--icase-pathspecs": "icase", "--glob-pathspecs": "glob", "--literal-pathspecs": "literal",
                  "--noglob-pathspecs": "literal"}
PATHSPEC_ENV = {"GIT_ICASE_PATHSPECS": "icase", "GIT_GLOB_PATHSPECS": "glob", "GIT_LITERAL_PATHSPECS": "literal",
                "GIT_NOGLOB_PATHSPECS": "literal"}
WRAPPER_DIRS = {"env": ("-C", "--chdir"), "sudo": ("-D", "--chdir")}
SPLIT_STRING = ("-S", "--split-string")
REDIRECTIONS = {">", ">>", ">|", "&>", "&>>", ">&", "<", "<<", "<<<", "<>", "<&"}
TRANSCRIPTS = "/.claude/projects/"
GIT_VALUED = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--attr-source"}
GIT_JOINED = ("--git-dir=", "--work-tree=", "--namespace=", "--attr-source=", "--config-env=", "--exec-path=")
GIT_FLAGS = {"--no-pager", "-P", "-p", "--paginate", "--no-optional-locks", "--literal-pathspecs", "--glob-pathspecs",
             "--noglob-pathspecs", "--icase-pathspecs", "--no-replace-objects", "--no-lazy-fetch", "--no-advice",
             "--bare", "--exec-path"}
UNRESOLVED = re.compile(r"[$`()]")
EXPANSION = re.compile(r"\$[\w{(]|`")
QUOTED_DOLLAR = "\x00"
ASSIGNMENT = re.compile(r"^([A-Za-z_]\w*)(\+?)=(.*)$", re.S)
VARIABLE = re.compile(r"\$(?:\{([A-Za-z_]\w*)\}|([A-Za-z_]\w*))")
DECLARERS = {"export", "local", "readonly", "declare", "typeset"}
UNSETTERS = {"unset", "read", "for", "select", "printf", "let", "getopts", "mapfile", "readarray"}
OPENERS = {"if", "while", "until", "for", "select", "case"}
CLOSERS = {"fi", "done", "esac", "}"}
UNCERTAIN = {"&&", "||", "|", "&", "|&"}
REV_PATH = re.compile(r"^[^-:/][^:]*:(.+)$")
GIT_GLOB = re.compile(r"[*?[\\]")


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
        return os.path.realpath(path)
    head, tail = os.path.split(path[:m.start()])
    return os.path.join(os.path.realpath(head or "/"), tail + path[m.start():])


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
        """The first blind file one of `masks` matches; a mask is compared only when a file starts with the text
        before its first wildcard, and one with `*` but no `**` is matched by `star_match`."""
        files = self.files(where)
        return next((f.split("/", 1)[-1] for f in files for m in masks
                     if f.startswith(re.split(r"[*?]", m, maxsplit=1)[0])
                     and (star_match(f, m) if "*" in m and "**" not in m else matches(f, [m]))), None)


def star_match(path, mask):
    """Whether `path` matches a mask whose wildcards are `*` and `?` (no `**`), as `common.matches` reads it, in time
    linear in the path: name by name, each piece between stars taken at its leftmost place."""
    names, patterns = path.split("/"), mask.split("/")
    return len(names) == len(patterns) and all(star_name(n, p) for n, p in zip(names, patterns))


def star_name(name, pattern):
    texts = pattern.split("*")
    pieces = [re.compile("".join("." if ch == "?" else re.escape(ch) for ch in text), re.S) for text in texts]
    if len(pieces) == 1:
        return bool(pieces[0].fullmatch(name))
    first = pieces[0].match(name)
    if not first:
        return False
    i = first.end()
    for piece in pieces[1:-1]:
        found = piece.search(name, i)
        if not found:
            return False
        i = found.end()
    start = len(name) - len(texts[-1])
    return start >= i and bool(pieces[-1].fullmatch(name, start))


def braces(mask, base=None):
    """The masks a brace pattern stands for (`a{b,c}` is `ab` and `ac`). A pattern with more than `BRACE_GROUPS`
    groups, or one that stands for more than `BRACE_LIMIT` masks, is not expanded: each brace-free fragment between
    `{`, `,` and `}` is a mask of its own, and so is the pattern with each top-level group read as `*`, each joined
    to `base` when it is relative."""
    done, todo, steps = [], [mask], 0
    while todo and mask.count("{") <= BRACE_GROUPS and steps <= 4 * BRACE_LIMIT:
        m = todo.pop()
        steps += 1
        g = re.search(r"\{([^{}]*)\}", m)
        if not g:
            done.append(m)
        else:
            todo += [m[:g.start()] + alt + m[g.end():] for alt in reversed(g.group(1).split(","))]
        if len(done) + len(todo) > BRACE_LIMIT:
            break
    else:
        if not todo:
            return done
    fragments = [f for f in re.split(r"[{},]", mask) if f] + [brace_wildcard(mask)]
    return [f if base is None or os.path.isabs(f) else os.path.join(base, f) for f in fragments]


def brace_wildcard(mask):
    """The mask with each top-level brace group, and an unclosed `{` with the rest, read as one `*`."""
    out, depth = [], 0
    for c in mask:
        if c == "{":
            if depth == 0 and out[-1:] != ["*"]:
                out.append("*")
            depth += 1
        elif c == "}" and depth:
            depth -= 1
        elif depth == 0:
            out.append(c)
    return "".join(out)


def area_masks(where, pattern=None, recursive=True):
    d = resolve(where).rstrip("/")
    if pattern:
        tail = pattern if "/" in pattern else "**/" + pattern
        return braces(tail if os.path.isabs(tail) else f"{d}/{tail}", d)
    return [d, f"{d}/**"] if recursive else [d, f"{d}/*"]


def tool_area(scope, name, args, cwd):
    where = absolute(args.get("path") or cwd, cwd)
    if name == "Glob":
        pattern = str(args.get("pattern") or "**")
        masks = braces(resolve(absolute(pattern, where)), where) if "/" in pattern else area_masks(where, pattern)
    elif name == "LS":
        masks = area_masks(where, recursive=False)
    else:
        masks = area_masks(where, str(args.get("glob") or "") or None)
    return scope.area(masks, where)


def without_descriptors(text):
    """The text without each descriptor that touches a redirection operator outside quotes: a number (`2>`, `2>&1`,
    `0<&-`) or a named one (`{fd}>`); one that a space parts from the operator is a word of its own and stays."""
    out, quote, i = [], None, 0
    while i < len(text):
        c = text[i]
        if quote:
            out.append(c)
            if c == quote:
                quote = None
            elif c == "\\" and quote == '"' and i + 1 < len(text):
                out.append(text[i + 1])
                i += 1
        elif c in "'\"":
            quote = c
            out.append(c)
        elif c == "\\" and i + 1 < len(text):
            out.append(c + text[i + 1])
            i += 1
        else:
            starts = (c.isdigit() or c == "{") and (not out or out[-1][-1] in " \t\n;&|()<>")
            m = re.match(r"(?:\d+|\{[A-Za-z_]\w*\})(?=[<>])", text[i:]) if starts else None
            if m:
                i += len(m.group())
                continue
            out.append(c)
        i += 1
    return "".join(out)


def commands(text, home, cwd):
    """The commands of a shell text as lists of words; a token that holds a parenthesis (a subshell, `<(`, `>(`, or
    a `$(` that `shell_scan` did not quote as one word) ends a command, and what follows a closing one starts the
    next."""
    return (words for words, _ in segments(text, home, cwd))


def segments(text, home, cwd):
    """The commands of a shell text as `commands` reads them, each with the operator and parenthesis tokens that
    come before it."""
    text = re.sub(r"\$\{?PWD\}?", cwd, re.sub(r"\$\{?HOME\}?", home, without_descriptors(text)))
    lex = shlex.shlex(text, posix=True, punctuation_chars=True)
    lex.whitespace_split = True
    lex.commenters = ""
    try:
        words = list(lex)
    except ValueError:
        words = text.split()
    current, before = [], []
    for w in words + [";"]:
        rest = w.strip("()") if set(w) <= set("();<>|&") and set(w) & set("()") and not w.endswith("(") else None
        if w in OPS or rest is not None or set(w) <= set("();<>|&") and w.endswith("("):
            if current:
                yield current, before
                before = []
            before.append(w)
            current = [rest] if rest and rest not in OPS else []
        else:
            current.append(w)


def split_redirections(words):
    """The words of a command without its redirections, and each redirection as `(operator, target)`."""
    kept, targets, operator = [], [], None
    for w in words:
        if operator:
            targets.append((operator, w))
            operator = None
        elif w in REDIRECTIONS:
            operator = w
        else:
            kept.append(w)
    return kept, targets


def substitutions(word):
    """The command text of each `$( … )` and backtick substitution in a word."""
    found, i = [], 0
    while i < len(word):
        if word.startswith("$(", i):
            depth, j = 1, i + 2
            while j < len(word) and depth:
                depth += {"(": 1, ")": -1}.get(word[j], 0)
                j += 1
            found.append(word[i + 2:j - 1] if depth == 0 else word[i + 2:])
            i = j
        elif word[i] == "`":
            j = word.find("`", i + 1)
            j = len(word) if j < 0 else j
            found.append(word[i + 1:j])
            i = j + 1
        else:
            i += 1
    return found


def closing(text, i):
    """The index after the parenthesis that closes an open one, reading from `i`."""
    depth = 1
    while i < len(text) and depth:
        depth += {"(": 1, ")": -1}.get(text[i], 0)
        i += 1
    return i


def heredoc_body(text, i, delimiter, strip_tabs):
    """The body of a heredoc whose lines start at `i`, and the index after its closing line."""
    lines = []
    while i < len(text):
        end = text.find("\n", i)
        end = len(text) if end < 0 else end
        line = text[i:end]
        i = end + 1
        if (line.lstrip("\t") if strip_tabs else line) == delimiter:
            break
        lines.append(line)
    return "\n".join(lines), i


def shell_scan(text):
    """The text with each heredoc body moved, as one quoted word, to the place of its delimiter, each live backtick
    substitution spelled `$( … )` and each one outside quotes quoted as one word, each newline outside quotes and
    heredoc bodies ending a command as `;` does and each backslash before a newline dropped with it, and the command
    text of each live substitution: one outside single quotes and outside a heredoc with a quoted delimiter.
    `$(( … ))` is arithmetic and no substitution. A `$` the shell does not expand (in single quotes, after a
    backslash, in a heredoc with a quoted delimiter) is spelled `QUOTED_DOLLAR` until `substituted` reads it. A `#` that starts a word outside quotes and heredoc bodies (at the
    start, or after whitespace or one of `;&|()`) starts a comment, dropped up to its newline; any other `#` is an
    ordinary character."""
    out, live, bodies, pending, quote, i, boundary = [], [], {}, [], None, 0, True
    while i < len(text):
        c = text[i]
        starts, boundary = boundary, False
        if quote == "'":
            quote = None if c == "'" else quote
            out.append(QUOTED_DOLLAR if c == "$" else c)
            i += 1
        elif quote is None and c == "#" and starts:
            end = text.find("\n", i)
            i = len(text) if end < 0 else end
        elif c == "\\" and text[i + 1:i + 2] == "\n":
            boundary = starts
            i += 2
        elif c == "\\" and i + 1 < len(text):
            out.append("\\" + QUOTED_DOLLAR if text[i + 1] == "$" else text[i:i + 2])
            i += 2
        elif c in "'\"" and quote in (None, c):
            quote = None if quote == c else c
            out.append(c)
            i += 1
        elif text.startswith("$(", i):
            end = closing(text, i + 2)
            arithmetic = text.startswith("$((", i)
            if not arithmetic:
                live.append(text[i + 2:end - 1] if text[end - 1:end] == ")" else text[i + 2:end])
            out.append(shlex.quote(text[i:end]) if quote is None and not arithmetic else text[i:end])
            i = end
        elif c == "`":
            end = text.find("`", i + 1)
            end = len(text) if end < 0 else end
            live.append(text[i + 1:end])
            out.append(f"$({text[i + 1:end]})" if quote else shlex.quote(f"$({text[i + 1:end]})"))
            i = end + 1
        elif quote is None and text.startswith("<<<", i):
            out.append("<<<")
            i += 3
        elif quote is None and HEREDOC.match(text, i):
            m = HEREDOC.match(text, i)
            delimiter = next(g for g in m.groups()[1:] if g is not None)
            pending.append((len(bodies) + len(pending), delimiter.replace("\\", ""),
                            m.group(4) is None or "\\" in delimiter, m.group(1) == "-"))
            out.append(pending[-1][0])
            i = m.end()
        elif c == "\n" and quote is None:
            out.append("\n ; ")
            boundary = True
            i += 1
            for slot, delimiter, quoted, strip_tabs in pending:
                bodies[slot], i = heredoc_body(text, i, delimiter, strip_tabs)
                live += [] if quoted else substitutions(bodies[slot])
                bodies[slot] = bodies[slot].replace("$", QUOTED_DOLLAR) if quoted else bodies[slot]
            pending = []
        else:
            boundary = quote is None and c in " \t;&|()"
            out.append(c)
            i += 1
    text = "".join(f" << {shlex.quote(bodies.get(p, ''))} " if isinstance(p, int) else p for p in out)
    return text, live


def shell_text(words):
    """The command string a shell runs with `-c` (also in a cluster such as `-lc`), else None."""
    if os.path.basename(words[0]) not in SHELLS:
        return None
    i, string = 1, False
    while i < len(words) and words[i].startswith(("-", "+")) and words[i] not in ("-", "+"):
        w = words[i]
        if w == "--":
            i += 1
            break
        string |= not w.startswith("--") and "c" in w[1:]
        i += 2 if w in SHELL_VALUED else 1
    return words[i] if string and i < len(words) else None


def physical(value, here):
    return os.path.realpath(os.path.join(here, os.path.expanduser(value)))


def git_globals(words, cwd, root):
    """`git` without its global options, the directories its paths may be read against (the one `-C` leads to;
    each `--work-tree`, read from there; the scope's root for `--git-dir` or an unresolved `-C` (`$W`, `$(pwd)`),
    which also keeps the command's own cwd), and the pathspec modes its options set."""
    i, here, trees, extra = 1, cwd, [], []
    while i < len(words):
        w = words[i]
        name, value = (w.split("=", 1) if w.startswith(GIT_JOINED) else (w, None))
        if w in GIT_VALUED and i + 1 < len(words):
            value, i = words[i + 1], i + 2
        elif value is not None or w in GIT_FLAGS:
            i += 1
        else:
            break
        if name == "-C" and value is not None:
            if UNRESOLVED.search(value):
                extra += [cwd, root]
            here = physical(value, here)
        elif name == "--work-tree" and value is not None:
            trees.append(value)
            if UNRESOLVED.search(value):
                extra += [cwd, root]
        elif name == "--git-dir":
            extra.append(root)
    dirs = [here] + [physical(t, here) for t in trees] + extra
    modes = frozenset(PATHSPEC_FLAGS[w] for w in words[1:i] if w in PATHSPEC_FLAGS)
    return ["git"] + words[i:], list(dict.fromkeys(dirs)), modes


def split_words(text):
    try:
        return shlex.split(text)
    except ValueError:
        return text.split()


def wrapper_option(words, i, valued):
    """`(option, value, used)` of the wrapper option at `words[i]`: a long option takes its `=` value or, when it
    takes one, the next word; a short cluster is read letter by letter, and its first valued letter takes the rest
    of the cluster or, when that is empty, the next word. `option` is None for a cluster of flags only."""
    w = words[i]
    following = words[i + 1] if i + 1 < len(words) else None
    if w.startswith("--"):
        option, joined = w.split("=", 1) if "=" in w else (w, None)
        if joined is None and option in valued and following is not None:
            return option, following, 2
        return option, joined, 1
    for k, letter in enumerate(w[1:], 2):
        if f"-{letter}" in valued:
            if w[k:]:
                return f"-{letter}", w[k:], 1
            return (f"-{letter}", following, 2) if following is not None else (f"-{letter}", None, 1)
    return None, None, 1


def unwrap(words, cwd):
    """The command a wrapper runs, without the wrapper's options, assignments and option values, and the cwd it
    runs in (`env -C`, `sudo -D`); the value of `env -S` is split and takes the option's place, and the duration
    of `timeout` is dropped."""
    name = os.path.basename(words[0])
    valued, dirs = WRAPPER_VALUED.get(name, set()), WRAPPER_DIRS.get(name, ())
    i = 1
    while i < len(words):
        w = words[i]
        if w == "--":
            i += 1
            break
        if name in WRAPPER_ASSIGNMENTS and re.match(r"^\w+=", w):
            i += 1
            continue
        if not w.startswith("-"):
            break
        option, value, used = wrapper_option(words, i, valued)
        if name == "env" and option in SPLIT_STRING:
            words = words[:i] + split_words(value or "") + words[i + used:]
            continue
        if option in dirs and value is not None:
            cwd = physical(value, cwd)
        i += used
    if name == "timeout" and i < len(words):
        i += 1
    return words[i:], cwd


def git_assignments(words):
    """Whether the words assign `GIT_DIR` or `GIT_WORK_TREE`, and the pathspec modes (`icase`, `glob`, `literal`)
    their `GIT_*_PATHSPECS` assignments turn on."""
    git_env = any(re.match(r"^GIT_(DIR|WORK_TREE)=", w) for w in words)
    modes = frozenset(mode for w in words if "=" in w for name, mode in PATHSPEC_ENV.items()
                      if w.split("=", 1)[0] == name and w.split("=", 1)[1].strip().lower() not in FALSE)
    return git_env, modes


def program(words, cwd, root=None):
    """The command's words with its leading assignments, shell keywords (`do`, `then`, `else`, `elif`, `if`, `while`,
    `until`, `!`, `{`), `function NAME` and wrappers dropped (keywords and wrappers in any order) and git's global
    options dropped, the directories its relative paths are read against, and the pathspec modes git applies to
    every pathspec."""
    git_env, modes = git_assignments(words)
    lead = next((k for k, w in enumerate(words) if not re.match(r"^\w+=", w)), len(words))
    words = words[lead:]
    while words and (words[0] in KEYWORDS or words[0] == "function" or os.path.basename(words[0]) in WRAPPERS):
        if words[0] in KEYWORDS:
            words = words[1:]
            continue
        if words[0] == "function":
            words = words[2:]
            continue
        more_git, more_modes = git_assignments(words[1:])
        git_env, modes = git_env or more_git, modes | more_modes
        words, cwd = unwrap(words, cwd)
    dirs = [cwd]
    if words and os.path.basename(words[0]) == "git":
        words, dirs, flags = git_globals(words, cwd, root or cwd)
        modes |= flags
        if git_env and root:
            dirs = list(dict.fromkeys(dirs + [root]))
    if len(words) > 2 and words[0] == "git" and words[1:3] == ["stash", "show"]:
        return ["git-stash-show"] + words[3:], dirs, modes
    if len(words) > 1 and words[0] == "git" and (words[1] == "grep" or words[1] in GIT_CONTENT):
        return [f"git-{words[1]}"] + words[2:], dirs, modes
    return words, dirs, modes


def git_positionals(words):
    """The positional words of a git subcommand that reads revisions, before `--`; option values are not."""
    if words[0].startswith("git-") and words[0][4:] in GIT_REV_READERS:
        args = words[1:]
    elif words[0] == "git" and len(words) > 1 and words[1] in GIT_REV_READERS:
        args = words[2:]
    else:
        return []
    found, skip = [], False
    for w in args:
        if skip:
            skip = False
        elif w == "--":
            break
        elif w.startswith("-"):
            skip = w in GIT_TEXT_VALUED
        else:
            found.append(w)
    return found


def rev_words(words):
    """The positional words that may be `<rev>:<path>`: a `git grep` without `-e` or `-f` drops its pattern."""
    found = git_positionals(words)
    grep = words[0] == "git-grep" or words[:2] == ["git", "grep"]
    if grep and found and not any(w.startswith(("-e", "-f", "--regexp", "--file")) for w in words):
        return found[1:]
    return found


def rev_path_hit(scope, words):
    """`<rev>:<path>` names a path from the repository top, wherever the command runs."""
    for w in rev_words(words):
        m = REV_PATH.match(w)
        if m:
            where = absolute(m.group(1), scope.root)
            found = scope.read(m.group(1), scope.root) or scope.area(area_masks(where), where)
            if found:
                return found
    return None


def excluded(word):
    """A pathspec that only narrows the result: `:!src`, `:^src`, `:(exclude)src`."""
    m = TOP_PATHSPEC.match(word)
    return word.startswith((":!", ":^")) or bool(m and m.group(1) is not None and "exclude" in [
        n.split(":", 1)[0].strip() for n in m.group(1).split(",")])


def magic_names(word):
    """The magic names of a pathspec with magic (`top`, `glob`, `literal`, ...)."""
    m = TOP_PATHSPEC.match(word)
    return frozenset() if not m or m.group(1) is None else frozenset(
        n.split(":", 1)[0].strip() for n in m.group(1).split(","))


def magic(word):
    """`(path, top, icase)` of a pathspec with magic (`:/src`, `:(top,glob)src`, `:(attr:x)src`), else None."""
    m = TOP_PATHSPEC.match(word)
    if not m:
        return None
    names = [] if m.group(1) is None else [n.split(":", 1)[0].strip() for n in m.group(1).split(",")]
    return m.group(2) or ".", m.group(1) is None or "top" in names, "icase" in names


def archived(args):
    """The areas `git archive` writes: the paths after its tree-ish, else the tree-ish's whole tree; a tree-ish
    `<rev>:<path>` with a path is read as such and adds no area."""
    words, skip = [], False
    for a in args:
        if skip:
            skip = False
        elif a == "--":
            continue
        elif a.startswith("-"):
            skip = a in ARCHIVE_VALUED
        else:
            words.append(a)
    paths = [(x, None) for x in words[1:] if not excluded(x)]
    if paths:
        return paths
    return None if words and ":" in words[0] and not words[0].endswith(":") else ("**", None)


def grep_revision(word, dirs):
    """A `git grep` word before `--` that git reads as a revision: it holds `$`, a backtick or parentheses, or no
    directory in `dirs` holds it as a path. A glob, a pathspec with magic or an exclude, and `<rev>:<path>` stay
    paths."""
    if GIT_GLOB.search(word) or magic(word) or excluded(word) or REV_PATH.match(word):
        return False
    return bool(UNRESOLVED.search(word)) or not any(os.path.lexists(absolute(word, d)) for d in dirs)


def searched(words, dirs=()):
    """The areas a command searches, as `(path, pattern)` pairs, `("**", None)` for the whole tree, or None. With
    `dirs`, the directories its paths are read against, the revisions of a `git grep` are not paths, and when it
    holds `--` only the words after it are."""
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
        if not patch or quiet and name != "git-archive":
            return None
        if name == "git-archive":
            return archived(args)
        if "--" in args:
            return [(x, None) for x in args[args.index("--") + 1:] if not excluded(x)] or ("**", None)
        revs = [x for x in args if not x.startswith("-")]
        if any(excluded(x) for x in revs):
            return [(x, None) for x in revs if magic(x) and not excluded(x)] or ("**", None)
        tops = [x for x in revs if magic(x)]
        if tops:
            return [(x, None) for x in tops]
        return None if revs and all(":" in x and not x.endswith(":") for x in revs) else ("**", None)
    if name in COPIERS:
        return [(x, None) for x in args if not x.startswith("-")]
    if name not in SEARCHERS and name != "git-grep" or not recursive:
        return None
    valued = {f for f in VALUED if name in VALUED_ONLY_FOR.get(f, {name})}
    paths, pattern, skip, expression, literal = [], None, False, False, False
    for i, a in enumerate(args):
        if skip:
            skip = False
            continue
        if a in valued or any(a.startswith(f + "=") for f in valued if f.startswith("--")):
            if a in FILTERS:
                pattern = args[i + 1] if i + 1 < len(args) else None
            elif a.startswith("--include="):
                pattern = a.split("=", 1)[1]
            skip = a in valued
            expression |= name == "find"
        elif a == "--" and name == "git-grep":
            literal = True
        elif a.startswith("-") or a in ("!", "(", ")"):
            expression |= name == "find"
        elif not expression:
            paths.append((a, literal))
    needs_pattern = name in ("rg", "ag", "ack", "grep", "egrep", "fgrep", "git-grep") and not any(
        a in ("-e", "--regexp", "-f", "--file") for a in args)
    paths = paths[1:] if needs_pattern else paths
    if name == "git-grep" and dirs:
        paths = [(p, after) for p, after in paths if after or not literal and not grep_revision(p, dirs)]
        paths = [] if all(excluded(p) for p, _ in paths) else paths
    return [(p, pattern) for p in [p for p, _ in paths] or ["."]]


def literal_head(word):
    """The literal directory before the first component of a word that expands (`tests` for `tests/$f`, `/abs` for
    `/abs/$x`), or an empty string when the first component expands."""
    parts = word.split("/")
    first = next((k for k, p in enumerate(parts) if EXPANSION.search(p)), 0)
    return "/".join(parts[:first]) or ("/" if first else "")


def literal_tail(word):
    """The literal path after the last component of a word that holds `$`, a backtick or parentheses (`$W/src` is
    `src`, `$(pwd)` is empty)."""
    parts = word.split("/")
    last = max((k for k, p in enumerate(parts) if UNRESOLVED.search(p)), default=-1)
    return "/".join(p for p in parts[last + 1:] if p)


def changed_directories(target, cwds, root):
    """The directories `cd target` may lead to from each of `cwds`: a target that expands (`$W/src`,
    `$(git rev-parse --show-toplevel)`) is read as its literal head from each of them when it has one, else as its
    literal tail from each of them and from the scope's root, keeping those that exist, or all of them and the root
    when none does."""
    if not EXPANSION.search(target):
        return list(dict.fromkeys(absolute(target, c) for c in cwds))
    head = literal_head(target)
    if head:
        return list(dict.fromkeys(absolute(head, c) for c in cwds))
    tail = literal_tail(target)
    found = list(dict.fromkeys(absolute(tail or ".", c) for c in cwds + [root]))
    return [d for d in found if os.path.isdir(d)] or list(dict.fromkeys(found + cwds + [root]))


def commit_messages(words):
    """The values of the `-m` and `--message` options of a `git commit`."""
    if words[:2] != ["git", "commit"]:
        return []
    found = []
    for k, w in enumerate(words[2:], 2):
        following = words[k + 1] if k + 1 < len(words) else None
        cluster = re.match(r"^-[a-zA-Z]*m(.*)$", w, re.S)
        if w == "--message" or cluster and not cluster.group(1):
            found.append(following)
        elif w.startswith("--message="):
            found.append(w.split("=", 1)[1])
        elif cluster:
            found.append(cluster.group(1))
    return [f for f in found if f is not None]


def substituted(word, env):
    """The word with each `$NAME` and `${NAME}` the shell expands replaced by its value in `env`, outside `$( … )`
    and backticks; other variables, `${NAME:-x}` and the like stay, and a `QUOTED_DOLLAR` becomes `$` again."""
    if "$" not in word:
        return word.replace(QUOTED_DOLLAR, "$")
    out, i = [], 0
    while i < len(word):
        if word.startswith("$(", i):
            end = closing(word, i + 2)
        elif word[i] == "`":
            end = word.find("`", i + 1)
            end = len(word) if end < 0 else end + 1
        else:
            m = VARIABLE.match(word, i) if word[i] == "$" else None
            name = m and (m.group(1) or m.group(2))
            if name in env:
                out.append(env[name][0])
                i = m.end()
            else:
                out.append(word[i])
                i += 1
            continue
        out.append(word[i:end])
        i = end
    return "".join(out).replace(QUOTED_DOLLAR, "$")


def literal_value(value, env, home):
    """The value an assignment gives when it is literal once the known variables are resolved (`~` at its start is
    `home`), else None: one that still expands, holds a wildcard, a quote, a backslash or whitespace, or is empty."""
    if QUOTED_DOLLAR in value:
        return None
    value = substituted(value, env)
    if value == "~" or value.startswith("~/"):
        value = home + value[1:]
    if not value or EXPANSION.search(value) or WILD.search(value) or re.search(r"[\s'\"\\~]", value):
        return None
    return value


def assign(env, word, home, certain, exported=False):
    """Records one `NAME=value` word in `env` (name to `(value, exported)`): a literal value from a certain
    assignment is known, anything else makes the name unknown."""
    m = ASSIGNMENT.match(word)
    value = literal_value(m.group(3), env, home) if certain and not m.group(2) else None
    if value is None:
        env.pop(m.group(1), None)
    else:
        env[m.group(1)] = (value, exported or env.get(m.group(1), ("", False))[1])


def variables(raw, env, blocks, certain, home, function=False):
    """The words of one command with the known variables resolved, and the leading assignments it passes to the
    programs it starts. `env` (name to `(value, exported)`) and `blocks` (the open `if`, loop, `case` and `{`
    blocks, `function` for a function body) change as the command assigns, unsets or opens and closes blocks; an
    assignment inside a block other than `{` or one that `certain` does not hold (after `&&`, `||` or `&`, or in a
    pipeline) makes the name unknown. `function` says the command follows `NAME()`, so a `{` it opens is a function
    body."""
    k = 0
    while k < len(raw) and (raw[k] in KEYWORDS or raw[k] in OPENERS or raw[k] == "function"):
        if raw[k] == "function":
            blocks.append("function")
            k += 2
            if raw[k:k + 1] == ["{"]:
                k += 1
            continue
        if raw[k] in OPENERS:
            blocks.append(raw[k])
        elif raw[k] == "{":
            blocks.append("function" if function and k == 0 else "{")
        if raw[k] in ("for", "select"):
            break
        k += 1
    if raw and raw[0] in CLOSERS and blocks:
        blocks.pop()
    certain = certain and all(b == "{" for b in blocks)
    body = raw[k:]
    if body and all(ASSIGNMENT.match(w) for w in body):
        words = raw[:k]
        for w in body:
            words.append(substituted(w, env))
            assign(env, w, home, certain)
        return words, {n: v for n, v in env.items() if v[1]}
    words = [substituted(w, env) for w in raw]
    name = body[0] if body else ""
    if name in DECLARERS:
        flags = "".join(w[1:] for w in body[1:] if w[:1] in "-+")
        for w in body[1:]:
            if ASSIGNMENT.match(w):
                assign(env, w, home, certain and name != "local", name == "export" or "x" in flags)
            elif re.match(r"^[A-Za-z_]\w*$", w):
                if name == "export" and w in env:
                    env[w] = (env[w][0], True)
                elif name != "export":
                    env.pop(w, None)
    elif name in UNSETTERS:
        for w in body[1:]:
            m = re.match(r"^[A-Za-z_]\w*", w)
            if m:
                env.pop(m.group(), None)
    elif name in ("eval", "source", "."):
        env.clear()
    lead = next((j for j, w in enumerate(body) if not ASSIGNMENT.match(w)), len(body))
    passed = {n: v for n, v in env.items() if v[1]}
    for w in body[:lead]:
        m = ASSIGNMENT.match(w)
        value = None if m.group(2) else literal_value(m.group(3), env, home)
        if value is None:
            passed.pop(m.group(1), None)
        else:
            passed[m.group(1)] = (value, True)
    return words, passed


def bash_hit(scope, command, cwd, allowed=(), depth=0, message=False, env=None):
    """The first blind path a shell command reaches from `cwd` (one directory or a list of those it may be); the
    text of a live substitution in a word and the string of a shell's `-c` (or, without one, its heredoc or
    here-string) are read as commands of their own, at most `NESTING` levels deep, and a heredoc body is the target
    of its operator, except in the substitution that gives a `git commit` its message (`message`), where it is
    prose. `cd` (or `pushd`) to a target that expands leads to each directory `changed_directories` names; `cd -`,
    `popd` and `pushd` without a directory lead to every directory the command line has been in so far. A variable
    the command line assigns a literal value (`variables`) is resolved in the words of the commands after it; `env`
    holds those the caller passes in (name to `(value, exported)`): a substitution sees every one, a shell it starts
    only the exported ones and its leading assignments."""
    home = os.path.expanduser("~")
    cwds = [cwd] if isinstance(cwd, str) else list(cwd)
    history = list(cwds)
    env, groups, blocks = dict(env or {}), [], []
    command = re.sub(r"\$\{?PWD\}?", cwds[0], re.sub(r"\$\{?HOME\}?", home, command))
    command, live = shell_scan(COMMIT_MESSAGE.sub(r"\1''", command))
    parts = list(segments(command, home, cwds[0]))
    for k, (raw, before) in enumerate(parts):
        for c in "".join(before):
            if c == "(":
                groups.append((dict(env), list(blocks)))
            elif c == ")" and groups:
                env, blocks = groups.pop()
        after = parts[k + 1][1] if k + 1 < len(parts) else []
        certain = not (UNCERTAIN & set(before) or {"|", "&", "|&"} & set(after))
        raw, passed = variables(raw, env, blocks, certain, home, "()" in before)
        for w in raw:
            if all(absolute(w, c) in allowed for c in cwds):
                continue
            for h in scope.hidden:
                if re.search(r"(?<![\w.-])" + re.escape(h) + r"(?![\w-])", w):
                    return h
        words, redirections = split_redirections(raw)
        runs = [program(words, c, scope.root) for c in cwds]
        words, modes = runs[0][0], runs[0][2]
        heres = list(dict.fromkeys(r[1][0] for r in runs))
        dirs = list(dict.fromkeys(d for r in runs for d in r[1]))
        prose = {t for m in commit_messages(words) for t in substitutions(m)}
        subs = [(t, t in prose) for w in raw for t in substitutions(w) if t in live]
        found = nested_hit(scope, [t for t, said in subs if not said], cwds, allowed, depth, env=env) or nested_hit(
            scope, [t for t, said in subs if said], cwds, allowed, depth, True, env)
        if found:
            return found
        targets = [(p, op == "<<") for op, t in redirections if not (message and op == "<<") for p in t.split() or [t]
                   if not all(absolute(p, c) in allowed for c in cwds)]
        if not words:
            found = next((f for here in dirs for t, body in targets for f in [read_hit(scope, t, here, body)] if f),
                         None)
            if found:
                return found
            continue
        if words[0] in ("cd", "pushd", "popd"):
            target = words[1] if len(words) > 1 else None
            if words[0] == "popd" or target == "-" or words[0] == "pushd" and (target is None or target[:1] in "+-"):
                cwds = list(history)
            elif target is not None:
                cwds = changed_directories(target, cwds, scope.root)
            history = list(dict.fromkeys(history + cwds))
            continue
        text = shell_text(words)
        scripts = [text] if text is not None else [t for op, t in redirections if op in ("<<", "<<<")] if (
            os.path.basename(words[0]) in SHELLS) else []
        found = nested_hit(scope, scripts, heres, allowed, depth, env=passed)
        if found:
            return found
        if "icase" in modes and scope.hidden and words[0].startswith("git-") and searched(words) is not None:
            return scope.hidden[0]
        found = (words[0].startswith("git") and rev_path_hit(scope, words)) or next(
            (f for here in dirs for f in [words_hit(scope, words, here, allowed, dirs, modes, targets)] if f), None)
        if found:
            return found
    return None


def nested_hit(scope, texts, cwd, allowed, depth, message=False, env=None):
    """The first blind path the command texts nested in a command reach; nesting deeper than `NESTING` cannot be
    followed, so it is a hit whenever the unit has blind files."""
    if texts and depth >= NESTING:
        return scope.hidden[0] if scope.hidden else None
    return next((f for text in texts for f in [bash_hit(scope, text, cwd, allowed, depth + 1, message, env)] if f),
                None)


def git_pattern_hit(scope, path, base, modes):
    """A git pathspec read from `base`: with a wildcard and neither `glob` nor `literal` mode, `*`, `?` and `[...]`
    cross `/` as in git and the pattern matches whole paths only; `literal` makes it a plain path."""
    where = absolute(path, base)
    if not GIT_GLOB.search(path) or "glob" in modes:
        return scope.read(path, base) or scope.area(area_masks(where), where)
    files = [(f"{t}/{h}", h) for t in scope.tops_for(base) for h in scope.hidden]
    if "literal" in modes:
        return next((h for f, h in files if f == where or f.startswith(where + "/")), None)
    patterns = [p.replace("[^", "[!") for p in {where, resolve(where)}]
    return next((h for f, h in files for p in patterns
                 if fnmatch.fnmatchcase(f, p)), None)


def pathspec_hit(scope, word, here, modes=None):
    """A pathspec with magic, read from where it points; one that folds case cannot be compared, so it is a hit.
    With `modes`, the git pathspec modes in force, a wildcard is matched as git matches it."""
    path, top, icase = magic(word)
    if icase:
        return scope.hidden[0] if scope.hidden else None
    base = scope.root if top else here
    where = absolute(path, base)
    if modes is not None:
        return git_pattern_hit(scope, path, base, modes | magic_names(word))
    return scope.read(path, base) or scope.area(area_masks(where), where)


def names_a_place(word):
    """Whether a word has a literal path component other than `.` and `..` before its first wildcard
    (`src/**/*.py`, `./src/*`), unlike `*.py`, `**`, `/**` or `a*b`."""
    head = WILD.split(word, maxsplit=1)[0]
    return any(c not in ("", ".", "..") for c in head.split("/")[:-1])


def read_hit(scope, word, here, text=False):
    """The blind path one word reaches when it is read as a path from `here`, or as a shell glob. A word of `text`
    (a heredoc body, or a quoted word that holds whitespace) is never a shell glob: a part or brace mask of it with a
    wildcard is read only when it names a place (`names_a_place`)."""
    if excluded(word):
        return None
    if magic(word):
        return pathspec_hit(scope, word, here)
    for part in dict.fromkeys([word] + PARTS.split(word)):
        if not part or part.startswith("-") or part in (".", "/"):
            continue
        wild = WILD.search(part)
        found = not (text and wild and not names_a_place(part)) and scope.read(part, here)
        if not found and wild:
            masks = [resolve(absolute(x, here)) for x in braces(part)
                     if not (text and WILD.search(x) and not names_a_place(x))]
            found = masks and scope.area(masks, absolute(part, here))
        if found:
            return found
    return None


def words_hit(scope, words, here, allowed=(), dirs=(), modes=frozenset(), targets=()):
    """The first blind path one command reaches when its relative paths are read against `here`; a word that is
    exactly an allowed file is skipped. `dirs` are all the directories the command's paths are read against,
    `modes` the git pathspec modes in force, and `targets` the targets of its redirections as `(word, body)`, `body`
    for a word of a heredoc body, read as words; a word that holds whitespace and each body word are text. A
    searched path that expands is read as its literal head directory from `here` (`tests/$f` searches `tests`),
    else as its literal tail (`$W/src`) or, without one, the default path (`$(echo src)`), read from `here` and from
    the scope's root; a copier's path that expands with neither head nor tail is skipped. Each path is brace-expanded
    first."""
    words = words[:1] + [w for w in words[1:] if absolute(w, here) not in allowed]
    git = words[0].startswith("git-")
    areas = searched(words, dirs or [here])
    copier = os.path.basename(words[0]) in COPIERS
    for given, pattern in ([] if areas is None else [("**", None)] if areas == ("**", None) else areas):
        if magic(given):
            found = pathspec_hit(scope, given, here, modes if git else None)
            if found:
                return found
            continue
        for where in [given] if given == "**" else braces(given):
            expands = bool(EXPANSION.search(where))
            head = expands and literal_head(where)
            tail = expands and not head and literal_tail(where)
            if head:
                where, bases = head, [here]
            elif expands and (tail or not copier):
                where = tail or ("**" if git and words[0] != "git-grep" else ".")
                bases = list(dict.fromkeys([here, scope.root]))
            elif expands:
                continue
            else:
                bases = [here]
            for base in bases:
                found = scope.area(["**"], base) if where == "**" else git_pattern_hit(scope, where, base, modes) if (
                    git) else scope.area(area_masks(absolute(where, base), pattern), absolute(where, base))
                if found:
                    return found
    read = [(w, bool(re.search(r"\s", w))) for w in words[1:]] + [
        (t, body or bool(re.search(r"\s", t))) for t, body in targets]
    return next((f for w, text in read for f in [read_hit(scope, w, here, text)] if f), None)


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


def hit(scope, name, args, transcript=None, own=None, allowed=()):
    cwd = scope.root
    text = json.dumps(args, ensure_ascii=False)[:200]
    if any(TRANSCRIPTS in s or (transcript and transcript in s) for s in strings(args)):
        return f"{name} {text} touches agent transcripts"
    if any(run_state(s, own) for s in strings(args)):
        return f"{name} {text} touches the run state of other units"
    if name in QUIET:
        return None
    if name in READS:
        if absolute(str(args.get(READS[name]) or ""), cwd) in allowed:
            return None
        found = scope.read(args.get(READS[name]) or "", cwd)
        return found and f"{name} {args.get(READS[name])}"
    if name in AREAS:
        found = tool_area(scope, name, args, cwd)
        return found and f"{name} {text} reaches {found}"
    if name == "Bash":
        found = bash_hit(scope, str(args.get("command") or ""), cwd, allowed)
        return found and f"Bash {str(args.get('command'))[:200]} reaches {found}"
    return f"{name} {text}: only Read, Grep, Glob, LS, Bash and file edits can be audited while paths are blind"


def audit(transcript, root, files, blind, own=None, allowed=()):
    """Blind-path hits in a transcript; `allowed` are absolute files it may read whatever the masks say."""
    calls = tool_calls(transcript) if transcript else None
    if calls is None:
        return None
    scope = Scope(root, sorted(f for f in files if matches(f, blind)), blind)
    return [h for name, args in calls if isinstance(args, dict) for h in [hit(scope, name, args, transcript, own, allowed)] if h]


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
