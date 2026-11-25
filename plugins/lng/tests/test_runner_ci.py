import json
import shlex
import sys
import time
import unittest
from pathlib import Path

from fixture import PLUGIN, Case, base_adapter, sh, unit

sys.path.insert(0, str(PLUGIN / "scripts"))
from lng import runner_ci  # noqa: E402

FAKE_CI = """import subprocess, sys
from pathlib import Path
bare, ref, sha, state = sys.argv[1:5]
got = subprocess.run(["git", "--git-dir", bare, "rev-parse", "-q", "--verify", ref], capture_output=True, text=True)
if got.stdout.strip() != sha:
    print("missing")
    sys.exit(0)
counter = Path(state) / "count"
n = int(counter.read_text()) + 1 if counter.exists() else 1
counter.write_text(str(n))
result = Path(state) / "result"
print("running" if n < 2 else (result.read_text().strip() if result.exists() else "success") + " " + sha)
"""


class CiCase(Case):
    def setUp(self):
        super().setUp()
        tmp = Path(self.t.name)
        self.bare = tmp / "ci.git"
        sh(tmp, "git", "init", "-q", "--bare", str(self.bare))
        self.state = tmp / "cistate"
        self.state.mkdir()
        script = tmp / "fakeci.py"
        script.write_text(FAKE_CI)
        self.status = f"{shlex.quote(sys.executable)} {shlex.quote(str(script))} {shlex.quote(str(self.bare))} {{ref}} {{sha}} {shlex.quote(str(self.state))}"
        self.conf = {"allow_push": True, "remote": "ci", "status": self.status, "log": "echo log of {job} at {sha}", "poll": 0.05}
        self.wt = self.f.worker(sh(self.f.repo, "git", "rev-parse", "main"))
        sh(self.wt, "git", "remote", "add", "ci", str(self.bare))
        self.f.commit(self.wt, "src/a.txt", "good\n")
        self.head = sh(self.wt, "git", "rev-parse", "HEAD")
        self.rd = self.f.home / "runs" / "r1"

    def ctx(self, **conf):
        return {"root": str(self.wt), "head": self.head, "unit": {"run": "r1", "id": "a"},
                "adapter": {"ci": {"gitea": {**self.conf, **conf}}}, "run_dir": self.rd}

    def check(self, **kw):
        return {"name": "pipe", "cmd": "build", "runner": "remote:ci:gitea", "timeout": 20, **kw}

    def allow(self):
        self.rd.mkdir(parents=True, exist_ok=True)
        runner_ci.save(runner_ci.allow_path(self.rd), {"quote": "yes, push", "at": "now"})

    def pushed(self):
        r = sh(self.bare, "git", "for-each-ref", "--format=%(refname) %(objectname)")
        return r


class CiRunTest(CiCase):
    def test_first_push_of_a_run_waits_for_the_person(self):
        r = runner_ci.run(self.ctx(), self.check())
        self.assertEqual(r["status"], "pending")
        self.assertIn("lng ci-allow --run r1", r["note"])
        self.assertIn("waiting for the person's yes", r["note"])
        self.assertEqual(self.pushed(), "")

    def test_allowed_run_pushes_the_exact_commit_and_pipeline_pass_is_pass(self):
        self.allow()
        self.f.commit(self.wt, "src/a.txt", "later\n")
        r = runner_ci.run(self.ctx(), self.check())
        self.assertEqual((r["status"], r["rc"]), ("pass", 0), r["text"])
        self.assertEqual(self.pushed(), f"refs/lng/ci/r1/a {self.head}")
        self.assertIn("log of build", r["text"])

    def test_pipeline_failure_is_red_with_the_log(self):
        self.allow()
        (self.state / "result").write_text("failed")
        r = runner_ci.run(self.ctx(), self.check())
        self.assertEqual((r["status"], r["rc"]), ("fail", "failed"))
        self.assertIn("log of build", r["text"])

    def test_unknown_or_empty_pipeline_state_is_red(self):
        self.allow()
        for word in ("cancelled", "???"):
            (self.state / "result").write_text(word)
            (self.state / "count").unlink(missing_ok=True)
            self.assertEqual(runner_ci.run(self.ctx(), self.check())["status"], "fail", word)
        r = runner_ci.run(self.ctx(status="true"), self.check())
        self.assertEqual(r["status"], "fail")

    def test_success_without_the_checked_sha_is_red(self):
        self.allow()
        r = runner_ci.run(self.ctx(status="echo success"), self.check())
        self.assertEqual((r["status"], r["rc"]), ("fail", "sha"))

    def test_timeout_is_red(self):
        self.allow()
        started = time.monotonic()
        r = runner_ci.run(self.ctx(status="echo running"), self.check(timeout=1))
        self.assertEqual((r["status"], r["rc"]), ("fail", "timeout"))
        self.assertLess(time.monotonic() - started, 10)

    def test_failing_status_command_is_red(self):
        self.allow()
        r = runner_ci.run(self.ctx(status="echo boom >&2; exit 4"), self.check())
        self.assertEqual((r["status"], r["rc"]), ("fail", "status"))
        self.assertIn("boom", r["text"])

    def test_push_must_be_allowed_by_the_adapter(self):
        self.allow()
        for conf in ({"allow_push": False}, {"allow_push": "yes"}):
            r = runner_ci.run(self.ctx(**conf), self.check())
            self.assertEqual((r["status"], r["rc"]), ("fail", "config"))
        ctx = self.ctx()
        ctx["adapter"] = {}
        self.assertEqual(runner_ci.run(ctx, self.check())["status"], "fail")
        self.assertEqual(self.pushed(), "")

    def test_unknown_remote_and_rejected_push_are_red(self):
        self.allow()
        self.assertEqual(runner_ci.run(self.ctx(remote="nope"), self.check())["status"], "fail")
        sh(self.wt, "git", "remote", "set-url", "ci", str(self.bare) + "-gone")
        r = runner_ci.run(self.ctx(), self.check())
        self.assertEqual((r["status"], r["rc"]), ("fail", "push"))

    def test_job_is_shell_quoted_in_templates(self):
        self.allow()
        r = runner_ci.run(self.ctx(), self.check(cmd="a b; touch " + str(Path(self.t.name) / "pwned")))
        self.assertFalse((Path(self.t.name) / "pwned").exists())
        self.assertEqual(r["status"], "pass")

    def test_unknown_placeholder_is_red(self):
        self.allow()
        self.assertEqual(runner_ci.run(self.ctx(status="echo {nope}"), self.check())["status"], "fail")
        self.assertEqual(runner_ci.run(self.ctx(log="echo {"), self.check())["status"], "fail")
        self.assertEqual(self.pushed(), "")


class CiGateTest(CiCase):
    def setUp(self):
        super().setUp()
        adapter = base_adapter()
        adapter["ci"] = {"gitea": self.conf}
        adapter["checks"]["pipe"] = {"when": ["src/**"], "cmd": "build", "runner": "remote:ci:gitea", "timeout": 20}
        self.f.set_adapter(adapter)
        self.f.plan([unit("a", ["src/**"])])
        self.prompt = self.f.dispatch()["dispatch"][0]["prompt"]
        base = json.loads(Path(self.prompt.split()[1]).read_text())["base"]
        self.wt = self.f.worker(base)
        self.f.commit(self.wt, "src/a.txt", "good\n")
        self.head = sh(self.wt, "git", "rev-parse", "HEAD")

    def test_gate_waits_for_the_person_then_ci_allow_resumes_to_green(self):
        r = self.f.gate(self.wt, self.prompt)
        self.assertEqual(r.stdout.strip(), "")
        v = self.f.verdict("a")
        self.assertEqual(v["verdict"], "manual-pending")
        self.assertIn("lng ci-allow", [c for c in v["checks"] if c["name"] == "pipe"][0]["note"])
        self.assertEqual(self.pushed(), "")
        self.assertEqual(self.f.lng("merge", "--run", "r1", "--unit", "a").returncode, 1)
        r = self.f.lng("ci-allow", "--run", "r1", "--quote", "yes, push it")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("a: green", r.stdout)
        self.assertEqual(self.pushed(), f"refs/lng/ci/r1/a {self.head}")
        self.assertEqual(self.f.lng("merge", "--run", "r1", "--unit", "a").returncode, 0)

    def test_ci_failure_after_allow_is_red(self):
        (self.state / "result").write_text("failed")
        self.f.gate(self.wt, self.prompt)
        r = self.f.lng("ci-allow", "--run", "r1", "--quote", "go")
        self.assertIn("a: red", r.stdout)
        self.assertEqual(self.f.verdict("a")["verdict"], "red")

    def test_second_gate_in_an_allowed_run_does_not_ask_again(self):
        self.f.gate(self.wt, self.prompt)
        self.f.lng("ci-allow", "--run", "r1", "--quote", "go")
        self.f.commit(self.wt, "src/a.txt", "better\n")
        (self.state / "count").unlink()
        self.f.gate(self.wt, self.prompt)
        self.assertEqual(self.f.verdict("a")["verdict"], "green")

    def test_ci_allow_needs_words_and_a_run(self):
        self.assertNotEqual(self.f.lng("ci-allow", "--run", "r1", "--quote", "  ").returncode, 0)
        self.assertNotEqual(self.f.lng("ci-allow", "--run", "nope", "--quote", "yes").returncode, 0)
        self.assertFalse(runner_ci.allow_path(self.rd).exists())


class CiAdapterTest(Case):
    def check(self, ci):
        adapter = base_adapter()
        adapter["ci"] = ci
        self.f.set_adapter(adapter)
        return self.f.lng("adapter", "check", str(self.f.adapter_path))

    def test_valid_ci_section(self):
        ci = {"gitea": {"allow_push": True, "remote": "ci", "status": "gt run {sha} {ref}", "log": "gt log {job}", "poll": 5}}
        self.assertEqual(self.check(ci).returncode, 0)

    def test_invalid_ci_sections_are_rejected(self):
        good = {"allow_push": False, "remote": "ci", "status": "x {sha}"}
        for ci, expected in [
            ([], "ci: an object"),
            ({"g": "x"}, "ci.g: an object"),
            ({"g": {**good, "allow_push": "yes"}}, "ci.g.allow_push"),
            ({"g": {k: v for k, v in good.items() if k != "allow_push"}}, "ci.g.allow_push"),
            ({"g": {**good, "remote": "--force"}}, "ci.g.remote"),
            ({"g": {**good, "remote": 3}}, "ci.g.remote"),
            ({"g": {k: v for k, v in good.items() if k != "status"}}, "ci.g.status"),
            ({"g": {**good, "status": "x {token}"}}, "unknown placeholder token"),
            ({"g": {**good, "status": "x {sha"}}, "unbalanced"),
            ({"g": {**good, "log": ""}}, "ci.g.log"),
            ({"g": {**good, "poll": 0}}, "ci.g.poll"),
            ({"g": {**good, "poll": True}}, "ci.g.poll"),
        ]:
            with self.subTest(expected=expected):
                r = self.check(ci)
                self.assertEqual(r.returncode, 1, r.stdout)
                self.assertIn(expected, r.stdout)


if __name__ == "__main__":
    unittest.main()
