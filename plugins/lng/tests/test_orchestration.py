"""Ticket 29: orchestrator commands. A look at the queue spends nothing, plan errors come all at once, merged units
are not parallel, and a run can do without an advisor the session cannot start."""
import json
import unittest

from fixture import Case, unit


class NextTest(Case):
    def test_peek_marks_nothing_and_an_unstarted_dispatch_is_offered_again(self):
        self.assertEqual(self.f.plan([unit("a", ["src/**"]), unit("b", ["lib/**"])]).returncode, 0)
        peek = json.loads(self.f.lng("next", "--run", "r1", "--peek").stdout)
        self.assertEqual(sorted(peek["ready"]), ["a", "b"])
        self.assertEqual(self.f.state()["units"]["a"]["status"], "pending")
        first = self.f.dispatch()["dispatch"]
        self.assertEqual(sorted(d["unit"] for d in first), ["a", "b"])
        self.f.lng("started", "--run", "r1", "--unit", "a", "--agent", "x1")
        again = self.f.dispatch()["dispatch"]
        self.assertEqual([d["unit"] for d in again], ["b"])
        self.assertEqual(again[0]["prompt"], [d for d in first if d["unit"] == "b"][0]["prompt"])

    def test_status_names_the_contract_of_a_working_unit(self):
        self.assertEqual(self.f.plan([unit("a", ["src/**"])]).returncode, 0)
        d = self.f.dispatch()["dispatch"][0]
        self.assertIn(d["prompt"].split()[1], self.f.lng("status", "--run", "r1").stdout)


class PlanTest(Case):
    def test_every_overlap_is_listed_at_once(self):
        r = self.f.plan([unit("a", ["src/**"]), unit("b", ["src/x/**"]), unit("c", ["src/y/**"])])
        self.assertEqual(r.returncode, 1)
        self.assertIn("a and b", r.stdout)
        self.assertIn("a and c", r.stdout)

    def test_a_merged_unit_does_not_run_in_parallel_with_a_new_one(self):
        self.assertEqual(self.f.plan([unit("a", ["src/**"])]).returncode, 0)
        d = self.f.dispatch()["dispatch"][0]
        wt = self.f.worker(json.loads(open(d["prompt"].split()[1]).read())["base"])
        self.f.commit(wt, "src/a.txt", "good\n")
        self.f.gate(wt, d["prompt"])
        self.assertEqual(self.f.lng("merge", "--run", "r1", "--unit", "a").returncode, 0)
        r = self.f.plan([unit("a", ["src/**"]), unit("b", ["src/**"])])
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_a_plan_can_turn_the_advisor_off_for_its_run(self):
        path = self.f.tmp / "plan-off.json"
        path.write_text(json.dumps({"run": "r2", "integration_worktree": str(self.f.integ), "advisor": False,
                                    "adapter": str(self.f.adapter_path), "units": [unit("a", ["src/**"])]}))
        self.assertEqual(self.f.lng("plan", str(path)).returncode, 0)
        snapshot = json.loads((self.f.home / "runs/r2/adapter.json").read_text())
        self.assertIs(snapshot["advisor"], False)


class AdvisorStatusTest(Case):
    def test_status_names_the_agent_file_of_the_running_plugin(self):
        out = self.f.lng("advisor", "status", "--root", str(self.f.integ)).stdout
        self.assertIn("lng:advisor", out)
        self.assertIn("agents/advisor.md", out)


class AdapterCheckTest(Case):
    def test_tests_that_call_git_are_named_until_tests_git_is_set(self):
        from fixture import sh
        adapter = {**self.f.adapter, "tests": {"patterns": ["tests/**"], "run": "python3 -m unittest -v {files}",
                                               "report": "unittest"}}
        (self.f.repo / "tests").mkdir()
        (self.f.repo / "tests/test_tool.py").write_text("import subprocess\nsubprocess.run(['git', 'init'])\n")
        sh(self.f.repo, "git", "add", "-A")
        sh(self.f.repo, "git", "commit", "-qm", "tests")
        path = self.f.repo / ".claude/lng.json"
        path.parent.mkdir()
        path.write_text(json.dumps(adapter))
        self.assertIn("tests/test_tool.py", self.f.lng("adapter", "check", str(path)).stdout)
        path.write_text(json.dumps({**adapter, "tests": {**adapter["tests"], "git": True}}))
        self.assertNotIn("call git", self.f.lng("adapter", "check", str(path)).stdout)


if __name__ == "__main__":
    unittest.main()
