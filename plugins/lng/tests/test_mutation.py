import json
import re
import tempfile
import unittest
from pathlib import Path

from fixture import sh, unit
from test_integrity import CALC, GateCase, packs, py_adapter, test_module

from lng import mutation  # noqa: E402
from lng import mutation_gen as gen  # noqa: E402
from lng import mutation_tools as tools  # noqa: E402

SIGN = "def sign(x):\n    return 1 if x > 0 else -1 if x < 0 else 0\n"
HELPER = "def _neg(x):\n    return x < 0\n\n\ndef sign(x):\n    return 1 if x > 0 else -1 if _neg(x) else 0\n"
STUB = "def sign(x):\n    raise NotImplementedError\n"
WEAK = "    def test_sign(self):\n        self.assertEqual(sign(-2), -1)\n"
HALF = "    def test_sign(self):\n        self.assertEqual(sign(-2), -1)\n        self.assertEqual(sign(1), 1)\n"
STRONG = ("    def test_sign(self):\n        self.assertEqual(sign(-2), -1)\n        self.assertEqual(sign(0), 0)\n"
          "        self.assertEqual(sign(1), 1)\n")
PYTHON = packs.load_pack("python")["tests"]


def adapter(threshold=0.8):
    return py_adapter(mutation={"tool": "builtin", "threshold": threshold})


def evidence_part(text):
    lines = text.splitlines()
    return "\n".join(lines[lines.index("EVIDENCE") + 1:next(i for i, x in enumerate(lines) if x.startswith("SCOPE "))])


class SingleUnitTest(GateCase):
    def run_a(self, body, threshold=0.8):
        self.f.set_adapter(adapter(threshold))
        d = self.start([unit("a", ["src/**", "tests/**"], tests="mutation")])["a"]
        wt = self.worktree(d)
        self.f.commit(wt, "src/calc.py", CALC.replace("def sign(x):\n    return 1 if x > 0 else 0\n", SIGN))
        self.f.commit(wt, "tests/test_sign.py", test_module("Sign", body))
        v, out = self.gate(wt, d)
        return d, wt, v, out

    def test_weak_test_leaves_survivors_with_full_evidence(self):
        d, wt, v, out = self.run_a(WEAK)
        self.assertEqual(v["verdict"], "red", v)
        self.assertIn("below the threshold 0.80", out["reason"])
        self.assertIn("`>` to `>=` at src/calc.py:6 survived (a boundary comparison changed)", out["reason"])
        self.assertEqual(v["mutation"]["counts"], {"killed": 2, "timeout": 0, "survived": 6, "unviable": 0})
        self.assertEqual(sh(wt, "git", "status", "--porcelain"), "")
        self.assertNotIn("lng-wt-", sh(self.f.repo, "git", "worktree", "list"))

    def test_strong_test_kills_every_mutant(self):
        d, wt, v, out = self.run_a(STRONG)
        self.assertEqual(v["verdict"], "green", (v, out))
        self.assertEqual(v["mutation"]["score"], 1.0)
        self.assertEqual(v["mutation"]["counts"]["killed"], 8)

    def test_threshold_is_respected(self):
        _, _, v, _ = self.run_a(HALF, threshold=0.5)
        self.assertEqual((v["verdict"], v["mutation"]["score"]), ("green", 0.5))
        self.t.cleanup()
        self.setUp()
        _, _, v, _ = self.run_a(HALF, threshold=0.55)
        self.assertEqual(v["verdict"], "red")

    def test_equivalent_mark_excludes_a_mutant(self):
        d, wt, v, out = self.run_a(HALF, threshold=0.55)
        self.assertEqual(v["verdict"], "red")
        listed = self.f.lng("equivalent", "--run", "r1", "--unit", "a")
        self.assertIn("survived", listed.stdout)
        target = next(m for m in v["mutation"]["mutants"] if m["status"] == "survived" and m["old"] == ">")
        r = self.f.lng("equivalent", "--run", "r1", "--unit", "a", "--mutant", target["id"])
        self.assertEqual(r.returncode, 1)
        self.assertIn("--reason", r.stderr)
        r = self.f.lng("equivalent", "--run", "r1", "--unit", "a", "--mutant", "m-0000000000", "--reason", "x")
        self.assertIn("not a surviving mutant", r.stderr)
        r = self.f.lng("equivalent", "--run", "r1", "--unit", "a", "--mutant", target["id"],
                       "--reason", "sign(0) is defined by the caller")
        self.assertEqual(r.returncode, 0, r.stderr)
        r = self.f.lng("recheck", "--run", "r1", "--unit", "a")
        self.assertEqual(r.returncode, 0, r.stderr)
        v = self.f.verdict("a")
        self.assertEqual(v["verdict"], "hold", v)
        self.assertIn("only because 1 mutants are marked equivalent", v["reason"])
        self.assertEqual(v["mutation"]["score"], round(4 / 7, 4))
        self.assertEqual([m["id"] for m in v["mutation"]["equivalent"]], [target["id"]])
        self.assertIn("sign(0) is defined by the caller", self.f.lng("equivalent", "--run", "r1", "--unit", "a").stdout)
        r = self.f.lng("merge", "--run", "r1", "--unit", "a")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("--approved", r.stderr + r.stdout)
        r = self.f.lng("merge", "--run", "r1", "--unit", "a", "--approved", "--quote", "yes")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)


class SplitTest(GateCase):
    def hand_off(self, body):
        self.f.set_adapter(adapter())
        t = unit("t", ["tests/test_sgn.py", "src/sgn.py", ".lng/trace/t.json"], tests="required", kind="tests",
                 interface=[{"file": "src/sgn.py", "signatures": ["def sign(x)"]}])
        i = unit("i", ["src/sgn.py"], tests="mutation")
        d = self.start([t, i], [{"from": "t", "to": "i", "carries": "tests/test_sgn.py"}])["t"]
        wt = self.worktree(d)
        self.f.commit(wt, "src/sgn.py", STUB)
        self.f.commit(wt, "tests/test_sgn.py", test_module("Sgn", body, "from src.sgn import sign"))
        self.f.commit(wt, ".lng/trace/t.json", json.dumps({"t done": ["tests.test_sgn.Sgn.test_sign"]}))
        v, out = self.gate(wt, d, agent="lng:test-author")
        self.assertEqual(v["verdict"], "green", out)
        self.assertEqual(self.f.lng("merge", "--run", "r1", "--unit", "t").returncode, 0)
        di = self.f.dispatch()["dispatch"][0]
        return di, self.worktree(di)

    def test_weak_test_returns_to_the_tests_unit_by_symbol_only(self):
        di, wt = self.hand_off(WEAK)
        self.f.commit(wt, "src/sgn.py", HELPER)
        r = self.f.gate(wt, di["prompt"], said="DONE i")
        self.assertEqual(r.stdout.strip(), "")
        v = self.f.verdict("i")
        self.assertEqual(v["verdict"], "interface-gap", v)
        self.assertIn("outside every interface symbol of t", v["reason"])
        self.assertIn("src/sgn.py:2", v["evidence"])

        self.f.commit(wt, "src/sgn.py", SIGN)
        r = self.f.gate(wt, di["prompt"], said="DONE i")
        self.assertEqual(r.stdout.strip(), "")
        v = self.f.verdict("i")
        self.assertEqual(v["verdict"], "waiting-tests", v)
        self.assertIn("lng retry --run r1 --unit t", v["reason"])
        self.assertIn("`>` to `>=` at src/sgn.py:2 survived", v["evidence"])
        self.assertEqual(sh(wt, "git", "status", "--porcelain"), "")
        self.assertFalse((self.f.home / "runs/r1/units/i.attempts").exists())

        vt = self.f.verdict("t")
        self.assertEqual(vt["verdict"], "red")
        self.assertIn("sign: a boundary comparison changed, and no test noticed (2)", vt["evidence"])
        self.assertTrue(vt["tests"]["new"])
        out = self.f.lng("retry", "--run", "r1", "--unit", "t").stdout
        shown = evidence_part(out) + "\n" + next(x for x in out.splitlines() if x.startswith("REASON "))
        self.assertIn("sign: a numeric constant changed, and no test noticed", shown)
        for leak in ("src/", "sgn.py", ">", "<", "return", "m-", "1 if", "x "):
            self.assertNotIn(leak, shown, leak)
        self.assertIsNone(re.search(r":\d", shown))

    def test_strong_tests_let_the_implementation_through(self):
        di, wt = self.hand_off(STRONG)
        self.f.commit(wt, "src/sgn.py", SIGN)
        self.f.gate(wt, di["prompt"], said="DONE i")
        v = self.f.verdict("i")
        self.assertEqual(v["verdict"], "green", v)
        self.assertEqual(self.f.verdict("t")["verdict"], "green")


class LoopholeTest(GateCase):
    def run_a(self, code, body, imports="from src.calc import add, sign"):
        self.f.set_adapter(adapter())
        d = self.start([unit("a", ["src/**", "tests/**"], tests="mutation")])["a"]
        wt = self.worktree(d)
        self.f.commit(wt, "src/calc.py", code)
        self.f.commit(wt, "tests/test_sign.py", test_module("Sign", body, imports))
        return self.gate(wt, d)

    def test_tests_that_watch_the_scratch_worktree_do_not_kill(self):
        body = WEAK + ("        out = subprocess.run(['git', 'status', '--porcelain', '--untracked-files=no'],\n"
                       "                             capture_output=True, text=True).stdout\n"
                       "        self.assertEqual(out, '')\n")
        v, out = self.run_a(CALC.replace("def sign(x):\n    return 1 if x > 0 else 0\n", SIGN), body,
                            "import subprocess\nfrom src.calc import sign")
        self.assertEqual(v["verdict"], "red", v)
        self.assertEqual(v["mutation"]["counts"]["survived"], 6)

    def test_changed_code_without_mutants_is_red(self):
        v, out = self.run_a(CALC + "\nfrom os import path as joined\n",
                            "    def test_joined(self):\n        self.assertTrue(hasattr(calc, 'joined'))\n",
                            "from src import calc")
        self.assertEqual(v["verdict"], "red", v)
        self.assertIn("gave no mutant", out["reason"])

    def test_switching_mutations_off_is_red(self):
        v, out = self.run_a(CALC.replace("def sign(x):\n    return 1 if x > 0 else 0\n",
                                         SIGN.replace("else 0\n", "else 0  # pragma: no mutate\n")), STRONG)
        self.assertEqual(v["verdict"], "red", v)
        self.assertIn("switch mutations off", out["reason"])


class GeneratorTest(unittest.TestCase):
    def test_python_mutants_cover_the_four_kinds_on_changed_lines_only(self):
        text = ('def f(x):\n    """x > 1"""\n    log("a < b")  # c > d\n    if x >= 2 and ok:\n'
                '        return True\n    return x == 3\n')
        found = gen.builtin("m.py", text, {3, 4, 5}, PYTHON)
        self.assertEqual(sorted((m["line"], m["old"], m["new"], m["kind"]) for m in found), [
            (3, "log('a < b')", "pass", "call"), (4, "2", "3", "constant"), (4, ">=", ">", "boundary"),
            (4, "and", "or", "logic"), (5, "True", "False", "boolean"), (5, "True", "None", "return")])
        self.assertTrue(all(gen.viable_python(gen.apply(text, m)) for m in found))
        self.assertIn("    if x > 2 and ok:\n", gen.apply(text, next(m for m in found if m["old"] == ">=")))

    def test_generic_mutants_skip_strings_comments_and_arrows(self):
        node = packs.load_pack("node")["tests"]
        line = '  if (a >= b && s === "x < y") { run(() => a->b); }  // c < d'
        found = gen.builtin("f.js", "function f() {\n" + line + "\n  log(a);\n  return a;\n}\n", {2, 3, 4}, node)
        self.assertEqual([(m["old"], m["new"], m["kind"]) for m in found], [
            (">=", ">", "boundary"), ("&&", "||", "logic"), ("===", "!==", "equality"),
            ("log(a);", "", "call"), ("a", "undefined", "return")])

    def test_python_arithmetic_is_binary_only(self):
        found = gen.builtin("m.py", "def f(a, b):\n    return -a + b * g(-2)\n", {2}, PYTHON)
        self.assertEqual([(m["old"], m["new"]) for m in found if m["kind"] == "arithmetic"], [("+", "-"), ("*", "/")])

    def test_ids_carry_the_enclosing_function(self):
        text = "def g(x):\n    return x > 0\n\n\ndef f(x):\n    return x > 0\n"
        found = mutation.number(gen.builtin("m.py", text, {2, 6}, PYTHON), {"m.py": text}, PYTHON)
        ids = [m["id"] for m in found if m["old"] == ">"]
        self.assertEqual(len(set(ids)), 2)
        self.assertFalse(any(i.endswith("-2") for i in ids))

    def test_ids_follow_content_not_line_numbers(self):
        a = gen.builtin("m.py", "def f(x):\n    return x > 0\n", {2}, PYTHON)
        b = gen.builtin("m.py", "\n\ndef f(x):\n    return x > 0\n", {4}, PYTHON)
        self.assertEqual([gen.ident(m) for m in a], [gen.ident(m) for m in b])
        c = gen.builtin("m.py", "def f(x):\n    return x > 1\n", {2}, PYTHON)
        self.assertNotEqual(gen.ident(a[0]), gen.ident(c[0]))


class SymbolTest(unittest.TestCase):
    def test_python_symbols(self):
        text = "class Amount:\n    def scaled(self, k):\n        return k > 1\n\n\ndef _help():\n    return 2\n"
        m = {"file": "a.py", "line": 3}
        self.assertEqual(gen.symbol(m, text, gen.names(["class Amount"]), PYTHON), "Amount")
        self.assertEqual(gen.symbol(m, text, gen.names(["class Amount", "def scaled(self, k)"]), PYTHON), "Amount.scaled")
        self.assertIsNone(gen.symbol(m, text, gen.names(["def scaled(self, k)"]), PYTHON))
        self.assertIsNone(gen.symbol({"file": "a.py", "line": 7}, text, ["Amount"], PYTHON))

    def test_brace_and_rust_symbols(self):
        node = packs.load_pack("node")["tests"]
        text = "export function parseAmount(s) {\n  if (s > 0) {\n    return 1;\n  }\n}\nfunction other() {\n  return 2;\n}\n"
        wanted = gen.names(["export function parseAmount(s: string): number"])
        self.assertEqual(gen.symbol({"file": "a.js", "line": 3}, text, wanted, node), "parseAmount")
        self.assertIsNone(gen.symbol({"file": "a.js", "line": 7}, text, wanted, node))
        rust = packs.load_pack("rust")["tests"]
        self.assertEqual(gen.symbol({"file": "src/lib.rs", "line": 9, "function": "<impl Display for Amount>::fmt"},
                                    "", ["Amount"], rust), "Amount")


class BindingTest(unittest.TestCase):
    CHANGED = {"src/a.rs": {3, 4, 5, 9}}

    def build(self, name, cfg, tests, changed=None):
        s = mutation.settings(cfg, packs.load_pack(name)["tests"])
        return tools.command(s["cmd"], cfg, packs.load_pack(name)["tests"], changed or self.CHANGED, tests,
                             "/tmp/d.diff", "/tmp/o"), s

    def test_cargo_mutants_command(self):
        cmd, s = self.build("rust", {"run": "cargo test --no-fail-fast {files}", "file_arg": "--test {stem}"},
                            ["tests/parse.rs"])
        self.assertEqual(cmd, "cargo mutants --in-diff /tmp/d.diff --output /tmp/o --in-place --no-shuffle -- --test parse")
        self.assertEqual(str(tools.report_path(s["outcomes"], "/wt", "/tmp/o")), "/tmp/o/mutants.out/outcomes.json")

    def test_stryker_command_uses_line_ranges(self):
        cmd, s = self.build("node", {"run": "npx vitest run {files}"}, ["a.test.ts"], {"src/a.ts": {3, 4, 5, 9}})
        self.assertEqual(cmd, "npx stryker run --mutate src/a.ts:3-5,src/a.ts:9-9 --reporters json")
        self.assertEqual(str(tools.report_path(s["outcomes"], "/wt", "/tmp/o")), "/wt/reports/mutation/mutation.json")

    def test_mutmut_command_filters_to_the_patch(self):
        cmd, _ = self.build("python", {"run": "python3 -m pytest -q {files} --junitxml={report}"},
                            ["tests/test_calc.py"], {"src/calc.py": {2}})
        self.assertEqual(cmd, "mutmut run --paths-to-mutate src/calc.py --use-patch-file /tmp/d.diff --runner "
                              "'python3 -m pytest -q tests/test_calc.py --junitxml=/dev/null' --no-progress; "
                              "mutmut junitxml --untested-policy=failure --suspicious-policy=failure > /tmp/o/mutmut.xml")

    def test_adapter_tool_overrides_the_pack(self):
        s = mutation.settings({"mutation": {"tool": "builtin", "threshold": 0.9}}, packs.load_pack("rust")["tests"])
        self.assertEqual((s["tool"], s["threshold"], s.get("cmd")), ("builtin", 0.9, None))
        self.assertEqual(mutation.validate({"mutation": {"tool": "pitest"}}), ["tests.mutation.tool: one of "
                                                                              "builtin, cargo-mutants, stryker, mutmut"])
        for bad in (0, 1.5, "0.8", True):
            self.assertTrue(mutation.validate({"mutation": {"threshold": bad}}), bad)

    def test_outcome_parsers(self):
        texts = {"src/lib.rs": "pub fn sign(x: i32) -> i32 {\n    if x > 0 { 1 } else { 0 }\n}\n"}
        span = {"start": {"line": 2, "column": 10}, "end": {"line": 2, "column": 11}}
        cargo = {"outcomes": [{"scenario": "Baseline", "summary": "Success"},
                              {"scenario": {"Mutant": {"file": "src/lib.rs", "span": span, "replacement": ">=",
                                                       "genre": "BinaryOperator", "function": {"function_name": "sign"}}},
                               "summary": "MissedMutant"}]}
        m = tools.cargo(cargo, texts)[0]
        self.assertEqual((m["old"], m["new"], m["kind"], m["status"], m["function"]), (">", ">=", "boundary", "survived", "sign"))
        with self.assertRaises(tools.Unreadable):
            tools.cargo({"outcomes": [{"scenario": "Baseline", "summary": "Failure"}]}, texts)
        stryker = {"files": {"src/lib.rs": {"mutants": [{"status": "NoCoverage", "replacement": ">=", "location": span},
                                                        {"status": "CompileError", "replacement": "<", "location": span}]}}}
        self.assertEqual([(m["kind"], m["status"]) for m in tools.stryker(stryker, texts)],
                         [("boundary", "survived"), ("boundary", "unviable")])
        odd = {"files": {"src/lib.rs": {"mutants": [{"status": "Ignored", "replacement": ">=", "location": span}]}}}
        self.assertEqual([m["status"] for m in tools.stryker(odd, texts)], ["survived"])
        xml = ('<testsuites><testsuite><testcase name="Mutant #1" file="src/lib.rs" line="2">'
               '<failure message="bad_survived">--- a\n+++ b\n-    if x > 0 { 1 }\n+    if x >= 0 { 1 }\n</failure>'
               '</testcase><testcase name="Mutant #2" file="src/lib.rs" line="2"/></testsuite></testsuites>')
        self.assertEqual([(m["old"], m["new"], m["status"]) for m in tools.mutmut(xml, texts)],
                         [(">", ">=", "survived"), ("", "", "killed")])


class OutcomeTest(unittest.TestCase):
    def test_broken_baseline_is_not_a_score(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "test_x.py").write_text("import unittest\n\n\nclass X(unittest.TestCase):\n"
                                                 "    def test_x(self):\n        self.assertEqual(1, 2)\n")
            cfg = {"run": "python3 -m unittest -v {files}", "report": "unittest"}
            with self.assertRaises(mutation.Stop) as e:
                mutation.baseline(tmp, cfg, PYTHON, ["test_x.py"])
            self.assertEqual(e.exception.key, "baseline")

    def test_only_failures_kill(self):
        res = lambda results, rc=1, text="": {"rc": rc, "results": results, "text": text}
        node = packs.load_pack("node")["tests"]
        self.assertEqual(mutation.outcome(res({"t.a": "fail"}), ["t.a"], node, False), "killed")
        self.assertEqual(mutation.outcome(res({"t.a": "pass", "t.b": "skip"}, 0), ["t.a", "t.b"], node, False), "survived")
        self.assertEqual(mutation.outcome(res({}, 1, "SyntaxError: x"), ["t.a"], node, False), "unviable")
        self.assertEqual(mutation.outcome(res({"t.a": "error"}, 1, "SyntaxError: Unexpected token"), ["t.a"], node,
                                          False), "unviable")
        self.assertEqual(mutation.outcome(res({}, "timeout"), ["t.a"], node, False), "timeout")


if __name__ == "__main__":
    unittest.main()
