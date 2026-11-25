import posixpath
import re
import shlex
from pathlib import Path

BLOCK_MARKERS = ("|", "|-", "|+", ">", ">-", ">+")
ENTRY = re.compile(r"""^("[^"]*"|'[^']*'|[\w.$/-]+)\s*:(?:\s+(.*))?$""")
KEYWORDS = {"if", "then", "else", "elif", "fi", "for", "while", "do", "done", "case", "esac", "echo", "printf", "set",
            "export", "cd", "test", "["}
TRIGGERS = {"push", "pull_request", "pull_request_target", "workflow_call"}
NOT_LOCAL_SHELLS = {"pwsh", "powershell", "cmd", "python"}
SKIP_STEM = re.compile(r"release|appimage|image|windows|publish|deploy|nightly|package|installer")
CD = re.compile(r"^cd\s+(\S+)\s*&&\s*(.+)$")
BARE_CD = re.compile(r"^cd\s+(\S+)\s*$")
INTERPRETERS = {"python", "python3", "bash", "sh", "node"}


def indent_of(line):
    return len(line) - len(line.lstrip(" "))


def next_index(lines, i):
    while i < len(lines) and (not lines[i].strip() or lines[i].lstrip().startswith("#")):
        i += 1
    return i


def clean_value(value):
    value = re.sub(r"\s+#.*$", "", value).strip()
    if len(value) > 1 and value[0] == value[-1] and value[0] in "'\"":
        value = value[1:-1]
    return value


def scalar(text):
    text = clean_value(text)
    if text.startswith("[") and text.endswith("]"):
        return [clean_value(p) for p in text[1:-1].split(",") if p.strip()]
    return text


def block_scalar(lines, i, indent, marker):
    k = i
    while k < len(lines) and (not lines[k].strip() or indent_of(lines[k]) > indent):
        k += 1
    body = [x for x in lines[i:k]]
    filled = [x for x in body if x.strip()]
    if not filled:
        return "", k
    cut = min(indent_of(x) for x in filled)
    rows = [x[cut:].rstrip() if x.strip() else "" for x in body]
    if marker.startswith(">"):
        return " ".join(r for r in rows if r), k
    return "\n".join(rows).strip("\n"), k


def parse_child(lines, j, indent):
    j = next_index(lines, j)
    if j < len(lines) and (indent_of(lines[j]) > indent
                           or (indent_of(lines[j]) == indent and lines[j].lstrip().startswith("- "))):
        return parse_node(lines, j)
    return None, j


def parse_list(lines, i, indent):
    items = []
    while True:
        i = next_index(lines, i)
        if i >= len(lines) or indent_of(lines[i]) != indent:
            break
        stripped = lines[i].strip()
        if stripped != "-" and not stripped.startswith("- "):
            break
        rest = stripped[1:].lstrip()
        if not rest:
            item, i = parse_child(lines, i + 1, indent)
        else:
            lines[i] = " " * (indent + len(stripped) - len(rest)) + rest
            item, i = parse_node(lines, i)
        items.append(item)
    return items, i


def parse_map(lines, i, indent):
    out = {}
    while True:
        i = next_index(lines, i)
        if i >= len(lines) or indent_of(lines[i]) != indent:
            break
        m = ENTRY.match(lines[i].strip())
        if not m:
            break
        key, rest = m.group(1).strip("'\""), (m.group(2) or "").strip()
        if rest in BLOCK_MARKERS:
            out[key], i = block_scalar(lines, i + 1, indent, rest)
        elif rest and not rest.startswith("#"):
            i += 1
            while i < len(lines) and lines[i].strip() and indent_of(lines[i]) > indent:
                rest += " " + lines[i].strip()
                i += 1
            out[key] = scalar(rest)
        else:
            out[key], i = parse_child(lines, i + 1, indent)
    return out, i


def parse_node(lines, i):
    i = next_index(lines, i)
    text = lines[i].strip()
    indent = indent_of(lines[i])
    if text == "-" or text.startswith("- "):
        return parse_list(lines, i, indent)
    if ENTRY.match(text):
        return parse_map(lines, i, indent)
    return scalar(text), i + 1


def parse_document(text):
    lines = text.splitlines()
    if next_index(lines, 0) >= len(lines):
        return {}
    try:
        node, _ = parse_node(lines, 0)
    except (IndexError, ValueError):
        return {}
    return node if isinstance(node, dict) else {}


HEREDOC = re.compile(r"<<-?\s*['\"]?(\w+)['\"]?")
OPEN_END = ("&&", "||", "|")


def balanced(text):
    try:
        shlex.split(text)
    except ValueError:
        return False
    return True


def join_continuations(lines):
    out, pending, drop, heredoc = [], "", False, None
    for raw in lines:
        line = raw.strip()
        if heredoc is not None:
            heredoc = None if line == heredoc else heredoc
            continue
        if not line or (line.startswith("#") and not pending):
            continue
        text = (pending + " " + line).strip() if pending else line
        pending = ""
        if text.endswith("\\"):
            pending = text[:-1].rstrip()
            continue
        if any(text.endswith(" " + op) or text == op for op in OPEN_END):
            pending = text
            continue
        if not balanced(text):
            pending = text
            drop = True
            continue
        m = HEREDOC.search(text)
        if m:
            heredoc = m.group(1)
            drop = True
        if not drop:
            out.append(text)
        drop = False
    if pending and not drop:
        out.append(pending)
    return out


def resolve_dir(base, target):
    if base is None or not target or target.startswith(("/", "~")) or "$" in target:
        return None
    joined = posixpath.normpath(posixpath.join(base, target))
    if joined == "." or joined == "":
        return ""
    return None if joined.startswith("..") else joined


def plausible(cmd):
    try:
        words = shlex.split(cmd)
    except ValueError:
        return False
    while words and re.match(r"^[A-Za-z_]\w*=", words[0]):
        words = words[1:]
    if not words or words[0] in KEYWORDS or not re.match(r"^[a-z0-9_./~]", words[0]) or words[0] == ".":
        return False
    return True


def triggers_of(doc):
    on = doc.get("on")
    if isinstance(on, dict):
        return set(on), on.get("push")
    if isinstance(on, list):
        return set(on), None
    return ({on} if isinstance(on, str) else set()), None


def accepted(doc, rel):
    if SKIP_STEM.search(Path(rel).stem.lower()):
        return False
    triggers, push = triggers_of(doc)
    if not triggers & TRIGGERS or "release" in triggers:
        return False
    return not (isinstance(push, dict) and "tags" in push)


def run_defaults(node):
    d = node.get("defaults") if isinstance(node, dict) else None
    run = d.get("run") if isinstance(d, dict) else None
    return run if isinstance(run, dict) else {}


def step_commands(step, base, rel):
    shell = str(step.get("shell") or base.get("shell") or "").split()
    if shell and Path(shell[0]).name in NOT_LOCAL_SHELLS:
        return []
    wd = str(step.get("working-directory") or base.get("working-directory") or "")
    if wd.startswith("/") or "${{" in wd:
        return []
    cur = resolve_dir("", wd or ".")
    found = []
    for cmd in join_continuations(step["run"].splitlines()):
        bare = BARE_CD.match(cmd)
        if bare:
            cur = resolve_dir(cur, bare.group(1))
            continue
        where, cmd = cur, cmd
        m = CD.match(cmd)
        if m:
            where, cmd = resolve_dir(cur, m.group(1)), m.group(2)
        if where is not None and plausible(cmd):
            found.append((where, cmd, f"ci:{rel}"))
    return found


def workflow_commands(text, rel):
    doc = parse_document(text)
    if not accepted(doc, rel):
        return []
    top = run_defaults(doc)
    found = []
    jobs = doc.get("jobs")
    for job in (jobs.values() if isinstance(jobs, dict) else []):
        if not isinstance(job, dict) or "windows" in str(job.get("runs-on", "")).lower():
            continue
        base = {**top, **run_defaults(job)}
        for step in job.get("steps") or []:
            if isinstance(step, dict) and isinstance(step.get("run"), str):
                found += step_commands(step, base, rel)
    return found


def script_path(cmd):
    try:
        words = shlex.split(cmd)
    except ValueError:
        return None
    while words and re.match(r"^[A-Za-z_]\w*=", words[0]):
        words = words[1:]
    if words and words[0] in INTERPRETERS:
        words = [w for w in words[1:] if not w.startswith("-")][:1]
    path = words[0].removeprefix("./") if words else ""
    return path if "/" in path else None


def tools_scope(path):
    parts = path.split("/")[:-1] if path else []
    return "/".join(parts[:parts.index("tools")]) if "tools" in parts else None
