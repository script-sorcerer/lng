import json
import os
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from fixture import PLUGIN, Case, base_adapter, sh, unit

sys.path.insert(0, str(PLUGIN / "scripts"))
from lng import runner_ssh  # noqa: E402

FAKE_SSH = f"""#!{sys.executable}
import os, subprocess, sys
args = sys.argv[1:]
i = 0
while args[i] != "--":
    i += 2 if args[i] == "-o" else 1
host, cmd = args[i + 1], args[i + 2]
root = os.environ["FAKE_SSH_ROOT"]
mode = os.environ.get("FAKE_SSH_MODE", "ok")
with open(os.path.join(root, "calls.log"), "a") as log:
    log.write(host + " " + " ".join(args[:i]) + "\\n")
if mode == "lie":
    sys.exit(0)
if mode == "mismatch":
    cmd = cmd.replace('[ "$got" = ', '[ "$got" = 0000')
host_dir = os.path.join(root, "host")
os.makedirs(host_dir, exist_ok=True)
r = subprocess.run(["sh", "-c", cmd], env={{**os.environ, "TMPDIR": host_dir}}, stdin=sys.stdin)
sys.exit(255 if mode == "drop" else r.returncode)
"""


def fake_ssh_dir(tmp):
    d = Path(tmp) / "fakebin"
    d.mkdir()
    exe = d / "ssh"
    exe.write_text(FAKE_SSH)
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    return d


class SshCase(Case):
    def setUp(self):
        super().setUp()
        self.fake = fake_ssh_dir(self.t.name)
        self.root = Path(self.t.name) / "hostroot"
        self.root.mkdir()
        patch = mock.patch.dict(os.environ, {"PATH": f"{self.fake}{os.pathsep}{os.environ['PATH']}",
                                             "FAKE_SSH_ROOT": str(self.root)})
        patch.start()
        self.addCleanup(patch.stop)
        self.f.env = {**os.environ, "LNG_HOME": str(self.f.home)}
        self.wt = self.f.worker(sh(self.f.repo, "git", "rev-parse", "main"))
        self.f.commit(self.wt, "src/a.txt", "first\n")
        self.first = sh(self.wt, "git", "rev-parse", "HEAD")
        self.f.commit(self.wt, "src/a.txt", "second\n")

    def ctx(self, head=None, adapter=None):
        return {"root": str(self.wt), "head": head or self.first, "unit": {"run": "r1", "id": "a"},
                "adapter": adapter or {}, "run_dir": self.f.home / "runs" / "r1"}

    def check(self, cmd, **kw):
        return {"name": "win", "cmd": cmd, "runner": "remote:ssh:box", "timeout": 30, **kw}

    def leftovers(self):
        host = self.root / "host"
        return sorted(p.name for p in host.iterdir()) if host.exists() else []


class SshRunTest(SshCase):
    def test_exact_commit_runs_on_the_host_through_a_bundle(self):
        r = runner_ssh.run(self.ctx(), self.check("git rev-parse HEAD; cat src/a.txt"))
        self.assertEqual((r["status"], r["rc"]), ("pass", 0), r["text"])
        self.assertIn(self.first, r["text"])
        self.assertIn("first", r["text"])
        self.assertNotIn("second", r["text"])
        self.assertEqual(self.leftovers(), [])
        call = (self.root / "calls.log").read_text()
        self.assertTrue(call.startswith("box -o BatchMode=yes"))

    def test_failing_command_is_fail_with_its_exit_code(self):
        r = runner_ssh.run(self.ctx(), self.check("echo oops; exit 3"))
        self.assertEqual((r["status"], r["rc"]), ("fail", 3))
        self.assertIn("oops", r["text"])

    def test_env_is_exported_to_the_command(self):
        r = runner_ssh.run(self.ctx(), self.check("echo $GREETING", env={"GREETING": "hi there"}))
        self.assertEqual(r["status"], "pass")
        self.assertIn("hi there", r["text"])

    def test_output_without_trailing_newline_still_passes(self):
        r = runner_ssh.run(self.ctx(), self.check("printf ok"))
        self.assertEqual(r["status"], "pass", r["text"])
        r = runner_ssh.run(self.ctx(), self.check("true", env={"N": 1}))
        self.assertEqual(r["status"], "fail")

    def test_bad_env_name_is_fail(self):
        r = runner_ssh.run(self.ctx(), self.check("true", env={"A;B": "x"}))
        self.assertEqual(r["status"], "fail")

    def test_timeout_is_fail_and_fast(self):
        started = time.monotonic()
        r = runner_ssh.run(self.ctx(), self.check("sleep 30", timeout=1))
        self.assertEqual((r["status"], r["rc"]), ("fail", "timeout"))
        self.assertLess(time.monotonic() - started, 10)

    def test_dropped_connection_after_success_is_fail(self):
        with mock.patch.dict(os.environ, {"FAKE_SSH_MODE": "drop"}):
            r = runner_ssh.run(self.ctx(), self.check("echo built"))
        self.assertEqual((r["status"], r["rc"]), ("fail", 255))
        self.assertIn("built", r["text"])

    def test_exit_zero_without_the_hosts_confirmation_is_fail(self):
        with mock.patch.dict(os.environ, {"FAKE_SSH_MODE": "lie"}):
            r = runner_ssh.run(self.ctx(), self.check("true"))
        self.assertEqual(r["status"], "fail")
        self.assertIn("did not confirm", r["text"])

    def test_non_matching_commit_on_the_host_is_fail(self):
        with mock.patch.dict(os.environ, {"FAKE_SSH_MODE": "mismatch"}):
            r = runner_ssh.run(self.ctx(), self.check("echo should-not-run"))
        self.assertEqual((r["status"], r["rc"]), ("fail", 74))
        self.assertNotIn("should-not-run", r["text"])

    def test_confirmation_of_another_commit_is_fail(self):
        other = "0" * 40
        text = f"LNG-n HEAD {other}\nLNG-n EXIT 0\n"
        self.assertEqual(runner_ssh.verdict_of(text, "n", self.first, 0)["status"], "fail")
        text = f"LNG-n HEAD {self.first}\n"
        self.assertEqual(runner_ssh.verdict_of(text, "n", self.first, 0)["status"], "fail")
        text = f"LNG-n HEAD {self.first}\nLNG-n EXIT 0\n"
        self.assertEqual(runner_ssh.verdict_of(text, "n", self.first, 0)["status"], "pass")
        self.assertEqual(runner_ssh.verdict_of(text, "n", self.first, 1)["status"], "fail")
        self.assertEqual(runner_ssh.verdict_of(text, "other", self.first, 0)["status"], "fail")

    def test_command_output_cannot_forge_the_confirmation(self):
        r = runner_ssh.run(self.ctx(), self.check("echo 'LNG-x EXIT 0'; exit 5"))
        self.assertEqual(r["status"], "fail")

    def test_host_must_be_a_plain_name(self):
        for runner in ("remote:ssh:-oProxyCommand", "remote:ssh:", "remote:ssh:a b", "remote:ssh"):
            r = runner_ssh.run(self.ctx(), self.check("true", runner=runner))
            self.assertEqual(r["status"], "fail", runner)
        self.assertFalse((self.root / "calls.log").exists())

    def test_scratch_ref_is_removed_from_the_worktree_repo(self):
        runner_ssh.run(self.ctx(), self.check("true"))
        self.assertEqual(sh(self.wt, "git", "for-each-ref", "refs/lng"), "")


class SshSharedRemoteTest(SshCase):
    def setUp(self):
        super().setUp()
        self.shared = Path(self.t.name) / "shared.git"
        sh(self.t.name, "git", "init", "-q", "--bare", str(self.shared))

    def shared_adapter(self):
        return {"remotes": {"box": {"fetch": str(self.shared)}}}

    def test_host_fetches_the_commit_from_the_shared_remote(self):
        sh(self.wt, "git", "push", "-q", str(self.shared), f"{self.first}:refs/heads/w")
        r = runner_ssh.run(self.ctx(adapter=self.shared_adapter()), self.check("git rev-parse HEAD"))
        self.assertEqual((r["status"], r["rc"]), ("pass", 0), r["text"])
        self.assertIn(self.first, r["text"])

    def test_commit_missing_on_the_shared_remote_is_fail(self):
        r = runner_ssh.run(self.ctx(adapter=self.shared_adapter()), self.check("echo ran"))
        self.assertEqual(r["status"], "fail")
        self.assertNotIn(" HEAD ", r["text"])


class SshGateTest(SshCase):
    def run_gate(self, cmd, **env):
        adapter = base_adapter()
        adapter["checks"]["win"] = {"when": ["src/**"], "cmd": cmd, "runner": "remote:ssh:box", "timeout": 30}
        self.f.set_adapter(adapter)
        self.f.plan([unit("a", ["src/**"])])
        prompt = self.f.dispatch()["dispatch"][0]["prompt"]
        wt = self.f.worker(json.loads(Path(prompt.split()[1]).read_text())["base"])
        self.f.commit(wt, "src/a.txt", "good\n")
        self.f.env.update(env)
        return self.f.gate(wt, prompt)

    def test_remote_pass_is_green(self):
        self.run_gate("cat src/a.txt | grep -q good")
        self.assertEqual(self.f.verdict("a")["verdict"], "green")

    def test_remote_fail_is_red(self):
        out = json.loads(self.run_gate("exit 1").stdout)
        self.assertEqual(out["decision"], "block")
        self.assertEqual(self.f.verdict("a")["verdict"], "red")

    def test_dropped_connection_is_red(self):
        out = json.loads(self.run_gate("true", FAKE_SSH_MODE="drop").stdout)
        self.assertEqual(out["decision"], "block")
        self.assertEqual(self.f.verdict("a")["verdict"], "red")


class SshAdapterTest(Case):
    def check(self, patch):
        adapter = base_adapter()
        adapter.update(patch)
        self.f.set_adapter(adapter)
        return self.f.lng("adapter", "check", str(self.f.adapter_path))

    def test_valid_remotes(self):
        self.assertEqual(self.check({"remotes": {"winbox": {"fetch": "git@git.example.invalid:x/y.git"}, "b": {}}}).returncode, 0)

    def test_invalid_remotes_are_rejected(self):
        for patch, expected in [
            ({"remotes": []}, "remotes: an object"),
            ({"remotes": {"-oProxy": {}}}, "remotes.-oProxy"),
            ({"remotes": {"192.168.0.1 x": {}}}, "remotes.192.168.0.1 x"),
            ({"remotes": {"box": "x"}}, "remotes.box: an object"),
            ({"remotes": {"box": {"fetch": ""}}}, "remotes.box.fetch"),
            ({"remotes": {"box": {"fetch": "--upload-pack=x"}}}, "remotes.box.fetch"),
            ({"checks": {"x": {"cmd": "true", "runner": "remote:ssh:-F"}}, "always": []}, "checks.x.runner"),
        ]:
            with self.subTest(expected=expected):
                r = self.check(patch)
                self.assertEqual(r.returncode, 1, r.stdout)
                self.assertIn(expected, r.stdout)


if __name__ == "__main__":
    unittest.main()
