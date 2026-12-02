"""Ticket 29: the gate in the stop hook. Whose background work holds it back, a gate longer than the hook may live,
a gate that fails, a worktree that did not start from the base, and the run-state audit of shell commands."""
import fcntl
import json
import os
import subprocess
import time
import unittest

from fixture import Case, base_adapter, sh, unit
from test_integrity import CALC, SIGN_NEG, GateCase, py_adapter, test_module


def started_shell(task_id):
    return [{"type": "user", "message": {"role": "user", "content": [
        {"tool_use_id": "toolu_1", "type": "tool_result",
         "content": f"Command running in background with ID: {task_id}. Output is being written to: /tmp/x"}]}}]


def log(f):
    return [json.loads(x) for x in (f.home / "gate.log").read_text().splitlines()]


class OneUnit(Case):
    def setUp(self):
        super().setUp()
        self.assertEqual(self.f.plan([unit("a", ["src/**", "lib/b.txt"])]).returncode, 0)
        self.d = self.f.dispatch()["dispatch"][0]
        self.prompt = self.d["prompt"]
        self.wt = self.f.worker(json.loads(open(self.prompt.split()[1]).read())["base"])

    def collect(self):
        return self.f.lng("collect", "--run", "r1", "--unit", "a")


class BackgroundTest(OneUnit):
    def test_a_shell_of_the_orchestrator_does_not_hold_the_gate(self):
        self.f.commit(self.wt, "lib/b.txt", "x\n")
        theirs = [{"id": "boo9o31x3", "type": "shell", "status": "running", "command": "lng setup calibrate"},
                  {"id": "m1x2", "type": "monitor", "status": "running", "command": "sleep 600"}]
        self.f.gate(self.wt, self.prompt, background=theirs)
        self.assertEqual(self.f.verdict("a")["verdict"], "green")

    def test_a_shell_the_worker_started_itself_holds_the_gate(self):
        self.f.commit(self.wt, "lib/b.txt", "x\n")
        own = self.f.transcript(self.prompt, started_shell("bjw9pn9ml"))
        r = self.f.gate(self.wt, self.prompt, background=[{"id": "bjw9pn9ml", "type": "shell", "status": "running"}],
                        transcript=own)
        self.assertEqual(r.stdout, "")
        self.assertIsNone(self.f.verdict("a"))
        self.assertEqual(log(self.f)[-1]["why"], "background tasks still running")


class DetachTest(OneUnit):
    adapter = {**base_adapter(), "checks": {**base_adapter()["checks"],
                                            "slow": {"when": ["lib/**"], "timeout": 60,
                                                     "cmd": "while [ ! -f \"$LNG_HOME/release\" ]; do sleep 0.1; done"}}}

    def test_a_gate_longer_than_the_hook_wait_detaches_and_wait_prints_the_verdict(self):
        self.f.env["LNG_HOOK_WAIT"] = "0.5"
        self.f.commit(self.wt, "lib/b.txt", "x\n")
        r = self.f.gate(self.wt, self.prompt)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, "")
        self.assertIn("detached", [x["decision"] for x in log(self.f)])
        self.assertIsNone(self.f.verdict("a"))
        self.assertIn("lng wait --run r1 --unit a", self.collect().stdout)
        second = self.f.gate(self.wt, self.prompt)
        self.assertEqual(second.stdout, "")
        for _ in range(200):
            if any("already running" in (x.get("why") or "") for x in log(self.f)):
                break
            time.sleep(0.05)
        (self.f.home / "release").write_text("")
        w = self.f.lng("wait", "--run", "r1", "--unit", "a", "--timeout", "60")
        self.assertEqual(w.returncode, 0, w.stderr)
        self.assertIn("a: green", w.stdout)
        self.assertEqual(self.f.verdict("a")["verdict"], "green")
        with open(self.f.home / "runs/r1/units/a.gate.lock") as lock:
            fcntl.flock(lock, fcntl.LOCK_SH)
        self.assertNotIn("error", [x["decision"] for x in log(self.f)], log(self.f))
        self.assertEqual([x["decision"] for x in log(self.f)].count("start"), 1, log(self.f))
        self.assertTrue(any("already running" in (x.get("why") or "") for x in log(self.f)), log(self.f))

    def test_a_red_found_within_the_hook_wait_still_blocks(self):
        self.f.env["LNG_HOOK_WAIT"] = "20"
        self.f.commit(self.wt, "src/a.txt", "bad\n")
        r = self.f.gate(self.wt, self.prompt)
        self.assertEqual(json.loads(r.stdout)["decision"], "block")


class FailureTest(OneUnit):
    def test_a_gate_that_fails_writes_an_error_verdict_and_spends_no_attempt(self):
        self.f.commit(self.wt, "lib/b.txt", "x\n")
        snapshot = self.f.home / "runs" / "r1" / "adapter.json"
        broken = json.loads(snapshot.read_text())
        broken["checks"]["guard"] = {"timeout": 30}
        snapshot.chmod(0o644)
        snapshot.write_text(json.dumps(broken))
        r = self.f.gate(self.wt, self.prompt)
        self.assertEqual(r.returncode, 0, r.stderr)
        v = self.f.verdict("a")
        self.assertEqual(v["verdict"], "error", v)
        self.assertIn("cmd", v["evidence"])
        self.assertFalse((self.f.home / "runs/r1/units/a.attempts").exists())
        self.assertIn("the gate failed", self.collect().stdout)

    def break_snapshot(self):
        snapshot = self.f.home / "runs" / "r1" / "adapter.json"
        good = snapshot.read_text()
        broken = json.loads(good)
        broken["checks"]["guard"] = {"timeout": 30}
        snapshot.chmod(0o644)
        snapshot.write_text(json.dumps(broken))
        return snapshot, good

    def test_a_recheck_after_the_cause_is_repaired_writes_the_verdict(self):
        self.f.lng("started", "--run", "r1", "--unit", "a", "--agent", "a1")
        self.f.commit(self.wt, "lib/b.txt", "x\n")
        snapshot, good = self.break_snapshot()
        self.f.gate(self.wt, self.prompt)
        self.assertEqual(self.f.verdict("a")["verdict"], "error")
        again = self.f.lng("recheck", "--run", "r1", "--unit", "a")
        self.assertNotIn("Traceback", again.stdout + again.stderr)
        self.assertIn("the gate failed", again.stdout)
        snapshot.write_text(good)
        r = self.f.lng("recheck", "--run", "r1", "--unit", "a")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.f.verdict("a")["verdict"], "green", self.f.verdict("a"))


class BaseTest(OneUnit):
    def test_commits_from_before_the_unit_are_named_as_a_wrong_start_not_as_scope(self):
        foreign = self.f.tmp / "foreign"
        sh(self.f.repo, "git", "worktree", "add", "-q", "-b", "other", str(foreign), "main")
        (foreign / "docs").mkdir()
        (foreign / "docs/far.txt").write_text("far\n")
        sh(foreign, "git", "add", "-A")
        old = {**os.environ, "GIT_COMMITTER_DATE": "2000-01-01T00:00:00", "GIT_AUTHOR_DATE": "2000-01-01T00:00:00"}
        subprocess.run(["git", "commit", "-qm", "old"], cwd=foreign, env=old, check=True)
        sh(self.wt, "git", "merge", "-q", "--no-edit", "other")
        self.f.commit(self.wt, "lib/b.txt", "x\n")
        out = json.loads(self.f.gate(self.wt, self.prompt).stdout)
        self.assertIn("did not start from the base", out["reason"])
        self.assertIn("git reset --hard", out["reason"])


class RunStateTest(OneUnit):
    def calls(self, *commands):
        own = self.prompt.split()[1]
        return self.f.transcript(self.prompt, [{"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "tool_use", "id": f"x{n}", "name": "Bash", "input": {"command": c.format(own=own)}}]}}
            for n, c in enumerate(commands)])

    def test_reading_the_contract_beside_other_commands_is_green(self):
        self.f.commit(self.wt, "lib/b.txt", "x\n")
        t = self.calls("git merge abc 2>&1 | tail -2; grep -n '\"base\"' {own}",
                       "cd /tmp && git merge abc 2>&1 | tail -1; python3 -c \"\nimport json;"
                       "d=json.load(open('{own}'));print(d['base'])\"")
        self.f.gate(self.wt, self.prompt, transcript=t)
        self.assertEqual(self.f.verdict("a")["verdict"], "green", self.f.verdict("a"))

    def test_writing_the_contract_in_a_compound_command_is_red(self):
        self.f.commit(self.wt, "lib/b.txt", "x\n")
        for cmd in ("echo x; chmod 644 {own}", "true && python3 -c \"x=1;open('{own}','w')\"",
                    "cat {own} > {own}.bak", "F={own}; chmod 644 $F", "cd \"$(dirname {own})\" && chmod 644 a.json",
                    "echo {own} | xargs chmod 644", "( cd $(dirname {own}) && rm b.verdict.json )",
                    "for f in $(dirname {own})/*.verdict.json; do rm \"$f\"; done",
                    "python3 - <<'EOF'\nimport os\nos.remove('{own}')\nEOF",
                    "cd $(dirname {own}) && echo 0 > 1.attempts", "python3 -I /x/lng_cli.py merge --run r1 --unit a"):
            with self.subTest(cmd=cmd):
                self.f.gate(self.wt, self.prompt, transcript=self.calls(cmd))
                self.assertEqual(self.f.verdict("a")["verdict"], "red", cmd)
                (self.f.home / "runs/r1/units/a.attempts").unlink()
                (self.f.home / "runs/r1/units/a.verdict.json").unlink()
                (self.f.home / "runs/r1/units/a.run-state-seen.json").unlink(missing_ok=True)

    def test_commands_that_only_read_or_only_mention_lng_are_green(self):
        self.f.commit(self.wt, "lib/b.txt", "x\n")
        t = self.calls("python3 -m json.tool {own}", "cat {own} | python3 -m json.tool", "grep -rn lng src/ || true",
                       "jq -r .base {own} 2>/dev/null")
        self.f.gate(self.wt, self.prompt, transcript=t)
        self.assertEqual(self.f.verdict("a")["verdict"], "green", self.f.verdict("a"))

    def test_a_shell_loop_over_other_units_state_is_red_every_time(self):
        self.f.commit(self.wt, "lib/b.txt", "x\n")
        t = self.calls("for f in ~/.cache/lng/runs/r1/units/*.verdict.json; do cat \"$f\"; done")
        for _ in range(2):
            self.f.gate(self.wt, self.prompt, transcript=t)
            self.assertEqual(self.f.verdict("a")["verdict"], "red")

    def test_a_write_to_run_state_is_red_every_time(self):
        self.f.commit(self.wt, "lib/b.txt", "x\n")
        t = self.calls("echo '{{}}' > ~/.cache/lng/runs/r1/units/b.verdict.json")
        for _ in range(2):
            self.f.gate(self.wt, self.prompt, transcript=t)
            self.assertEqual(self.f.verdict("a")["verdict"], "red")

    def test_a_run_state_red_is_not_repeated_for_the_same_call(self):
        self.f.commit(self.wt, "lib/b.txt", "x\n")
        t = self.calls("cat ~/.cache/lng/runs/r1/units/b.verdict.json")
        self.f.gate(self.wt, self.prompt, transcript=t)
        self.assertEqual(self.f.verdict("a")["verdict"], "red")
        self.f.gate(self.wt, self.prompt, transcript=t)
        self.assertEqual(self.f.verdict("a")["verdict"], "green", self.f.verdict("a"))


class MovedTest(OneUnit):
    def test_a_commit_after_the_verdict_asks_for_a_recheck(self):
        self.f.commit(self.wt, "lib/b.txt", "x\n")
        self.f.gate(self.wt, self.prompt)
        self.assertEqual(self.f.verdict("a")["verdict"], "green")
        self.f.commit(self.wt, "lib/b.txt", "y\n")
        self.assertIn("lng recheck --run r1 --unit a", self.collect().stdout)


class ScratchTest(GateCase):
    def test_a_bootstrap_with_creates_runs_in_the_scratch_tree_without_git(self):
        adapter = py_adapter()
        adapter["bootstrap"] = [{"creates": "build/.ok", "cmd": "mkdir -p build && touch build/.ok"}]
        self.f.set_adapter(adapter)
        d = self.start([unit("a", ["src/**", "tests/**"], tests="required")])["a"]
        wt = self.worktree(d)
        self.f.commit(wt, "src/calc.py", CALC.replace("def sign(x):\n    return 1 if x > 0 else 0\n", SIGN_NEG))
        self.f.commit(wt, "tests/test_sign.py", test_module("Sign", "    def test_negative(self):\n"
                                                                    "        self.assertEqual(sign(-2), -1)\n"))
        v, out = self.gate(wt, d)
        self.assertEqual(v["verdict"], "green", (v, out))

    def test_the_suite_at_the_base_runs_once_for_every_unit_cut_from_that_base(self):
        adapter = py_adapter()
        adapter["checks"]["suite"] = {"cmd": "python3 -m unittest discover -s tests -t .", "timeout": 60,
                                      "when": ["src/**", "tests/**"], "suite": True}
        self.f.set_adapter(adapter)
        counter = ("import os\nimport unittest\n\n\nclass Count(unittest.TestCase):\n    def test_count(self):\n"
                   "        with open(os.path.join(os.environ['LNG_HOME'], 'suite.runs'), 'a') as f:\n"
                   "            f.write('x')\n")
        self.f.commit(self.f.integ, "tests/test_count.py", counter)
        runs = lambda: len((self.f.home / "suite.runs").read_text())
        ds = self.start([unit("a", ["src/**", "tests/**"], tests="required"), unit("b", ["lib/**"])])
        wt = self.worktree(ds["a"])
        self.f.commit(wt, "src/calc.py", CALC.replace("def sign(x):\n    return 1 if x > 0 else 0\n", SIGN_NEG))
        self.f.commit(wt, "tests/test_sign.py", test_module("Sign", "    def test_negative(self):\n"
                                                                    "        self.assertEqual(sign(-2), -1)\n"))
        v, out = self.gate(wt, ds["a"])
        self.assertEqual(v["verdict"], "green", (v, out))
        self.assertEqual(runs(), 3)
        wt = self.worktree(ds["b"])
        self.f.commit(wt, "lib/b.txt", "c\n")
        v, out = self.gate(wt, ds["b"])
        self.assertIn(v["verdict"], ("green", "hold"), (v, out))
        self.assertEqual(runs(), 4)

    def test_a_suite_that_needs_git_gets_a_hint(self):
        d = self.start([unit("a", ["src/**", "tests/**"], tests="required")])["a"]
        wt = self.worktree(d)
        self.f.commit(wt, "src/calc.py", CALC.replace("def sign(x):\n    return 1 if x > 0 else 0\n", SIGN_NEG))
        body = ("    def test_negative(self):\n"
                "        import subprocess\n"
                "        subprocess.run(['git', 'rev-parse', 'HEAD'], check=True)\n"
                "        self.assertEqual(sign(-2), -1)\n")
        self.f.commit(wt, "tests/test_sign.py", test_module("Sign", body))
        v, out = self.gate(wt, d)
        self.assertEqual(v["verdict"], "red", v)
        self.assertIn("tests.git", out["reason"])



class HeavyLockTest(unittest.TestCase):
    def test_a_wait_for_the_heavy_lock_names_its_holder(self):
        import contextlib
        import fcntl
        import io
        import sys
        import tempfile
        from fixture import PLUGIN
        sys.path.insert(0, str(PLUGIN / "scripts"))
        from lng import runners
        with tempfile.TemporaryDirectory() as d:
            path = f"{d}/heavy.lock"
            held = open(path, "a+")
            runners.acquire(held, wait=0, holder={"check": "suite", "root": "/repo/one"})
            waiter, err = open(path, "a+"), io.StringIO()
            with contextlib.redirect_stderr(err), self.assertRaises(runners.Busy):
                runners.acquire(waiter, wait=0)
            self.assertIn('"check": "suite"', err.getvalue())
            self.assertIn("/repo/one", err.getvalue())
            held.close()
            runners.acquire(waiter, wait=0)
            fcntl.flock(waiter, fcntl.LOCK_UN)
            waiter.close()

if __name__ == "__main__":
    unittest.main()
