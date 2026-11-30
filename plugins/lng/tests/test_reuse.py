import json
import sys
import unittest
from pathlib import Path

from fixture import CLI, Case, base_adapter, unit

sys.path.insert(0, str(CLI.parent))
from lng import adapter as adapters  # noqa: E402

COUNT = 'echo run >> "$LNG_HOME/count"'


def counted(pure):
    a = base_adapter()
    a["checks"]["count"] = {"when": ["src/**"], "cmd": COUNT, "timeout": 30, **({"pure": True} if pure else {})}
    return a


class CoversTest(unittest.TestCase):
    def adapter(self):
        return {"version": 1, "checks": {
            "smoke": {"when": ["src/**"], "cmd": "true"},
            "full": {"when": ["src/ui/**"], "cmd": "true", "covers": ["smoke"]}}}

    def test_a_covering_check_replaces_the_covered_one(self):
        names = lambda files: [c["name"] for c in adapters.select_checks(self.adapter(), files)]
        self.assertEqual(names(["src/ui/a.txt"]), ["full"])
        self.assertEqual(names(["src/a.txt"]), ["smoke"])

    def test_light_checks_run_before_heavy_ones(self):
        a = {"version": 1, "checks": {"suite": {"when": ["src/**"], "cmd": "true", "heavy": True},
                                      "fmt": {"when": ["src/**"], "cmd": "true"},
                                      "lint": {"when": ["src/**"], "cmd": "true"}}}
        self.assertEqual([c["name"] for c in adapters.select_checks(a, ["src/a.txt"])], ["fmt", "lint", "suite"])

    def test_covers_names_another_check(self):
        a = self.adapter()
        self.assertEqual(adapters.validate(a), [])
        a["checks"]["full"]["covers"] = ["full"]
        self.assertTrue(any("covers" in e for e in adapters.validate(a)))
        a["checks"]["full"]["covers"] = ["missing"]
        self.assertTrue(any("covers" in e for e in adapters.validate(a)))


class OverlapTest(unittest.TestCase):
    def test_masks_that_cannot_share_a_path_do_not_overlap(self):
        from lng.common import overlap
        for p, q in (("*.uproject", "Server/src/**"), ("Source/*.Target.cs", "Source/game/Private/**"),
                     ("**/*.md", "src/**/*.rs"), ("src/*.ts", "src/a/*.ts"), ("a/*.Build.cs", "a/*.Target.cs")):
            self.assertFalse(overlap(p, q), (p, q))
            self.assertFalse(overlap(q, p), (q, p))

    def test_masks_that_can_share_a_path_overlap(self):
        from lng.common import overlap
        for p, q in (("src/**", "src/ipc/**"), ("**/*.txt", "src/**"), ("Server/**/migrations/**", "Server/src/**"),
                     ("src/*.ts", "src/a*.ts"), ("*.lock", "Cargo.*"), ("Content/**/*.uasset", "Content/UI/**"),
                     ("src/*", "src/**/a.ts"), ("a/**", "a/*")):
            self.assertTrue(overlap(p, q), (p, q))
            self.assertTrue(overlap(q, p), (q, p))


class PureReuseTest(Case):
    def runs(self):
        path = self.f.home / "count"
        return len(path.read_text().splitlines()) if path.exists() else 0

    def green_unit(self, adapter):
        self.f.set_adapter(adapter)
        self.assertEqual(self.f.plan([unit("a", ["src/**"])]).returncode, 0)
        d = self.f.dispatch()["dispatch"][0]
        base = json.loads(Path(d["prompt"].splitlines()[0].split(": ", 1)[1]).read_text())["base"]
        wt = self.f.worker(base)
        self.f.commit(wt, "src/a.txt", "good\n")
        self.f.gate(wt, d["prompt"])
        self.assertEqual(self.f.verdict("a")["verdict"], "green", self.f.verdict("a"))
        return wt

    def test_a_pure_check_is_not_run_again_on_the_same_tree(self):
        self.green_unit(counted(pure=True))
        self.assertEqual(self.runs(), 1)
        m = self.f.lng("merge", "--run", "r1", "--unit", "a")
        self.assertEqual(m.returncode, 0, m.stdout + m.stderr)
        self.assertEqual(self.runs(), 1)
        f = self.f.lng("final", "--run", "r1")
        self.assertEqual(f.returncode, 0, f.stdout + f.stderr)
        self.assertEqual(self.runs(), 1)

    def test_a_check_without_pure_runs_at_every_step(self):
        self.green_unit(counted(pure=False))
        self.f.lng("merge", "--run", "r1", "--unit", "a")
        self.f.lng("final", "--run", "r1")
        self.assertEqual(self.runs(), 3)

    def test_a_pure_check_with_inputs_ignores_other_files(self):
        a = counted(pure=True)
        a["checks"]["count"]["inputs"] = ["src/**"]
        self.green_unit(a)
        self.f.commit(self.f.integ, "lib/b.txt", "moved\n")
        m = self.f.lng("merge", "--run", "r1", "--unit", "a")
        self.assertEqual(m.returncode, 0, m.stdout + m.stderr)
        self.assertEqual(self.f.lng("final", "--run", "r1").returncode, 0)
        self.assertEqual(self.runs(), 1)

    def test_a_pure_check_with_inputs_runs_again_when_they_change(self):
        a = counted(pure=True)
        a["checks"]["count"]["inputs"] = ["src/**", "lib/**"]
        self.green_unit(a)
        self.f.commit(self.f.integ, "lib/b.txt", "moved\n")
        self.f.lng("merge", "--run", "r1", "--unit", "a")
        self.assertEqual(self.runs(), 2)

    def test_a_pure_check_runs_again_when_the_merged_tree_differs(self):
        self.green_unit(counted(pure=True))
        self.f.commit(self.f.integ, "lib/b.txt", "moved\n")
        m = self.f.lng("merge", "--run", "r1", "--unit", "a")
        self.assertEqual(m.returncode, 0, m.stdout + m.stderr)
        self.assertEqual(self.runs(), 2)


class DeferTest(Case):
    def test_a_deferred_check_runs_in_recheck_not_in_the_hook(self):
        a = base_adapter()
        a["checks"]["long"] = {"when": ["src/**"], "cmd": COUNT, "timeout": 30, "defer": True}
        self.f.set_adapter(a)
        self.assertEqual(self.f.plan([unit("a", ["src/**"])]).returncode, 0)
        d = self.f.dispatch()["dispatch"][0]
        base = json.loads(Path(d["prompt"].splitlines()[0].split(": ", 1)[1]).read_text())["base"]
        wt = self.f.worker(base)
        self.f.commit(wt, "src/a.txt", "good\n")
        self.f.gate(wt, d["prompt"])
        v = self.f.verdict("a")
        self.assertEqual((v["verdict"], v["deferred"]), ("deferred", ["long"]), v)
        self.assertFalse((self.f.home / "count").exists())
        self.assertIn("lng recheck", self.f.lng("collect", "--run", "r1", "--unit", "a").stdout)
        self.assertNotEqual(self.f.lng("merge", "--run", "r1", "--unit", "a").returncode, 0)
        r = self.f.lng("recheck", "--run", "r1", "--unit", "a")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.f.verdict("a")["verdict"], "green", self.f.verdict("a"))
        self.assertTrue((self.f.home / "count").exists())

    def test_a_quick_red_does_not_wait_for_the_deferred_check(self):
        a = base_adapter()
        a["checks"]["long"] = {"when": ["src/**"], "cmd": COUNT, "timeout": 30, "defer": True}
        self.f.set_adapter(a)
        self.assertEqual(self.f.plan([unit("a", ["src/**"])]).returncode, 0)
        d = self.f.dispatch()["dispatch"][0]
        base = json.loads(Path(d["prompt"].splitlines()[0].split(": ", 1)[1]).read_text())["base"]
        wt = self.f.worker(base)
        self.f.commit(wt, "src/a.txt", "bad\n")
        self.f.gate(wt, d["prompt"])
        self.assertEqual(self.f.verdict("a")["verdict"], "red")
        self.assertFalse((self.f.home / "count").exists())


if __name__ == "__main__":
    unittest.main()
