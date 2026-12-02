"""Ticket 30: defects from the document-methods run of 2026-12-02. A gate that stopped without a verdict is named,
a run-state red asks for a fresh agent, the first return already names the way out of a renamed test and of a guard
criterion, a hold records the approver's words and names the held files first, and the orchestrator's texts are
accurate."""
import json
import os
import unittest

from fixture import Case, sh, unit
from test_hook_gate import OneUnit
from test_integrity import CALC, SIGN_NEG, TEST_CALC, GateCase, test_module


class DeadGateTest(OneUnit):
    def test_collect_names_a_gate_that_stopped_without_a_verdict(self):
        (self.f.home / "runs/r1/units/a.gate.lock").write_text("{}")
        out = self.collect().stdout
        self.assertIn("stopped without a verdict", out)
        self.assertIn("lng recheck --run r1 --unit a", out)

    def test_a_lock_left_by_an_earlier_attempt_is_not_a_dead_gate(self):
        lock = self.f.home / "runs/r1/units/a.gate.lock"
        lock.write_text("{}")
        os.utime(lock, (1, 1))
        out = self.collect().stdout
        self.assertNotIn("stopped without a verdict", out)
        self.assertIn("the gate did not run", out)

    def test_dead_gate_after_retry(self):
        lock = self.f.home / "runs/r1/units/a.gate.lock"
        self.assertEqual(self.f.lng("retry", "--run", "r1", "--unit", "a").returncode, 0)
        lock.write_text("{}")
        out = self.collect().stdout
        self.assertIn("stopped without a verdict", out)
        self.assertIn("lng recheck --run r1 --unit a", out)


class RunStateRedTest(OneUnit):
    def test_a_run_state_red_asks_for_a_fresh_agent(self):
        self.f.commit(self.wt, "lib/b.txt", "x\n")
        own = self.prompt.split()[1]
        t = self.f.transcript(self.prompt, [{"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "tool_use", "id": "x1", "name": "Bash",
             "input": {"command": f"python3 -I /tmp/trace.py {own} {self.wt}/.lng/trace/a.json"}}]}}])
        r = self.f.gate(self.wt, self.prompt, transcript=t)
        self.assertEqual(self.f.verdict("a")["verdict"], "red")
        self.assertIn("fresh agent", json.loads(r.stdout)["reason"])
        self.assertNotIn("Undo", json.loads(r.stdout)["reason"])
        out = self.collect().stdout
        self.assertIn("lng retry --run r1 --unit a", out)
        self.assertIn("fresh", out)
        self.assertNotIn("SendMessage", out)

    def test_retry_after_a_run_state_red_does_not_wait_for_the_advisor(self):
        v = self.f.home / "runs/r1/units/a.verdict.json"
        self.f.commit(self.wt, "lib/b.txt", "x\n")
        own = self.prompt.split()[1]
        for n in range(2):
            t = self.f.transcript(self.prompt, [{"type": "assistant", "message": {"role": "assistant", "content": [
                {"type": "tool_use", "id": "x1", "name": "Bash", "input": {"command": f"chmod 644 {own}"}}]}}])
            self.f.gate(self.wt, self.prompt, transcript=t)
        self.assertEqual(json.loads(v.read_text())["attempt"], 2)
        r = self.f.lng("retry", "--run", "r1", "--unit", "a")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


class FirstReturnTest(GateCase):
    def one(self, mode="required"):
        d = self.start([unit("a", ["src/**", "tests/**"], tests=mode)])["a"]
        return d, self.worktree(d)

    def test_a_renamed_test_is_explained_on_the_first_return(self):
        d, wt = self.one()
        self.f.commit(wt, "src/calc.py", CALC.replace("def sign(x):\n    return 1 if x > 0 else 0\n", SIGN_NEG))
        self.f.commit(wt, "tests/test_calc.py", TEST_CALC.replace("def test_", "def test_renamed_", 1))
        v, out = self.gate(wt, d)
        self.assertEqual(v["verdict"], "red")
        self.assertIn("deleted-test", out["reason"])
        self.assertIn("keep its name", out["reason"])

    def test_a_test_that_passes_at_the_base_names_the_guard_case(self):
        d, wt = self.one()
        self.f.commit(wt, "src/calc.py", CALC.replace("def sign(x):\n    return 1 if x > 0 else 0\n", SIGN_NEG))
        self.f.commit(wt, "tests/test_sign.py", test_module("Sign", "    def test_positive(self):\n"
                                                                    "        self.assertEqual(sign(2), 1)\n"))
        v, out = self.gate(wt, d)
        self.assertEqual(v["verdict"], "red")
        self.assertIn("guard", out["reason"])


class HoldTest(Case):
    def setUp(self):
        super().setUp()
        self.assertEqual(self.f.plan([unit("a", ["lib/**"])]).returncode, 0)
        self.prompt = self.f.dispatch()["dispatch"][0]["prompt"]
        self.wt = self.f.worker(json.loads(open(self.prompt.split()[1]).read())["base"])

    def collect(self):
        return self.f.lng("collect", "--run", "r1", "--unit", "a")

    def held(self):
        for n in range(6):
            self.f.commit(self.wt, f"lib/m{n}.txt", "x\n")
        self.f.commit(self.wt, "lib/secret/0044.txt", "x\n")
        self.f.gate(self.wt, self.prompt)
        self.assertEqual(self.f.verdict("a")["verdict"], "hold")

    def test_the_hold_line_names_the_held_files_first(self):
        self.held()
        out = self.collect().stdout
        self.assertIn("lib/secret/0044.txt", out)

    def test_an_approved_merge_records_the_words_of_the_person(self):
        self.held()
        r = self.f.lng("merge", "--run", "r1", "--unit", "a", "--approved")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("--quote", r.stdout + r.stderr)
        r = self.f.lng("merge", "--run", "r1", "--unit", "a", "--approved", "--quote", "yes, ship the secret")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        record = json.loads((self.f.home / "runs/r1/units/a.approval.json").read_text())
        self.assertEqual(record["approvals"][-1]["quote"], "yes, ship the secret")
        self.assertEqual(record["approvals"][-1]["kind"], "hold")


class PlanLineTest(OneUnit):
    def test_the_plan_line_names_the_tip_new_units_start_from(self):
        self.f.commit(self.wt, "lib/b.txt", "x\n")
        self.f.gate(self.wt, self.prompt)
        self.assertEqual(self.f.lng("merge", "--run", "r1", "--unit", "a").returncode, 0)
        tip = sh(self.f.integ, "git", "rev-parse", "HEAD")[:12]
        r = self.f.plan([unit("a", ["src/**", "lib/b.txt"]), unit("c", ["docs/**"])])
        self.assertIn(tip, r.stdout)


class AdviseTextTest(unittest.TestCase):
    def test_a_tests_unit_without_blind_paths_gets_no_blind_sentence(self):
        from lng import advice
        req = {"for": {"verdict": "red", "attempt": 1}, "kind": "tests", "rules": "/x/test-author.md", "blind": []}
        text = advice.start_parameters("/x/req.json", "t", req, {"scope": ["tests/**"], "blind": []})["prompt"]
        self.assertNotIn("match ,", text)
        self.assertNotIn("never read, search", text)


if __name__ == "__main__":
    unittest.main()
