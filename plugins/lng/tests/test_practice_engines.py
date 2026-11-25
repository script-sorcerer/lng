import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from lng import common  # noqa: E402
from lng import practice_engines as engines  # noqa: E402
from lng import practice_scan as scan  # noqa: E402
from lng import practice_suppress as suppress  # noqa: E402
from lng.practice_format import parse_entry  # noqa: E402

PY = shlex.quote(sys.executable)
# A project "linter": prints `path:line: msg` for every print( in src/**/*.py, plus a summary line that the
# parse regex does not match.
LINT = (f"{PY} -c \"import pathlib\n"
        "for p in sorted(pathlib.Path('src').rglob('*.py')):\n"
        "    for i, l in enumerate(p.read_text().splitlines(), 1):\n"
        "        if 'print(' in l: print(f'{p}:{i}: print call')\n"
        "print('summary: done')\"")
PARSE = r"^(?P<file>[^:]+):(?P<line>\d+): (?P<msg>.*)$"

# A recorded ast-grep match in the documented `--json=stream` shape (one object per line; `range` lines and
# columns are 0-based). Written by hand from the ast-grep JSON output docs, not captured from a live run:
# ast-grep is not installed where this test was written.
AST_GREP_SAMPLE = json.dumps({
    "text": "print('debug')",
    "range": {"byteOffset": {"start": 13, "end": 27}, "start": {"line": 1, "column": 4},
              "end": {"line": 1, "column": 18}},
    "file": "src/a.py",
    "lines": "    print('debug')",
    "charCount": {"leading": 4, "trailing": 0},
    "language": "Python",
    "metaVariables": {"single": {"A": {"text": "'debug'", "range": {
        "byteOffset": {"start": 19, "end": 26}, "start": {"line": 1, "column": 10},
        "end": {"line": 1, "column": 17}}}}, "multi": {}, "transformed": {}},
    "ruleId": "project.no-print",
    "severity": "warning",
    "note": None,
    "message": "no print",
    "labels": [],
}) + "\n"


DEFAULT = object()


def make(uid="project.no-print", engine="pattern", rule=DEFAULT, before="def f():\n    print('debug')\n",
         after="def f():\n    return 1\n", file="src/x.py", **meta):
    fields = {"id": uid, "title": "no print", "languages": ["python"], "paths": ["src/**"], "severity": "error",
              "engine": engine, "rule": {"regex": r"\bprint\("} if rule is DEFAULT else rule,
              "origin": "review note 1", "occurrences": 2}
    fields.update(meta)
    fields = {k: v for k, v in fields.items() if v is not None}
    text = ("---\n" + json.dumps(fields) + "\n---\n\n## Problem\n\nPrints leak.\n\n"
            f"## Before\n\n```py file={file}\n{before}```\n\n## After\n\n```py file={file}\n{after}```\n\n"
            "## Checklist\n\n- No print?\n")
    entry, errors = parse_entry(text, "project", "project/x.md")
    assert not errors, errors
    return entry


def git(root, *args):
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


class Tree(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="lng-engines-"))
        self.addCleanup(subprocess.run, ["rm", "-rf", str(self.tmp)])
        home = mock.patch.object(common, "HOME", self.tmp / "home")
        home.start()
        self.addCleanup(home.stop)
        self.root = self.tmp / "repo"
        self.root.mkdir()

    def write(self, files):
        for rel, text in files.items():
            path = self.root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            (path.write_bytes if isinstance(text, bytes) else path.write_text)(text)

    def repo(self, files, untracked=None):
        git(self.root, "init", "-q", "-b", "main")
        self.write(files)
        git(self.root, "add", "-A")
        git(self.root, "-c", "user.email=t@example.invalid", "-c", "user.name=t", "commit", "-qm", "init")
        self.write(untracked or {})

    def lines(self, result):
        return [(f["file"], f["line"]) for f in result["findings"]]


class PatternTest(Tree):
    def test_finds_the_planted_violation_in_tracked_files_only(self):
        self.repo({"src/a.py": "x = 1\nprint('debug')\n", "lib/b.py": "print('outside paths')\n"},
                  untracked={"src/new.py": "print('untracked')\n"})
        r = scan.scan_all([make()], self.root, {})["project.no-print"]
        self.assertEqual(r["status"], "ok")
        self.assertEqual(self.lines(r), [("src/a.py", 2)])
        self.assertEqual(r["findings"][0]["text"], "print('debug')")
        self.assertEqual(r["skipped_files"], 0)

    def test_binary_large_and_symlinks_are_skipped_and_counted(self):
        self.repo({"src/bin.py": b"print('x')\x00\n", "src/big.py": "print('x')\n" * (engines.MAX_BYTES // 10),
                   "src/ok.py": "print('ok')\n", "lib/far.py": b"\x00"})
        os.symlink("ok.py", self.root / "src/link.py")
        git(self.root, "add", "-A")
        git(self.root, "-c", "user.email=t@example.invalid", "-c", "user.name=t", "commit", "-qm", "link")
        self.assertIn("src/link.py", scan.tracked_files(self.root))
        r = scan.scan_all([make()], self.root, {})["project.no-print"]
        self.assertEqual(self.lines(r), [("src/ok.py", 1)])
        self.assertEqual(r["skipped_files"], 3)  # lib/far.py is skipped too, but outside the entry's paths

    def test_tracked_files_without_git_walks_the_tree_with_a_skip_list(self):
        self.write({"src/a.py": "print(1)\n", "node_modules/m/x.py": "print(1)\n", "src/__pycache__/a.py": "",
                    ".hg/x": "", "deep/b.txt": "b\n"})
        os.symlink(self.root / "src", self.root / "linked")
        self.assertEqual(scan.tracked_files(self.root), ["deep/b.txt", "linked", "src/a.py"])
        r = scan.scan_all([make(paths=["**"], languages=["any"])], self.root, {})["project.no-print"]
        self.assertEqual(self.lines(r), [("src/a.py", 1)])
        self.assertEqual(r["skipped_files"], 1)

    def test_review_entries_are_not_scanned(self):
        self.repo({"src/a.py": "print(1)\n"})
        review = make(uid="project.r", engine="review", severity="review", rule=None)
        self.assertEqual(scan.scan_all([review], self.root, {}), {})


class CommandTest(Tree):
    def run_cmd(self, cmd, adapter=None, parse=PARSE, **rule):
        entry = make(engine="command", rule=dict({"cmd": cmd, "parse": parse}, **rule))
        return scan.scan_all([entry], self.root, adapter or {})["project.no-print"]

    def test_finds_the_planted_violation_and_ignores_other_lines(self):
        self.repo({"src/a.py": "x = 1\nprint('debug')\n", "src/b.py": "y = 2\n"},
                  untracked={"src/new.py": "print('untracked')\n"})
        r = self.run_cmd(LINT)
        self.assertEqual(r["status"], "ok", r)
        self.assertEqual(self.lines(r), [("src/a.py", 2)])
        self.assertEqual(r["findings"][0]["text"], "print('debug')")
        self.assertEqual(r["findings"][0]["msg"], "print call")

    def test_a_nonzero_exit_with_findings_is_ok_and_paths_are_normalized(self):
        self.repo({"src/a.py": "print(1)\n"})
        cmd = f"{PY} -c \"import sys; print('./src/a.py:1: bad'); print('{self.root}/src/a.py:1: abs'); sys.exit(1)\""
        r = self.run_cmd(cmd)
        self.assertEqual(r["status"], "ok", r)
        self.assertEqual(self.lines(r), [("src/a.py", 1), ("src/a.py", 1)])

    def test_a_nonzero_exit_without_a_parsable_finding_is_an_error(self):
        self.repo({"src/a.py": "print(1)\n"})
        for cmd in (f"{PY} -c \"import sys; sys.exit(3)\"", f"{PY} -c \"raise SystemExit('Traceback: boom')\""):
            with self.subTest(cmd):
                r = self.run_cmd(cmd)
                self.assertEqual(r["status"], "error")
                self.assertIn("with no parsable finding", r["reason"])
                self.assertEqual(r["findings"], [])

    def test_a_command_that_cannot_start_is_skipped_and_red_when_required(self):
        self.repo({"src/a.py": "print(1)\n"})
        r = self.run_cmd("lng-no-such-linter --all")
        self.assertEqual(r["status"], "skipped")
        self.assertIn("command cannot start", r["reason"])
        r = self.run_cmd("lng-no-such-linter --all", adapter={"practice": {"require": ["command"]}})
        self.assertEqual(r["status"], "error")
        self.assertIn("required", r["reason"])

    def test_a_timeout_is_an_error(self):
        self.repo({"src/a.py": "print(1)\n"})
        r = self.run_cmd(f"{PY} -c \"import time; print('src/a.py:1: x'); time.sleep(5)\"", timeout=1)
        self.assertEqual(r["status"], "error")
        self.assertIn("timed out after 1 s", r["reason"])

    def test_verify_runs_the_command_on_the_examples(self):
        entry = make(engine="command", rule={"cmd": LINT, "parse": PARSE})
        self.assertEqual(engines.verify_entry(entry, lambda e, p: True, {})["status"], "pass")
        bad = make(engine="command", rule={"cmd": f"{PY} -c \"import sys; sys.exit(2)\"", "parse": PARSE})
        r = engines.verify_entry(bad, lambda e, p: True, {})
        self.assertEqual(r["status"], "fail")
        self.assertIn("Before: command exit 2", r["reason"])
        self.assertFalse(engines._cache_path(bad, {}).exists(), "an error is not cached")

    def test_timeout_must_be_positive(self):
        self.assertIn("rule.timeout: a positive number of seconds",
                      engines.validate_rule("command", {"cmd": "x", "parse": PARSE, "timeout": 0}))


class StructuralTest(Tree):
    RULE = {"language": "python", "rule": {"pattern": "print($A)"}}

    def fake(self, stdout, rc=0):
        """A stand-in ast-grep that records its argv and prints `stdout`."""
        (self.tmp / "out.txt").write_text(stdout)
        path = self.tmp / "ast-grep"
        path.write_text(f"#!{sys.executable}\nimport json, sys\n"
                        f"open({str(self.tmp / 'argv.json')!r}, 'w').write(json.dumps(sys.argv[1:]))\n"
                        f"sys.stdout.write(open({str(self.tmp / 'out.txt')!r}).read())\nsys.exit({rc})\n")
        path.chmod(0o755)
        return mock.patch.object(engines, "ast_grep", return_value=str(path))

    def test_missing_ast_grep_is_skipped_and_red_when_required(self):
        self.repo({"src/a.py": "print(1)\n"})
        entry = make(engine="structural", rule=self.RULE)
        with mock.patch.object(engines, "ast_grep", return_value=None):
            r = scan.scan_all([entry], self.root, {})["project.no-print"]
            self.assertEqual(r["status"], "skipped")
            self.assertEqual(r["reason"], "ast-grep not installed")
            r = scan.scan_all([entry], self.root, {"practice": {"require": ["structural"]}})["project.no-print"]
            self.assertEqual(r["status"], "error")
            self.assertIn("ast-grep not installed", r["reason"])
            v = engines.verify_entry(entry, lambda e, p: True, {})
            self.assertEqual((v["status"], v["reason"]), ("skipped", "ast-grep not installed"))
            self.assertFalse(engines._cache_path(entry, {}).exists(), "skipped is not cached")

    def test_sg_counts_only_when_it_is_ast_grep(self):
        shadow = self.tmp / "bin" / "sg"
        shadow.parent.mkdir()
        shadow.write_text("#!/bin/sh\necho 'sg: group --version does not exist' >&2\nexit 1\n")
        shadow.chmod(0o755)
        with mock.patch.dict(os.environ, {"PATH": str(shadow.parent)}):
            self.assertIsNone(engines.ast_grep())
            shadow.write_text("#!/bin/sh\necho 'ast-grep 0.39.0'\n")
            self.assertEqual(engines.ast_grep(), str(shadow))

    def test_parses_the_json_stream_and_finds_the_planted_violation(self):
        self.repo({"src/a.py": "def f():\n    print('debug')\n", "src/b.py": "x = 1\n"})
        entry = make(engine="structural", rule=self.RULE)
        with self.fake(AST_GREP_SAMPLE):
            r = scan.scan_all([entry], self.root, {})["project.no-print"]
        self.assertEqual(r["status"], "ok", r)
        self.assertEqual(r["findings"], [{"file": "src/a.py", "line": 2, "text": "    print('debug')",
                                          "msg": "no print"}])
        argv = json.loads((self.tmp / "argv.json").read_text())
        self.assertEqual(argv[:2], ["scan", "--inline-rules"])
        self.assertEqual(json.loads(argv[2]), {"id": "project.no-print", "language": "python",
                                               "severity": "warning", "message": "no print",
                                               "rule": {"pattern": "print($A)"}})
        self.assertEqual(argv[3:], ["--json=stream", "src/a.py", "src/b.py"])

    def test_bad_output_or_a_crash_is_an_error(self):
        self.repo({"src/a.py": "print(1)\n"})
        entry = make(engine="structural", rule=self.RULE)
        for out, rc, reason in (("not json\n", 0, "ast-grep output"), ("", 2, "ast-grep exit 2")):
            with self.subTest(reason), self.fake(out, rc):
                r = scan.scan_all([entry], self.root, {})["project.no-print"]
                self.assertEqual(r["status"], "error")
                self.assertIn(reason, r["reason"])

    def test_verify_through_the_scanner(self):
        entry = make(engine="structural", rule=self.RULE, file="src/a.py", before="def f():\n    print('debug')\n")
        with self.fake(AST_GREP_SAMPLE):
            v = engines.verify_entry(entry, lambda e, p: True, {})
        # The fake reports the same match for After as well, so verify fails on After: the scanner ran.
        self.assertEqual(v["status"], "fail")
        self.assertIn("After: 1 finding(s) at src/a.py:2", v["reason"])


class SuppressionTest(Tree):
    def findings(self, results, uid):
        return [(f["file"], f["line"]) for f in results.get(uid, {}).get("findings", [])]

    def test_a_suppression_with_a_reason_suppresses_on_the_line_and_the_line_before(self):
        self.repo({"src/a.py": ("print(1)  # lng-allow: project.no-print the CLI prints its result\n"
                                "# lng-allow: project.no-print progress output for the operator\n"
                                "print(2)\n"
                                "\n"
                                "print(3)\n"),
                   "src/b.py": "# lng-allow: lng.wait-without-timeout turned off here, still a known id\n"})
        adapter = {"practice": {"off": [{"id": "lng.wait-without-timeout", "reason": "no compose"}]}}
        results = scan.scan_all([make()], self.root, adapter)
        self.assertEqual(self.findings(results, "project.no-print"), [("src/a.py", 5)])
        self.assertEqual([f["line"] for f in results["project.no-print"]["suppressed"]], [1, 3])
        self.assertNotIn(suppress.SUPPRESSION_ID, results)

    def test_a_suppression_without_a_reason_or_with_an_unknown_id_is_a_finding(self):
        self.repo({"src/a.py": ("print(1)  # lng-allow: project.no-print\n"
                                "print(2)  /* lng-allow: project.no-print */\n"
                                "print(3)  # lng-allow: project.nope a reason for a missing entry\n"),
                   "docs/n.md": "<!-- lng-allow: -->\n"})
        results = scan.scan_all([make()], self.root, {})
        self.assertEqual(self.findings(results, "project.no-print"), [("src/a.py", 1), ("src/a.py", 2),
                                                                      ("src/a.py", 3)])
        bad = results[suppress.SUPPRESSION_ID]
        self.assertTrue(bad["builtin"])
        self.assertEqual(self.findings(results, suppress.SUPPRESSION_ID),
                         [("docs/n.md", 1), ("src/a.py", 1), ("src/a.py", 2), ("src/a.py", 3)])
        msgs = [f["msg"] for f in bad["findings"]]
        self.assertEqual(msgs, ["lng-allow names no entry id"] + ["lng-allow: project.no-print has no reason"] * 2
                         + ["lng-allow names an unknown entry project.nope"])

    def test_known_ids_cover_entries_left_out_of_the_scan(self):
        self.repo({"src/a.py": "x = 1  # lng-allow: project.unverified not scanned on this machine\n"})
        self.assertIn(suppress.SUPPRESSION_ID, scan.scan_all([make()], self.root, {}))
        results = scan.scan_all([make()], self.root, {}, known_ids={"project.unverified"})
        self.assertNotIn(suppress.SUPPRESSION_ID, results)

    def test_line_numbers_count_newlines_only(self):
        self.repo({"src/a.py": "x = 1\f# page\r\nprint(1)  # lng-allow: project.no-print form feed above\r\n\r\nprint(2)\n"})
        r = scan.scan_all([make()], self.root, {})["project.no-print"]
        self.assertEqual(self.lines(r), [("src/a.py", 4)])
        self.assertEqual(r["findings"][0]["text"], "print(2)")
        self.assertEqual([f["line"] for f in r["suppressed"]], [2])

    def test_malformed_markers_join_a_catalog_entry_of_that_id(self):
        self.repo({"src/a.py": "x = 1  # lng-allow: project.no-print\n"})
        own = make(uid=suppress.SUPPRESSION_ID.replace("lng.", "project."), rule={"regex": "nothing-matches"})
        own["id"] = suppress.SUPPRESSION_ID
        results = scan.scan_all([make(), own], self.root, {})
        self.assertNotIn("builtin", results[suppress.SUPPRESSION_ID])
        self.assertEqual(self.findings(results, suppress.SUPPRESSION_ID), [("src/a.py", 1)])


if __name__ == "__main__":
    unittest.main()
