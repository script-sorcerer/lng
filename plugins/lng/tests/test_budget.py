"""Time budget for new tests (spec 9.9)."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

from fixture import PLUGIN, Fixture, sh, unit
from test_integrity import CALC, FILES, GateCase, py_adapter, test_module

sys.path.insert(0, str(PLUGIN / "scripts"))

from lng import integrity  # noqa: E402
from lng import integrity_budget as bud  # noqa: E402

# A junit writer for unittest, so the tests need no pytest. NO_TIMES=1 leaves the time attributes out.
JUNIT = '''import os
import sys
import time
import unittest
from xml.sax.saxutils import escape, quoteattr


class Result(unittest.TestResult):
    def __init__(self):
        super().__init__()
        self.rows = {}

    def startTest(self, test):
        super().startTest(test)
        self.rows[test.id()] = ["pass", 0.0, ""]
        self.began = time.perf_counter()

    def stopTest(self, test):
        self.rows[test.id()][1] = time.perf_counter() - self.began
        super().stopTest(test)

    def addFailure(self, test, err):
        super().addFailure(test, err)
        self.rows.setdefault(test.id(), ["", 0.0, ""])[::2] = ["failure", self._exc_info_to_string(err, test)]

    def addError(self, test, err):
        super().addError(test, err)
        self.rows.setdefault(test.id(), ["", 0.0, ""])[::2] = ["error", self._exc_info_to_string(err, test)]


report, files = sys.argv[1], sys.argv[2:]
sys.path.insert(0, os.getcwd())
result = Result()
unittest.defaultTestLoader.loadTestsFromNames([f[:-3].replace("/", ".") for f in files]).run(result)
cases = []
for tid, (outcome, secs, text) in result.rows.items():
    cls, name = tid.rsplit(".", 1)
    timed = "" if os.environ.get("NO_TIMES") else f' time="{secs:.3f}"'
    body = "" if outcome == "pass" else f"<{outcome} message={quoteattr(text.strip().splitlines()[-1])}>{escape(text)}</{outcome}>"
    cases.append(f"<testcase classname={quoteattr(cls)} name={quoteattr(name)}{timed}>{body}</testcase>")
with open(report, "w") as out:
    out.write("<testsuite>" + "".join(cases) + "</testsuite>")
sys.exit(0 if result.wasSuccessful() else 1)
'''
SIGN_NEG = CALC.replace("def sign(x):\n    return 1 if x > 0 else 0\n",
                        "def sign(x):\n    return 1 if x > 0 else -1 if x < 0 else 0\n")
SGN = "def sign(x):\n    return 1 if x > 0 else -1 if x < 0 else 0\n"
STUB = "def sign(x):\n    raise NotImplementedError\n"
# A busy wait, not a sleep: the base catalog already rejects a fixed sleep in a test.
BURN = ("        end = time.perf_counter() + {secs}\n"
        "        while time.perf_counter() < end:\n            pass\n")
FAST = "    def test_negative(self):\n        self.assertEqual(sign(-2), -1)\n"
SLOW = FAST + BURN.format(secs=0.6)
# Slow in its first run only: the marker lives outside the throwaway worktrees.
ONCE = (FAST + "        mark = os.path.join(os.environ['LNG_HOME'], 'ran')\n"
        "        first = not os.path.exists(mark)\n"
        "        with open(mark, 'a') as f:\n            f.write('x\\n')\n"
        "        if first:\n" + BURN.format(secs=0.6).replace("        ", "            "))
IMPORTS = "import os\nimport time\nfrom src.calc import add, sign"
OLD_SLOW = test_module("Add", "    def test_add(self):\n        self.assertEqual(add(1, 1), 2)\n"
                       + BURN.format(secs=0.6), IMPORTS)


def junit_adapter(budget, **extra):
    return py_adapter(**{"run": "python3 tools/junit.py {report} {files}", "report": "junit", "budget": budget, **extra})


class BudgetCase(GateCase):
    files = {**FILES, "tools/junit.py": JUNIT}
    budget = {"test": 0.3}
    adapter_extra = {}

    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.f = Fixture(self.t.name, junit_adapter(self.budget, **self.adapter_extra), self.files)

    def one(self, mode="required"):
        d = self.start([unit("a", ["src/**", "tests/**"], tests=mode)])["a"]
        return d, self.worktree(d)

    def sign_unit(self, body, mode="required", path="tests/test_sign.py"):
        d, wt = self.one(mode)
        self.f.commit(wt, "src/calc.py", SIGN_NEG)
        self.f.commit(wt, path, test_module("Sign", body, IMPORTS))
        return self.gate(wt, d)


class PerTestTest(BudgetCase):
    def test_a_fast_new_test_is_green_and_recorded(self):
        v, out = self.sign_unit(FAST)
        self.assertEqual(v["verdict"], "green", (v, out))
        self.assertEqual(v["tests"]["budget"], {"test": {"limit": 0.3, "status": "pass"}})

    def test_a_new_test_over_the_budget_is_red_and_named(self):
        v, out = self.sign_unit(SLOW)
        self.assertEqual(v["verdict"], "red", v)
        self.assertIn("over the time budget, measured twice: tests.test_sign.Sign.test_negative", out["reason"])
        self.assertRegex(out["reason"], r"tests\.test_sign\.Sign\.test_negative: 0\.\d\d s and 0\.\d\d s \(budget 0\.3 s\)")
        self.assertIn("make the tests fast", out["reason"])
        row = v["tests"]["budget"]
        self.assertEqual((row["test"]["status"], list(row["test"]["over"]), row["remeasured"]),
                         ("over", ["tests.test_sign.Sign.test_negative"], True))

    def test_an_overrun_in_one_run_only_is_green(self):
        v, out = self.sign_unit(ONCE)
        self.assertEqual(v["verdict"], "green", (v, out))
        self.assertEqual(v["tests"]["budget"], {"test": {"limit": 0.3, "status": "pass"}, "remeasured": True})
        runs = (self.f.home / "ran").read_text().splitlines()
        self.assertEqual(len(runs), 2, "the head and the second run; on the base the test fails before its mark")

    def test_mode_none_is_judged_too(self):
        v, out = self.sign_unit(SLOW, mode="none")
        self.assertEqual(v["verdict"], "red", v)
        self.assertIn("tests.test_sign.Sign.test_negative", out["reason"])


class OldTestTest(BudgetCase):
    files = {**BudgetCase.files, "tests/test_calc.py": OLD_SLOW}

    def test_a_slow_test_that_existed_at_the_base_is_not_judged(self):
        d, wt = self.one()
        self.f.commit(wt, "src/calc.py", SIGN_NEG)
        self.f.commit(wt, "tests/test_calc.py", OLD_SLOW + "\n    def test_negative(self):\n"
                                                "        self.assertEqual(sign(-2), -1)\n")
        v, out = self.gate(wt, d)
        self.assertEqual(v["verdict"], "green", (v, out))
        self.assertEqual(v["tests"]["new"], ["tests.test_calc.Add.test_negative"])
        self.assertEqual(v["tests"]["budget"], {"test": {"limit": 0.3, "status": "pass"}})


class RunBudgetTest(BudgetCase):
    budget = {"test": 0.3, "run": 0.01}
    adapter_extra = {"report": "unittest", "run": "python3 -m unittest -v {files}"}

    def test_without_times_per_test_the_test_key_is_skipped_and_the_run_is_judged(self):
        v, out = self.sign_unit(FAST)
        self.assertEqual(v["verdict"], "red", v)
        self.assertIn("measured twice: the run of the test files", out["reason"])
        self.assertRegex(out["reason"], r"the run of the test files: \d+\.\d s and \d+\.\d s \(budget 0\.01 s\)")
        row = v["tests"]["budget"]
        self.assertEqual(row["test"], {"limit": 0.3, "status": "skipped",
                                       "reason": "the unittest report carries no time per test"})
        self.assertEqual((row["run"]["status"], len(row["run"]["over"])), ("over", 2))


class RunAtTheBaseTest(BudgetCase):
    files = {**BudgetCase.files, "tests/test_calc.py": OLD_SLOW}
    budget = {"run": 0.3}

    def test_a_fast_test_added_to_files_already_over_at_the_base_is_green(self):
        d, wt = self.one()
        self.f.commit(wt, "src/calc.py", SIGN_NEG)
        self.f.commit(wt, "tests/test_calc.py", OLD_SLOW + "\n" + FAST)
        v, out = self.gate(wt, d)
        self.assertEqual(v["verdict"], "green", (v, out))
        self.assertEqual(v["tests"]["budget"], {"run": {"limit": 0.3, "status": "pass"}})

    def test_touching_a_file_already_over_does_not_excuse_a_slow_new_file(self):
        d, wt = self.one()
        self.f.commit(wt, "src/calc.py", SIGN_NEG)
        self.f.commit(wt, "tests/test_calc.py", OLD_SLOW + "\n\nTOUCHED = True\n")
        self.f.commit(wt, "tests/test_sign.py", test_module("Sign", SLOW, IMPORTS))
        v, out = self.gate(wt, d)
        self.assertEqual(v["verdict"], "red", (v, out))
        self.assertIn("measured twice: the run of the test files", out["reason"])


class ExitReportTest(BudgetCase):
    budget = {"test": 0.3, "run": 0.01}
    adapter_extra = {"report": "exit", "run": "python3 -m unittest {files}"}

    def test_a_report_without_test_names_still_has_its_run_judged(self):
        v, out = self.sign_unit(FAST, mode="none")
        self.assertEqual(v["verdict"], "red", (v, out))
        self.assertIn("measured twice: the run of the test files", out["reason"])
        self.assertEqual(v["tests"]["budget"]["test"]["status"], "skipped")


class NoTestsTest(BudgetCase):
    def test_a_unit_without_new_tests_is_recorded_as_not_judged(self):
        d, wt = self.one(mode="none")
        self.f.commit(wt, "src/calc.py", CALC + "\n")
        v, out = self.gate(wt, d)
        self.assertEqual(v["verdict"], "green", (v, out))
        self.assertEqual(v["tests"]["budget"], {"test": {"limit": 0.3, "status": "none"}})


class NoTimesTest(BudgetCase):
    adapter_extra = {"env": {"NO_TIMES": "1"}}

    def test_a_junit_report_without_times_is_skipped_not_passed(self):
        v, out = self.sign_unit(SLOW)
        self.assertEqual(v["verdict"], "green", (v, out))
        self.assertEqual(v["tests"]["budget"]["test"]["status"], "skipped")


OLD_SGN = test_module("Old", "    def test_old(self):\n        self.assertTrue(time)\n" + BURN.format(secs=0.6),
                      "import time")


class SplitCase(BudgetCase):
    files = {**BudgetCase.files, "src/sgn.py": "", "tests/test_calc.py": FILES["tests/test_calc.py"]}
    PLAN = ([unit("t", ["tests/test_sgn.py", "src/sgn.py", ".lng/trace/t.json"], tests="required", kind="tests",
                  interface=[{"file": "src/sgn.py", "signatures": ["def sign(x)"]}]),
             unit("i", ["src/sgn.py"], tests="required")],
            [{"from": "t", "to": "i", "carries": "tests/test_sgn.py"}])

    def hand_off(self, d, wt, text=None):
        if text is not None:
            self.f.commit(wt, "tests/test_sgn.py", text)
        v, out = self.gate(wt, d, agent="lng:test-author")
        self.assertEqual(v["verdict"], "green", out)
        self.assertNotIn("budget", v["tests"], "the tests fail on stubs: a tests unit is not judged")
        m = self.f.lng("merge", "--run", "r1", "--unit", "t")
        self.assertEqual(m.returncode, 0, m.stdout + m.stderr)

    def retry(self, uid):
        r = self.f.lng("retry", "--run", "r1", "--unit", uid)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r.stdout

    def authored(self, text):
        d = self.start(*self.PLAN)["t"]
        wt = self.worktree(d)
        self.f.commit(wt, "src/sgn.py", STUB)
        self.f.commit(wt, ".lng/trace/t.json", json.dumps({"t done": ["tests.test_sgn.Sgn.test_negative"]}))
        self.hand_off(d, wt, text)
        return d, wt

    def implementation(self):
        d = self.f.dispatch()["dispatch"][0]
        wt = self.worktree(d)
        self.f.commit(wt, "src/sgn.py", SGN)
        return d, wt

    def finish(self, d, wt):
        r = self.f.gate(wt, d["prompt"], said="DONE i")
        self.assertEqual(r.stdout.strip(), "", "the implementation is not sent back to work")
        return self.f.verdict("i")

    def again(self, d, wt):
        shown = self.retry("i")
        sh(wt, "git", "merge", "-q", shown.split("run git merge ")[1].split(",")[0])
        return self.finish(d, wt)


def sgn(body):
    return test_module("Sgn", body, "import time\nfrom src.sgn import sign")


class SplitTest(SplitCase):
    def test_an_overrun_goes_back_to_the_tests_unit_once_and_then_to_the_person(self):
        dt, wt_t = self.authored(sgn(SLOW))
        self.assertEqual(self.contract(dt)["budget"], {"test": 0.3})
        di, wt_i = self.implementation()
        self.assertEqual(self.contract(di)["budget"], {"test": 0.3})

        v = self.finish(di, wt_i)
        self.assertEqual(v["verdict"], "waiting-tests", v)
        self.assertIn("lng retry --run r1 --unit t", v["reason"])
        self.assertFalse((self.f.home / "runs/r1/units/i.attempts").exists())
        vt = self.f.verdict("t")
        self.assertEqual(vt["verdict"], "red")
        self.assertRegex(vt["evidence"], r"^tests\.test_sgn\.Sgn\.test_negative: 0\.\d\d s and 0\.\d\d s \(budget 0\.3 s\)$")
        self.assertEqual(list(vt["returned"]["budget"]["test"]), ["tests.test_sgn.Sgn.test_negative"])
        self.assertEqual(self.finish(di, wt_i)["verdict"], "waiting-tests", "the return still waits for the tests unit")
        shown = self.retry("t")
        self.assertIn("over the time budget", shown)
        for leak in ("src/", "sgn.py", "return", "1 if"):
            self.assertNotIn(leak, shown.split("EVIDENCE")[1].split("SCOPE")[0], leak)

        sh(wt_t, "git", "merge", "-q", sh(self.f.integ, "git", "rev-parse", "HEAD"))
        self.hand_off(dt, wt_t, sgn(SLOW + "        self.assertEqual(sign(3), 1)\n"))
        v = self.again(di, wt_i)
        self.assertEqual(v["verdict"], "hold", v)
        self.assertIn("still over the time budget after their one return", v["reason"])
        self.assertIn("a person decides", v["reason"])

    def test_a_tests_unit_that_comes_back_unchanged_is_not_returned_again(self):
        dt, wt_t = self.authored(sgn(SLOW))
        di, wt_i = self.implementation()
        self.assertEqual(self.finish(di, wt_i)["verdict"], "waiting-tests")
        self.retry("t")
        self.hand_off(dt, wt_t)
        v = self.again(di, wt_i)
        self.assertEqual(v["verdict"], "hold", v)
        self.assertEqual(self.f.verdict("t")["verdict"], "green", "the tests unit is not made red a second time")

    def test_a_tests_unit_handed_off_again_is_merged_in_before_its_tests_are_timed(self):
        dt, wt_t = self.authored(sgn(SLOW))
        di, wt_i = self.implementation()
        self.assertEqual(self.finish(di, wt_i)["verdict"], "waiting-tests")
        self.retry("t")
        sh(wt_t, "git", "merge", "-q", sh(self.f.integ, "git", "rev-parse", "HEAD"))
        self.hand_off(dt, wt_t, sgn(SLOW + "        self.assertEqual(sign(3), 1)\n"))
        v = self.finish(di, wt_i)
        self.assertEqual(v["verdict"], "waiting-tests", "not hold: the old tests were timed, not the reworked ones")
        self.assertIn("wait until it is handed off again", v["reason"])

    def test_a_rewritten_tests_unit_gets_its_return_back(self):
        dt, wt_t = self.authored(sgn(SLOW))
        di, wt_i = self.implementation()
        self.finish(di, wt_i)
        record = self.f.home / "runs/r1/units/t.budget-returned.json"
        self.assertEqual(json.loads(record.read_text())["by"], "i")
        self.retry("t")
        self.assertTrue(record.exists(), "a plain retry keeps the one return used")
        units, edges = self.PLAN
        r = self.f.plan([{**units[0], "done": ["t done", "t more"]}, units[1]], edges)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.retry("t")
        self.assertFalse(record.exists())


class SplitRunTest(SplitCase):
    budget = {"run": 0.3}

    def test_a_run_over_the_budget_goes_back_to_the_authored(self):
        self.authored(sgn(SLOW))
        v = self.finish(*self.implementation())
        self.assertEqual(v["verdict"], "waiting-tests", v)
        vt = self.f.verdict("t")
        self.assertRegex(vt["evidence"], r"^the run of the test files: \d+\.\d s and \d+\.\d s \(budget 0\.3 s\)$")
        self.assertEqual(len(vt["returned"]["budget"]["run"]), 2)


class SplitOldFileTest(SplitCase):
    files = {**SplitCase.files, "tests/test_sgn.py": OLD_SGN}
    budget = {"run": 0.3}

    def test_a_file_over_the_budget_before_the_tests_unit_touched_it_is_not_its_doing(self):
        self.authored(OLD_SGN.replace("import time", "import time\nfrom src.sgn import sign")
                        + "\n\nclass Sgn(unittest.TestCase):\n" + FAST)
        v = self.finish(*self.implementation())
        self.assertEqual(v["verdict"], "green", v)
        self.assertEqual(v["tests"]["budget"], {"run": {"limit": 0.3, "status": "pass"}, "remeasured": True})


class PartsTest(unittest.TestCase):
    def test_only_a_handed_off_tests_unit_is_judged(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp)
            (run_dir / "units").mkdir()
            (run_dir / "state.json").write_text(json.dumps({"units": {
                "merged": {"status": "merged"}, "open": {"status": "handed-off"}}}))
            for t in ("merged", "open"):
                (run_dir / "units" / f"{t}.verdict.json").write_text(json.dumps({"tests": {"new": [f"{t}.test"]}}))
            ctx = {"run_dir": str(run_dir), "unit_dir": str(run_dir / "units"), "verdict": {"tests": {"new": []}}}
            ran = {"ran": True, "took": 1.0, "results": {"merged.test": "pass", "open.test": "pass"}}
            parts = integrity.budget_parts(ctx, {}, {"new": []}, ran, {"ran": False}, ran,
                                           {"merged": ["tests/a.py"], "open": ["tests/b.py"]})
        self.assertEqual([(p["owner"], p["ids"], p["files"]) for p in parts],
                         [(None, [], []), ("open", ["open.test"], ["tests/b.py"])])


class UnitTest(unittest.TestCase):
    def test_the_budget_block_is_validated(self):
        base = {"patterns": ["tests/**"], "run": "x {report} {files}"}
        ok = [{"test": 2}, {"run": 120}, {"test": 0.5, "run": 1.5}]
        bad = [{}, [], {"test": 0}, {"run": -1}, {"test": True}, {"test": "2"}, {"each": 2}]
        for b in ok:
            self.assertEqual(integrity.validate_tests({**base, "budget": b}), [], b)
        for b in bad:
            self.assertTrue(any("tests.budget" in e for e in integrity.validate_tests({**base, "budget": b})), b)

    def test_a_budget_is_a_finite_number(self):
        self.assertEqual(bud.validate({"budget": {"test": float("inf")}}), ["tests.budget.test: a positive number of seconds"])
        self.assertEqual(bud.validate({"budget": {"run": float("nan")}}), ["tests.budget.run: a positive number of seconds"])

    def test_a_run_over_at_the_base_counts_only_by_what_it_adds(self):
        lim, res = {"run": 4}, {"ran": True, "took": 9.0, "times": None}
        self.assertEqual(bud.measure(lim, res, ["a"], "junit", before=6.0)["run"], None)
        self.assertEqual(bud.measure(lim, res, ["a"], "junit", before=4.5)["run"], 9.0)
        self.assertEqual(bud.measure(lim, res, ["a"], "junit", before=3.0)["run"], 9.0)

    def test_measure_judges_only_the_given_ids(self):
        res = {"ran": True, "took": 5.0, "times": {"a": 3.0, "b": 0.1, "old": 9.0}}
        found = bud.measure({"test": 1, "run": 4}, res, ["a", "b"], "junit")
        self.assertEqual(found, {"test": {"a": 3.0}, "run": 5.0, "skipped": {}})
        self.assertEqual(bud.measure({"test": 1, "run": 4}, res, [], "junit"), {"test": {}, "run": None, "skipped": {}})

    def test_a_test_without_a_time_is_named_as_skipped(self):
        found = bud.measure({"test": 1}, {"ran": True, "took": 1.0, "times": {"a": 0.1}}, ["a", "b"], "junit")
        self.assertEqual(found["skipped"], {"test": "the report has no time for b"})

    def test_only_what_both_runs_exceed_counts(self):
        first = {"test": {"a": 3.0, "b": 2.0}, "run": 5.0, "skipped": {}}
        second = {"test": {"a": 2.5}, "run": None, "skipped": {}}
        self.assertEqual(bud.both(first, second), {"test": {"a": [3.0, 2.5]}, "run": None, "skipped": {}})


if __name__ == "__main__":
    unittest.main()
