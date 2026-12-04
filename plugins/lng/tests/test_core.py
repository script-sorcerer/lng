import fcntl
import json
import unittest
from pathlib import Path

from fixture import Case, base_adapter, sh, unit
from test_hook_gate import started_shell

UNIT_A = unit("a", ["src/**"])
UNIT_B = unit("b", ["lib/**"])
EDGE = {"from": "a", "to": "b", "carries": "src/a.txt"}


class PlanTest(Case):
    def test_edge_without_carries_is_rejected(self):
        r = self.f.plan([UNIT_A, UNIT_B], [{"from": "a", "to": "b", "carries": " "}])
        self.assertEqual(r.returncode, 1)
        self.assertIn("carries", r.stdout)

    def test_cycle_is_rejected(self):
        r = self.f.plan([UNIT_A, UNIT_B], [EDGE, {"from": "b", "to": "a", "carries": "y"}])
        self.assertEqual(r.returncode, 1)
        self.assertIn("cycle", r.stdout)

    def test_parallel_units_with_shared_scope_are_rejected(self):
        wide = dict(UNIT_B, scope=["**/*.txt"])
        r = self.f.plan([UNIT_A, wide])
        self.assertEqual(r.returncode, 1)
        self.assertIn("in parallel", r.stdout)
        self.assertEqual(self.f.plan([UNIT_A, wide], [EDGE]).returncode, 0)

    def test_exact_files_do_not_overlap_by_prefix(self):
        self.assertEqual(self.f.plan([unit("a", ["src/a.ts"]), unit("b", ["src/a.tsx"])]).returncode, 0)

    def test_tests_mode_is_required(self):
        bare = {k: v for k, v in UNIT_A.items() if k != "tests"}
        r = self.f.plan([bare])
        self.assertEqual(r.returncode, 1)
        self.assertIn("tests must be set explicitly", r.stdout)

    def test_tests_mode_needs_adapter_tests_section(self):
        r = self.f.plan([unit("a", ["src/**"], tests="required")])
        self.assertEqual(r.returncode, 1)
        self.assertIn("needs a tests section", r.stdout)

    def test_tests_unit_needs_interface(self):
        r = self.f.plan([unit("t", ["tests/**"], kind="tests")])
        self.assertEqual(r.returncode, 1)
        self.assertIn("interface", r.stdout)

    def test_dependent_unit_waits_for_merge(self):
        self.f.plan([UNIT_A, UNIT_B], [EDGE])
        first = self.f.dispatch()
        self.assertEqual([d["unit"] for d in first["dispatch"]], ["a"])
        self.assertTrue(first["dispatch"][0]["prompt"].startswith("LNG-UNIT: "))
        self.assertEqual(first["dispatch"][0]["subagent_type"], "lng:worker")
        self.assertEqual(self.f.dispatch()["dispatch"], [])

    def test_tests_unit_dispatches_test_author_with_author_model(self):
        adapter = base_adapter()
        adapter["tests"] = {"patterns": ["tests/**"], "run": "python3 -m unittest -v {files}", "report": "unittest",
                            "static": "python", "author_model": "sonnet"}
        self.f.set_adapter(adapter)
        t = unit("t", ["tests/**", "src/api.py", ".lng/trace/t.json"], tests="required", kind="tests",
                 interface=[{"file": "src/api.py", "signatures": ["def parse(x)"]}])
        i = unit("i", ["src/**"], tests="required")
        self.assertEqual(self.f.plan([t, i], [{"from": "t", "to": "i", "carries": "tests/test_api.py"}]).returncode, 0)
        d = self.f.dispatch()["dispatch"]
        self.assertEqual([(x["unit"], x["subagent_type"], x["model"]) for x in d], [("t", "lng:test-author", "sonnet")])

    def test_unit_model_picks_the_worker_model_without_raising_the_lane(self):
        self.assertEqual(self.f.plan([unit("a", ["src/a/**"], model="opus")]).returncode, 0)
        d = self.f.dispatch()["dispatch"][0]
        self.assertEqual((d["model"], d["effort"]), ("opus", "high"))
        plan = json.loads((self.f.home / "runs/r1/plan.json").read_text())
        self.assertEqual(plan["planned_lane"], {"a": 1})

    def test_unit_model_overrides_the_author_model_of_a_tests_unit(self):
        adapter = base_adapter()
        adapter["tests"] = {"patterns": ["tests/**"], "run": "python3 -m unittest -v {files}", "report": "unittest",
                            "static": "python", "author_model": "opus"}
        self.f.set_adapter(adapter)
        t = unit("t", ["tests/**", "src/api.py", ".lng/trace/t.json"], tests="required", kind="tests",
                 model="sonnet", interface=[{"file": "src/api.py", "signatures": ["def parse(x)"]}])
        i = unit("i", ["src/**"], tests="required")
        self.assertEqual(self.f.plan([t, i], [{"from": "t", "to": "i", "carries": "tests/test_api.py"}]).returncode, 0)
        self.assertEqual(self.f.dispatch()["dispatch"][0]["model"], "sonnet")

    def test_unknown_unit_model_is_refused(self):
        r = self.f.plan([unit("a", ["src/a/**"], model="haiku")])
        self.assertEqual(r.returncode, 1)
        self.assertIn("a: model is opus or sonnet", r.stdout)

    def test_adapter_snapshot_is_read_only(self):
        self.f.plan([UNIT_A])
        snap = self.f.home / "runs/r1/adapter.json"
        self.assertEqual(json.loads(snap.read_text())["checks"].keys(), self.f.adapter["checks"].keys())
        self.assertFalse(snap.stat().st_mode & 0o222)

    def test_planned_lane_is_in_contract(self):
        self.f.plan([unit("a", ["lib/secret/**"], risk="risky"), UNIT_A | {"id": "c"}])
        d = {x["unit"]: x for x in self.f.dispatch()["dispatch"]}
        lanes = {k: json.loads(Path(v["prompt"].split()[1]).read_text())["planned_lane"] for k, v in d.items()}
        self.assertEqual(lanes, {"a": 3, "c": 1})


class GateTest(Case):
    def setUp(self):
        super().setUp()
        self.f.plan([UNIT_A, UNIT_B], [EDGE])
        d = self.f.dispatch()["dispatch"][0]
        self.prompt = d["prompt"]
        self.contract = json.loads(Path(self.prompt.split()[1]).read_text())
        self.wt = self.f.worker(self.contract["base"])

    def test_green_then_merge_releases_next_unit(self):
        self.f.commit(self.wt, "src/a.txt", "good\n")
        r = self.f.gate(self.wt, self.prompt)
        self.assertEqual(r.stdout.strip(), "", r.stderr)
        v = self.f.verdict("a")
        self.assertEqual(v["verdict"], "green")
        self.assertEqual(v["head"], sh(self.wt, "git", "rev-parse", "HEAD"))
        self.assertEqual([c["name"] for c in v["checks"]], ["guard", "src"])
        self.assertIn("green", self.f.lng("collect", "--run", "r1", "--unit", "a").stdout)
        m = self.f.lng("merge", "--run", "r1", "--unit", "a")
        self.assertEqual(m.returncode, 0, m.stdout + m.stderr)
        self.assertEqual((self.f.integ / "src/a.txt").read_text(), "good\n")
        nxt = self.f.dispatch()["dispatch"]
        self.assertEqual([d["unit"] for d in nxt], ["b"])
        self.assertEqual(json.loads(Path(nxt[0]["prompt"].split()[1]).read_text())["base"],
                         sh(self.f.integ, "git", "rev-parse", "HEAD"))

    def test_out_of_scope_blocks_with_scope_line(self):
        self.f.commit(self.wt, "lib/b.txt", "x\n")
        out = json.loads(self.f.gate(self.wt, self.prompt).stdout)
        self.assertEqual(out["decision"], "block")
        self.assertIn("VERDICT red", out["reason"])
        self.assertIn("lib/b.txt", out["reason"])
        self.assertIn("SCOPE", out["reason"])
        self.assertEqual(self.f.verdict("a")["verdict"], "red")
        relay = self.f.lng("collect", "--run", "r1", "--unit", "a").stdout
        self.assertIn("SendMessage", relay)
        self.assertIn(out["reason"], relay)
        self.assertIn("lng started --run r1 --unit a", relay)

    def test_failing_check_blocks_then_exhausts_on_third_attempt(self):
        self.f.commit(self.wt, "src/a.txt", "bad\n")
        out = json.loads(self.f.gate(self.wt, self.prompt).stdout)
        self.assertIn("attempt 1 of 3", out["reason"])
        self.assertIn("check src failed", out["reason"])
        self.assertEqual(self.f.gate(self.wt, self.prompt).stdout.strip(), "")
        self.assertEqual(self.f.lng("advise", "--run", "r1", "--unit", "a", "--skip", "no advisor here").returncode, 0)
        relay = self.f.lng("collect", "--run", "r1", "--unit", "a").stdout
        self.assertIn("attempt 2 of 3", relay)
        self.assertIn("check src failed", relay)
        third = self.f.gate(self.wt, self.prompt)
        self.assertEqual(third.stdout.strip(), "")
        self.assertEqual(self.f.verdict("a")["verdict"], "exhausted")
        self.assertIn("the plan is wrong", self.f.verdict("a")["reason"])
        self.assertIn("3 attempts without green", self.f.lng("collect", "--run", "r1", "--unit", "a").stdout)
        self.assertNotEqual(self.f.lng("merge", "--run", "r1", "--unit", "a").returncode, 0)

    def test_rename_from_outside_scope_is_red(self):
        sh(self.wt, "git", "mv", "lib/b.txt", "src/b.txt")
        sh(self.wt, "git", "commit", "-qm", "move")
        self.assertIn("lib/b.txt", json.loads(self.f.gate(self.wt, self.prompt).stdout)["reason"])

    def test_busy_heavy_lock_stops_without_attempt(self):
        adapter = base_adapter()
        adapter["checks"]["src"]["heavy"] = True
        self.f.set_adapter(adapter)
        self.f.plan([UNIT_A, UNIT_B], [EDGE])
        self.f.env["LNG_LOCK_WAIT"] = "1"
        self.f.home.mkdir(parents=True, exist_ok=True)
        self.f.commit(self.wt, "src/a.txt", "good\n")
        with open(self.f.home / "heavy.lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            r = self.f.gate(self.wt, self.prompt)
        self.assertEqual(r.stdout.strip(), "")
        self.assertEqual(self.f.verdict("a")["verdict"], "busy")
        self.assertFalse((self.f.home / "runs/r1/units/a.attempts").exists())
        self.assertEqual(self.f.gate(self.wt, self.prompt).stdout.strip(), "")
        self.assertEqual(self.f.verdict("a")["verdict"], "green")

    def test_uncommitted_work_is_red(self):
        (self.wt / "src/a.txt").write_text("good\n")
        self.assertIn("uncommitted", json.loads(self.f.gate(self.wt, self.prompt).stdout)["reason"])

    def test_missing_base_is_red(self):
        self.f.commit(self.f.integ, "lib/b.txt", "moved\n")
        self.f.lng("retry", "--run", "r1", "--unit", "a")
        self.f.commit(self.wt, "src/a.txt", "good\n")
        self.assertIn("does not contain the base", json.loads(self.f.gate(self.wt, self.prompt).stdout)["reason"])

    def test_sibling_and_own_subagent_entries_in_background_tasks_do_not_skip(self):
        self.f.commit(self.wt, "lib/b.txt", "x\n")
        live = [{"id": "s1", "type": "subagent", "status": "running", "agent_type": "lng:test-author"},
                {"id": "a1", "type": "subagent", "status": "running", "agent_type": "lng:worker"}]
        self.f.gate(self.wt, self.prompt, background=live)
        self.assertIsNotNone(self.f.verdict("a"))
        before = self.f.verdict("a")["at"], len((self.f.home / "gate.log").read_text().splitlines())
        own = self.f.transcript(self.prompt, started_shell("b2x9k"))
        self.assertEqual(self.f.gate(self.wt, self.prompt, transcript=own, background=[
            {"id": "b2x9k", "type": "bash", "status": "running"}]).stdout, "")
        log = (self.f.home / "gate.log").read_text().splitlines()
        self.assertEqual(json.loads(log[-1])["why"], "background tasks still running")
        self.assertEqual(len(log), before[1] + 1)

    def test_a_second_stop_event_on_the_same_head_spends_no_attempt(self):
        self.f.env["LNG_DEDUPE_SECS"] = "60"
        self.f.commit(self.wt, "src/a.txt", "bad\n")
        first = json.loads(self.f.gate(self.wt, self.prompt).stdout)
        second = json.loads(self.f.gate(self.wt, self.prompt).stdout)
        self.assertEqual(second, first)
        self.assertEqual(self.f.verdict("a")["attempt"], 1)

    def test_other_agents_and_interim_stops_are_ignored(self):
        self.f.commit(self.wt, "lib/b.txt", "x\n")
        self.assertEqual(self.f.gate(self.wt, self.prompt, agent_type="general-purpose").stdout, "")
        self.assertEqual(self.f.gate(self.wt, self.prompt, background=[{"id": "b1x7q"}],
                                     transcript=self.f.transcript(self.prompt, started_shell("b1x7q"))).stdout, "")
        self.assertEqual(self.f.gate(self.wt, "no contract here").stdout, "")
        self.assertIsNone(self.f.verdict("a"))
        log = [json.loads(x) for x in (self.f.home / "gate.log").read_text().splitlines()]
        self.assertEqual([x["decision"] for x in log], ["skip", "skip", "skip"])
        self.assertEqual(log[0]["agent_type"], "general-purpose")

    def test_blocked_question_stops_without_green(self):
        r = self.f.gate(self.wt, self.prompt, said="BLOCKED a: needs lib/b.txt outside the scope")
        self.assertEqual(r.stdout.strip(), "")
        self.assertEqual(self.f.verdict("a")["verdict"], "blocked")
        self.assertIn("question", self.f.lng("collect", "--run", "r1", "--unit", "a").stdout)
        self.assertNotEqual(self.f.lng("merge", "--run", "r1", "--unit", "a").returncode, 0)

    def test_work_in_integration_checkout_is_red(self):
        self.assertIn("integration checkout", json.loads(self.f.gate(self.f.integ, self.prompt).stdout)["reason"])

    def test_hold_lane_needs_approval(self):
        self.f.plan([dict(UNIT_A, scope=["src/**", "lib/secret/**"]), UNIT_B], [EDGE])
        self.f.commit(self.wt, "lib/secret/k.txt", "k\n")
        self.f.lng("retry", "--run", "r1", "--unit", "a")
        self.assertEqual(self.f.gate(self.wt, self.prompt).stdout.strip(), "")
        self.assertEqual(self.f.verdict("a")["verdict"], "hold")
        self.assertNotEqual(self.f.lng("merge", "--run", "r1", "--unit", "a").returncode, 0)
        self.assertEqual(self.f.lng("merge", "--run", "r1", "--unit", "a", "--approved", "--quote", "yes").returncode, 0)

    def test_integration_failure_reverts_merge(self):
        self.f.commit(self.wt, "src/a.txt", "good\n")
        self.f.gate(self.wt, self.prompt)
        (self.f.integ / ".fail-here").write_text("")
        sh(self.f.integ, "git", "add", "-f", ".fail-here")
        sh(self.f.integ, "git", "commit", "-qm", "the integration branch moved on")
        before = sh(self.f.integ, "git", "rev-parse", "HEAD")
        m = self.f.lng("merge", "--run", "r1", "--unit", "a")
        self.assertEqual(m.returncode, 5, m.stdout + m.stderr)
        self.assertEqual(sh(self.f.integ, "git", "rev-parse", "HEAD"), before)
        self.assertEqual(self.f.state()["units"]["a"]["status"], "integration-red")
        retry = self.f.lng("retry", "--run", "r1", "--unit", "a").stdout
        self.assertIn("guard", retry)
        self.assertIn(f"git merge {before}", retry)

    def test_conflict_is_reported_and_aborted(self):
        self.f.commit(self.wt, "src/a.txt", "good\n")
        self.f.gate(self.wt, self.prompt)
        self.f.commit(self.f.integ, "src/a.txt", "other\n")
        self.assertEqual(self.f.lng("merge", "--run", "r1", "--unit", "a").returncode, 2)
        self.assertEqual(sh(self.f.integ, "git", "status", "--porcelain"), "")
        self.assertEqual(self.f.state()["units"]["a"]["status"], "conflict")

    def test_final_reports_open_units(self):
        r = self.f.lng("final", "--run", "r1")
        self.assertEqual(r.returncode, 1)
        self.assertIn("open 2", r.stdout)

    def test_lesson_goes_to_splitter_brief(self):
        r = self.f.lng("lesson", "--run", "r1", "--unit", "a", "--text", "adapters   keep named arguments")
        self.assertEqual(r.returncode, 0, r.stderr)
        text = (self.f.integ / "docs/agents/lng-lessons.md").read_text()
        self.assertIn("- adapters keep named arguments (r1/a, ", text)
        self.assertEqual(sh(self.f.integ, "git", "status", "--porcelain"), "")
        self.assertIn("lng lesson r1: a", sh(self.f.integ, "git", "log", "-1", "--format=%s"))

    def test_unknown_runner_module_is_red_not_green(self):
        adapter = base_adapter()
        adapter["checks"]["far"] = {"when": ["src/**"], "cmd": "true", "runner": "remote:ssh:nowhere"}
        self.f.set_adapter(adapter)
        self.f.plan([UNIT_A, UNIT_B], [EDGE])
        self.f.commit(self.wt, "src/a.txt", "good\n")
        r = self.f.gate(self.wt, self.prompt)
        self.assertNotEqual(self.f.verdict("a")["verdict"], "green", r.stdout)


BROKEN = 'test ! -f "$LNG_HOME/broken"'


class MergeEnvironmentTest(Case):
    """A bootstrap or a service that fails after the merge is the environment: the unit keeps its state."""

    def green_unit(self, adapter):
        self.f.set_adapter(adapter)
        self.assertEqual(self.f.plan([UNIT_A]).returncode, 0)
        prompt = self.f.dispatch()["dispatch"][0]["prompt"]
        wt = self.f.worker(json.loads(Path(prompt.split()[1]).read_text())["base"])
        self.f.commit(wt, "src/a.txt", "good\n")
        self.assertEqual(self.f.gate(wt, prompt).stdout.strip(), "")
        self.assertIn("a: green", self.f.lng("collect", "--run", "r1", "--unit", "a").stdout)

    def attempts(self):
        path = self.f.home / "runs/r1/units/a.attempts"
        return path.read_text() if path.exists() else None

    def merge_with_a_broken_environment(self, what, evidence):
        before = sh(self.f.integ, "git", "rev-parse", "HEAD")
        state, attempts = self.f.state(), self.attempts()
        (self.f.home / "broken").write_text("")
        m = self.f.lng("merge", "--run", "r1", "--unit", "a")
        self.assertEqual(m.returncode, 6, m.stdout + m.stderr)
        self.assertIn(f"a: merge undone, {what}:", m.stdout)
        self.assertIn(evidence, m.stdout)
        self.assertIn("That is the environment, not the unit", m.stdout)
        self.assertIn("run lng merge --run r1 --unit a again", m.stdout)
        self.assertNotIn("lng retry", m.stdout)
        self.assertEqual(sh(self.f.integ, "git", "rev-parse", "HEAD"), before)
        self.assertEqual(sh(self.f.integ, "git", "status", "--porcelain"), "")
        self.assertEqual(self.f.state(), state)
        self.assertEqual(self.f.state()["units"]["a"]["status"], "green")
        self.assertEqual(self.attempts(), attempts)
        self.assertIn("Next: lng merge", self.f.lng("collect", "--run", "r1", "--unit", "a").stdout)
        (self.f.home / "broken").unlink()
        m = self.f.lng("merge", "--run", "r1", "--unit", "a")
        self.assertEqual(m.returncode, 0, m.stdout + m.stderr)
        self.assertEqual(self.f.state()["units"]["a"]["status"], "merged")

    def test_a_failed_bootstrap_in_merge_is_not_the_units_red(self):
        a = base_adapter()
        a["bootstrap"] = {"when": ["src/**"], "cmd": BROKEN}
        self.green_unit(a)
        self.merge_with_a_broken_environment("the worktree could not be prepared, so no check ran",
                                             f"bootstrap {BROKEN} failed (exit 1)")

    def test_a_service_that_does_not_start_in_merge_is_not_the_units_red(self):
        a = base_adapter()
        a["services"] = {"svc": {"up": "echo no port; exit 1", "health": BROKEN}}
        a["checks"]["src"]["services"] = ["svc"]
        self.green_unit(a)
        self.merge_with_a_broken_environment("a service of src did not start, so the check did not run",
                                             "service svc: up failed (exit 1)\nno port")


class RussianTest(Case):
    adapter = base_adapter("ru")

    def test_return_text_follows_adapter_language(self):
        self.f.plan([UNIT_A])
        prompt = self.f.dispatch()["dispatch"][0]["prompt"]
        wt = self.f.worker(json.loads(Path(prompt.split()[1]).read_text())["base"])
        self.f.commit(wt, "src/a.txt", "bad\n")
        reason = json.loads(self.f.gate(wt, prompt).stdout)["reason"]
        self.assertIn("попытка 1 из 3", reason)
        self.assertIn("проверка src не прошла", reason)


if __name__ == "__main__":
    unittest.main()
