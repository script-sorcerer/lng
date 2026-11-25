"""Measures with a ratchet (spec 13.8): adapter measures, the built-in counts, `lng final`, setup."""
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from fixture import CLI, Case, base_adapter, sh, unit
from test_practice_gate import LEGACY, OVERLAP, entry

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from lng import adapter as adapters  # noqa: E402
from lng import practice_measures as pm  # noqa: E402

METRIC = "python3 -c \"print('size', open('src/metric.txt').read().strip())\""
PARSE = r"size (?P<value>-?[\d.]+)"


def with_measures(measures, **extra):
    a = base_adapter()
    a["measures"] = measures
    a.update(extra)
    return a


def size(tolerance=0, when="gate", **kw):
    return {"size": {"cmd": METRIC, "parse": PARSE, "better": "lower", "tolerance": tolerance, "when": when, **kw}}


class MeasureCase(Case):
    measures = size()
    extra_adapter = {}
    layer = {}

    def setUp(self):
        self.adapter = with_measures(self.measures, **self.extra_adapter)
        super().setUp()
        folder = self.f.integ / ".claude/lng/practice"
        folder.mkdir(parents=True)
        for name, text in self.layer.items():
            (folder / name).write_text(text)
        for rel, text in {"src/metric.txt": "10\n", "src/legacy.py": LEGACY}.items():
            (self.f.integ / rel).write_text(text)
        sh(self.f.integ, "git", "add", "-A")
        sh(self.f.integ, "git", "commit", "-qm", "metric and legacy code")
        r = self.f.plan([unit("a", ["src/**"])])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.prompt = self.f.dispatch()["dispatch"][0]["prompt"]
        self.contract = json.loads(Path(self.prompt.split()[1]).read_text())
        self.wt = self.f.worker(self.contract["base"])

    def stop(self):
        r = self.f.gate(self.wt, self.prompt)
        self.assertEqual(r.returncode, 0, r.stderr)
        return (json.loads(r.stdout)["reason"] if r.stdout.strip() else None), self.f.verdict("a")


class AdapterMeasureTest(MeasureCase):
    measures = size(tolerance=1)

    def test_a_head_worse_beyond_tolerance_is_red(self):
        self.f.commit(self.wt, "src/metric.txt", "12\n")
        text, v = self.stop()
        self.assertEqual(v["verdict"], "red")
        self.assertIn("REASON measure size: 10 → 12 (better: lower, tolerance 1)", text)
        self.assertEqual({k: v["measures"]["size"][k] for k in ("base", "head", "status")},
                         {"base": 10, "head": 12, "status": "worse"})
        self.assertNotIn("checks", v, "measures run before the adapter's checks")
        self.assertIn("practice", v, "the practice step ran first")

    def test_a_head_within_tolerance_is_green(self):
        self.f.commit(self.wt, "src/metric.txt", "11\n")
        text, v = self.stop()
        self.assertEqual(v["verdict"], "green", text)
        self.assertEqual({k: v["measures"]["size"][k] for k in ("base", "head", "status")},
                         {"base": 10, "head": 11, "status": "pass"})
        self.assertEqual(v["measures"]["suppressions"]["status"], "pass", "the built-ins are always on")

    def test_the_base_value_is_cached_per_base_and_measure(self):
        self.f.commit(self.wt, "src/metric.txt", "9\n")
        _, first = self.stop()
        self.assertEqual(first["measures"]["size"]["base_cache"], "miss")
        cache = list((self.f.home / "practice" / "measures").glob(f"{self.contract['base']}-*.json"))
        self.assertEqual(len(cache), 1)
        self.assertEqual(json.loads(cache[0].read_text())["value"], 10)
        self.f.commit(self.wt, "src/metric.txt", "8\n")
        _, second = self.stop()
        self.assertEqual((second["verdict"], second["measures"]["size"]["base_cache"]), ("green", "hit"))
        self.assertEqual(second["measures"]["size"]["base"], 10)


class PercentToleranceTest(MeasureCase):
    measures = size(tolerance="10%")

    def test_percent_of_the_base(self):
        self.f.commit(self.wt, "src/metric.txt", "11\n")
        text, v = self.stop()
        self.assertEqual(v["verdict"], "green", text)
        self.f.commit(self.wt, "src/metric.txt", "11.5\n")
        text, v = self.stop()
        self.assertEqual(v["verdict"], "red")
        self.assertIn("measure size: 10 → 11.5 (better: lower, tolerance 10%)", text)


class HigherIsBetterTest(MeasureCase):
    measures = {"size": dict(size()["size"], better="higher")}

    def test_a_lower_head_is_red(self):
        self.f.commit(self.wt, "src/metric.txt", "9\n")
        text, v = self.stop()
        self.assertEqual(v["verdict"], "red")
        self.assertIn("measure size: 10 → 9 (better: higher, tolerance 0)", text)


class SkippedTest(MeasureCase):
    measures = {"tool": {"cmd": "no-such-tool-xyz --count", "parse": PARSE, "better": "lower"},
                "silent": {"cmd": "echo nothing to see", "parse": PARSE, "better": "lower"},
                "head-only": {"cmd": "cat src/head.txt", "parse": PARSE, "better": "lower"}}

    def test_missing_tool_and_no_value_are_skipped_never_pass(self):
        self.f.commit(self.wt, "src/head.txt", "no number\n")
        text, v = self.stop()
        self.assertEqual(v["verdict"], "green", text)
        m = v["measures"]
        self.assertEqual(m["tool"]["status"], "skipped")
        self.assertIn("at the base: command not found", m["tool"]["reason"])
        self.assertEqual(m["silent"]["status"], "skipped")
        self.assertIn("no value in the output", m["silent"]["reason"])
        self.assertEqual(m["head-only"]["status"], "skipped")
        self.assertIn("at the base: exit 1", m["head-only"]["reason"])
        self.assertEqual(list((self.f.home / "practice" / "measures").glob("*.json")), [], "skipped is not cached")


class RequiredTest(MeasureCase):
    measures = {"tool": {"cmd": "no-such-tool-xyz --count", "parse": PARSE, "better": "lower"}}
    extra_adapter = {"practice": {"require": ["measures"]}}

    def test_a_skipped_measure_is_red_when_measures_are_required(self):
        self.f.commit(self.wt, "src/metric.txt", "10\n\n")
        text, v = self.stop()
        self.assertEqual(v["verdict"], "red")
        self.assertIn("REASON measure tool could not be measured, and practice.require lists measures: "
                      "at the base: command not found", text)


class HeadValueTest(MeasureCase):
    measures = {"size": {"cmd": "cat src/metric.txt | sed 's/^/size /'", "parse": PARSE, "better": "lower"}}

    def test_no_value_at_the_head_is_skipped(self):
        self.f.commit(self.wt, "src/metric.txt", "gone\n")
        text, v = self.stop()
        self.assertEqual(v["verdict"], "green", text)
        self.assertEqual(v["measures"]["size"]["base"], 10)
        self.assertIn("at the head: no value", v["measures"]["size"]["reason"])


class BuiltinTest(MeasureCase):
    measures = {}
    extra_adapter = {"practice": {"off": OVERLAP}}
    layer = {"todo.md": entry(uid="project.todo", regex=r"\bTODO\b", severity="warn",
                              before="# TODO later\n", after="# done\n", problem="Untracked work."),
             "no-print.md": entry()}

    def test_an_added_warn_finding_is_red_through_the_ratchet(self):
        self.f.commit(self.wt, "src/new.py", "# TODO one\n")
        text, v = self.stop()
        self.assertEqual(v["verdict"], "red")
        self.assertIn("measure warn:project.todo: 0 → 1 (better: lower, tolerance 0)", text)
        self.assertEqual(v["practice"]["new"]["project.todo"], {"severity": "warn", "count": 1})
        self.assertEqual({k: v["measures"]["warn:project.todo"][k] for k in ("base", "head", "status", "builtin")},
                         {"base": 0, "head": 1, "status": "worse", "builtin": True})

    def test_a_suppression_counts_as_one_more(self):
        self.f.commit(self.wt, "src/new.py", "def g():\n    # lng-allow: project.no-print the CLI prints\n"
                                             "    print('x')\n")
        text, v = self.stop()
        self.assertEqual(v["verdict"], "hold", text)
        self.assertEqual({k: v["measures"]["suppressions"][k] for k in ("base", "head", "status")},
                         {"base": 0, "head": 1, "status": "worse"})
        self.assertEqual(v["practice"]["suppressed"], {"project.no-print": 1})


class SwapTest(Case):
    """A warn finding moved to another place keeps the count: the ratchet holds the number, not the lines."""

    def setUp(self):
        self.adapter = base_adapter()
        super().setUp()
        folder = self.f.integ / ".claude/lng/practice"
        folder.mkdir(parents=True)
        (folder / "todo.md").write_text(BuiltinTest.layer["todo.md"])
        (self.f.integ / "src/old.py").write_text("# TODO old\n")
        sh(self.f.integ, "git", "add", "-A")
        sh(self.f.integ, "git", "commit", "-qm", "todo at the base")
        self.assertEqual(self.f.plan([unit("a", ["src/**"])]).returncode, 0)
        self.prompt = self.f.dispatch()["dispatch"][0]["prompt"]
        base = json.loads(Path(self.prompt.split()[1]).read_text())["base"]
        self.wt = self.f.worker(base)

    def test_one_fixed_and_one_new_is_green(self):
        sh(self.wt, "git", "rm", "-q", "src/old.py")
        self.f.commit(self.wt, "src/new.py", "# TODO new\n")
        r = self.f.gate(self.wt, self.prompt)
        v = self.f.verdict("a")
        self.assertEqual(v["verdict"], "green", r.stdout)
        self.assertEqual(v["practice"]["new"]["project.todo"], {"severity": "warn", "count": 1})
        self.assertEqual({k: v["measures"]["warn:project.todo"][k] for k in ("base", "head", "status")},
                         {"base": 1, "head": 1, "status": "pass"})


class FinalTest(MeasureCase):
    measures = {**size(when="final"),
                "lines": {"cmd": "touch src/left-by-the-measure.tmp; wc -l < src/metric.txt | sed 's/^ */size /'", "parse": PARSE, "better": "lower",
                          "when": "final", "tolerance": 5}}

    def merge(self, text):
        self.f.commit(self.wt, "src/metric.txt", text)
        _, v = self.stop()
        self.assertEqual(v["verdict"], "green")
        self.assertNotIn("size", v["measures"], "final measures do not run in the gate")
        r = self.f.lng("merge", "--run", "r1", "--unit", "a")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_a_worse_final_measure_makes_final_red(self):
        self.merge("15\n")
        r = self.f.lng("final", "--run", "r1")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertTrue(r.stdout.startswith("final: red"), r.stdout + r.stderr)
        self.assertIn("measures, run base", r.stdout)
        lines = r.stdout.splitlines()
        row = next(line for line in lines if line.startswith("size "))
        self.assertEqual(row.split(), ["size", "10", "15", "worse"])
        self.assertIn("measure size: 10 → 15 (better: lower, tolerance 0)", r.stdout)
        final = json.loads((self.f.home / "runs/r1/final.json").read_text())
        self.assertEqual(final["verdict"], "red")
        self.assertEqual((final["measures"]["size"]["status"], final["measures"]["lines"]["status"]),
                         ("worse", "pass"))
        self.assertEqual(sh(self.f.integ, "git", "status", "--porcelain"), "")

    def test_a_better_final_measure_keeps_final_green(self):
        self.merge("7\n")
        r = self.f.lng("final", "--run", "r1")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(r.stdout.startswith("final: green"), r.stdout)
        self.assertIn("pass", next(line for line in r.stdout.splitlines() if line.startswith("size ")))


class ValidateTest(unittest.TestCase):
    def errors(self, measures):
        return adapters.validate(with_measures(measures))

    def test_a_good_measure_passes(self):
        self.assertEqual(self.errors(size(tolerance="5%", timeout=60, runner="remote:ssh:box")), [])
        self.assertEqual(self.errors({"m": {"cmd": "x", "parse": PARSE, "better": "higher", "when": "final"}}), [])

    def test_bad_measures_are_refused_with_a_reason(self):
        good = size()["size"]
        cases = {
            "parse": dict(good, parse=r"size (\d+)"),
            "regex": dict(good, parse=r"size (?P<value>"),
            "better": dict(good, better="smaller"),
            "tolerance": dict(good, tolerance="5"),
            "negative": dict(good, tolerance=-1),
            "flag": dict(good, tolerance=True),
            "when": dict(good, when="always"),
            "timeout": dict(good, timeout=0),
            "runner": dict(good, runner="manual"),
            "cmd": dict(good, cmd=" "),
            "key": dict(good, heavy=True),
        }
        expect = {"parse": "measures.size.parse: a regex with a (?P<value>...) group",
                  "regex": "measures.size.parse: not a valid regex", "better": "measures.size.better",
                  "tolerance": "measures.size.tolerance", "negative": "measures.size.tolerance",
                  "flag": "measures.size.tolerance", "when": "measures.size.when", "timeout": "measures.size.timeout",
                  "runner": "measures.size.runner", "cmd": "measures.size.cmd", "key": "measures.size.heavy: unknown key"}
        for key, m in cases.items():
            with self.subTest(key=key):
                errors = self.errors({"size": m})
                self.assertTrue(any(e.startswith(expect[key]) for e in errors), errors)
        self.assertTrue(self.errors({"suppressions": good}))
        self.assertTrue(self.errors({"warn:x": good}))
        self.assertTrue(self.errors([good]))

    def test_practice_require_takes_measures(self):
        self.assertEqual(adapters.validate(with_measures({}, practice={"require": ["measures"]})), [])


class CompareTest(unittest.TestCase):
    def test_allowance_and_direction(self):
        lower = {"better": "lower", "tolerance": "50%"}
        self.assertEqual(pm.compare("m", lower, 2, 3)["status"], "pass")
        self.assertEqual(pm.compare("m", lower, 2, 3.5)["status"], "worse")
        self.assertEqual(pm.compare("m", lower, 0, 0.1)["status"], "worse", "a percent of base 0 is 0")
        higher = {"better": "higher", "tolerance": 1}
        self.assertEqual(pm.compare("m", higher, 5, 4)["status"], "pass")
        self.assertEqual(pm.compare("m", higher, 5, 3.9)["status"], "worse")
        self.assertIn("лучше: больше", pm.compare("m", higher, 5, 1, "ru")["reason"])

    def test_parse_takes_the_first_match(self):
        self.assertEqual(pm.parse_value(PARSE, "x\nsize 3\nsize 4\n"), (3.0, None))
        self.assertEqual(pm.parse_value(PARSE, "nothing")[0], None)
        self.assertIn("not a number", pm.parse_value(r"size (?P<value>\S+)", "size abc")[1])
        self.assertIn("not a number", pm.parse_value(r"size (?P<value>\S+)", "size nan")[1])
        self.assertIsNone(pm.parse_value(r"size (?P<value>\S+)", "size inf")[0])

    def test_the_tool_parse_regexes_read_their_documented_output(self):
        lizard = ("Total nloc   Avg.NLOC  AvgCCN  Avg.token   Fun Cnt  Warning cnt   Fun Rt   nloc Rt\n"
                  "------------------------------------------------------------------------------------------\n"
                  "       123       4.5     1.8       30.2        20            3      0.15    0.20\n")
        self.assertEqual(pm.parse_value(pm.TOOLS["complexity"][1]["parse"], lizard), (3.0, None))
        jscpd = ("│ Total:     │ 2              │ 20          │ 100          │ 1            │ 5 (25.5%)        │"
                 " 40 (40%)          │\n")
        self.assertEqual(pm.parse_value(pm.TOOLS["duplication"][1]["parse"], jscpd), (25.5, None))
        for name, (_, m) in pm.TOOLS.items():
            self.assertEqual(adapters.validate_measures({name: m}), [], name)


FAKE_LIZARD = """#!/bin/sh
cat <<'OUT'
Total nloc   Avg.NLOC  AvgCCN  Avg.token   Fun Cnt  Warning cnt   Fun Rt   nloc Rt
------------------------------------------------------------------------------------------
         3       3.0     1.0       10.0        1            2      0.00    0.00
OUT
"""
FLAKY_LIZARD = """#!/bin/sh
n=0; [ -f "$TMPDIR_FLAKY/n" ] && n=$(cat "$TMPDIR_FLAKY/n"); echo $((n + 1)) > "$TMPDIR_FLAKY/n"
printf 'Total nloc x\\n-----\\n 1 1 1 1 1 %s 0 0\\n' "$n"
"""


class SetupTest(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.tmp = Path(self.t.name)
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        self.root = self.tmp / "repo"
        self.root.mkdir()
        for args in (("init", "-q", "-b", "main"), ("config", "user.email", "t@example.invalid"),
                     ("config", "user.name", "t")):
            sh(self.root, "git", *args)
        (self.root / "pyproject.toml").write_text("[tool.pytest.ini_options]\n")
        (self.root / "app.py").write_text("x = 1\n")
        sh(self.root, "git", "add", "-A")
        sh(self.root, "git", "commit", "-qm", "init")

    def tearDown(self):
        self.t.cleanup()

    def lng(self, *args, path):
        env = {**os.environ, "PATH": path, "LNG_HOME": str(self.tmp / "home"), "TMPDIR_FLAKY": str(self.tmp)}
        return subprocess.run([sys.executable, "-I", str(CLI), *args], capture_output=True, text=True, env=env)

    def fake(self, name, text):
        path = self.bin / name
        path.write_text(text)
        path.chmod(path.stat().st_mode | stat.S_IXUSR)

    def clean_path(self):
        """PATH without any lizard or jscpd of the machine."""
        dirs = [d for d in os.environ.get("PATH", "").split(os.pathsep)
                if d and not (Path(d) / "lizard").exists() and not (Path(d) / "jscpd").exists()]
        return os.pathsep.join(dirs)

    def detect(self, path):
        r = self.lng("setup", "detect", "--root", str(self.root), path=path)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return json.loads(r.stdout)

    def test_lizard_is_proposed_only_when_it_is_on_path(self):
        self.assertNotIn("measures", self.detect(self.clean_path()))
        self.fake("lizard", FAKE_LIZARD)
        adapter = self.detect(os.pathsep.join([str(self.bin), self.clean_path()]))
        self.assertEqual(sorted(adapter["measures"]), ["complexity"], "jscpd is not installed")
        m = adapter["measures"]["complexity"]
        self.assertEqual((m["when"], m["better"]), ("final", "lower"))
        self.assertTrue(m["cmd"].startswith("lizard "))

    def calibrate(self, path):
        adapter = dict(self.detect(path), checks={"ok": {"cmd": "true", "when": ["**"]}}, always=[])
        src = self.tmp / "in.json"
        src.write_text(json.dumps(adapter))
        out = self.tmp / "out.json"
        r = self.lng("setup", "calibrate", "--root", str(self.root), "--adapter", str(src), "--out", str(out),
                     path=path)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r, json.loads(out.read_text())

    def test_calibration_keeps_a_steady_measure(self):
        self.fake("lizard", FAKE_LIZARD)
        r, final = self.calibrate(os.pathsep.join([str(self.bin), self.clean_path()]))
        self.assertIn("complexity", final["measures"])
        self.assertIn("measure complexity: ok (value 2)", r.stdout)

    def test_calibration_excludes_a_flaky_measure(self):
        self.fake("lizard", FLAKY_LIZARD)
        r, final = self.calibrate(os.pathsep.join([str(self.bin), self.clean_path()]))
        self.assertNotIn("measures", final)
        self.assertEqual(final["excluded_measures"]["complexity"]["kind"], "flaky")
        self.assertIn("measure complexity: excluded (flaky)", r.stdout)
        self.assertEqual(sh(self.root, "git", "worktree", "list").count("\n"), 0)


if __name__ == "__main__":
    unittest.main()
