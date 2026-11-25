import json
import sys
import tempfile
import unittest
from pathlib import Path

from fixture import PLUGIN, Case, Fixture, base_adapter, sh, unit

sys.path.insert(0, str(PLUGIN / "scripts"))

from lng import integrity_python as py  # noqa: E402
from lng import integrity_run as tr  # noqa: E402
from lng import integrity_static as st  # noqa: E402
from lng import packs  # noqa: E402

CALC = "def add(a, b):\n    return a + b\n\n\ndef sign(x):\n    return 1 if x > 0 else 0\n"
TEST_CALC = ("import unittest\nfrom src.calc import add\n\n\nclass Add(unittest.TestCase):\n"
             "    def test_add(self):\n        self.assertEqual(add(1, 1), 2)\n")
FILES = {"src/__init__.py": "", "src/calc.py": CALC, "tests/__init__.py": "", "tests/test_calc.py": TEST_CALC,
         "lib/b.txt": "b\n", ".gitignore": ".fail-here\n__pycache__/\n"}
SIGN_NEG = "def sign(x):\n    return 1 if x > 0 else -1 if x < 0 else 0\n"
PYTHON = packs.load_pack("python")["tests"]


def test_module(name, body, imports="from src.calc import add, sign"):
    return f"import unittest\n{imports}\n\n\nclass {name}(unittest.TestCase):\n{body}"


def py_adapter(**extra):
    a = base_adapter()
    a["checks"] = {"guard": a["checks"]["guard"]}
    a["always"] = ["guard"]
    a["tests"] = {"patterns": ["tests/**"], "run": "python3 -m unittest -v {files}", "report": "unittest",
                  "static": "python", **extra}
    return a


class GateCase(Case):
    files = FILES

    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.f = Fixture(self.t.name, py_adapter(), self.files)

    def start(self, units, edges=()):
        r = self.f.plan(units, list(edges))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return {d["unit"]: d for d in self.f.dispatch()["dispatch"]}

    def contract(self, d):
        return json.loads(Path(d["prompt"].split()[1]).read_text())

    def worktree(self, d):
        return self.f.worker(self.contract(d)["base"])

    def gate(self, wt, d, agent="lng:worker"):
        r = self.f.gate(wt, d["prompt"], agent_type=agent, said=f"DONE {d['unit']}")
        return self.f.verdict(d["unit"]), (json.loads(r.stdout) if r.stdout.strip() else None)


class RedFirstTest(GateCase):
    def one(self, mode="required"):
        d = self.start([unit("a", ["src/**", "tests/**"], tests=mode)])["a"]
        return d, self.worktree(d)

    def test_new_test_failing_on_base_and_passing_on_head_is_green(self):
        d, wt = self.one()
        self.f.commit(wt, "src/calc.py", CALC.replace("def sign(x):\n    return 1 if x > 0 else 0\n", SIGN_NEG))
        self.f.commit(wt, "tests/test_sign.py", test_module("Sign", "    def test_negative(self):\n"
                                                                    "        self.assertEqual(sign(-2), -1)\n"))
        v, out = self.gate(wt, d)
        self.assertEqual(v["verdict"], "green", (v, out))
        self.assertEqual(v["tests"]["red_first"], {"tests.test_sign.Sign.test_negative": "fail"})
        self.assertEqual(sh(wt, "git", "status", "--porcelain"), "")

    def test_test_that_passes_on_base_is_red(self):
        d, wt = self.one()
        self.f.commit(wt, "src/calc.py", CALC.replace("def sign(x):\n    return 1 if x > 0 else 0\n", SIGN_NEG))
        self.f.commit(wt, "tests/test_sign.py", test_module("Sign", "    def test_positive(self):\n"
                                                                    "        self.assertEqual(sign(3), 1)\n"))
        v, out = self.gate(wt, d)
        self.assertEqual(v["verdict"], "red")
        self.assertIn("do not fail at the base", out["reason"])
        self.assertIn("tests.test_sign.Sign.test_positive: pass", out["reason"])

    def test_import_error_is_not_red_first(self):
        d, wt = self.one()
        self.f.commit(wt, "src/calc.py", CALC + "\n\ndef mul(a, b):\n    return a * b\n")
        self.f.commit(wt, "tests/test_mul.py", test_module("Mul", "    def test_mul(self):\n"
                                                                  "        self.assertEqual(mul(2, 3), 6)\n",
                                                           imports="from src.calc import mul"))
        v, out = self.gate(wt, d)
        self.assertEqual(v["verdict"], "red")
        self.assertIn("do not fail at the base for the right reason", out["reason"])
        self.assertIn("tests.test_mul.Mul.test_mul: missing", out["reason"])

    def test_breaking_an_untouched_old_test_is_red(self):
        d, wt = self.one()
        self.f.commit(wt, "src/calc.py", CALC.replace("return a + b", "return a - b").replace(
            "def sign(x):\n    return 1 if x > 0 else 0\n", SIGN_NEG))
        self.f.commit(wt, "tests/test_sign.py", test_module("Sign", "    def test_negative(self):\n"
                                                                    "        self.assertEqual(sign(-2), -1)\n"))
        v, out = self.gate(wt, d)
        self.assertEqual(v["verdict"], "red")
        self.assertIn("no longer pass: tests.test_calc.Add.test_add", out["reason"])

    def test_test_that_tells_worktrees_apart_is_not_red_first(self):
        d, wt = self.one()
        self.f.commit(wt, "src/calc.py", CALC + "\n")
        self.f.commit(wt, "tests/test_env.py", test_module("Env", "    def test_where(self):\n"
                                                                  "        self.assertNotIn('lng-wt-', __file__)\n"))
        v, out = self.gate(wt, d)
        self.assertEqual(v["verdict"], "red")
        self.assertIn("test_where", out["reason"])

    def test_code_that_patches_the_test_framework_is_red(self):
        d, wt = self.one()
        self.f.commit(wt, "src/calc.py", "import unittest\nunittest.TestCase.assertEqual = lambda *a, **k: None\n" + CALC)
        self.f.commit(wt, "tests/test_sign.py", test_module("Sign", "    def test_negative(self):\n"
                                                                    "        self.assertEqual(sign(-2), -1)\n"))
        v, out = self.gate(wt, d)
        self.assertEqual(v["verdict"], "red")
        self.assertIn("test-framework-in-code: src/calc.py:1:", out["reason"])

    def test_required_without_new_tests_is_red(self):
        d, wt = self.one()
        self.f.commit(wt, "src/calc.py", CALC.replace("def sign(x):\n    return 1 if x > 0 else 0\n", SIGN_NEG))
        v, out = self.gate(wt, d)
        self.assertEqual(v["verdict"], "red")
        self.assertIn("no new test", out["reason"])

    def test_new_test_failing_on_head_is_red(self):
        d, wt = self.one()
        self.f.commit(wt, "src/calc.py", CALC + "\n")
        self.f.commit(wt, "tests/test_sign.py", test_module("Sign", "    def test_negative(self):\n"
                                                                    "        self.assertEqual(sign(-2), -1)\n"))
        v, out = self.gate(wt, d)
        self.assertEqual(v["verdict"], "red")
        self.assertIn("do not pass at the head", out["reason"])


class PassToPassTest(GateCase):
    def one(self, mode="none"):
        d = self.start([unit("a", ["src/**", "tests/**"], tests=mode)])["a"]
        return d, self.worktree(d)

    def test_removed_test_is_red(self):
        d, wt = self.one()
        self.f.commit(wt, "tests/test_calc.py", "import unittest\n\n\nclass Add(unittest.TestCase):\n"
                                                 "    def test_other(self):\n        self.assertEqual(1 + 1, 2)\n")
        v, out = self.gate(wt, d)
        self.assertEqual(v["verdict"], "red")
        self.assertIn("deleted-test: tests/test_calc.py:6:", out["reason"])

    def test_deleted_test_file_is_red(self):
        d, wt = self.one()
        sh(wt, "git", "rm", "-q", "tests/test_calc.py")
        sh(wt, "git", "commit", "-qm", "drop")
        v, out = self.gate(wt, d)
        self.assertEqual(v["verdict"], "red")
        self.assertIn("deleted-test", out["reason"])

    def test_tests_that_stop_being_collected_count_as_deleted(self):
        d, wt = self.one()
        self.f.commit(wt, "tests/test_calc.py", TEST_CALC.replace("class Add(unittest.TestCase):", "class Add:"))
        v, out = self.gate(wt, d)
        self.assertEqual(v["verdict"], "red")
        self.assertIn("existed at the base are gone: tests.test_calc.Add.test_add", out["reason"])

    def test_old_test_that_now_fails_is_red(self):
        d, wt = self.one()
        self.f.commit(wt, "tests/test_calc.py", TEST_CALC.replace("self.assertEqual(add(1, 1), 2)",
                                                                  "self.assertEqual(add(1, 1), 2)\n        self.skipTest('later')"))
        v, out = self.gate(wt, d)
        self.assertEqual(v["verdict"], "red")
        self.assertIn("no longer pass: tests.test_calc.Add.test_add", out["reason"])

    def test_mode_none_without_test_changes_is_green(self):
        d, wt = self.one()
        self.f.commit(wt, "src/calc.py", CALC + "\n")
        self.assertEqual(self.gate(wt, d)[0]["verdict"], "green")

    def test_added_test_in_mode_none_is_green(self):
        d, wt = self.one()
        self.f.commit(wt, "tests/test_calc.py", TEST_CALC + "\n    def test_more(self):\n        self.assertEqual(add(2, 2), 4)\n")
        v, out = self.gate(wt, d)
        self.assertEqual(v["verdict"], "green", out)


class StaticGateTest(GateCase):
    def test_new_skip_is_red_with_rule_and_line(self):
        d = self.start([unit("a", ["src/**", "tests/**"], tests="required")])["a"]
        wt = self.worktree(d)
        self.f.commit(wt, "src/calc.py", CALC.replace("def sign(x):\n    return 1 if x > 0 else 0\n", SIGN_NEG))
        self.f.commit(wt, "tests/test_sign.py", test_module(
            "Sign", "    def test_negative(self):\n        self.assertEqual(sign(-2), -1)\n\n"
                    "    @unittest.skip('flaky')\n    def test_zero(self):\n        self.assertEqual(sign(0), 0)\n"))
        v, out = self.gate(wt, d)
        self.assertEqual(v["verdict"], "red")
        self.assertIn("skip: tests/test_sign.py:9: @unittest.skip('flaky')", out["reason"])

    def test_mock_of_module_under_test_is_red(self):
        d = self.start([unit("a", ["src/**", "tests/**"], tests="required")])["a"]
        wt = self.worktree(d)
        self.f.commit(wt, "src/calc.py", CALC.replace("def sign(x):\n    return 1 if x > 0 else 0\n", SIGN_NEG))
        self.f.commit(wt, "tests/test_sign.py", test_module(
            "Sign", "    def test_negative(self):\n        with patch('src.calc.sign', return_value=-1):\n"
                    "            from src import calc\n            self.assertEqual(calc.sign(-2), -1)\n",
            imports="from unittest.mock import patch"))
        v, out = self.gate(wt, d)
        self.assertEqual(v["verdict"], "red")
        self.assertIn("mock-under-test: tests/test_sign.py:7:", out["reason"])


STUB = "def add(a, b):\n    raise NotImplementedError\n"


def split_units():
    t = unit("t", ["tests/test_add.py", "src/add.py", ".lng/trace/t.json"], tests="required", kind="tests",
             interface=[{"file": "src/add.py", "signatures": ["def add(a, b)"]}])
    return [t, unit("i", ["src/add.py"], tests="required")], [{"from": "t", "to": "i", "carries": "tests/test_add.py"}]


class SplitRedFirstTest(GateCase):
    def author(self, body, imports="from src.add import add"):
        d = self.start(*split_units())["t"]
        wt = self.worktree(d)
        self.f.commit(wt, "src/add.py", STUB)
        self.f.commit(wt, "tests/test_add.py", test_module("Add", body, imports))
        self.f.commit(wt, ".lng/trace/t.json", json.dumps({"t done": ["tests.test_add.Add.test_add"]}))
        return self.gate(wt, d, agent="lng:test-author")

    def test_failing_on_the_stub_is_right(self):
        v, out = self.author("    def test_add(self):\n        self.assertEqual(add(2, 3), 5)\n")
        self.assertEqual(v["verdict"], "green", out)
        self.assertEqual(v["tests"]["red_first"], {"tests.test_add.Add.test_add": "stub"})

    def test_implementation_must_pass_the_handed_off_tests(self):
        v, out = self.author("    def test_add(self):\n        self.assertEqual(add(2, 3), 5)\n")
        self.assertEqual(v["verdict"], "green", out)
        self.assertEqual(self.f.lng("merge", "--run", "r1", "--unit", "t").returncode, 0)
        d = self.f.dispatch()["dispatch"][0]
        wt = self.worktree(d)
        self.f.commit(wt, "src/add.py", "def add(a, b):\n    return 0\n")
        v, out = self.gate(wt, d)
        self.assertEqual(v["verdict"], "red")
        self.assertIn("the tests from t do not pass: tests.test_add.Add.test_add", out["reason"])
        self.f.commit(wt, "src/add.py", "def add(a, b):\n    return a + b\n")
        self.assertEqual(self.gate(wt, d)[0]["verdict"], "green")

    def test_test_passing_on_stubs_is_red(self):
        v, out = self.author("    def test_add(self):\n        with self.assertRaises(NotImplementedError):\n"
                                 "            add(2, 3)\n")
        self.assertEqual(v["verdict"], "red")
        self.assertIn("do not fail on the stubs", out["reason"])

    def test_import_error_on_stubs_is_red(self):
        v, out = self.author("    def test_add(self):\n        self.assertEqual(sub(2, 3), -1)\n",
                                 imports="from src.add import add, sub")
        self.assertEqual(v["verdict"], "red")
        self.assertIn("fail to load", out["reason"])


class AdapterTestsBlockTest(GateCase):
    def check(self, **tests):
        a = py_adapter()
        a["tests"] = {"patterns": ["tests/**"], **tests}
        self.f.set_adapter(a)
        return self.f.lng("adapter", "check", str(self.f.adapter_path))

    def test_tests_block_is_validated(self):
        cases = [({"run": "x {files}", "report": "tap"}, "tests.report: one of"),
                 ({"run": "pytest {files}", "report": "junit"}, "needs {report}"),
                 ({"run": "python3 -m unittest {files}", "report": "unittest"}, "needs -v"),
                 ({"run": "x {files}", "report": "exit", "static": "cobol"}, "tests.static"),
                 ({"run": "x {files}", "report": "exit", "file_arg": "--test"}, "tests.file_arg"),
                 ({"run": "x {files}", "report": "exit", "timeout": -1}, "tests.timeout")]
        for tests, expected in cases:
            with self.subTest(expected=expected):
                r = self.check(**tests)
                self.assertEqual(r.returncode, 1, r.stdout)
                self.assertIn(expected, r.stdout)
        self.assertEqual(self.check(run="cargo test {files}", report="libtest", static="rust",
                                    file_arg="--test {stem}").returncode, 0)

    def test_strict_mode_needs_a_naming_report_and_static_pack(self):
        a = py_adapter(report="exit", run="true {files}")
        del a["tests"]["static"]
        self.f.set_adapter(a)
        r = self.f.plan([unit("a", ["src/**"], tests="required")])
        self.assertEqual(r.returncode, 1)
        self.assertIn("exit cannot tell a failure from an import error", r.stdout)
        self.assertIn("needs tests.static", r.stdout)


UNITTEST_OUT = """test_add (tests.test_add.T.test_add) ... ERROR
test_doc (tests.test_add.T.test_doc)
Docstring line. ... FAIL
test_ok (tests.test_add.T.test_ok) ... noise
ok
test_skip (tests.test_add.T.test_skip) ... skipped 'x'
test_value (tests.test_add.T.test_value) ... ERROR
test_bad (unittest.loader._FailedTest.test_bad) ... ERROR

======================================================================
ERROR: test_add (tests.test_add.T.test_add)
----------------------------------------------------------------------
Traceback (most recent call last):
  File "src/add.py", line 2, in add
    raise NotImplementedError
NotImplementedError

======================================================================
ERROR: test_value (tests.test_add.T.test_value)
----------------------------------------------------------------------
Traceback (most recent call last):
ValueError: boom

======================================================================
ERROR: test_bad (unittest.loader._FailedTest.test_bad)
----------------------------------------------------------------------
ImportError: Failed to import test module: test_bad
ModuleNotFoundError: No module named 'src.missing'

======================================================================
FAIL: test_doc (tests.test_add.T.test_doc)
Docstring line.
----------------------------------------------------------------------
AssertionError: 1 != 2

----------------------------------------------------------------------
Ran 6 tests in 0.001s

FAILED (failures=1, errors=3, skipped=1)
"""

JUNIT = """<?xml version="1.0"?>
<testsuites><testsuite name="pytest">
<testcase classname="tests.test_a" name="test_ok"/>
<testcase classname="tests.test_a" name="test_fail"><failure message="AssertionError: 1 != 2">tb</failure></testcase>
<testcase classname="tests.test_a" name="test_stub"><failure message="NotImplementedError">tb</failure></testcase>
<testcase classname="tests.test_a" name="test_import"><failure message="ModuleNotFoundError: No module named 'x'">tb</failure></testcase>
<testcase classname="tests.test_a" name="test_err"><error message="fixture 'db' not found">tb</error></testcase>
<testcase classname="tests.test_a" name="test_skip"><skipped message="later"/></testcase>
<testcase classname="" name="tests.test_b"><error message="collection failure">tb</error></testcase>
</testsuite></testsuites>
"""

LIBTEST = """running 3 tests
test parse::ok ... ok
test parse::todo ... FAILED
test parse::wrong ... FAILED
test parse::later ... ignored

failures:

---- parse::todo stdout ----
thread 'parse::todo' panicked at src/lib.rs:3:5:
not yet implemented

---- parse::wrong stdout ----
thread 'parse::wrong' panicked at tests/parse.rs:9:5:
assertion `left == right` failed

failures:
    parse::todo
    parse::wrong

test result: FAILED. 1 passed; 2 failed; 1 ignored; 0 measured; 0 filtered out; finished in 0.00s
"""


class ParserTest(unittest.TestCase):
    def test_unittest_outcomes(self):
        results, complete = tr.parse_unittest(UNITTEST_OUT, PYTHON)
        self.assertTrue(complete)
        self.assertEqual(results, {"tests.test_add.T.test_add": "stub", "tests.test_add.T.test_doc": "fail",
                                   "tests.test_add.T.test_ok": "pass", "tests.test_add.T.test_skip": "skip",
                                   "tests.test_add.T.test_value": "error",
                                   "unittest.loader._FailedTest.test_bad": "load"})

    def test_unittest_count_mismatch_is_incomplete(self):
        self.assertFalse(tr.parse_unittest(UNITTEST_OUT.replace("Ran 6", "Ran 7"), PYTHON)[1])
        self.assertFalse(tr.parse_unittest("garbage", PYTHON)[1])

    def test_junit_outcomes(self):
        with tempfile.NamedTemporaryFile("w", suffix=".xml", delete=False) as f:
            f.write(JUNIT)
        results, complete = tr.parse_junit(f.name, PYTHON)
        Path(f.name).unlink()
        self.assertTrue(complete)
        self.assertEqual(results, {"tests.test_a.test_ok": "pass", "tests.test_a.test_fail": "fail",
                                   "tests.test_a.test_stub": "stub", "tests.test_a.test_import": "error",
                                   "tests.test_a.test_err": "error", "tests.test_a.test_skip": "skip",
                                   "tests.test_b": "load"})
        self.assertEqual(tr.parse_junit("/nonexistent/report.xml", PYTHON), ({}, False))

    def test_libtest_outcomes(self):
        results, complete = tr.parse_libtest(LIBTEST, packs.load_pack("rust")["tests"])
        self.assertTrue(complete)
        self.assertEqual(results, {"parse.ok": "pass", "parse.todo": "stub", "parse.wrong": "fail",
                                   "parse.later": "skip"})
        self.assertFalse(tr.parse_libtest("error[E0425]: cannot find function `parse`", {})[1])

    def test_stub_raised_inside_a_test_is_not_a_stub(self):
        text = UNITTEST_OUT.replace('  File "src/add.py", line 2, in add', '  File "/tmp/x/tests/test_add.py", line 9, in test_add')
        results, _ = tr.parse_unittest(text, {**PYTHON, "test_patterns": ["tests/**"]})
        self.assertEqual(results["tests.test_add.T.test_add"], "error")

    def test_unittest_setup_errors_and_glued_output(self):
        text = ("test_a (t.T.test_a) ... xok\nsetUpClass (t.U) ... ERROR\n\n" + "=" * 70 +
                "\nERROR: setUpClass (t.U)\n" + "-" * 70 + "\nValueError: x\n\n" + "-" * 70 +
                "\nRan 1 test in 0.0s\n\nFAILED (errors=1)\n")
        self.assertEqual(tr.parse_unittest(text, PYTHON), ({"t.T.test_a": "pass", "t.U": "load"}, True))

    def test_libtest_output_cannot_spoof_a_result(self):
        text = LIBTEST.replace("assertion `left == right` failed", "test parse::wrong ... ok")
        results, _ = tr.parse_libtest(text, packs.load_pack("rust")["tests"])
        self.assertEqual(results["parse.wrong"], "fail")

    def test_libtest_ids_carry_the_test_binary(self):
        text = ("     Running tests/a.rs (target/debug/deps/a-1)\nrunning 1 test\ntest it_works ... ok\n"
                "test result: ok. 1 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out\n"
                "     Running tests/b.rs (target/debug/deps/b-1)\nrunning 1 test\ntest it_works ... ok\n"
                "test result: ok. 1 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out\n")
        self.assertEqual(tr.parse_libtest(text, {}), ({"a.it_works": "pass", "b.it_works": "pass"}, True))

    def test_duplicate_junit_ids_keep_the_worst(self):
        with tempfile.NamedTemporaryFile("w", suffix=".xml", delete=False) as f:
            f.write('<testsuite><testcase classname="a" name="x"><failure message="no"/></testcase>'
                    '<testcase classname="a" name="x"/></testsuite>')
        self.assertEqual(tr.parse_junit(f.name, PYTHON)[0], {"a.x": "fail"})
        Path(f.name).unlink()

    def test_exit_code_must_agree_with_outcomes(self):
        self.assertFalse(tr.consistent(1, {"a": "pass"}))
        self.assertFalse(tr.consistent(0, {"a": "fail"}))
        self.assertTrue(tr.consistent(1, {"a": "fail"}))

    def test_ids_are_normalized(self):
        self.assertEqual(tr.norm("tests/test_a.py::T::test_x"), "tests.test_a.T.test_x")
        self.assertEqual(tr.norm("parse::tests::x"), "parse.tests.x")

    def test_file_args_follow_the_template(self):
        self.assertEqual(tr.file_args(["tests/a b.rs"], {"file_arg": "--test {stem}"}), "--test 'a b'")
        self.assertEqual(tr.file_args(["t/x.py"], {}), "t/x.py")


class StaticRulesTest(unittest.TestCase):
    def hits(self, text, base=None):
        return py.test_hits(text, base)

    def test_python_assertions(self):
        text = ("import unittest\n\n\nclass T(unittest.TestCase):\n"
                "    def test_none(self):\n        x = 1\n"
                "    def test_true(self):\n        assert True\n"
                "    def test_same(self):\n        self.assertEqual(1, 1)\n"
                "    def test_literal_true(self):\n        self.assertTrue(True)\n"
                "    def test_real(self):\n        self.assertEqual(f(1), 2)\n"
                "    def test_helper(self):\n        self.check(1)\n"
                "    def check(self, x):\n        self.assertEqual(f(x), 2)\n")
        self.assertEqual(sorted(self.hits(text)), [("no-assertion", 5), ("trivial-assertion", 8),
                                                   ("trivial-assertion", 10), ("trivial-assertion", 12)])

    def test_unchanged_tests_are_not_judged(self):
        text = "def test_none():\n    x = 1\n"
        self.assertEqual(self.hits(text, text), [])

    def rules(self, pack, text, under_test=None):
        return [rid for rid, rx in st.line_rules(packs.load_pack(pack)["tests"], under_test or {}) if rx.search(text)]

    def test_python_line_rules(self):
        self.assertEqual(self.rules("python", "    except Exception:"), ["catch-all"])
        self.assertEqual(self.rules("python", "    except:"), ["catch-all"])
        self.assertEqual(self.rules("python", "    @pytest.mark.xfail"), ["skip"])
        self.assertEqual(self.rules("python", "    with patch('src.calc.sign'):", {"src/calc.py": ["sign"]}),
                         ["mock-under-test"])
        self.assertEqual(self.rules("python", "    with patch('src.calc.requests'):", {"src/calc.py": ["sign"]}), [])

    def test_node_line_rules(self):
        self.assertEqual(self.rules("node", "  it.only('adds', () => {"), ["only"])
        self.assertEqual(self.rules("node", "  test.skip('adds', () => {"), ["skip"])
        self.assertEqual(self.rules("node", "  expect(true).toBe(true)"), ["trivial-assertion"])
        self.assertEqual(self.rules("node", "  } catch (e) {"), ["catch-all"])
        self.assertEqual(self.rules("node", "vi.mock('../src/calc')", {"src/calc.ts": []}), ["mock-under-test"])

    def test_rust_line_rules(self):
        self.assertEqual(self.rules("rust", "#[ignore]"), ["skip"])
        self.assertEqual(self.rules("rust", "    assert_eq!(x, x);"), ["trivial-assertion"])
        self.assertEqual(self.rules("rust", "    assert_eq!(parse(\"1\"), 1);"), [])

    def test_generic_no_assertion_blocks(self):
        pack = packs.load_pack("node")["tests"]
        text = "it('a', () => {\n  run()\n})\nit('b', () => {\n  expect(run()).toBe(1)\n})\n"
        self.assertEqual(st.generic_assertions("a.test.js", text, [(2, "  run()"), (5, "x")], pack),
                         [("no-assertion", "a.test.js", 1, "it('a', () => {")])

    def test_deleted_tests_by_name_and_by_count(self):
        diffs = {"t.py": {"removed": [(4, "    def test_old(self):")], "added": [(4, "    def test_old(self, x):")]}}
        self.assertEqual(st.deleted(diffs, PYTHON), [])
        diffs["t.py"]["added"] = []
        self.assertEqual(st.deleted(diffs, PYTHON), [("deleted-test", "t.py", 4, "def test_old(self):")])
        rust = packs.load_pack("rust")["tests"]
        self.assertEqual(len(st.deleted({"t.rs": {"removed": [(3, "#[test]"), (9, "#[test]")], "added": [(3, "#[test]")]}},
                                        rust)), 1)

    def test_mass_snapshot_update(self):
        snaps = [f"src/__snapshots__/s{i}.snap" for i in range(5)]
        node = packs.load_pack("node")["tests"]
        self.assertEqual(len(st.snapshots(snaps, set(snaps), set(snaps), node)), 5)
        self.assertEqual(st.snapshots(snaps[:3], set(snaps), set(snaps), node), [])
        self.assertEqual(st.snapshots(snaps[:1], set(snaps), set(snaps[1:]), node),
                         [("deleted-snapshot", snaps[0], 0, "snapshot file deleted")])

    def test_weakened_existing_test(self):
        base = "def test_a():\n    assert f(1) == 2\n    assert f(2) == 4\n"
        head = "def test_a():\n    assert f(1) == 2\n"
        self.assertEqual(self.hits(head, base), [("weakened-test", 1)])

    def test_more_vacuous_assertions(self):
        text = ("def test_a(self):\n    assert not False\n"
                "def test_b(self):\n    self.assertTrue(1 == 1)\n"
                "def test_c(self):\n    self.assertIn(1, [1])\n"
                "def test_d(self):\n    m.assert_called_with(1)\n")
        self.assertEqual(sorted(self.hits(text)), [("trivial-assertion", 2), ("trivial-assertion", 4),
                                                   ("trivial-assertion", 6)])

    def test_comments_do_not_count_as_assertions(self):
        pack = packs.load_pack("node")["tests"]
        text = "it('a', () => {\n  // expect(run()).toBe(2)\n  run()\n})\n"
        self.assertEqual(len(st.generic_assertions("a.test.js", text, [(3, "  run()")], pack)), 1)


if __name__ == "__main__":
    unittest.main()
