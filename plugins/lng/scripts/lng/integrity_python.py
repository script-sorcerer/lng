import ast
import re

ASSERT_CALL = re.compile(r"^(assert|fail$|raises$|expect)")
SAME = ("assertEqual", "assertEquals", "assertIs", "assertListEqual", "assertDictEqual", "assertTupleEqual",
        "assertSetEqual", "assertCountEqual", "assertMultiLineEqual", "assertSequenceEqual", "assertAlmostEqual",
        "assertGreaterEqual", "assertLessEqual")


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


def asserts(node, helpers):
    for sub in body_nodes(node):
        if isinstance(sub, ast.Assert):
            return True
        if isinstance(sub, ast.Call):
            name = call_name(sub)
            if ASSERT_CALL.match(name) or name in helpers:
                return True
    return False


def helpers(tree):
    found = set()
    others = [(q.rsplit(".", 1)[-1], n) for q, n in functions(tree) if not n.name.startswith("test")]
    while True:
        more = {name for name, n in others if name not in found and asserts(n, found)}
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


def trivial(sub):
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
    return call_name(sub) in SAME and len(sub.args) >= 2 and ast.dump(sub.args[0]) == ast.dump(sub.args[1])


def count_asserts(node):
    return sum(1 for sub in body_nodes(node)
               if isinstance(sub, ast.Assert) or (isinstance(sub, ast.Call) and ASSERT_CALL.match(call_name(sub))))


def changed_functions(head_tree, base_tree):
    old = {q: ast.dump(n) for q, n in functions(base_tree)} if base_tree else {}
    return [(q, n) for q, n in functions(head_tree) if old.get(q) != ast.dump(n)]


def test_hits(head_text, base_text):
    tree = parse(head_text)
    if tree is None:
        return []
    known = helpers(tree)
    hits = []
    base_tree = parse(base_text)
    before = {q: count_asserts(n) for q, n in functions(base_tree)} if base_tree else {}
    for q, node in changed_functions(tree, base_tree):
        if not node.name.startswith("test"):
            continue
        if count_asserts(node) < before.get(q, 0):
            hits.append(("weakened-test", node.lineno))
        for sub in body_nodes(node):
            if trivial(sub):
                hits.append(("trivial-assertion", sub.lineno))
        if not asserts(node, known):
            hits.append(("no-assertion", node.lineno))
    return hits
