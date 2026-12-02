import json
import tempfile
import unittest
from pathlib import Path

from fixture import sh, unit
from test_integrity import STUB, GateCase, test_module

from lng import integrity_review as review  # noqa: E402

TEST_ADD = "    def test_add(self):\n        self.assertEqual(add(2, 3), 5)\n"
TEST_NEG = "    def test_neg(self):\n        self.assertEqual(add(-2, -3), -5)\n"
TRACE = {"adds": ["tests.test_add.Add.test_add"]}


def pair(risky=True, scope=("src/add.py",)):
    t = unit("t", ["tests/test_add.py", "src/add.py", ".lng/trace/t.json"], tests="required", kind="tests",
             done=["adds"], interface=[{"file": "src/add.py", "signatures": ["def add(a, b)"]}])
    i = unit("i", list(scope), tests="required", **({"risk": "risky"} if risky else {}))
    return [t, i], [{"from": "t", "to": "i", "carries": "tests/test_add.py"}]


class DecideTest(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.rd = Path(self.t.name)

    def tearDown(self):
        self.t.cleanup()

    def decide(self, unit_, lane=1, planned=None, edges=(), approved=False):
        (self.rd / "plan.json").write_text(json.dumps({"planned_lane": planned or {}, "edges": list(edges)}))
        (self.rd / "state.json").write_text(json.dumps({"units": {"t": {"status": "handed-off", "head": "h1"}}}))
        (self.rd / "units").mkdir(exist_ok=True)
        (self.rd / "units/t.approval.json").unlink(missing_ok=True)
        if approved:
            (self.rd / "units/t.approval.json").write_text(json.dumps({"approvals": [{"head": "h1", "tests": {}}]}))
        v = {"lane": lane}
        return review.decide({"unit": unit_, "run_dir": self.rd, "lang": "en"}, v, unit_.get("tests")), v.get("why")

    def test_table(self):
        t = {"id": "t", "kind": "tests", "tests": "required"}
        edge = [{"from": "t", "to": "i"}]
        self.assertEqual(self.decide(t, planned={"t": 1, "i": 1}, edges=edge)[0], "green")
        verdict, why = self.decide(t, planned={"t": 1, "i": 2}, edges=edge)
        self.assertEqual((verdict, why), ("tests-review", "lane 2: the tests are reviewed by a person before the implementation"))
        i = {"id": "i", "tests": "required"}
        self.assertEqual(self.decide(i, planned={"i": 2})[0], "tests-review")
        self.assertEqual(self.decide({**i, "tests_from": ["t"]}, planned={"i": 2}, approved=True)[0], "green")
        self.assertEqual(self.decide({**i, "tests_from": ["t"]}, planned={"i": 2}),
                         ("tests-review", "lane 2: the tests of t were not reviewed by a person"))
        self.assertEqual(self.decide({**i, "tests_from": ["t"]}, lane=2, planned={"i": 1}),
                         ("tests-review", "lane 2: the tests of t were not reviewed by a person"))
        self.assertEqual(self.decide({**i, "tests": "none"}, planned={"i": 2})[1], "planned lane 2 without tests: a person decides")
        self.assertEqual(self.decide({**i, "tests": "none"}, planned={"i": 2})[0], "hold")
        self.assertEqual(self.decide({**i, "tests_from": ["t"]}, lane=3, planned={"i": 1})[0], "hold")
        self.assertEqual(self.decide({**i, "tests": "none"}, planned={"i": 1})[0], "green")


class ApprovalTest(GateCase):
    def author(self, d, body=TEST_ADD, wt=None):
        wt = wt or self.worktree(d)
        self.f.commit(wt, "src/add.py", STUB)
        self.f.commit(wt, "tests/test_add.py", test_module("Add", body, "from src.add import add"))
        self.f.commit(wt, ".lng/trace/t.json", json.dumps(TRACE))
        v, out = self.gate(wt, d, agent="lng:test-author")
        return wt, v

    def lng(self, *args):
        return self.f.lng(*args[:1], "--run", "r1", *args[1:])

    def approve(self, quote="yes, these tests are right"):
        shown = self.lng("review", "--unit", "t")
        self.assertEqual(shown.returncode, 0, shown.stderr)
        r = self.lng("approve", "--unit", "t", "--quote", quote)
        self.assertEqual(r.returncode, 0, r.stderr)
        return shown.stdout

    def test_approve_counts_the_test_files_the_unit_changed(self):
        units, edges = pair()
        self.author(self.start(units, edges)["t"])
        self.assertEqual(self.lng("review", "--unit", "t").returncode, 0)
        r = self.lng("approve", "--unit", "t", "--quote", "yes")
        self.assertIn(": 1 test files", r.stdout)

    def test_implementation_waits_for_approval(self):
        units, edges = pair()
        d = self.start(units, edges)["t"]
        wt, v = self.author(d)
        self.assertEqual(v["verdict"], "tests-review", v)
        self.assertEqual(self.lng("merge", "--unit", "t").returncode, 1)
        self.assertEqual([x["unit"] for x in self.f.dispatch()["dispatch"]], [])
        r = self.lng("approve", "--unit", "t", "--quote", "yes")
        self.assertEqual(r.returncode, 1)
        self.assertIn("has not seen these tests", r.stderr)
        self.assertNotEqual(self.lng("approve", "--unit", "t", "--quote", "  ").returncode, 0)
        shown = self.approve()
        self.assertIn("+        self.assertEqual(add(2, 3), 5)", shown)
        self.assertIn("- adds: tests.test_add.Add.test_add", shown)
        self.assertIn("- tests.test_add.Add.test_add: stub", shown)
        self.assertIn("lane 2: the tests are reviewed by a person before the implementation", shown)
        record = json.loads((self.f.home / "runs/r1/units/t.approval.json").read_text())["approvals"][-1]
        self.assertEqual(record["quote"], "yes, these tests are right")
        self.assertEqual(record["head"], v["head"])
        blob = lambda p: sh(wt, "git", "rev-parse", f"HEAD:{p}")
        self.assertEqual(record["tests"], {p: blob(p) for p in ("tests/__init__.py", "tests/test_add.py", "tests/test_calc.py")})
        self.assertEqual(record["extra"], {p: blob(p) for p in (".lng/trace/t.json", "src/add.py")})
        self.assertEqual(record["done"], ["adds"])
        self.assertEqual(self.lng("merge", "--unit", "t").returncode, 0)
        self.assertEqual([x["unit"] for x in self.f.dispatch()["dispatch"]], ["i"])

    def test_approve_needs_tests_review(self):
        units, edges = pair(risky=False)
        d = self.start(units, edges)["t"]
        self.author(d)
        r = self.lng("approve", "--unit", "t", "--quote", "ok")
        self.assertEqual(r.returncode, 1)
        self.assertIn("verdict green, approve needs tests-review", r.stderr)

    def test_changed_test_needs_a_new_approval_and_shows_only_the_new_diff(self):
        units, edges = pair()
        d = self.start(units, edges)["t"]
        wt, v = self.author(d)
        self.approve("ok")
        self.f.commit(wt, "tests/test_add.py", test_module("Add", TEST_ADD + "\n" + TEST_NEG, "from src.add import add"))
        v2, out = self.gate(wt, d, agent="lng:test-author")
        self.assertEqual(v2["verdict"], "tests-review", out)
        self.assertNotEqual(v2["head"], v["head"])
        self.assertEqual(self.lng("merge", "--unit", "t").returncode, 1)
        shown = self.approve("ok again")
        self.assertIn("the tests changed since the last approval", shown)
        self.assertIn("+        self.assertEqual(add(-2, -3), -5)", shown)
        self.assertNotIn("+        self.assertEqual(add(2, 3), 5)", shown)
        self.assertEqual(self.lng("merge", "--unit", "t").returncode, 0)

    def test_review_lists_removed_test_files(self):
        units, edges = pair()
        units[0]["scope"].append("tests/test_more.py")
        d = self.start(units, edges)["t"]
        wt = self.worktree(d)
        self.f.commit(wt, "tests/test_more.py", test_module("More", TEST_NEG, "from src.add import add"))
        self.author(d, wt=wt)
        self.approve()
        sh(wt, "git", "rm", "-q", "tests/test_more.py")
        sh(wt, "git", "-c", "user.email=a@b", "-c", "user.name=a", "commit", "-q", "-m", "drop")
        self.gate(wt, d, agent="lng:test-author")
        self.assertIn("removed since the last approval: tests/test_more.py", self.lng("review", "--unit", "t").stdout)

    def test_lane_one_tests_for_a_lane_two_implementation_are_reviewed(self):
        units, edges = pair(risky=True)
        d = self.start(units, edges)["t"]
        self.assertEqual(self.contract(d)["planned_lane"], 2)
        self.assertEqual(self.author(d)[1]["verdict"], "tests-review")

    def test_lane_one_pair_needs_no_review(self):
        units, edges = pair(risky=False)
        d = self.start(units, edges)["t"]
        self.assertEqual(self.author(d)[1]["verdict"], "green")


class MarksTest(unittest.TestCase):
    def test_marks_list_and_object(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "units").mkdir()
            path = Path(d) / "units/t.equivalent.json"
            path.write_text(json.dumps([{"id": "m1", "reason": "same value"}]))
            self.assertEqual(review.marks(d, "t"), [{"id": "m1", "reason": "same value"}])
            path.write_text(json.dumps({"marks": [{"id": "m2", "reason": "dead code"}]}))
            self.assertEqual(review.marks(d, "t")[0]["id"], "m2")


class HoldTest(GateCase):
    def test_planned_lane_three_without_tests_is_held(self):
        d = self.start([unit("c", ["lib/**"])])["c"]
        wt = self.worktree(d)
        self.f.commit(wt, "lib/b.txt", "c\n")
        v, out = self.gate(wt, d)
        self.assertEqual((v["verdict"], v["lane"]), ("hold", 1))
        self.assertEqual(v["why"], "planned lane 3 without tests: a person decides")


class FrozenTest(GateCase):
    def handed(self, risky=True):
        units, edges = pair(risky=risky, scope=("src/add.py", "tests/**"))
        d = self.start(units, edges)["t"]
        wt = self.worktree(d)
        self.f.commit(wt, "src/add.py", STUB)
        self.f.commit(wt, "tests/test_add.py", test_module("Add", TEST_ADD, "from src.add import add"))
        self.f.commit(wt, ".lng/trace/t.json", json.dumps(TRACE))
        self.gate(wt, d, agent="lng:test-author")
        if risky:
            self.assertEqual(self.f.lng("review", "--run", "r1", "--unit", "t").returncode, 0)
            self.assertEqual(self.f.lng("approve", "--run", "r1", "--unit", "t", "--quote", "ok").returncode, 0)
        self.assertEqual(self.f.lng("merge", "--run", "r1", "--unit", "t").returncode, 0)
        di = self.f.dispatch()["dispatch"][0]
        wi = self.worktree(di)
        self.f.commit(wi, "src/add.py", "def add(a, b):\n    return a + b\n")
        return di, wi

    def test_unchanged_tests_pass(self):
        di, wi = self.handed()
        v, out = self.gate(wi, di)
        self.assertEqual(v["verdict"], "green", out)

    def test_changed_tests_after_approval_are_red(self):
        di, wi = self.handed()
        self.f.commit(wi, "tests/test_add.py", test_module("Add", "    def test_add(self):\n"
                                                                  "        self.assertTrue(add(2, 3))\n",
                                                           "from src.add import add"))
        v, out = self.gate(wi, di)
        self.assertEqual(v["verdict"], "red")
        self.assertIn("the tests of t changed after their review: tests/test_add.py", out["reason"])
        self.assertIn("tests/test_add.py: changed", out["reason"])

    def test_unreviewed_tests_and_shared_test_files_are_frozen_too(self):
        di, wi = self.handed(risky=False)
        sh(wi, "git", "rm", "-q", "tests/test_calc.py")
        sh(wi, "git", "-c", "user.email=a@b", "-c", "user.name=a", "commit", "-q", "-m", "drop")
        v, out = self.gate(wi, di)
        self.assertEqual(v["verdict"], "red")
        self.assertIn("tests/test_calc.py: deleted", out["reason"])

    def test_reopened_tests_unit_makes_the_implementation_wait(self):
        di, wi = self.handed()
        self.assertEqual(self.f.lng("retry", "--run", "r1", "--unit", "t").returncode, 0)
        v, out = self.gate(wi, di)
        self.assertEqual(v["verdict"], "waiting-tests", out)
        self.assertIsNone(out)
        dt = {"prompt": f"LNG-UNIT: {self.f.home / 'runs/r1/units/t.json'}\n", "unit": "t"}
        wt = self.f.worker(self.contract(dt)["base"])
        sh(wt, "git", "reset", "-q", "--hard", self.f.state()["units"]["t"]["head"])
        self.f.commit(wt, "tests/test_add.py", test_module("Add", TEST_ADD + "\n" + TEST_NEG, "from src.add import add"))
        vt, _ = self.gate(wt, dt, agent="lng:test-author")
        self.assertEqual(vt["verdict"], "tests-review", vt)
        self.assertEqual(self.f.lng("merge", "--run", "r1", "--unit", "t").returncode, 1)
        self.assertEqual(self.f.lng("review", "--run", "r1", "--unit", "t").returncode, 0)
        self.assertEqual(self.f.lng("approve", "--run", "r1", "--unit", "t", "--quote", "ok").returncode, 0)
        self.assertEqual(self.f.lng("merge", "--run", "r1", "--unit", "t").returncode, 0)
        self.assertEqual(self.gate(wi, di)[0]["verdict"], "waiting-tests")
        self.assertEqual(self.f.lng("retry", "--run", "r1", "--unit", "i").returncode, 0)
        sh(wi, "git", "-c", "user.email=a@b", "-c", "user.name=a", "merge", "-q", "--no-edit", self.contract(di)["base"])
        v, out = self.gate(wi, di)
        self.assertEqual(v["verdict"], "green", out)


if __name__ == "__main__":
    unittest.main()
