import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from fixture import Case, base_adapter, sh, unit
from lng import adapter, common, services


def spec(tmp, **kw):
    m = Path(tmp) / "marker"
    return {"up": f"echo x >> {tmp}/counter; sleep 0.3; touch {m}", "health": f"test -f {m}",
            "down": f"rm -f {m}", **kw}


class Base(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.tmp = self.t.name
        common.HOME = Path(self.tmp) / "home"
        self.root = Path(self.tmp) / "wt"
        self.root.mkdir()
        self.old_poll = services.POLL
        services.POLL = 0.05

    def tearDown(self):
        services.POLL = self.old_poll
        self.t.cleanup()

    def ctx(self, svc, **kw):
        return {"root": str(self.root), "adapter": {"services": {"s": svc}, **kw}}

    def count(self):
        p = Path(self.tmp) / "counter"
        return len(p.read_text().split()) if p.exists() else 0


class EnsureTest(Base):
    def test_parallel_ensure_starts_once(self):
        svc = spec(self.tmp)
        results = []

        def go():
            results.append(services.ensure(self.ctx(svc), {"services": ["s"]}))

        threads = [threading.Thread(target=go) for _ in range(4)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(results, [None] * 4)
        self.assertEqual(self.count(), 1)

    def test_already_healthy_is_not_started_nor_recorded(self):
        svc = spec(self.tmp)
        (Path(self.tmp) / "marker").touch()
        self.assertIsNone(services.ensure(self.ctx(svc), {"services": ["s"]}))
        self.assertEqual(self.count(), 0)
        self.assertEqual(services.started(), [])

    def test_failing_up_is_a_problem(self):
        svc = {"up": "echo boom; exit 3", "health": "false", "health_timeout": 1}
        problem = services.ensure(self.ctx(svc), {"services": ["s"]})
        self.assertIn("up failed", problem)
        self.assertIn("boom", problem)
        self.assertEqual(services.started(), [])

    def test_health_timeout_is_a_problem(self):
        svc = {"up": "true", "health": "false", "health_timeout": 1, "down": "true"}
        problem = services.ensure(self.ctx(svc), {"services": ["s"]})
        self.assertIn("not healthy", problem)
        self.assertEqual(len(services.started()), 1)

    def test_second_ensure_after_start_does_not_run_up(self):
        svc = spec(self.tmp)
        for _ in range(2):
            self.assertIsNone(services.ensure(self.ctx(svc), {"services": ["s"]}))
        self.assertEqual(self.count(), 1)


class StopTest(Base):
    def run_cli(self, *argv):
        a = services_args(*argv)
        return a.func(a)

    def test_stop_runs_down_only_for_started(self):
        svc = spec(self.tmp)
        services.ensure(self.ctx(svc), {"services": ["s"]})
        marker = Path(self.tmp) / "marker"
        self.assertTrue(marker.exists())
        self.assertEqual(self.run_cli("stop"), 0)
        self.assertFalse(marker.exists())
        self.assertEqual(services.started(), [])

    def test_service_healthy_before_lng_is_never_stopped(self):
        svc = spec(self.tmp)
        marker = Path(self.tmp) / "marker"
        marker.touch()
        services.ensure(self.ctx(svc), {"services": ["s"]})
        self.assertEqual(self.run_cli("stop"), 0)
        self.assertEqual(self.run_cli("stop", "--name", "s"), 0)
        self.assertTrue(marker.exists())

    def test_stop_by_name_leaves_others(self):
        a, b = spec(self.tmp), dict(spec(self.tmp), health="test -f " + self.tmp + "/m2", up="touch " + self.tmp + "/m2",
                                    down="rm -f " + self.tmp + "/m2")
        ctx = {"root": str(self.root), "adapter": {"services": {"a": a, "b": b}}}
        services.ensure(ctx, {"services": ["a", "b"]})
        self.run_cli("stop", "--name", "b")
        self.assertTrue((Path(self.tmp) / "marker").exists())
        self.assertFalse((Path(self.tmp) / "m2").exists())
        self.assertEqual([s["name"] for _, s in services.started()], ["a"])

    def test_failed_down_keeps_state(self):
        svc = spec(self.tmp, down="exit 1")
        services.ensure(self.ctx(svc), {"services": ["s"]})
        self.assertEqual(self.run_cli("stop"), 1)
        self.assertEqual(len(services.started()), 1)

    def test_no_down_command_is_not_stopped(self):
        svc = {k: v for k, v in spec(self.tmp).items() if k != "down"}
        services.ensure(self.ctx(svc), {"services": ["s"]})
        self.assertEqual(self.run_cli("stop"), 1)
        self.assertTrue((Path(self.tmp) / "marker").exists())

    def test_malformed_record_is_skipped(self):
        services.state_dir().mkdir(parents=True)
        (services.state_dir() / "bad.json").write_text("{nope")
        self.assertEqual(self.run_cli("status"), 0)
        self.assertEqual(self.run_cli("stop"), 0)

    def test_status_lists_started(self):
        svc = spec(self.tmp)
        services.ensure(self.ctx(svc), {"services": ["s"]})
        self.assertEqual(self.run_cli("status"), 0)


def services_args(*argv):
    import argparse
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    services.register(sub)
    return p.parse_args(["services", *argv])


class BootstrapTest(Base):
    def entry(self, **kw):
        return {"when": ["lock.json"], "cmd": f"echo x >> {self.tmp}/boots; touch node_modules", "creates": "node_modules", **kw}

    def setup_repo(self):
        sh(self.root, "git", "init", "-q")
        (self.root / "lock.json").write_text("{}")
        sh(self.root, "git", "add", "-A")

    def boots(self):
        p = Path(self.tmp) / "boots"
        return len(p.read_text().split()) if p.exists() else 0

    def test_runs_once_then_skips_when_creates_exists(self):
        self.setup_repo()
        ctx = {"root": str(self.root), "files": [], "adapter": {"bootstrap": self.entry()}}
        self.assertIsNone(services.bootstrap(ctx))
        self.assertIsNone(services.bootstrap(ctx))
        self.assertEqual(self.boots(), 1)

    def test_skips_when_no_tracked_file_matches(self):
        self.setup_repo()
        ctx = {"root": str(self.root), "files": [], "adapter": {"bootstrap": self.entry(when=["other.json"])}}
        self.assertIsNone(services.bootstrap(ctx))
        self.assertEqual(self.boots(), 0)

    def test_failing_bootstrap_is_a_problem(self):
        self.setup_repo()
        ctx = {"root": str(self.root), "files": [], "adapter": {"bootstrap": [self.entry(cmd="echo bad; exit 2")]}}
        self.assertIn("failed (exit 2)", services.bootstrap(ctx))

    def test_cmd_that_does_not_create_is_a_problem(self):
        self.setup_repo()
        ctx = {"root": str(self.root), "files": [], "adapter": {"bootstrap": self.entry(cmd="true")}}
        self.assertIn("did not create", services.bootstrap(ctx))

    def test_without_creates_runs_on_changed_file(self):
        entry = {"when": ["lock.json"], "cmd": f"echo x >> {self.tmp}/boots"}
        for files, n in (([], 0), (["lock.json"], 1)):
            ctx = {"root": str(self.root), "files": files, "adapter": {"bootstrap": entry}}
            self.assertIsNone(services.bootstrap(ctx))
            self.assertEqual(self.boots(), n)

    def test_dict_form(self):
        self.setup_repo()
        ctx = {"root": str(self.root), "files": [], "adapter": {"bootstrap": self.entry()}}
        self.assertIsNone(services.bootstrap(ctx))
        self.assertTrue((self.root / "node_modules").exists())


class ValidateTest(unittest.TestCase):
    def errors(self, svc=None, boot=None):
        a = base_adapter()
        a["services"] = {"s": dict({"up": "x", "health": "y"}, **(svc or {}))}
        if boot is not None:
            a["bootstrap"] = boot
        return "\n".join(adapter.validate(a))

    def test_valid(self):
        self.assertEqual(self.errors({"down": "z", "timeout": 5, "health_timeout": 5, "shared": True},
                                     [{"cmd": "c", "when": ["a"], "creates": "d/e"}]), "")

    def test_invalid(self):
        for svc, text in (({"down": ""}, "services.s.down"), ({"down": 3}, "services.s.down"),
                          ({"timeout": 0}, "services.s.timeout"), ({"health_timeout": "5"}, "services.s.health_timeout"),
                          ({"health_timeout": True}, "services.s.health_timeout"), ({"shared": "yes"}, "services.s.shared")):
            with self.subTest(svc=svc):
                self.assertIn(text, self.errors(svc))
        for boot, text in (([{"cmd": "c", "when": "a"}], "bootstrap[0].when"),
                           ([{"cmd": "c", "creates": "/abs"}], "bootstrap[0].creates"),
                           ([{"cmd": "c", "creates": "../x"}], "bootstrap[0].creates"),
                           ([{"cmd": "c"}], "bootstrap[0]: needs creates or when"),
                           ([{"cmd": "c", "creates": "."}], "bootstrap[0].creates"),
                           ([{"cmd": "c", "creates": 1}], "bootstrap[0].creates")):
            with self.subTest(boot=boot):
                self.assertIn(text, self.errors(boot=boot))


class GateServicesTest(Case):
    def prepare(self, svc):
        a = base_adapter()
        a["services"] = {"svc": svc}
        a["checks"]["src"]["services"] = ["svc"]
        a["bootstrap"] = {"when": [".gitignore"], "cmd": "touch booted", "creates": "booted"}
        self.f.set_adapter(a)
        self.f.plan([unit("a", ["src/**"])])
        d = self.f.dispatch()["dispatch"][0]
        contract = json.loads(Path(d["prompt"].split()[1]).read_text())
        wt = self.f.worker(contract["base"])
        self.f.commit(wt, "src/a.txt", "good\n")
        return wt, d["prompt"]

    def test_failing_service_is_red_and_bootstrap_ran(self):
        wt, prompt = self.prepare({"up": "exit 1", "health": "false"})
        out = json.loads(self.f.gate(wt, prompt).stdout)
        self.assertEqual(out["decision"], "block")
        self.assertIn("check src failed", out["reason"])
        self.assertIn("up failed", out["reason"])
        self.assertTrue((wt / "booted").exists())

    def test_working_service_is_green(self):
        marker = Path(self.t.name) / "m"
        wt, prompt = self.prepare({"up": f"touch {marker}", "health": f"test -f {marker}"})
        self.assertEqual(self.f.gate(wt, prompt).stdout.strip(), "")
        self.assertEqual(self.f.verdict("a")["verdict"], "green")


if __name__ == "__main__":
    unittest.main()
