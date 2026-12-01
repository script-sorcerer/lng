"""The practice step of the gate (spec 13.5, 13.6): the head against the unit's base, by finding key."""
import json
import os
import stat
import sys
import unittest
from pathlib import Path

from fixture import Case, base_adapter, sh, unit

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from lng import practice_engines  # noqa: E402

# Long enough that git still sees a rename after a few lines change (rename detection needs 50% similarity).
LEGACY = "def old():\n    print('old')\n" + "".join(f"X{i} = {i}\n" for i in range(20))


def entry(uid="project.no-print", regex=r"\bprint\(", severity="error", engine="pattern", rule=None,
          before="def f():\n    print('debug')\n", after="def f():\n    return 1\n", problem="Prints leak into output."):
    fields = {"id": uid, "title": uid, "languages": ["python"], "paths": ["src/**"], "severity": severity,
              "engine": engine, "rule": rule or {"regex": regex}, "origin": "review note 1", "occurrences": 2}
    return ("---\n" + json.dumps(fields, indent=2) + "\n---\n\n"
            f"## Problem\n\n{problem}\n\n"
            f"## Before\n\n```py file=src/x.py\n{before}```\n\n"
            f"## After\n\n```py file=src/x.py\n{after}```\n\n"
            "## Checklist\n\n- Checked?\n")


def own(counts):
    """The project entries' part of a verdict count: the base catalog's entries also see the fixture's code."""
    return {k: v for k, v in counts.items() if not k.startswith("lng.") or k == "lng.suppression-without-reason"}


# The base entries that also see the fixtures' prints and TODOs: off, so a test sees only its project entries.
OVERLAP = [{"id": "lng.debug-output", "reason": "the fixtures print"},
           {"id": "lng.todo-without-ticket", "reason": "the fixtures leave TODOs"}]


class PracticeGateCase(Case):
    adapter = dict(base_adapter(), practice={"off": OVERLAP})
    layer = {"no-print.md": entry(),
             "todo.md": entry(uid="project.todo", regex=r"\bTODO\b", severity="warn",
                              before="# TODO later\n", after="# done\n", problem="Untracked work.")}
    extra = {}

    def setUp(self):
        super().setUp()
        folder = self.f.integ / ".claude/lng/practice"
        folder.mkdir(parents=True)
        for name, text in self.layer.items():
            (folder / name).write_text(text)
        for rel, text in {"src/legacy.py": LEGACY, **self.extra}.items():
            (self.f.integ / rel).write_text(text)
        sh(self.f.integ, "git", "add", "-A")
        sh(self.f.integ, "git", "commit", "-qm", "practice layer and legacy code")
        r = self.f.plan([unit("a", ["src/**"])])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.prompt = self.f.dispatch()["dispatch"][0]["prompt"]
        self.contract = json.loads(Path(self.prompt.split()[1]).read_text())
        self.wt = self.f.worker(self.contract["base"])

    def stop(self):
        r = self.f.gate(self.wt, self.prompt)
        self.assertEqual(r.returncode, 0, r.stderr)
        return (json.loads(r.stdout)["reason"] if r.stdout.strip() else None), self.f.verdict("a")

    def assertGreen(self):
        text, v = self.stop()
        self.assertEqual(v["verdict"], "green", text)
        self.assertEqual(v["practice"]["new"].get("project.no-print"), None)
        return v


class NewAgainstBaseTest(PracticeGateCase):
    def test_a_new_violation_is_red_with_the_entry_problem_and_after(self):
        self.f.commit(self.wt, "src/new.py", "def g():\n    print('x')\n    print('y')\n")
        text, v = self.stop()
        self.assertEqual(v["verdict"], "red")
        self.assertIn("REASON practice: project.no-print at src/new.py:2: print('x') (+1 more)", text)
        self.assertIn("src/new.py:3: print('y')", text)
        self.assertIn("Prints leak into output.", text)
        self.assertIn("After:\n```py file=src/x.py\ndef f():\n    return 1\n```", text)
        self.assertEqual(own(v["practice"]["new"]), {"project.no-print": {"severity": "error", "count": 2}})
        self.assertEqual(own(v["practice"]["base"]), {"project.no-print": 1})
        self.assertNotIn("checks", v, "the practice step runs before the adapter's checks")

    def test_a_violation_already_at_the_base_is_not_red(self):
        self.f.commit(self.wt, "src/a.txt", "good\n")
        v = self.assertGreen()
        self.assertEqual(own(v["practice"]["base"]), {"project.no-print": 1})
        self.assertEqual(own(v["practice"]["new"]), {})

    def test_moved_code_is_not_new(self):
        self.f.commit(self.wt, "src/legacy.py", "import os\n\n\n" + LEGACY.replace("    print", "        print"))
        self.assertGreen()
        sh(self.wt, "git", "mv", "src/legacy.py", "src/renamed.py")
        sh(self.wt, "git", "commit", "-qm", "rename")
        v = self.assertGreen()
        self.assertEqual(own(v["practice"]["base"]), {"project.no-print": 1})

    def test_a_second_identical_line_in_the_same_file_is_new(self):
        self.f.commit(self.wt, "src/legacy.py", LEGACY + "def older():\n    print('old')\n")
        text, v = self.stop()
        self.assertEqual(v["verdict"], "red")
        self.assertIn("project.no-print at src/legacy.py:24: print('old')", text)
        self.assertEqual(v["practice"]["new"]["project.no-print"]["count"], 1)

    def test_fixed_base_findings_are_counted(self):
        self.f.commit(self.wt, "src/legacy.py", "def old():\n    return 0\n")
        v = self.assertGreen()
        self.assertEqual(own(v["practice"]["fixed"]), {"project.no-print": 1})
        self.assertEqual(own(v["practice"]["base"]), {})


class ExportIgnoreTest(PracticeGateCase):
    extra = {".gitattributes": "src/legacy.py export-ignore\n"}

    def test_the_base_is_a_checkout_so_export_ignore_paths_keep_their_baseline(self):
        self.f.commit(self.wt, "src/a.txt", "good\n")
        v = self.assertGreen()
        self.assertEqual(own(v["practice"]["base"]), {"project.no-print": 1})


class TestAuthorTest(PracticeGateCase):
    def test_a_test_author_stop_runs_the_same_step(self):
        self.f.commit(self.wt, "src/new.py", "print('x')\n")
        r = self.f.gate(self.wt, self.prompt, agent_type="lng:test-author")
        self.assertIn("REASON practice: project.no-print at src/new.py:1", json.loads(r.stdout)["reason"])
        self.assertEqual(self.f.verdict("a")["practice"]["new"]["project.no-print"]["count"], 1)


class SuppressionTest(PracticeGateCase):
    def test_a_suppression_with_a_reason_passes_the_practice_step(self):
        self.f.commit(self.wt, "src/new.py", "def g():\n    # lng-allow: project.no-print the CLI prints\n"
                                             "    print('x')\n")
        text, v = self.stop()
        self.assertNotIn("project.no-print", v["practice"]["new"])
        self.assertEqual(own(v["practice"]["suppressed"]), {"project.no-print": 1})
        # the step passes; a new reasoned suppression goes to the person: the verdict is hold, not red
        self.assertEqual(v["verdict"], "hold", text)
        self.assertIn("measure suppressions", v["reason"])
        self.assertEqual((v["measures"]["suppressions"]["base"], v["measures"]["suppressions"]["head"],
                          v["measures"]["suppressions"]["status"]), (0, 1, "worse"))

    def test_a_suppression_without_a_reason_is_red(self):
        self.f.commit(self.wt, "src/new.py", "def g():\n    print('x')  # lng-allow: project.no-print\n")
        text, v = self.stop()
        self.assertEqual(v["verdict"], "red")
        self.assertIn("lng.suppression-without-reason src/new.py:2:", text)
        self.assertIn("lng-allow: project.no-print has no reason", text)
        self.assertIn("project.no-print src/new.py:2:", text)
        self.assertIn("`lng-allow: <id> <reason>`", text)
        self.assertEqual(v["practice"]["new"]["lng.suppression-without-reason"], {"severity": "error", "count": 1})


class SeverityAndCatalogTest(PracticeGateCase):
    def test_warn_entries_are_never_red_in_the_practice_step(self):
        self.f.commit(self.wt, "src/new.py", "# TODO one\n# TODO two\n")
        text, v = self.stop()
        self.assertEqual(v["practice"]["new"]["project.todo"], {"severity": "warn", "count": 2})
        # the ratchet of the built-in measures (ticket 20) decides, not the practice step
        self.assertEqual(v["verdict"], "red", text)
        self.assertEqual((v["measures"]["warn:project.todo"]["base"], v["measures"]["warn:project.todo"]["head"],
                          v["measures"]["warn:project.todo"]["status"]), (0, 2, "worse"))

    def test_an_entry_that_fails_verify_is_not_scanned_and_is_reported(self):
        copy = self.f.home / "runs" / "r1" / "practice" / "project" / "no-print.md"
        copy.chmod(stat.S_IWUSR | stat.S_IRUSR)
        copy.write_text(entry(after="def f():\n    print('still')\n"))
        self.f.commit(self.wt, "src/new.py", "print('x')\n")
        v = self.assertGreen()
        self.assertEqual([x["id"] for x in v["practice"]["unverified"]], ["project.no-print"])
        self.assertIn("After: 1 finding", v["practice"]["unverified"][0]["reason"])
        out = self.f.lng("collect", "--run", "r1", "--unit", "a").stdout
        self.assertIn("a: practice: Not checked (catalog problems, not yours): project.no-print (After: 1 finding",
                      out)

    @unittest.skipIf(practice_engines.ast_grep(), "ast-grep is installed: the structural entry would run")
    def test_a_required_engine_that_is_missing_is_red(self):
        copy = self.f.home / "runs" / "r1" / "practice" / "project" / "struct.md"
        copy.write_text(entry(uid="project.struct", engine="structural",
                              rule={"language": "python", "rule": {"pattern": "print($A)"}}))
        adapter = self.f.home / "runs" / "r1" / "adapter.json"
        adapter.chmod(stat.S_IWUSR | stat.S_IRUSR)
        adapter.write_text(json.dumps(dict(json.loads(adapter.read_text()), practice={"require": ["structural"]})))
        self.f.commit(self.wt, "src/a.txt", "good\n")
        text, v = self.stop()
        self.assertEqual(v["verdict"], "red")
        self.assertIn("practice: project.struct could not be checked: engine structural is required", text)

    def test_the_base_is_cached_per_base_and_catalog(self):
        self.f.commit(self.wt, "src/new.py", "print('x')\n")
        _, first = self.stop()
        self.assertEqual((first["verdict"], first["practice"]["base_cache"]), ("red", "miss"))
        cache = list((self.f.home / "practice" / "base").glob(f"{self.contract['base']}-*.json"))
        self.assertEqual(len(cache), 1)
        self.f.commit(self.wt, "src/new.py", "x = 1\n")
        second = self.assertGreen()
        self.assertEqual(second["practice"]["base_cache"], "hit")
        self.assertEqual(own(second["practice"]["base"]), {"project.no-print": 1})

    def test_recheck_runs_the_practice_step_again(self):
        self.f.commit(self.wt, "src/new.py", "print('x')\n")
        self.stop()
        r = self.f.lng("recheck", "--run", "r1", "--unit", "a")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(r.stdout.startswith("a: red"), r.stdout)
        self.assertIn("practice: project.no-print at src/new.py:1", self.f.verdict("a")["reason"])
        self.assertEqual(self.f.verdict("a")["practice"]["base_cache"], "hit")


class DirectTest(unittest.TestCase):
    def test_renames_reads_pairs_with_z(self):
        from lng import practice_gate
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sh(root, "git", "init", "-q")
            sh(root, "git", "config", "user.email", "t@example.invalid")
            sh(root, "git", "config", "user.name", "t")
            (root / "a b.py").write_text("x = 1\n" * 20)
            (root / "gone.py").write_text("y\n")
            sh(root, "git", "add", "-A")
            sh(root, "git", "commit", "-qm", "one")
            base = sh(root, "git", "rev-parse", "HEAD")
            os.makedirs(root / "sub")
            sh(root, "git", "mv", "a b.py", "sub/ä.py")
            sh(root, "git", "rm", "-q", "gone.py")
            sh(root, "git", "commit", "-qm", "two")
            self.assertEqual(practice_gate.renames(root, base, "HEAD"), {"a b.py": "sub/ä.py"})
            self.assertEqual(practice_gate.tree_files(root, base), ["a b.py", "gone.py"])
            with self.assertRaises(practice_gate.Unreadable):
                practice_gate.tree_files(root, "0" * 40)


if __name__ == "__main__":
    unittest.main()
