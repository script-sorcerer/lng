import fcntl
import json
import unittest
from pathlib import Path

from fixture import Case, base_adapter, sh, unit

SUITE = "python3 -m unittest discover -s tests -t ."
FILES = {"src/__init__.py": "", "src/calc.py": "def other():\n    return 1\n", "tests/__init__.py": "",
         "tests/test_other.py": "import unittest\nfrom src.calc import other\n\n\nclass O(unittest.TestCase):\n    def test_other(self):\n        self.assertEqual(other(), 1)\n",
         "lib/b.txt": "b\n", ".gitignore": ".fail-here\n__pycache__/\n"}


TEST_ADD = ("import unittest\nfrom src.add import add\n\n\nclass T(unittest.TestCase):\n"
            "    def test_add(self):\n        self.assertEqual(add(2, 3), 5)\n")


TRACE = '{"t done": ["tests.test_add.T.test_add"]}\n'


def split_adapter():
    a = base_adapter()
    a["checks"] = {"guard": a["checks"]["guard"],
                   "suite": {"cmd": SUITE, "timeout": 60, "suite": True}}
    a["always"] = ["guard", "suite"]
    a["tests"] = {"patterns": ["tests/**"], "run": "python3 -m unittest -v {files}", "report": "unittest",
                  "static": "python"}
    return a


class SplitTest(Case):
    def setUp(self):
        super().setUp()
        self.t.cleanup()
        import tempfile
        from fixture import Fixture
        self.t = tempfile.TemporaryDirectory()
        self.f = Fixture(self.t.name, split_adapter(), FILES)

    def contract(self, d):
        return json.loads(Path(d["prompt"].split()[1]).read_text())

    def test_tests_unit_hands_off_and_merges_with_implementation(self):
        t = unit("t", ["tests/test_add.py", "src/add.py", ".lng/trace/t.json"], tests="required", kind="tests",
                 interface=[{"file": "src/add.py", "signatures": ["def add(a, b)"]}])
        i = unit("i", ["src/add.py"], tests="required")
        c = unit("c", ["lib/b.txt"])
        r = self.f.plan([t, i, c], [{"from": "t", "to": "i", "carries": "tests/test_add.py"}])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        first = {d["unit"]: d for d in self.f.dispatch()["dispatch"]}
        self.assertEqual(sorted(first), ["c", "t"])

        wt_t = self.f.worker(self.contract(first["t"])["base"])
        self.f.commit(wt_t, "src/add.py", "def add(a, b):\n    raise NotImplementedError\n")
        self.f.commit(wt_t, "tests/test_add.py", TEST_ADD)
        self.f.commit(wt_t, ".lng/trace/t.json", TRACE)
        self.assertEqual(self.f.gate(wt_t, first["t"]["prompt"], agent_type="lng:test-author").stdout.strip(), "")
        vt = self.f.verdict("t")
        self.assertEqual(vt["verdict"], "green", vt)
        self.assertNotIn("suite", [x["name"] for x in vt["checks"]])
        integ_before = sh(self.f.integ, "git", "rev-parse", "HEAD")
        self.assertEqual(self.f.lng("merge", "--run", "r1", "--unit", "t").returncode, 0)
        self.assertEqual(sh(self.f.integ, "git", "rev-parse", "HEAD"), integ_before)
        self.assertEqual(self.f.state()["units"]["t"]["status"], "handed-off")

        wt_c = self.f.worker(self.contract(first["c"])["base"])
        self.f.commit(wt_c, "lib/b.txt", "c\n")
        self.f.gate(wt_c, first["c"]["prompt"], said="DONE c")
        self.assertEqual(self.f.verdict("c")["verdict"], "green")
        self.assertEqual(self.f.lng("merge", "--run", "r1", "--unit", "c").returncode, 0)

        nxt = self.f.dispatch()["dispatch"]
        self.assertEqual([d["unit"] for d in nxt], ["i"])
        base_i = self.contract(nxt[0])["base"]
        self.assertEqual(sh(self.f.integ, "git", "merge-base", "--is-ancestor", vt["head"], base_i), "")
        self.assertEqual(sh(self.f.integ, "git", "merge-base", "--is-ancestor",
                            sh(self.f.integ, "git", "rev-parse", "HEAD"), base_i), "")
        self.assertEqual(self.contract(nxt[0])["tests_from"], ["t"])

        wt_i = self.f.worker(base_i)
        self.f.commit(wt_i, "src/add.py", "def add(a, b):\n    return a + b\n")
        self.f.gate(wt_i, nxt[0]["prompt"], said="DONE i")
        vi = self.f.verdict("i")
        self.assertEqual(vi["verdict"], "green", vi)
        self.assertIn("suite", [x["name"] for x in vi["checks"]])
        m = self.f.lng("merge", "--run", "r1", "--unit", "i")
        self.assertEqual(m.returncode, 0, m.stdout + m.stderr)
        self.assertTrue((self.f.integ / "tests/test_add.py").exists())
        self.assertEqual({k: v["status"] for k, v in self.f.state()["units"].items()},
                         {"t": "merged", "i": "merged", "c": "merged"})
        self.assertTrue(self.f.dispatch()["done"])
        self.assertEqual(self.f.lng("final", "--run", "r1").returncode, 0)

    def test_implementation_editing_tests_is_red(self):
        t = unit("t", ["tests/test_add.py", "src/add.py", ".lng/trace/t.json"], tests="required", kind="tests",
                 interface=[{"file": "src/add.py", "signatures": ["def add(a, b)"]}])
        i = unit("i", ["src/add.py"], tests="required")
        self.f.plan([t, i], [{"from": "t", "to": "i", "carries": "tests/test_add.py"}])
        d = self.f.dispatch()["dispatch"][0]
        wt = self.f.worker(self.contract(d)["base"])
        self.f.commit(wt, "src/add.py", "def add(a, b):\n    raise NotImplementedError\n")
        self.f.commit(wt, "tests/test_add.py", TEST_ADD)
        self.f.commit(wt, ".lng/trace/t.json", TRACE)
        self.f.gate(wt, d["prompt"], agent_type="lng:test-author")
        self.f.lng("merge", "--run", "r1", "--unit", "t")
        di = self.f.dispatch()["dispatch"][0]
        wt_i = self.f.worker(self.contract(di)["base"])
        self.f.commit(wt_i, "tests/test_add.py", "")
        out = json.loads(self.f.gate(wt_i, di["prompt"]).stdout)
        self.assertIn("tests/test_add.py", out["reason"])


class ResumeTest(Case):
    def test_recheck_after_busy_reuses_passed_checks_and_keeps_lane_hold(self):
        adapter = base_adapter()
        adapter["checks"]["guard"]["cmd"] = "echo run >> ../guard-runs; test ! -f .fail-here"
        adapter["checks"]["secret"] = {"when": ["lib/secret/**"], "cmd": "true", "heavy": True}
        self.f.set_adapter(adapter)
        self.f.plan([unit("a", ["lib/secret/**"])])
        d = self.f.dispatch()["dispatch"][0]
        wt = self.f.worker(json.loads(Path(d["prompt"].split()[1]).read_text())["base"])
        self.f.commit(wt, "lib/secret/k.txt", "k\n")
        self.f.env["LNG_LOCK_WAIT"] = "1"
        self.f.home.mkdir(parents=True, exist_ok=True)
        with open(self.f.home / "heavy.lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.f.gate(wt, d["prompt"])
        v = self.f.verdict("a")
        self.assertEqual(v["verdict"], "busy")
        self.assertEqual(v["worktree"], str(wt.resolve()))
        r = self.f.lng("recheck", "--run", "r1", "--unit", "a")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.f.verdict("a")["verdict"], "hold")
        self.assertEqual((self.f.tmp / "guard-runs").read_text().count("run"), 1)
        self.assertTrue(self.f.verdict("a")["checks"][0].get("cached"))

    def test_recheck_checks_a_clean_worktree_that_moved(self):
        self.f.plan([unit("a", ["src/**"])])
        d = self.f.dispatch()["dispatch"][0]
        wt = self.f.worker(json.loads(Path(d["prompt"].split()[1]).read_text())["base"])
        self.f.commit(wt, "src/a.txt", "good\n")
        self.f.gate(wt, d["prompt"])
        head = self.f.commit(wt, "src/a.txt", "again\n")
        r = self.f.lng("recheck", "--run", "r1", "--unit", "a")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.f.verdict("a")["verdict"], "green")
        if head:
            self.assertEqual(self.f.verdict("a")["head"], head)

    def test_recheck_refuses_a_moved_worktree_with_uncommitted_changes(self):
        self.f.plan([unit("a", ["src/**"])])
        d = self.f.dispatch()["dispatch"][0]
        wt = self.f.worker(json.loads(Path(d["prompt"].split()[1]).read_text())["base"])
        self.f.commit(wt, "src/a.txt", "good\n")
        self.f.gate(wt, d["prompt"])
        self.f.commit(wt, "src/a.txt", "again\n")
        (Path(wt) / "src" / "a.txt").write_text("dirty\n")
        r = self.f.lng("recheck", "--run", "r1", "--unit", "a")
        self.assertEqual(r.returncode, 1)
        self.assertIn("moved", r.stderr)


if __name__ == "__main__":
    unittest.main()
