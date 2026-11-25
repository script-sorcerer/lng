import json
import os
import stat
import sys
import unittest
from pathlib import Path

from fixture import Case, base_adapter, sh, unit

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from lng import practice as practice_mod  # noqa: E402  imported after the sys.path insert

PY_BEFORE = "def f():\n    print('debug')\n"
PY_AFTER = "def f():\n    return 1\n"


def entry(uid="project.no-print", before=PY_BEFORE, after=PY_AFTER, file="src/x.py", engine="pattern",
          body=None, **meta):
    fields = {"id": uid, "title": "no print", "languages": ["python"], "paths": ["src/**"], "severity": "error",
              "engine": engine, "rule": {"regex": r"\bprint\("}, "origin": "review note 1", "occurrences": 2}
    fields.update(meta)
    fields = {k: v for k, v in fields.items() if v is not None}
    text = "---\n" + json.dumps(fields, indent=2) + "\n---\n\n"
    return text + (body if body is not None else (
        "## Problem\n\nPrints leak into output.\n\n"
        f"## Before\n\n```py file={file}\n{before}```\n\n"
        f"## After\n\n```py file={file}\n{after}```\n\n"
        "## Checklist\n\n- No print left?\n"))


def base_entries():
    entries, errors = practice_mod.load_layers()
    assert not errors, errors
    return entries


def base_for(*paths):
    """The base catalog's ids for paths, in `lng practice for` order: the tests do not pin the catalog's size."""
    return [e["id"] for e in practice_mod.entries_for(base_entries(), paths)]


def own(ids):
    return [i for i in ids if not i.startswith("lng.")]


class PracticeCase(Case):
    def layer(self, files, root=None):
        folder = (root or self.f.repo) / ".claude/lng/practice"
        folder.mkdir(parents=True, exist_ok=True)
        for name, text in files.items():
            (folder / name).parent.mkdir(parents=True, exist_ok=True)
            (folder / name).write_text(text)
        return folder

    def practice(self, *args):
        return self.f.lng("practice", *args, "--root", str(self.f.repo))

    def adapter_check(self, adapter=None):
        path = self.f.repo / ".claude/lng.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(adapter or base_adapter()))
        return self.f.lng("adapter", "check", str(path))


class FormatTest(PracticeCase):
    def test_file_without_valid_frontmatter_is_an_error(self):
        cases = {
            "no frontmatter": "## Problem\n\nx\n",
            "not JSON": "---\nid: project.x\n---\n\n## Problem\n",
            "no closing ---": '---\n{"id": "project.x"}\n',
            "frontmatter must be a JSON object": "---\n[1, 2]\n---\n",
        }
        for reason, text in cases.items():
            with self.subTest(reason):
                self.layer({"bad.md": text})
                r = self.practice("verify")
                self.assertEqual(r.returncode, 1, r.stdout)
                self.assertIn("project/bad.md", r.stdout)
                self.assertIn(reason, r.stdout)
                self.assertNotIn("pass ", r.stdout)
                self.assertEqual(self.practice("show", "lng.wait-without-timeout").returncode, 1)

    def test_readme_and_underscore_dirs_are_not_entries(self):
        self.layer({"README.md": "not an entry", "_drafts/x.md": "nope", "good.md": entry()})
        r = self.practice("verify")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("pass     project.no-print", r.stdout)

    def test_project_entry_with_a_base_id_is_refused(self):
        self.layer({"x.md": entry(uid="lng.no-print")})
        r = self.practice("verify")
        self.assertEqual(r.returncode, 1)
        self.assertIn("id: the project layer takes only project. ids", r.stdout)
        r = self.adapter_check()
        self.assertEqual(r.returncode, 1)
        self.assertIn("project layer takes only project. ids", r.stdout)

    def test_field_rules(self):
        cases = [
            (dict(title=None), "title: required"),
            (dict(origin=None), "origin: required"),
            (dict(occurrences=1), "a single one needs a justification"),
            (dict(engine="regex"), "engine: one of pattern, structural, command, review"),
            (dict(severity="fatal"), "severity: one of error, warn, review"),
            (dict(languages=["cobol"]), "languages:"),
            (dict(rule={"regex": "("}), "rule.regex:"),
            (dict(rule={"regex": "x", "glob": "y"}), "rule.glob: unknown key"),
            (dict(engine="structural"), "rule.language: required"),
            (dict(engine="command", rule={"cmd": "lint", "parse": "(?P<file>.*)"}), "line, msg"),
            (dict(engine="review", severity="review"), "rule: a review entry has no rule"),
            (dict(uid="project.Bad_Name"), "id: lowercase kebab"),
            (dict(colour="red"), "colour: unknown field"),
            (dict(file="../escape.py"), "every fence names one relative file"),
        ]
        for meta, reason in cases:
            with self.subTest(reason):
                self.layer({"x.md": entry(**meta)})
                r = self.practice("verify")
                self.assertEqual(r.returncode, 1, r.stdout)
                self.assertIn(reason, r.stdout)
        self.layer({"x.md": entry(occurrences=1, justification="a single incident with data loss")})
        self.assertEqual(self.practice("verify").returncode, 0)

    def test_sections_are_required_and_fence_aware(self):
        body = "## Problem\n\nx\n\n## Before\n\n```md file=src/a.md\n## Checklist\n```\n\n## After\n\nprose only\n"
        self.layer({"x.md": entry(body=body)})
        r = self.practice("verify")
        self.assertEqual(r.returncode, 1)
        self.assertIn("section Checklist: missing", r.stdout)
        self.assertIn("After: needs at least one fenced example", r.stdout)

    def test_duplicate_ids_are_refused(self):
        self.layer({"a.md": entry(), "b.md": entry()})
        r = self.practice("verify")
        self.assertEqual(r.returncode, 1)
        self.assertIn("id project.no-print is already used by project/a.md", r.stdout)


class VerifyTest(PracticeCase):
    def test_base_catalog_verifies(self):
        r = self.practice("verify")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        statuses = dict(line.split()[1::-1] for line in r.stdout.split("verify:")[0].splitlines())
        mechanical = {e["id"] for e in base_entries() if e["engine"] != "review"}
        self.assertEqual({i for i, s in statuses.items() if s == "pass"}, mechanical)
        self.assertIn("pass     lng.wait-without-timeout", r.stdout)

    def test_before_that_does_not_trigger_fails(self):
        self.layer({"x.md": entry(before="def f():\n    return 2\n")})
        r = self.practice("verify")
        self.assertEqual(r.returncode, 1)
        self.assertIn("fail     project.no-print  Before: no finding", r.stdout)

    def test_after_that_triggers_fails(self):
        self.layer({"x.md": entry(after="def f():\n    pass\n    print('x')\n")})
        r = self.practice("verify")
        self.assertEqual(r.returncode, 1)
        self.assertIn("After: 1 finding(s) at src/x.py:3", r.stdout)

    def test_example_outside_the_entry_paths_fails_with_that_reason(self):
        self.layer({"x.md": entry(file="lib/x.py")})
        r = self.practice("verify")
        self.assertEqual(r.returncode, 1)
        self.assertIn("Before: lib/x.py is outside the entry's paths", r.stdout)

    def test_review_is_not_verified_and_missing_engine_is_skipped_unless_required(self):
        from lng import practice_engines
        if practice_engines.ast_grep():
            self.skipTest("ast-grep is installed")
        self.layer({"r.md": entry(uid="project.r", engine="review", severity="review", rule=None),
                    "s.md": entry(uid="project.s", engine="structural",
                                  rule={"language": "python", "rule": {"pattern": "print($A)"}})})
        r = self.practice("verify")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("review   project.r", r.stdout)
        self.assertIn("skipped  project.s  ast-grep not installed", r.stdout)
        self.assertEqual(self.adapter_check().returncode, 0)
        r = self.adapter_check(dict(base_adapter(), practice={"require": ["structural"]}))
        self.assertEqual(r.returncode, 1)
        self.assertIn("project.s: skipped", r.stdout)

    def test_results_are_cached_by_content(self):
        self.layer({"x.md": entry()})
        self.assertEqual(self.practice("verify").returncode, 0)
        cache = self.f.home / "practice" / "verify"
        first = set(os.listdir(cache))
        mechanical = sum(e["engine"] != "review" for e in base_entries())
        self.assertEqual(len(first), mechanical + 1)
        self.assertEqual(self.practice("verify").returncode, 0)
        self.assertEqual(set(os.listdir(cache)), first)
        self.layer({"x.md": entry(after="def f():\n    print(2)\n")})
        self.assertEqual(self.practice("verify").returncode, 1)
        self.assertEqual(len(os.listdir(cache)), mechanical + 2)


class AdapterTest(PracticeCase):
    def test_off_needs_a_reason_and_a_base_id(self):
        cases = [
            ([{"id": "lng.wait-without-timeout"}], "practice.off[0].reason: required"),
            ([{"id": "lng.wait-without-timeout", "reason": " "}], "practice.off[0].reason: required"),
            ([{"id": "lng.no-such", "reason": "x"}], "'lng.no-such' is not a base entry"),
            ([{"id": "project.x", "reason": "x"}], "is not a base entry"),
            ("lng.wait-without-timeout", "practice.off: a list"),
        ]
        for off, reason in cases:
            with self.subTest(reason):
                r = self.adapter_check(dict(base_adapter(), practice={"off": off}))
                self.assertEqual(r.returncode, 1, r.stdout)
                self.assertIn(reason, r.stdout)
        r = self.adapter_check(dict(base_adapter(), practice={"require": ["ast-grep"]}))
        self.assertIn("practice.require: a list of engines from pattern, structural, command", r.stdout)
        ok = dict(base_adapter(), practice={"off": [{"id": "lng.wait-without-timeout", "reason": "no compose"}],
                                            "require": ["pattern"]})
        r = self.adapter_check(ok)
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_adapter_check_refuses_a_failing_project_entry(self):
        self.layer({"x.md": entry(before="pass\n")})
        r = self.adapter_check()
        self.assertEqual(r.returncode, 1)
        self.assertIn("practice verify: project.no-print: fail: Before: no finding", r.stdout)
        self.layer({"x.md": entry()})
        r = self.adapter_check()
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn(f"practice {len(base_entries())} base and 1 project entries", r.stdout)

    def test_adapter_and_project_layer_are_in_lane_hold_by_default(self):
        r = self.f.plan([unit("a", [".claude/lng/practice/**"]), unit("b", ["src/**"]),
                         unit("c", [".claude/lng.json"])])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("planned lanes a=3, c=3", r.stdout)

    def test_a_wildcard_scope_does_not_plan_as_hold_but_a_real_change_is_held(self):
        from lng import adapter as adapters
        self.assertEqual(adapters.planned_lane({}, {"scope": ["**/*.md"]}), 1)
        self.assertEqual(adapters.planned_lane({}, {"scope": [".claude/lng/**"]}), 3)
        self.assertEqual(adapters.lane({}, [".claude/lng/practice/x.md"]), 3)


class PlanTest(PracticeCase):
    def commit_layer(self, files):
        self.layer(files, root=self.f.integ)
        sh(self.f.integ, "git", "add", "-A")
        sh(self.f.integ, "git", "commit", "-qm", "practice")

    def copied(self):
        target = self.f.home / "runs" / "r1" / "practice"
        return sorted(p.relative_to(target).as_posix() for p in target.rglob("*.md")), target

    def test_plan_copies_both_layers_read_only_with_off_applied(self):
        self.commit_layer({"x.md": entry()})
        r = self.f.plan([unit("a", ["src/**"])])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        files, target = self.copied()
        base = sorted(e["source"] for e in base_entries())
        self.assertEqual(files, base + ["project/x.md"])
        self.assertFalse((target / "project/x.md").stat().st_mode & stat.S_IWUSR)
        self.assertEqual(json.loads((target / "off.json").read_text()), [])
        off = [{"id": "lng.wait-without-timeout", "reason": "no compose here"}]
        self.f.set_adapter(dict(base_adapter(), practice={"off": off}))
        self.commit_layer({"x.md": entry(uid="project.renamed")})
        r = self.f.plan([unit("a", ["src/**"])])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        files, target = self.copied()
        self.assertEqual(files, [f for f in base if f != "base/wait-without-timeout.md"] + ["project/x.md"])
        self.assertIn("project.renamed", (target / "project/x.md").read_text())
        self.assertEqual(json.loads((target / "off.json").read_text()), off)

    def test_plan_refuses_a_failing_project_entry_and_writes_nothing(self):
        self.commit_layer({"x.md": entry(after=PY_BEFORE)})
        r = self.f.plan([unit("a", ["src/**"])])
        self.assertEqual(r.returncode, 1)
        self.assertIn("project.no-print: fail: After", r.stdout)
        self.assertFalse((self.f.home / "runs" / "r1").exists())


class ForAndShowTest(PracticeCase):
    def setUp(self):
        super().setUp()
        self.layer({
            "a.md": entry(uid="project.zeta", severity="error"),
            "b.md": entry(uid="project.alpha", severity="warn"),
            "c.md": entry(uid="project.beta", engine="review", severity="review", rule=None, languages=["any"]),
            "d.md": entry(uid="project.rusty", languages=["rust"], file="src/x.rs"),
            "e.md": entry(uid="project.not-tests", exclude=["src/tests/**"]),
        })

    def ids(self, *paths):
        r = self.practice("for", *paths, "--json")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        got = json.loads(r.stdout)
        order = [(practice_mod.SEVERITY.index(e["severity"]), e["id"]) for e in got]
        self.assertEqual(order, sorted(order), "sorted by severity, then id")
        return [e["id"] for e in got]

    def test_for_matches_paths_and_languages_sorted_by_severity_then_id(self):
        cases = {"src/x.py": ["project.not-tests", "project.zeta", "project.alpha", "project.beta"],
                 "src/x.rs": ["project.rusty", "project.beta"],
                 "src/tests/t.py": ["project.zeta", "project.alpha", "project.beta"],
                 "docs/a.txt": [], "ci/up.sh": []}
        for path, mine in cases.items():
            with self.subTest(path):
                got = self.ids(path)
                self.assertEqual(own(got), mine)
                self.assertEqual([i for i in got if i.startswith("lng.")], base_for(path))
        self.assertIn("lng.wait-without-timeout", self.ids("src/x.py"))
        self.assertIn("lng.wait-without-timeout", self.ids("ci/up.sh"))
        self.assertNotIn("lng.wait-without-timeout", self.ids("src/x.rs"))
        self.assertIn("project.rusty", self.ids("src/**"))

    def test_for_applies_practice_off(self):
        path = self.f.repo / ".claude/lng.json"
        path.write_text(json.dumps(dict(base_adapter(), practice={
            "off": [{"id": "lng.wait-without-timeout", "reason": "no compose"}]})))
        self.assertEqual(self.ids("ci/up.sh"), [i for i in base_for("ci/up.sh") if i != "lng.wait-without-timeout"])
        r = self.practice("show", "lng.wait-without-timeout")
        self.assertEqual(r.returncode, 0)
        self.assertIn("off: no compose", r.stdout)

    def test_a_bracket_in_a_file_name_is_literal(self):
        self.layer({"f.md": entry(uid="project.ts-only", languages=["node"], paths=["**/*.ts"], file="app/x.ts")})
        self.assertEqual(own(self.ids("app/[id]/page.css")), [])
        self.assertIn("project.ts-only", self.ids("app/[id]/page.ts"))
        self.assertIn("project.ts-only", self.ids("app/**"))

    def test_an_invalid_off_in_the_project_adapter_is_an_error(self):
        path = self.f.repo / ".claude/lng.json"
        path.write_text(json.dumps(dict(base_adapter(), practice={"off": [{"id": ["x"]}, {"reason": "r"}]})))
        r = self.practice("for", "ci/up.sh")
        self.assertEqual(r.returncode, 1)
        self.assertIn("practice.off[0].reason: required", r.stdout)
        self.assertIn("practice.off[1].id: None is not a base entry", r.stdout)

    def test_show_prints_the_entry(self):
        r = self.practice("show", "project.zeta")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("# project/a.md", r.stdout)
        self.assertIn("## Checklist", r.stdout)
        self.assertEqual(self.practice("show", "project.none").returncode, 1)


if __name__ == "__main__":
    unittest.main()
