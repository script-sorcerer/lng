import ast
import hashlib
import io
import re
import tokenize

from . import packs
from .integrity_static import code_part

COMPARE = {">": ">=", ">=": ">", "<": "<=", "<=": "<", "==": "!=", "!=": "==", "===": "!==", "!==": "==="}
BOUNDARY = {">", ">=", "<", "<="}
EQUALITY = {"==", "!=", "===", "!=="}
ARITH = {"+": "-", "-": "+", "*": "/", "/": "*"}
LOGIC = {"and": "or", "or": "and", "&&": "||", "||": "&&"}
BOOLS = {"True": "False", "False": "True", "true": "false", "false": "true"}
SKIP = (tokenize.NL, tokenize.NEWLINE, tokenize.COMMENT, tokenize.INDENT, tokenize.DEDENT)
PY_WORDS = {"return", "and", "or", "not", "if", "else", "elif", "in", "is", "lambda", "yield", "await", "assert",
            "while", "for", "del", "raise", "print"}
INT = re.compile(r"\d+\Z")
NUMBER = re.compile(r"-?\d+(?:\.\d+)?\Z")
OPS = re.compile(r"(?<![<>=!\-])(===|!==|>=|<=|==|!=|>|<)(?![<>=])|(&&|\|\|)|(?<=[\w)\]] )([-+*/])(?= [\w(\[])")
WORDS = re.compile(r"(?<![\w$.])(true|false|True|False|\d+)(?![\w$.])")
RETURN = re.compile(r"^(\s*return\s+)(.*?)(\s*;?\s*)$")
CALL = re.compile(r"^\s*[A-Za-z_$][\w$.]*\s*\(.*\)\s*;?\s*$")
KEYWORDS = re.compile(r"^\s*(?:if|while|for|switch|catch|function|return|await|new|super|this)\b")
NAME = re.compile(r"\b(?:def|class|fn|function|struct|enum|trait|interface|type|impl)\s+([A-Za-z_$][\w$]*)")
TOKEN = re.compile(r"\w+|[^\w\s]+|\s+")
CALLED = re.compile(r"([A-Za-z_$][\w$]*)\s*[(<]")


def classify(old, new):
    pair = {old.strip(), new.strip()}
    if pair <= BOUNDARY:
        return "boundary"
    if pair & BOUNDARY and pair <= BOUNDARY | EQUALITY:
        return "comparison"
    if pair <= EQUALITY:
        return "equality"
    if pair <= set(LOGIC):
        return "logic"
    if pair <= set(BOOLS):
        return "boolean"
    if pair <= set(ARITH):
        return "arithmetic"
    if all(NUMBER.match(x) for x in pair):
        return "constant"
    return "other"


def core(old, new):
    a, b = TOKEN.findall(old), TOKEN.findall(new)
    i = 0
    while i < min(len(a), len(b)) and a[i] == b[i]:
        i += 1
    j = 0
    while j < min(len(a), len(b)) - i and a[-1 - j] == b[-1 - j]:
        j += 1
    return "".join(a[i:len(a) - j]).strip(), "".join(b[i:len(b) - j]).strip()


def mutant(path, lines, start, end, old, new, kind):
    raw = lines[start[0] - 1] if 0 < start[0] <= len(lines) else ""
    return {"file": path, "line": start[0], "lead": start[1] - (len(raw) - len(raw.lstrip())), "start": list(start),
            "end": list(end), "old": old, "new": new, "kind": kind, "text": raw.strip()[:200]}


def ident(m, symbol=""):
    key = "\0".join(str(x) for x in (m["file"], symbol, m["text"], m.get("lead", 0), m["old"], m["new"], m["kind"]))
    return "m-" + hashlib.sha1(key.encode()).hexdigest()[:10]


def char_col(line, byte_col):
    return len(line.encode()[:byte_col].decode("utf-8", "replace"))


def py_tokens(path, text, lines, changed):
    found = []
    try:
        tokens = [t for t in tokenize.generate_tokens(io.StringIO(text).readline) if t.type not in SKIP]
    except (tokenize.TokenError, SyntaxError, IndentationError):
        return found
    for k, tok in enumerate(tokens):
        if tok.start[0] not in changed:
            continue
        s = tok.string
        if tok.type == tokenize.OP and s in ARITH and k and binary(tokens[k - 1]):
            found.append(mutant(path, lines, tok.start, tok.end, s, ARITH[s], "arithmetic"))
        elif tok.type == tokenize.OP and s in COMPARE and s not in ("===", "!=="):
            found.append(mutant(path, lines, tok.start, tok.end, s, COMPARE[s], classify(s, COMPARE[s])))
        elif tok.type == tokenize.NAME and s in ("True", "False", "and", "or"):
            new = BOOLS.get(s) or LOGIC[s]
            found.append(mutant(path, lines, tok.start, tok.end, s, new, classify(s, new)))
        elif tok.type == tokenize.NUMBER and INT.match(s):
            found.append(mutant(path, lines, tok.start, tok.end, s, str(int(s) + 1), "constant"))
    return found


def binary(prev):
    return prev.type in (tokenize.NAME, tokenize.NUMBER, tokenize.STRING) and prev.string not in PY_WORDS or \
        prev.string in (")", "]", "}")


def span(lines, node):
    return ((node.lineno, char_col(lines[node.lineno - 1], node.col_offset)),
            (node.end_lineno, char_col(lines[node.end_lineno - 1], node.end_col_offset)))


def py_nodes(path, text, lines, changed):
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return []
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Return) and node.value is not None and node.lineno in changed:
            if isinstance(node.value, ast.Constant) and node.value.value is None:
                continue
            start, end = span(lines, node.value)
            found.append(mutant(path, lines, start, end, ast.unparse(node.value)[:60], "None", "return"))
        elif isinstance(node, ast.Expr) and isinstance(node.value, ast.Call) and node.lineno in changed:
            start, end = span(lines, node)
            found.append(mutant(path, lines, start, end, ast.unparse(node.value)[:60], "pass", "call"))
        elif isinstance(node, (ast.Raise, ast.Assign, ast.AugAssign)) and node.lineno in changed:
            start, end = span(lines, node)
            found.append(mutant(path, lines, start, end, ast.unparse(node)[:60], "pass", "statement"))
    return found


def python(path, text, changed):
    lines = text.split("\n")
    found = py_tokens(path, text, lines, changed) + py_nodes(path, text, lines, changed)
    return [m for m in found if viable_python(apply(text, m))]


def viable_python(text):
    try:
        compile(text, "<mutant>", "exec", dont_inherit=True)
        return True
    except (SyntaxError, ValueError):
        return False


def masked(line, comment):
    code = code_part(line, comment)
    out, quote, i = [], None, 0
    while i < len(code):
        c = code[i]
        if quote:
            out.append(c if c == quote else "_")
            if c == "\\" and i + 1 < len(code):
                out.append("_")
                i += 1
            elif c == quote:
                quote = None
        else:
            quote = c if c in "'\"`" else None
            out.append(c)
        i += 1
    return "".join(out)


def generic_line(path, n, line, lines, pack):
    code = masked(line, pack.get("comment"))
    builtin = (pack.get("mutation") or {}).get("builtin") or {}
    found = []
    for m in OPS.finditer(code):
        s = m.group(0)
        new = COMPARE.get(s) or LOGIC.get(s) or ARITH[s]
        found.append(mutant(path, lines, (n, m.start()), (n, m.end()), s, new, classify(s, new)))
    for m in WORDS.finditer(code):
        s = m.group(1)
        new = BOOLS.get(s) or str(int(s) + 1)
        found.append(mutant(path, lines, (n, m.start()), (n, m.end()), s, new, classify(s, new)))
    ret = RETURN.match(code)
    if ret and ret.group(2).strip() and "none" in builtin and ret.group(2).strip() != builtin["none"]:
        a, b = ret.start(2), ret.end(2)
        found.append(mutant(path, lines, (n, a), (n, b), line[a:b][:60], builtin["none"], "return"))
    if CALL.match(code) and not KEYWORDS.match(code) and balanced(code) and "nothing" in builtin:
        a = len(code) - len(code.lstrip())
        b = len(code.rstrip())
        found.append(mutant(path, lines, (n, a), (n, b), line[a:b][:60], builtin["nothing"], "call"))
    return found


def balanced(code):
    depth = 0
    for c in code:
        depth += {"(": 1, ")": -1}.get(c, 0)
        if depth < 0:
            return False
    return depth == 0


def generic(path, text, changed, pack):
    lines = text.split("\n")
    return [m for n in sorted(changed) if 0 < n <= len(lines) for m in generic_line(path, n, lines[n - 1], lines, pack)]


def builtin(path, text, changed, pack):
    if packs.parses(pack, path):
        return python(path, text, changed)
    return generic(path, text, changed, pack)


def offset(lines, pos):
    return sum(len(x) + 1 for x in lines[:pos[0] - 1]) + pos[1]


def apply(text, m):
    lines = text.split("\n")
    a, b = offset(lines, m["start"]), offset(lines, m["end"])
    return text[:a] + m["new"] + text[b:]


def names(signatures):
    found = []
    for s in signatures or []:
        m = NAME.search(s) or CALLED.search(s)
        if m:
            found.append(m.group(1))
    return found


def py_chain(text, line):
    try:
        tree = ast.parse(text or "")
    except (SyntaxError, ValueError):
        return []
    nodes = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
             and n.lineno <= line <= (n.end_lineno or n.lineno)]
    return [n.name for n in sorted(nodes, key=lambda n: (n.lineno, -(n.end_lineno or n.lineno)))]


def brace_end(lines, start, comment):
    depth, opened = 0, False
    for i in range(start, len(lines)):
        for c in masked(lines[i], comment):
            if c == "{":
                depth, opened = depth + 1, True
            elif c == "}":
                depth -= 1
                if opened and depth == 0:
                    return i + 1
        if not opened and i > start and masked(lines[i], comment).strip().endswith(";"):
            return None
    return None


def brace_chain(text, line, wanted, pack):
    lines = (text or "").split("\n")
    decls = [re.compile(d) for key in ("functions", "containers", "records") for d in pack.get(key, [])]
    found = []
    for name in wanted:
        rx = re.compile(r"(?<![\w$])" + re.escape(name) + r"(?![\w$])")
        for i, raw in enumerate(lines):
            code = masked(raw, pack.get("comment")).strip().rstrip("{").strip()
            if not rx.search(code) or not any(d.search(code) for d in decls):
                continue
            end = brace_end(lines, i, pack.get("comment"))
            if end and i + 1 <= line <= end:
                found.append((i + 1, name))
    return [name for _, name in sorted(found)]


def reported_chain(function_name):
    """The enclosing function a mutation tool reports itself (cargo-mutants: function.function_name), as names."""
    plain = re.sub(r"<impl (?:[^<>]* for )?([^<>]*)>", r"\1", function_name or "")
    parts = [p for p in re.sub(r"<[^<>]*>", "", plain).split("::") if p]
    return [re.sub(r"\W", "", p) for p in parts]


def chain(m, text, wanted, pack):
    if m.get("function"):
        return reported_chain(m["function"])
    if packs.symbols(pack) == packs.PYTHON_AST and m["file"].endswith(".py"):
        return py_chain(text, m["line"])
    if packs.symbols(pack) == packs.BRACES:
        return brace_chain(text, m["line"], wanted, pack)
    return []


def symbol(m, text, wanted, pack):
    names_in = chain(m, text, wanted, pack)
    if m.get("function") or packs.symbols(pack) == packs.PYTHON_AST:
        listed = 0
        while listed < len(names_in) and names_in[listed] in wanted:
            listed += 1
        return ".".join(names_in[:listed]) or None
    hits = [n for n in names_in if n in wanted]
    return hits[-1] if hits else None
