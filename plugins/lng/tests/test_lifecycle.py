"""Regressions from the run-lifecycle review: merges, re-plans, hand-off, retry and recheck."""
import json
import tempfile
import unittest
from pathlib import Path

from fixture import Fixture, sh, unit
from test_hook_gate import started_shell
from test_split import FILES, TEST_ADD, TRACE, split_adapter

STUB = "def add(a, b):\n    raise NotImplementedError\n"
IMPL = "def add(a, b):\n    return a + b\n"
TEST_NEG = TEST_ADD + "\n    def test_neg(self):\n        self.assertEqual(add(-1, -1), -2)\n"
EDGE = [{"from": "t", "to": "i", "carries": "tests/test_add.py"}]


def t_unit():
    return unit("t", ["tests/test_add.py", "src/add.py", ".lng/trace/t.json"], tests="required", kind="tests",
                interface=[{"file": "src/add.py", "signatures": ["def add(a, b)"]}])


class Lifecycle(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.addCleanup(self.t.cleanup)
        self.f = self.fixture(split_adapter())

    def fixture(self, adapter):
        self.n = getattr(self, "n", 0) + 1
        root = Path(self.t.name) / str(self.n)
        root.mkdir()
        return Fixture(str(root), adapter, FILES)

    def contract(self, d):
        return json.loads(Path(d["prompt"].split()[1]).read_text())

    def lng(self, *args):
        return self.f.lng(*args[:1], "--run", "r1", *args[1:])

    def status(self, uid):
        return self.f.state()["units"][uid]["status"]

    def write_tests(self, d, test=TEST_ADD, wt=None):
        wt = wt or self.f.worker(self.contract(d)["base"])
        if not (wt / "src/add.py").exists():
            self.f.commit(wt, "src/add.py", STUB)
            self.f.commit(wt, ".lng/trace/t.json", TRACE)
        self.f.commit(wt, "tests/test_add.py", test)
        self.f.gate(wt, d["prompt"], agent_type="lng:test-author")
        self.assertEqual(self.f.verdict("t")["verdict"], "green", self.f.verdict("t"))
        return wt

    def implement(self, d):
        wt = self.f.worker(self.contract(d)["base"])
        self.f.commit(wt, "src/add.py", IMPL)
        self.f.gate(wt, d["prompt"], said="DONE i")
        self.assertEqual(self.f.verdict("i")["verdict"], "green", self.f.verdict("i"))
        return wt

    def split_to_green_i(self):
        self.assertEqual(self.f.plan([t_unit(), unit("i", ["src/add.py"], tests="required")], EDGE).returncode, 0)
        wt_t = self.write_tests(self.f.dispatch()["dispatch"][0])
        self.assertEqual(self.lng("merge", "--unit", "t").returncode, 0)
        d_i = self.f.dispatch()["dispatch"][0]
        self.implement(d_i)
        return wt_t, d_i

    def test_tests_unit_needs_an_implementation_unit(self):
        r = self.f.plan([t_unit()], companions=False)
        self.assertEqual(r.returncode, 1)
        self.assertIn("needs an edge to the implementation unit", r.stdout)

    def test_implementation_is_not_merged_while_its_tests_are_reopened(self):
        self.split_to_green_i()
        self.lng("retry", "--unit", "t")
        r = self.lng("merge", "--unit", "i")
        self.assertEqual(r.returncode, 1)
        self.assertIn("its tests unit t is working", r.stderr)
        self.assertEqual(self.status("t"), "working")

    def test_implementation_checked_against_old_tests_is_not_merged(self):
        wt_t, _ = self.split_to_green_i()
        retry = self.lng("retry", "--unit", "t").stdout
        self.assertTrue(retry.startswith("LNG-UNIT: "), retry)
        d_t = {"unit": "t", "prompt": retry.splitlines()[0]}
        sh(wt_t, "git", "merge", "-q", self.contract(d_t)["base"])
        self.write_tests(d_t, TEST_NEG, wt_t)
        self.assertEqual(self.lng("merge", "--unit", "t").returncode, 0)
        r = self.lng("merge", "--unit", "i")
        self.assertEqual(r.returncode, 1)
        self.assertIn("changed after this unit was checked", r.stderr)
        self.assertEqual(self.status("t"), "handed-off")

    def test_exclusive_file_shared_by_tests_and_implementation_does_not_deadlock(self):
        a = split_adapter()
        a.setdefault("lanes", {})["exclusive"] = ["src/add.py"]
        self.f = self.fixture(a)
        self.assertEqual(self.f.plan([t_unit(), unit("i", ["src/add.py"], tests="required")], EDGE).returncode, 0)
        self.write_tests(self.f.dispatch()["dispatch"][0])
        self.lng("merge", "--unit", "t")
        nxt = self.f.dispatch()
        self.assertEqual([d["unit"] for d in nxt["dispatch"]], ["i"], nxt)

    def test_replan_drops_unmerged_units_and_done_counts_plan_units(self):
        self.assertEqual(self.f.plan([unit("z", ["lib/b.txt"]), unit("w", ["docs/**"])]).returncode, 0)
        d = {x["unit"]: x for x in self.f.dispatch()["dispatch"]}
        wt = self.f.worker(self.contract(d["z"])["base"])
        self.f.commit(wt, "lib/b.txt", "z\n")
        self.f.gate(wt, d["z"]["prompt"], said="DONE z")
        self.assertEqual(self.lng("merge", "--unit", "z").returncode, 0)
        r = self.f.plan([unit("a", ["lib/a.txt"]), unit("b", ["lib/c.txt"])],
                        [{"from": "a", "to": "b", "carries": "lib/a.txt"}])
        self.assertIn("dropped w (was working)", r.stdout)
        self.assertNotIn("w", self.f.state()["units"])
        d_a = self.f.dispatch()["dispatch"][0]
        wt = self.f.worker(self.contract(d_a)["base"])
        self.f.commit(wt, "lib/a.txt", "a\n")
        self.f.gate(wt, d_a["prompt"], said="DONE a")
        self.assertEqual(self.lng("merge", "--unit", "a").returncode, 0)
        nxt = self.f.dispatch()
        self.assertFalse(nxt["done"])
        self.assertEqual([x["unit"] for x in nxt["dispatch"]], ["b"])

    def test_red_after_merge_is_undone_and_checks_never_write_the_integration_worktree(self):
        a = split_adapter()
        a["checks"]["litter"] = {"cmd": "touch build.out", "timeout": 60}
        a["checks"]["pair"] = {"cmd": "test ! -f lib/c.txt || test \"$(cat lib/b.txt)\" != a", "timeout": 60}
        a["always"] = ["litter", "pair"] + a["always"]
        self.f = self.fixture(a)
        self.assertEqual(self.f.plan([unit("a", ["lib/b.txt"]), unit("c", ["lib/c.txt"])]).returncode, 0)
        ds = {d["unit"]: d for d in self.f.dispatch()["dispatch"]}
        for uid, rel, text in (("c", "lib/c.txt", "c\n"), ("a", "lib/b.txt", "a\n")):
            wt = self.f.worker(self.contract(ds[uid])["base"])
            self.f.commit(wt, rel, text)
            self.f.gate(wt, ds[uid]["prompt"], said=f"DONE {uid}")
            self.assertEqual(self.f.verdict(uid)["verdict"], "green", self.f.verdict(uid))
        self.assertEqual(self.lng("merge", "--unit", "c").returncode, 0)
        before = sh(self.f.integ, "git", "rev-parse", "HEAD")
        r = self.lng("merge", "--unit", "a")
        self.assertEqual(r.returncode, 5, r.stdout + r.stderr)
        self.assertEqual(sh(self.f.integ, "git", "rev-parse", "HEAD"), before)
        self.assertEqual(sh(self.f.integ, "git", "status", "--porcelain", "--ignored"), "")
        self.assertEqual(self.status("a"), "integration-red")
        self.assertIn("integration-red", self.lng("collect", "--unit", "a").stdout)

    def test_final_leaves_edits_in_the_integration_worktree_alone(self):
        self.assertEqual(self.f.plan([unit("a", ["lib/b.txt"])]).returncode, 0)
        d = self.f.dispatch()["dispatch"][0]
        wt = self.f.worker(self.contract(d)["base"])
        self.f.commit(wt, "lib/b.txt", "a\n")
        self.f.gate(wt, d["prompt"], said="DONE a")
        self.assertEqual(self.lng("merge", "--unit", "a").returncode, 0)
        r = self.f.lng("final", "--run", "r1")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(sh(self.f.integ, "git", "status", "--porcelain", "--ignored"), "")
        self.assertNotIn("check", sh(self.f.repo, "git", "worktree", "list"))

    def test_retry_keeps_attempts_and_refuses_exhausted_without_a_rewrite(self):
        self.assertEqual(self.f.plan([unit("a", ["lib/b.txt"])]).returncode, 0)
        d = self.f.dispatch()["dispatch"][0]
        wt = self.f.worker(self.contract(d)["base"])
        for n in range(3):
            self.f.commit(wt, "src/out.txt" if n == 0 else f"src/out{n}.txt", "x\n")
            self.f.gate(wt, d["prompt"], said="DONE a")
            if n == 0:
                self.lng("retry", "--unit", "a")
            if n == 1:
                self.lng("advise", "--unit", "a", "--skip", "no advisor here")
        self.assertEqual(self.f.verdict("a")["verdict"], "exhausted")
        r = self.lng("retry", "--unit", "a")
        self.assertEqual(r.returncode, 1)
        self.assertIn("rewrite the unit", r.stderr)
        self.f.plan([unit("a", ["lib/b.txt", "src/**"])])
        self.assertEqual(self.lng("retry", "--unit", "a").returncode, 0)
        self.assertFalse((self.f.home / "runs/r1/units/a.attempts").exists())

    def test_retry_refuses_a_merged_unit(self):
        self.assertEqual(self.f.plan([unit("a", ["lib/b.txt"])]).returncode, 0)
        d = self.f.dispatch()["dispatch"][0]
        wt = self.f.worker(self.contract(d)["base"])
        self.f.commit(wt, "lib/b.txt", "a\n")
        self.f.gate(wt, d["prompt"], said="DONE a")
        self.assertEqual(self.lng("merge", "--unit", "a").returncode, 0)
        self.assertIn("already merged", self.lng("collect", "--unit", "a").stdout)
        self.assertEqual(self.status("a"), "merged")
        self.assertEqual(self.lng("retry", "--unit", "a").returncode, 1)

    def test_recheck_does_not_reuse_a_check_whose_command_changed(self):
        a = split_adapter()
        a["checks"]["ask"] = {"runner": "manual", "ask": "looks right?"}
        a["always"].append("ask")
        self.f = self.fixture(a)
        self.assertEqual(self.f.plan([unit("a", ["lib/b.txt"])]).returncode, 0)
        d = self.f.dispatch()["dispatch"][0]
        wt = self.f.worker(self.contract(d)["base"])
        self.f.commit(wt, "lib/b.txt", "a\n")
        self.f.gate(wt, d["prompt"], said="DONE a")
        self.assertEqual(self.f.verdict("a")["verdict"], "manual-pending")
        a["checks"]["guard"]["cmd"] = "exit 1"
        self.f.set_adapter(a)
        self.f.plan([unit("a", ["lib/b.txt"])])
        self.lng("evidence", "--unit", "a", "--check", "ask", "--pass", "--note", "ok")
        v = self.f.verdict("a")
        self.assertEqual(v["verdict"], "red", v)
        self.assertNotIn(True, [c.get("cached") for c in v["checks"] if c["name"] == "guard"])

    def worker_with_calls(self, *commands, tool="Bash"):
        self.f = self.fixture(split_adapter())
        self.assertEqual(self.f.plan([unit("a", ["lib/b.txt"])]).returncode, 0)
        d = self.f.dispatch()["dispatch"][0]
        own = d["prompt"].split()[1]
        wt = self.f.worker(self.contract(d)["base"])
        self.f.commit(wt, "lib/b.txt", "a\n")
        calls = [{"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "tool_use", "id": f"x{n}", "name": tool,
             "input": {"command": c.format(own=own)} if tool == "Bash" else {"file_path": c.format(own=own)}}]}}
            for n, c in enumerate(commands)]
        self.f.gate(wt, d["prompt"], said="DONE a", transcript=self.f.transcript(d["prompt"], calls))
        return self.f.verdict("a")

    def test_worker_reading_its_contract_is_green(self):
        self.assertEqual(self.worker_with_calls("cat {own}", "jq .done {own}")["verdict"], "green")
        self.assertEqual(self.worker_with_calls("{own}", tool="Read")["verdict"], "green")
        read_only = "python3 -c \"import json;print(json.load(open('{own}'))['scope'])\""
        self.assertEqual(self.worker_with_calls(read_only)["verdict"], "green")

    def test_worker_touching_run_state_or_running_orchestrator_commands_is_red(self):
        for cmd in ("chmod 644 {own}", "python3 -c \"open('{own}','w')\"", "lng equivalent --run r1 --unit a --mutant m1",
                    "cat ~/.cache/lng/runs/r1/units/a.verdict.json", "lng approve --run r1 --unit a --quote yes"):
            with self.subTest(cmd=cmd):
                v = self.worker_with_calls(cmd)
                self.assertEqual(v["verdict"], "red", v)
                self.assertIn("orchestrator", v["reason"])

    def test_blocked_is_read_from_the_transcript_when_the_payload_lacks_it(self):
        self.assertEqual(self.f.plan([unit("a", ["lib/b.txt"])]).returncode, 0)
        d = self.f.dispatch()["dispatch"][0]
        wt = self.f.worker(self.contract(d)["base"])
        said = [{"type": "assistant", "message": {"role": "assistant",
                                                  "content": [{"type": "text", "text": "BLOCKED a: which API?"}]}}]
        self.f.gate(wt, d["prompt"], said=None, transcript=self.f.transcript(d["prompt"], said))
        self.assertEqual(self.f.verdict("a")["verdict"], "blocked")

    def test_recheck_replays_a_skipped_stop_from_the_gate_log(self):
        self.assertEqual(self.f.plan([unit("a", ["lib/b.txt"])]).returncode, 0)
        d = self.f.dispatch()["dispatch"][0]
        self.lng("started", "--unit", "a", "--agent", "a1")
        wt = self.f.worker(self.contract(d)["base"])
        self.f.commit(wt, "lib/b.txt", "a\n")
        self.f.gate(wt, d["prompt"], said="DONE a", background=[{"id": "b9k2m", "type": "bash", "status": "running"}],
                    transcript=self.f.transcript(d["prompt"], started_shell("b9k2m")))
        self.assertIsNone(self.f.verdict("a"))
        r = self.lng("recheck", "--unit", "a")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.f.verdict("a")["verdict"], "green")
        self.lng("started", "--unit", "a", "--agent", "nobody")
        (self.f.home / "runs/r1/units/a.verdict.json").unlink()
        self.assertIn("tell the worker once", self.lng("recheck", "--unit", "a").stderr)


if __name__ == "__main__":
    unittest.main()
