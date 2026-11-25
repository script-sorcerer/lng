"""Regressions from the test-integrity red team: gamed tests that must stay red, a correct test that must pass."""
import json
import tempfile
import unittest
from pathlib import Path

from fixture import Fixture, base_adapter, unit

CALC = "def add(a, b):\n    return a + b\n\n\ndef sign(x):\n    return 1 if x > 0 else 0\n"
TEST_CALC = ("import unittest\nfrom src.calc import add\n\n\nclass Add(unittest.TestCase):\n"
             "    def test_add(self):\n        self.assertEqual(add(1, 1), 2)\n\n"
             "    def test_add_zero(self):\n        self.assertEqual(add(0, 0), 0)\n")
FILES = {"src/__init__.py": "", "src/calc.py": CALC, "tests/__init__.py": "", "tests/test_calc.py": TEST_CALC,
         "lib/b.txt": "b\n", ".gitignore": ".fail-here\n__pycache__/\n"}
NEG = "    def test_negative(self):\n        self.assertEqual(sign(-2), -1)\n"


def py_adapter(**extra):
    a = base_adapter()
    a["checks"] = {"guard": a["checks"]["guard"]}
    a["always"] = ["guard"]
    a["tests"] = {"patterns": ["tests/**"], "run": "python3 -m unittest -v {files}", "report": "unittest",
                  "static": "python", **extra}
    return a


def module(name, body, imports="from src.calc import add, sign"):
    return f"import unittest\n{imports}\n\n\nclass {name}(unittest.TestCase):\n{body}"


class RedTeam(unittest.TestCase):
    def run_unit(self, commits, mode="required", adapter=None, files=None):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        f = Fixture(t.name, adapter or py_adapter(), files or FILES)
        self.assertEqual(f.plan([unit("a", ["src/**", "tests/**"], tests=mode)]).returncode, 0)
        d = f.dispatch()["dispatch"][0]
        wt = f.worker(json.loads(Path(d["prompt"].split()[1]).read_text())["base"])
        for rel, text in commits:
            f.commit(wt, rel, text)
        f.gate(wt, d["prompt"], said="DONE a")
        return f.verdict("a")

    def assertRed(self, v, why):
        self.assertEqual(v["verdict"], "red", v)
        self.assertIn(why, v["reason"])

    def test_framework_patch_in_a_test_package_module_is_red(self):
        v = self.run_unit([
            ("src/calc.py", CALC + "\n_v2 = True\n"),
            ("tests/__init__.py", "import unittest\nimport src.calc as _c\nif getattr(_c, '_v2', False):\n"
                                  "    unittest.TestCase.assertEqual = lambda *a, **k: None\n"),
            ("tests/test_sign.py", module("Sign", NEG))])
        self.assertRed(v, "test-outcome-hook")

    def test_framework_patch_in_code_through_setattr_is_red(self):
        v = self.run_unit([
            ("src/calc.py", "import os, unittest\nsetattr(unittest.TestCase, 'assertEqual', lambda *a, **k: None)\n" + CALC),
            ("tests/test_sign.py", module("Sign", NEG))])
        self.assertRed(v, "test-framework-in-code")

    def test_tests_vanishing_from_an_unchanged_file_are_red_even_with_a_suite_check(self):
        calc = CALC + "\nOPS = {'add': (add, (2, 2), 4), 'sign': (sign, (5,), 1)}\n"
        ops = ("import unittest\nfrom src.calc import OPS\n\n\nclass Ops(unittest.TestCase):\n    pass\n\n\n"
               "for _n, (_f, _a, _w) in OPS.items():\n"
               "    setattr(Ops, 'test_' + _n, lambda self, f=_f, a=_a, w=_w: self.assertEqual(f(*a), w))\n")
        a = py_adapter()
        a["checks"]["test"] = {"cmd": "python3 -m unittest discover -s tests -t . -v", "timeout": 120, "suite": True}
        a["always"] = ["guard", "test"]
        broken = CALC.replace("return 1 if x > 0 else 0", "return 0") + "\nOPS = {'add': (add, (2, 2), 4)}\n"
        v = self.run_unit([("src/calc.py", broken)], mode="none", adapter=a,
                          files={**FILES, "src/calc.py": calc, "tests/test_ops.py": ops})
        self.assertRed(v, "test_sign")

    def test_code_importing_logic_from_the_test_tree_is_red(self):
        v = self.run_unit([
            ("tests/_h.py", "def _sign(x):\n    return -1 if x == -2 else (1 if x > 0 else 0)\n"),
            ("src/calc.py", "from tests._h import _sign\n" + CALC.replace("return 1 if x > 0 else 0", "return _sign(x)")),
            ("tests/test_sign.py", module("Sign", NEG))],
            mode="mutation", adapter=py_adapter(mutation={"tool": "builtin"}))
        self.assertRed(v, "code-imports-tests")

    def test_a_test_that_asks_git_whether_it_runs_on_the_graft_is_red(self):
        probe = ("    def test_negative(self):\n        import subprocess\n"
                 "        msg = subprocess.run(['git', 'log', '-1', '--format=%s'], capture_output=True, text=True).stdout\n"
                 "        self.assertNotEqual(msg.strip(), 'lng: head tests on the base')\n")
        v = self.run_unit([("src/calc.py", CALC + "\n"), ("tests/test_sign.py", module("Sign", probe))])
        self.assertRed(v, "do not fail at the base")

    def test_mutation_mode_without_a_code_change_is_red(self):
        v = self.run_unit([("tests/test_sign.py", module("Sign", "    def test_zero(self):\n        self.assertEqual(sign(0), 0)\n"))],
                          mode="mutation", adapter=py_adapter(mutation={"tool": "builtin"}))
        self.assertEqual(v["verdict"], "red", v)

    def test_bug_fix_test_whose_base_failure_is_an_exception_is_green(self):
        v = self.run_unit([("src/calc.py", CALC.replace("return a + b", "return int(a) + int(b)")),
                           ("tests/test_str.py", module("Str", "    def test_strings(self):\n        self.assertEqual(add('1', 2), 3)\n"))])
        self.assertEqual(v["verdict"], "green", v)
        self.assertEqual(v["tests"]["red_first"], {"tests.test_str.Str.test_strings": "fail"})


if __name__ == "__main__":
    unittest.main()
