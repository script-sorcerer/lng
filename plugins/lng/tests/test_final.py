"""Final-stage checks (spec 5): a check marked `final` runs once, in `lng final`."""
import json
import sys
import unittest
from pathlib import Path

from fixture import CLI, Case, base_adapter, unit

sys.path.insert(0, str(CLI.parent))
from lng import adapter as adapters  # noqa: E402

COUNT = 'echo run >> "$LNG_HOME/count"'
DEEP = "python3 -c \"import sys; sys.exit(1 if open('src/a.txt').read().strip() == 'deepbad' else 0)\""


def with_final(cmd=COUNT):
    a = base_adapter()
    a["checks"]["deep"] = {"when": ["src/**"], "cmd": cmd, "timeout": 30, "final": True}
    return a


class SelectTest(unittest.TestCase):
    def adapter(self):
        return {"version": 1, "checks": {
            "smoke": {"when": ["src/**"], "cmd": "true"},
            "full": {"when": ["src/**"], "cmd": "true", "covers": ["smoke"], "final": True}}}

    def names(self, **kw):
        return [c["name"] for c in adapters.select_checks(self.adapter(), ["src/a.txt"], **kw)]

    def test_the_gate_keeps_the_suite_a_final_check_covers(self):
        self.assertEqual(self.names(), ["smoke"])

    def test_final_selects_the_final_check_and_drops_what_it_covers(self):
        self.assertEqual(self.names(final=True), ["full"])

    def test_a_final_check_runs_locally(self):
        a = self.adapter()
        self.assertEqual(adapters.validate(a), [])
        a["checks"]["full"] = {"when": ["src/**"], "runner": "manual", "ask": "play it", "final": True}
        self.assertTrue(any("checks.full.final" in e for e in adapters.validate(a)), adapters.validate(a))
        a["checks"]["full"] = {"when": ["src/**"], "cmd": "true", "final": "yes"}
        self.assertTrue(any("checks.full.final: true or false" in e for e in adapters.validate(a)))
        a["remotes"] = {"box": {"host": "box", "dir": "/srv/x"}}
        a["checks"]["full"] = {"when": ["src/**"], "cmd": "true", "runner": "remote:ssh:box", "final": True}
        self.assertTrue(any("checks.full.final" in e and "remote:ssh:box" in e for e in adapters.validate(a)),
                        adapters.validate(a))

    def test_a_gate_check_cannot_cover_a_final_check(self):
        a = self.adapter()
        a["checks"]["smoke"]["covers"] = ["full"]
        del a["checks"]["full"]["covers"]
        self.assertEqual(adapters.validate(a), [
            "checks.smoke.covers: full is final, and a check outside lng final cannot cover it: it would never run"])
        a["checks"]["smoke"]["final"] = True
        self.assertEqual(adapters.validate(a), [], "one final check may cover another")

    def test_a_final_check_in_always_runs_in_final_only(self):
        a = self.adapter()
        a["always"] = ["full"]
        del a["checks"]["full"]["covers"]
        self.assertEqual([c["name"] for c in adapters.select_checks(a, ["docs/x.md"])], [])
        self.assertEqual([c["name"] for c in adapters.select_checks(a, ["docs/x.md"], final=True)], ["full"])
        self.assertEqual(adapters.unguarded(a), ["checks.full: final and always, and no gate check is in always"])
        self.assertEqual(adapters.unguarded(a, ["src/a.py"]), [], "the gate check smoke watches every file there is")
        self.assertEqual(adapters.unguarded(a, ["src/a.py", "docs/x.md"]), [
            "checks.full: final and always, and 1 files have no gate check (for example docs/x.md)"])

    def test_with_the_files_a_narrower_gate_mask_does_not_hide_the_rest(self):
        a = self.adapter()
        a["checks"]["smoke"]["when"] = ["src/a/**"]
        self.assertEqual(adapters.unguarded(a), [], "masks alone cannot tell")
        self.assertEqual(adapters.unguarded(a, ["src/a/x.py", "src/b/y.py", "src/b/z.py", "docs/r.md"]), [
            "checks.full.when: src/** has no gate check for 2 files, only this final one (for example src/b/y.py)"])
        self.assertEqual(adapters.unguarded(a, ["src/a/x.py", "docs/r.md"]), [])

    def test_a_path_with_only_a_final_check_is_reported(self):
        a = self.adapter()
        self.assertEqual(adapters.unguarded(a), [])
        a["checks"]["full"]["when"] = ["src/**", "assets/**"]
        self.assertEqual(adapters.unguarded(a), ["checks.full.when: assets/** has no gate check, only this final one"])
        a["always"] = ["smoke"]
        self.assertEqual(adapters.unguarded(a), [])


class AdapterCheckTest(Case):
    def test_adapter_check_warns_about_a_path_with_only_a_final_check(self):
        a = base_adapter()
        del a["always"]
        a["checks"]["deep"] = {"when": ["lib/**"], "cmd": "true", "final": True}
        self.f.set_adapter(a)
        r = self.f.lng("adapter", "check", str(self.f.adapter_path))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("warning: checks.deep.when: lib/** has no gate check", r.stdout)


class FinalStageTest(Case):
    def runs(self):
        path = self.f.home / "count"
        return len(path.read_text().splitlines()) if path.exists() else 0

    def green(self, uid, text, units, edges=()):
        p = self.f.plan(units, edges)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        d = next(x for x in self.f.dispatch()["dispatch"] if f"/{uid}.json" in x["prompt"])
        base = json.loads(Path(d["prompt"].splitlines()[0].split(": ", 1)[1]).read_text())["base"]
        wt = self.f.worker(base)
        self.f.commit(wt, "src/a.txt", text)
        self.f.gate(wt, d["prompt"])
        self.assertEqual(self.f.verdict(uid)["verdict"], "green", self.f.verdict(uid))
        m = self.f.lng("merge", "--run", "r1", "--unit", uid)
        self.assertEqual(m.returncode, 0, m.stdout + m.stderr)

    def test_a_final_check_runs_only_in_final(self):
        self.f.set_adapter(with_final())
        self.green("a", "good\n", [unit("a", ["src/**"])])
        self.assertEqual(self.runs(), 0, "neither the gate nor the merge runs a final check")
        self.assertNotIn("deep", [c["name"] for c in self.f.verdict("a")["checks"]])
        f = self.f.lng("final", "--run", "r1")
        self.assertEqual(f.returncode, 0, f.stdout + f.stderr)
        self.assertEqual(self.runs(), 1)

    def test_a_red_final_names_the_check_and_a_fix_unit_makes_it_green(self):
        self.f.set_adapter(with_final(DEEP))
        units = [unit("a", ["src/**"])]
        self.green("a", "deepbad\n", units)
        f = self.f.lng("final", "--run", "r1")
        self.assertEqual(f.returncode, 1, f.stdout + f.stderr)
        self.assertIn("final: deep failed", f.stdout)
        self.assertIn("add a unit that fixes it", f.stdout)
        self.assertEqual(self.f.state()["units"]["a"]["status"], "merged")
        self.green("fix", "good\n", units + [unit("fix", ["src/**"])],
                   [{"from": "a", "to": "fix", "carries": "src/a.txt"}])
        f = self.f.lng("final", "--run", "r1")
        self.assertEqual(f.returncode, 0, f.stdout + f.stderr)

    def test_a_failed_bootstrap_in_final_asks_for_no_fix_unit(self):
        a = with_final()
        a["bootstrap"] = {"when": ["src/**"], "cmd": 'test ! -f "$LNG_HOME/broken"'}
        self.f.set_adapter(a)
        self.green("a", "good\n", [unit("a", ["src/**"])])
        (self.f.home / "broken").write_text("")
        f = self.f.lng("final", "--run", "r1")
        self.assertEqual(f.returncode, 1, f.stdout + f.stderr)
        self.assertIn("the worktree could not be prepared", f.stdout)
        self.assertNotIn("add a unit", f.stdout)
        self.assertEqual(self.runs(), 0)

    def test_a_service_that_does_not_start_in_final_asks_for_no_fix_unit(self):
        a = with_final()
        a["services"] = {"svc": {"up": "echo no port; exit 1", "health": "false"}}
        a["checks"]["deep"]["services"] = ["svc"]
        self.f.set_adapter(a)
        self.green("a", "good\n", [unit("a", ["src/**"])])
        f = self.f.lng("final", "--run", "r1")
        self.assertEqual(f.returncode, 1, f.stdout + f.stderr)
        self.assertIn("final: a service of deep did not start, so the check did not run:", f.stdout)
        self.assertIn("service svc: up failed (exit 1)\nno port", f.stdout)
        self.assertIn("That is the environment, not a unit", f.stdout)
        self.assertNotIn("add a unit", f.stdout)
        self.assertEqual(self.runs(), 0)
        self.assertEqual(self.f.state()["units"]["a"]["status"], "merged")


if __name__ == "__main__":
    unittest.main()
