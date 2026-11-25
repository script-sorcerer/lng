import ast
import re

NEVER = re.compile(r"(?!)")


class Forms:
    """The test framework's assertion calls, from the profile's tests.json: assert_calls (a regex on the called
    name) and same_value_asserts (calls that compare their first two arguments)."""

    def __init__(self, pack):
        pack = pack or {}
        self.call = re.compile(pack["assert_calls"]) if pack.get("assert_calls") else NEVER
        self.same = tuple(pack.get("same_value_asserts", ()))


def parse(text):
    try:
        return ast.parse(text or "")
    except (SyntaxError, ValueError):
        return None


def functions(tree, prefix=""):
    for node in getattr(tree, "body", []):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield prefix + node.name, node
        elif isinstance(node, ast.ClassDef):
            yield from functions(node, prefix + node.name + ".")


def top_symbols(text):
    tree = parse(text)
    return sorted(n.name for n in getattr(tree, "body", [])
                  if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)))


def call_name(call):
    f = call.func
    return f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else ""


def body_nodes(node):
    for stmt in node.body:
        yield from ast.walk(stmt)


def asserts(node, helpers, forms):
    for sub in body_nodes(node):
        if isinstance(sub, ast.Assert):
            return True
        if isinstance(sub, ast.Call):
            name = call_name(sub)
            if forms.call.match(name) or name in helpers:
                return True
    return False


def helpers(tree, forms):
    found = set()
    others = [(q.rsplit(".", 1)[-1], n) for q, n in functions(tree) if not n.name.startswith("test")]
    while True:
        more = {name for name, n in others if name not in found and asserts(n, found, forms)}
        if not more:
            return found
        found |= more


def constant(node):
    return isinstance(node, ast.Constant)


def inert(nodes):
    return all(not isinstance(sub, (ast.Name, ast.Attribute, ast.Call, ast.Subscript, ast.Starred))
               for node in nodes for sub in ast.walk(node))


def own_assert(call):
    f = call.func
    return (isinstance(f, ast.Name) and f.id.startswith("assert")) or (
        isinstance(f, ast.Attribute) and f.attr.startswith("assert") and isinstance(f.value, ast.Name)
        and f.value.id in ("self", "cls"))


def trivial(sub, forms):
    if isinstance(sub, ast.Assert):
        t = sub.test
        if inert([t]):
            return True
        return (isinstance(t, ast.Compare) and len(t.comparators) == 1 and isinstance(t.ops[0], (ast.Eq, ast.Is))
                and ast.dump(t.left) == ast.dump(t.comparators[0]))
    if not isinstance(sub, ast.Call) or not own_assert(sub):
        return False
    args = list(sub.args) + [k.value for k in sub.keywords if k.arg in (None, "first", "second", "expr", "obj")]
    if args and inert(args):
        return True
    return call_name(sub) in forms.same and len(sub.args) >= 2 and ast.dump(sub.args[0]) == ast.dump(sub.args[1])


def count_asserts(node, forms):
    return sum(1 for sub in body_nodes(node)
               if isinstance(sub, ast.Assert) or (isinstance(sub, ast.Call) and forms.call.match(call_name(sub))))


def changed_functions(head_tree, base_tree):
    old = {q: ast.dump(n) for q, n in functions(base_tree)} if base_tree else {}
    return [(q, n) for q, n in functions(head_tree) if old.get(q) != ast.dump(n)]


def test_hits(head_text, base_text, pack):
    tree = parse(head_text)
    if tree is None:
        return []
    forms = Forms(pack)
    known = helpers(tree, forms)
    hits = []
    base_tree = parse(base_text)
    before = {q: count_asserts(n, forms) for q, n in functions(base_tree)} if base_tree else {}
    for q, node in changed_functions(tree, base_tree):
        if not node.name.startswith("test"):
            continue
        if count_asserts(node, forms) < before.get(q, 0):
            hits.append(("weakened-test", node.lineno))
        for sub in body_nodes(node):
            if trivial(sub, forms):
                hits.append(("trivial-assertion", sub.lineno))
        if not asserts(node, known, forms):
            hits.append(("no-assertion", node.lineno))
    return hits


REFS = (ast.Name, ast.Constant, ast.Slice)
FACTORIES = ("TypeVar", "ParamSpec", "TypeVarTuple", "NewType", "auto", "field")
ABSTRACT = ("overload", "abstractmethod")


def reference(node):
    if inert([node]):
        return True
    if isinstance(node, ast.BinOp):
        return isinstance(node.op, ast.BitOr) and reference(node.left) and reference(node.right)
    if isinstance(node, ast.Call):
        return call_name(node) in FACTORIES and arguments(node)
    if isinstance(node, (ast.Tuple, ast.List, ast.Subscript, ast.Attribute, ast.UnaryOp)):
        return all(reference(c) for c in ast.iter_child_nodes(node) if isinstance(c, ast.expr))
    return isinstance(node, REFS) and not isinstance(node, ast.Starred)


def arguments(call):
    return all(reference(a) for a in call.args) and all(reference(k.value) for k in call.keywords)


def decorator(node):
    return reference(node.func) and arguments(node) if isinstance(node, ast.Call) else reference(node)


def named(node, names):
    target = node.func if isinstance(node, ast.Call) else node
    return (target.id if isinstance(target, ast.Name) else getattr(target, "attr", "")) in names


def stub_raise(stmt, forms):
    if not isinstance(stmt, ast.Raise) or not (stmt.cause is None or constant(stmt.cause)):
        return False
    text = ast.unparse(ast.Raise(exc=stmt.exc))
    if any(text == f.strip() for f in forms):
        return True
    exc = stmt.exc
    target = exc.func if isinstance(exc, ast.Call) else exc
    args = list(exc.args) if isinstance(exc, ast.Call) else []
    return isinstance(target, ast.Name) and target.id == "NotImplementedError" and inert(args) and not getattr(exc, "keywords", None)


def ellipsis(stmt):
    return isinstance(stmt, ast.Expr) and constant(stmt.value) and stmt.value.value is Ellipsis


def stub_function(node, forms):
    body = node.body
    if body and isinstance(body[0], ast.Expr) and constant(body[0].value) and not ellipsis(body[0]) and len(body) > 1:
        body = body[1:]
    args = node.args
    defaults = list(args.defaults) + [d for d in args.kw_defaults if d is not None]
    abstract = any(named(d, ABSTRACT) for d in node.decorator_list)
    single = len(body) == 1 and (stub_raise(body[0], forms) or (abstract and ellipsis(body[0])))
    return single and all(reference(d) for d in defaults) and all(decorator(d) for d in node.decorator_list)


def type_checking(stmt):
    return (isinstance(stmt, ast.If) and isinstance(stmt.test, (ast.Name, ast.Attribute)) and named(stmt.test, ("TYPE_CHECKING",))
            and not stmt.orelse and all(isinstance(x, (ast.Import, ast.ImportFrom)) for x in stmt.body))


def declaration(stmt):
    if isinstance(stmt, (ast.Import, ast.ImportFrom, ast.Pass)) or type_checking(stmt):
        return True
    if isinstance(stmt, ast.Expr):
        return constant(stmt.value)
    if isinstance(stmt, ast.AnnAssign):
        return stmt.value is None or reference(stmt.value)
    if isinstance(stmt, ast.Assign):
        return reference(stmt.value)
    return isinstance(stmt, getattr(ast, "TypeAlias", ()))


def grouped(tree):
    found = {}
    for q, n in functions(tree) if tree else []:
        found.setdefault(q, []).append(n)
    return found


def stub_hits(head_text, base_text, forms):
    tree = parse(head_text)
    if tree is None:
        return [("stub-syntax", 1)]
    base = parse(base_text) if base_text is not None else None
    old, new = grouped(base), grouped(tree)
    hits = [("stub-removes-existing", n.lineno) for q, ns in old.items()
            for n in ns[len(new.get(q, [])):]]
    for q, nodes in new.items():
        before = [ast.dump(n) for n in old.get(q, [])]
        for i, node in enumerate(nodes):
            if i < len(before) and before[i] != ast.dump(node):
                hits.append(("stub-changes-existing", node.lineno))
            elif i >= len(before) and not stub_function(node, forms):
                hits.append(("stub-has-logic", node.lineno))
    hits += [("stub-removes-existing", n.lineno) for n in kept(base.body if base else [], tree.body)]
    hits += [("stub-has-logic", n.lineno) for n in loose(tree.body, base.body if base else [])]
    return hits


def statements(body):
    return {ast.dump(s) for s in body if not isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}


def header(cls):
    return ast.dump(ast.ClassDef(name=cls.name, bases=cls.bases, keywords=cls.keywords, body=[],
                                 decorator_list=cls.decorator_list, type_params=getattr(cls, "type_params", [])))


def kept(old_body, new_body):
    now = statements(new_body)
    classes = {c.name: c for c in new_body if isinstance(c, ast.ClassDef)}
    gone = []
    for stmt in old_body:
        if isinstance(stmt, ast.ClassDef):
            twin = classes.get(stmt.name)
            if twin is None or header(twin) != header(stmt):
                gone.append(stmt)
            else:
                gone += kept(stmt.body, twin.body)
        elif not isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)) and ast.dump(stmt) not in now:
            gone.append(stmt)
    return gone


def loose(body, old_body):
    old = statements(old_body)
    classes = {c.name: c for c in old_body if isinstance(c, ast.ClassDef)}
    found = []
    for stmt in body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)) or ast.dump(stmt) in old:
            continue
        if isinstance(stmt, ast.ClassDef):
            twin = classes.get(stmt.name)
            same = twin is not None and header(twin) == header(stmt)
            plain = (all(reference(x) for x in stmt.bases) and all(reference(k.value) for k in stmt.keywords)
                     and all(decorator(d) for d in stmt.decorator_list))
            found += ([] if plain or same else [stmt]) + loose(stmt.body, twin.body if same else [])
        elif not declaration(stmt):
            found.append(stmt)
    return found


def enclosing(text, line):
    tree = parse(text)
    best = None
    for q, node in functions(tree) if tree else []:
        if node.lineno <= line <= (node.end_lineno or node.lineno):
            if best is None or node.lineno >= best[1].lineno:
                best = (q, node)
    return best[0] if best else None
