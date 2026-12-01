"""Parallel checks (spec 5): with `parallel` in the adapter the light checks run at the same time."""
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

from fixture import CLI, Case, base_adapter, unit

sys.path.insert(0, str(CLI.parent))
from lng import adapter as adapters  # noqa: E402
from lng import runners  # noqa: E402


def check(name, cmd, **extra):
    return {"name": name, "cmd": cmd, "timeout": 30, **extra}


def meets(own, other):
    """Passes only while the other check runs: it waits, for a bounded time, for the other's mark."""
    return (f'touch "$MARKS/{own}.up"; for i in $(seq 100); do test -f "$MARKS/{other}.up" && exit 0; '
            f'sleep 0.05; done; exit 1')


class RunCase(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.root = Path(self.t.name)
        self.log = self.root / "logs" / "checks.log"

    def tearDown(self):
        self.t.cleanup()

    def run_checks(self, checks, parallel=4, cache=None):
        known = {c["name"]: c for c in checks if not c["name"].startswith("unit-")}
        ctx = {"root": str(self.root), "adapter": {"checks": known, **({"parallel": parallel} if parallel else {})}}
        started = time.monotonic()
        results, failure = runners.run_checks(ctx, checks, self.log, cache=cache)
        return results, failure, time.monotonic() - started

    def names(self, results):
        return [r["name"] for r in results]


class TogetherTest(RunCase):
    def test_two_sleeping_checks_finish_in_about_the_time_of_one(self):
        results, failure, took = self.run_checks([check("a", "sleep 0.6"), check("b", "sleep 0.6")])
        self.assertIsNone(failure)
        self.assertEqual([(r["name"], r["status"]) for r in results], [("a", "pass"), ("b", "pass")])
        self.assertLess(took, 1.1)

    def test_without_the_key_checks_run_one_at_a_time(self):
        for parallel in (None, 1):
            results, failure, took = self.run_checks([check("a", "sleep 0.3"), check("b", "sleep 0.3")], parallel)
            self.assertEqual(self.names(results), ["a", "b"])
            self.assertGreaterEqual(took, 0.6)

    def test_no_more_than_the_limit_run_at_once(self):
        results, failure, took = self.run_checks([check(n, "sleep 0.3") for n in "abcd"], parallel=2)
        self.assertEqual(self.names(results), list("abcd"))
        self.assertGreaterEqual(took, 0.6)

    def test_results_keep_the_order_of_the_checks_whatever_finishes_first(self):
        results, failure, _ = self.run_checks([check("slow", "sleep 0.3"), check("quick", "true")])
        self.assertEqual(self.names(results), ["slow", "quick"])
        self.assertIn("$ [local] sleep 0.3", self.log.read_text())
        self.assertIn("$ [local] true", self.log.read_text())

    def test_the_failed_check_is_last_and_its_output_is_the_evidence(self):
        results, failure, _ = self.run_checks([check("a", "true"), check("red", "sleep 0.3; echo broken here; exit 3"),
                                               check("c", "true")])
        self.assertEqual(self.names(results), ["a", "c", "red"])
        self.assertEqual((failure["name"], results[-1]["rc"], results[-1]["status"]), ("red", 3, "fail"))
        self.assertIn("broken here", failure["evidence"])

    def test_a_red_check_ends_a_longer_sibling_at_once(self):
        slow = f'echo $$ > "{self.root}/slow.pid"; sleep 30; touch "{self.root}/slow.done"'
        results, failure, took = self.run_checks([check("slow", slow), check("red", "sleep 0.4; exit 1")])
        self.assertLess(took, 10)
        self.assertEqual(failure["name"], "red")
        self.assertEqual(self.names(results), ["red"], "a killed check has no result: it neither passed nor failed")
        self.assertFalse((self.root / "slow.done").exists())
        with self.assertRaises(ProcessLookupError):
            os.kill(int((self.root / "slow.pid").read_text()), 0)

    def test_a_check_that_has_not_started_does_not_start_after_a_red(self):
        mark = self.root / "third.ran"
        results, failure, _ = self.run_checks(
            [check("red", "exit 1"), check("slow", "sleep 0.5"), check("third", f'touch "{mark}"')], parallel=2)
        self.assertEqual(failure["name"], "red")
        self.assertFalse(mark.exists())

    def test_a_kept_pass_is_not_run_again(self):
        mark = self.root / "a.ran"
        a = check("a", f'touch "{mark}"')
        kept = {"a": {"name": "a", "cmd": a["cmd"], "runner": "local", "rc": 0, "status": "pass", "secs": 1}}
        results, failure, _ = self.run_checks([a, check("b", "true")], cache=kept)
        self.assertEqual([(r["name"], r.get("cached")) for r in results], [("a", True), ("b", None)])
        self.assertFalse(mark.exists())


class StopTest(RunCase):
    def test_a_sibling_whose_child_left_its_process_group_does_not_hold_the_red(self):
        leaves = ("python3 -c \"import os, time\nif os.fork():\n    os._exit(0)\n"
                  "os.setsid()\ntime.sleep(3)\"")
        results, failure, took = self.run_checks([check("leaves", leaves), check("red", "sleep 0.5; exit 1")])
        self.assertEqual(failure["name"], "red")
        self.assertEqual(self.names(results), ["red"])
        self.assertLess(took, 2.5, "the child holds the output pipe for 3 s; the red does not wait for it")

    def test_a_check_that_cannot_be_started_is_a_failed_check_and_stops_the_rest(self):
        results, failure, took = self.run_checks([{"name": "broken"}, check("slow", "sleep 30")])
        self.assertLess(took, 10)
        self.assertEqual((failure["name"], results[-1]["rc"], results[-1]["status"]), ("broken", "error", "fail"))
        self.assertIn("KeyError", failure["evidence"])

    def test_a_timeout_inside_the_group_is_a_failed_check(self):
        results, failure, took = self.run_checks([check("long", "sleep 30", timeout=1), check("b", "true")])
        self.assertEqual((failure["name"], results[-1]["rc"]), ("long", "timeout"))
        self.assertLess(took, 10)


class OthersTest(RunCase):
    def test_a_check_a_unit_brings_from_the_plan_runs_after_the_adapter_checks(self):
        done = f'"{self.root}/a.done" -a -f "{self.root}/b.done"'
        checks = [check("a", f'sleep 0.3; touch "{self.root}/a.done"'),
                  check("b", f'sleep 0.3; touch "{self.root}/b.done"'),
                  check("unit-1", f"test -f {done}")]
        results, failure, _ = self.run_checks(checks)
        self.assertIsNone(failure, results)
        self.assertEqual(self.names(results), ["a", "b", "unit-1"])

    def test_a_check_with_a_service_or_the_heavy_lock_is_not_light(self):
        self.assertTrue(runners.light({"cmd": "true"}))
        for extra in ({"heavy": True}, {"services": ["db"]}, {"runner": "remote:ssh:box"}, {"runner": "manual"}):
            self.assertFalse(runners.light({"cmd": "true", **extra}), extra)

    def test_the_other_checks_run_after_the_light_ones_one_at_a_time(self):
        done = f'"{self.root}/a.done" -a -f "{self.root}/b.done"'
        checks = [check("s", f"test -f {done}", services=["db"]),
                  check("a", f'sleep 0.3; touch "{self.root}/a.done"'),
                  check("b", f'sleep 0.3; touch "{self.root}/b.done"')]
        results, failure, _ = self.run_checks(checks)
        self.assertIsNone(failure, results)
        self.assertEqual(self.names(results), ["s", "a", "b"], "the rows follow the checks, not the order of the runs")

    def test_a_red_light_check_stops_before_the_others(self):
        mark = self.root / "s.ran"
        checks = [check("a", "exit 1"), check("b", "true"), check("s", f'touch "{mark}"', services=["db"])]
        results, failure, _ = self.run_checks(checks)
        self.assertEqual(failure["name"], "a")
        self.assertFalse(mark.exists())

    def test_one_light_check_runs_as_before(self):
        results, failure, _ = self.run_checks([check("a", "true"), check("s", "true", services=["db"])])
        self.assertEqual(self.names(results), ["a", "s"])


class AdapterTest(unittest.TestCase):
    def test_parallel_is_a_whole_number_from_one(self):
        for good in (1, 2, 16):
            self.assertEqual(adapters.validate({**base_adapter(), "parallel": good}), [], good)
        for bad in (0, -2, True, "4", 1.5, None):
            self.assertTrue(any(e.startswith("parallel:") for e in adapters.validate({**base_adapter(), "parallel": bad})), bad)


class GateTest(Case):
    def meeting(self):
        a = base_adapter()
        a["parallel"] = 2
        a["checks"] = {"one": {"when": ["src/**"], "cmd": meets("one", "two"), "timeout": 30},
                       "two": {"when": ["src/**"], "cmd": meets("two", "one"), "timeout": 30},
                       "src": a["checks"]["src"]}
        a["always"] = []
        for c in a["checks"].values():
            c["env"] = {"MARKS": str(self.f.home)}
        return a

    def stopped(self, text):
        self.f.home.mkdir(parents=True, exist_ok=True)
        self.f.set_adapter(self.meeting())
        p = self.f.plan([unit("a", ["src/**"])])
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        d = self.f.dispatch()["dispatch"][0]
        wt = self.f.worker(self.f.state()["units"]["a"]["base"])
        self.f.commit(wt, "src/a.txt", text)
        self.f.gate(wt, d["prompt"])
        return self.f.verdict("a")

    def test_the_gate_and_the_final_run_light_checks_together(self):
        v = self.stopped("good\n")
        self.assertEqual(v["verdict"], "green", v)
        self.assertEqual([c["name"] for c in v["checks"]], ["one", "two", "src"])
        for mark in self.f.home.glob("*.up"):
            mark.unlink()
        m = self.f.lng("merge", "--run", "r1", "--unit", "a")
        self.assertEqual(m.returncode, 0, m.stdout + m.stderr)
        self.assertIn("not repeated", m.stdout)
        self.assertEqual(sorted(p.name for p in self.f.home.glob("*.up")), [])
        final = self.f.lng("final", "--run", "r1")
        self.assertEqual(final.returncode, 0, final.stdout + final.stderr)
        self.assertEqual(sorted(p.name for p in self.f.home.glob("*.up")), ["one.up", "two.up"])

    def test_a_red_check_among_them_is_the_verdict(self):
        v = self.stopped("bad\n")
        self.assertEqual(v["verdict"], "red", v)
        self.assertEqual(v["checks"][-1]["name"], "src")


if __name__ == "__main__":
    unittest.main()
