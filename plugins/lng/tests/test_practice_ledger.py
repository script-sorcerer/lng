"""The ledger of repeated findings and `lng practice propose/draft`, `verify --file` (spec 13.10)."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fixture import Case, base_adapter, sh, unit

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

from lng import common, gate, practice_ledger as ledger  # noqa: E402

# The exit code is the sum of the numbers in src/*/rc.txt, so each unit's red reason differs only in a number.
RC_CHECK = ("python3 -c \"import glob, sys; "
            "sys.exit(sum(int(open(p).read()) for p in glob.glob('src/*/rc.txt')))\"")


def adapter():
    a = base_adapter()
    a["checks"]["rc"] = {"when": ["src/**"], "cmd": RC_CHECK, "timeout": 30}
    return a


def filled(text, uid="project.rc-file"):
    """A draft with every FILL replaced: a rule that finds `rc = ` and examples that verify."""
    meta = json.loads(text.split("---\n")[1])
    meta.update(id=uid, title="A return code file", languages=["any"], paths=["src/**"],
                rule={"regex": r"^rc = "})
    return ("---\n" + json.dumps(meta, indent=2) + "\n---\n\n## Problem\n\nReturn codes live in files.\n\n"
            "## Before\n\n```text file=src/x.txt\nrc = 3\n```\n\n"
            "## After\n\n```text file=src/x.txt\nok\n```\n\n## Checklist\n\n- No rc files?\n")


class SignatureTest(unittest.TestCase):
    def test_paths_numbers_hashes_and_quotes_are_removed(self):
        a = ledger.signature("check unit failed in src/a/x.py:12 at 1a2b3c4d5e6f: got `foo` and 'bar' (exit 3)")
        b = ledger.signature("check unit failed in lib/deep/y.py:140 at 99aa88bb77cc: got `baz` and 'qux' (exit 41)")
        self.assertEqual(a, b)
        self.assertEqual(a, "check unit failed in at : got and (exit )")
        self.assertEqual(ledger.sig_hash(a), ledger.sig_hash(b))

    def test_whitespace_collapses_and_the_result_is_deterministic(self):
        text = "  a  \n\t b   C:\\work\\a.rs:3:4  https://x.example/a?b=1 \"quoted text\" 550e8400-e29b-41d4-a716-446655440000"
        self.assertEqual(ledger.signature(text), "a b")
        self.assertEqual(ledger.signature(text), ledger.signature(text))

    def test_apostrophes_words_and_entry_ids_stay(self):
        self.assertEqual(ledger.signature("the unit's scope and the worker's files"),
                         "the unit's scope and the worker's files")
        self.assertEqual(ledger.signature("practice: lng.stub-left at src/a.py:3: x"), "practice: lng.stub-left at : x")
        self.assertEqual(ledger.signature("a defaced word"), "a defaced word")

    def test_a_different_reason_is_a_different_signature(self):
        self.assertNotEqual(ledger.signature("check unit failed"), ledger.signature("check lint failed"))


def row(run, uid, reason, attempt=1, kind="red", entry_id=""):
    sig = ledger.signature(reason)
    return {"project": "p", "run": run, "unit": uid, "attempt": attempt, "kind": kind, "signature": sig,
            "hash": ledger.sig_hash(sig), "example": reason, "evidence": "", "entry_id": entry_id, "count": 1,
            "at": "2026-11-26T00:00:00+0000"}


class ProposalsTest(unittest.TestCase):
    def test_a_practice_red_of_an_existing_entry_is_covered(self):
        rows = [row("r1", "a", "practice: project.no-print at src/a.py:2: print(1)", entry_id="project.no-print"),
                row("r2", "b", "practice: project.no-print at src/b.py:9: print(1)", entry_id="project.no-print")]
        self.assertEqual(ledger.proposals([{"id": "project.no-print", "origin": "review"}], rows), [])
        self.assertEqual(len(ledger.proposals([], rows)), 1, "an entry that is gone no longer covers it")

    def test_a_measure_red_is_covered_by_its_measure(self):
        reason = "measure warn:project.todo: 0 → 1 (better: lower, tolerance 0)"
        ctx = {"unit": {"run": "r1", "id": "a"}, "attempt": 1}
        v = {"verdict": "red", "reason": reason, "at": "t",
             "measures": {"warn:project.todo": {"status": "worse", "reason": reason}}}
        tagged = ledger.rows_of(ctx, v, "p")
        self.assertEqual([r["entry_id"] for r in tagged], ["measure:warn:project.todo"])
        rows = tagged + [dict(tagged[0], unit="b")]
        self.assertEqual(ledger.proposals([], rows), [])
        self.assertEqual(len(ledger.proposals([], [dict(r, entry_id="") for r in rows])), 1)

    def test_process_reds_are_not_proposed(self):
        rows = [row("r1", "a", "uncommitted changes"), row("r1", "b", "uncommitted changes"),
                row("r1", "c", "HEAD does not contain the base 1a2b3c4d5e6f"),
                row("r1", "d", "HEAD does not contain the base 9f8e7d6c5b4a")]
        self.assertEqual(ledger.proposals([], rows), [])

    def test_the_same_unit_twice_is_one_unit_and_runs_count_apart(self):
        rows = [row("r1", "a", "check x failed (exit 1)"), row("r1", "a", "check x failed (exit 2)", attempt=2)]
        self.assertEqual(ledger.proposals([], rows), [])
        found = ledger.proposals([], rows + [row("r2", "a", "check x failed (exit 3)")])
        self.assertEqual([(p["count"], p["units"]) for p in found], [(3, ["r1/a", "r2/a"])])


class GateLedgerTest(Case):
    adapter = adapter()

    def setUp(self):
        super().setUp()
        r = self.f.plan([unit("a", ["src/a/**"]), unit("b", ["src/b/**"])])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.prompts = {d["unit"]: d["prompt"] for d in self.f.dispatch()["dispatch"]}
        self.base = json.loads(Path(self.prompts["a"].split()[1]).read_text())["base"]

    def red(self, uid, rc, wt=None):
        wt = wt or self.f.worker(self.base)
        self.f.commit(wt, f"src/{uid}/rc.txt", f"{rc}\n")
        r = self.f.gate(wt, self.prompts[uid])
        self.assertEqual(r.returncode, 0, r.stderr)
        v = self.f.verdict(uid)
        self.assertEqual(v["verdict"], "red", v)
        self.assertIn(f"(exit {rc})", v["reason"])
        return wt

    def propose(self, *more):
        r = self.f.lng("practice", "propose", "--root", str(self.f.integ), "--json", *more)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return json.loads(r.stdout)

    def test_the_same_red_reason_in_two_units_is_one_proposal(self):
        wt = self.red("a", 3)
        self.red("a", 5, wt)
        self.assertEqual(self.propose(), [], "one unit, red twice, is not a class")
        self.red("b", 4)
        found = self.propose()
        self.assertEqual(len(found), 1, found)
        p = found[0]
        self.assertEqual((p["units"], p["count"]), (["r1/a", "r1/b"], 3))
        self.assertEqual(p["hash"], ledger.sig_hash(p["signature"]))
        self.assertTrue(all("check rc failed" in ex["reason"] for ex in p["examples"]))
        self.assertIn("similar", p)
        self.assertEqual(self.propose("--min", "3"), [])

    def test_a_draft_is_refused_until_filled_and_then_covers_its_signature(self):
        self.red("a", 3)
        self.red("b", 4)
        h = self.propose()[0]["hash"]
        draft = self.f.tmp / "drafts" / "rc-file.md"
        r = self.f.lng("practice", "draft", h, "--out", str(draft), "--root", str(self.f.integ))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        meta = json.loads(draft.read_text().split("---\n")[1])
        self.assertIn(f"ledger:{h}", meta["origin"])
        self.assertIn("r1/a", meta["origin"])
        self.assertEqual(meta["occurrences"], 2)
        self.assertIn("check rc failed", draft.read_text())

        r = self.f.lng("practice", "verify", "--file", str(draft), "--root", str(self.f.integ))
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("refused", r.stdout)
        draft.write_text(filled(draft.read_text()))
        r = self.f.lng("practice", "verify", "--file", str(draft), "--root", str(self.f.integ))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("pass", r.stdout)

        layer = self.f.integ / ".claude/lng/practice"
        layer.mkdir(parents=True)
        (layer / "rc-file.md").write_text(draft.read_text())
        self.assertEqual(self.propose(), [], "an entry drafted from the signature covers it")
        r = self.f.lng("practice", "verify", "--file", str(layer / "rc-file.md"), "--root", str(self.f.integ))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        r = self.f.lng("practice", "verify", "--file", str(draft), "--root", str(self.f.integ))
        self.assertEqual(r.returncode, 1, "a second file with the same id is refused")
        self.assertIn("already used", r.stdout)

    def test_a_draft_that_fails_verify_is_refused(self):
        self.red("a", 3)
        self.red("b", 4)
        h = self.propose()[0]["hash"]
        draft = self.f.tmp / "d.md"
        self.assertEqual(self.f.lng("practice", "draft", h, "--out", str(draft), "--root", str(self.f.integ))
                         .returncode, 0)
        text = filled(draft.read_text()).replace("rc = 3\n", "no match here\n")
        draft.write_text(text)
        r = self.f.lng("practice", "verify", "--file", str(draft), "--root", str(self.f.integ))
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("fail", r.stdout)
        self.assertIn("refused", r.stdout)

    def test_an_unwritable_ledger_does_not_change_the_verdict(self):
        (self.f.home / "ledger.sqlite").mkdir(parents=True)
        self.red("a", 3)
        self.assertEqual(self.f.verdict("a")["attempt"], 1)
        log = (self.f.home / "gate.log").read_text()
        self.assertIn('"ledger": "error"', log)


class PracticeFindingsTest(Case):
    """Reds of the practice step are tagged with their entry, so propose leaves them out; warn findings count too."""

    def setUp(self):
        from test_practice_gate import entry
        super().setUp()
        layer = self.f.integ / ".claude/lng/practice"
        layer.mkdir(parents=True)
        (layer / "no-print.md").write_text(entry())
        (layer / "todo.md").write_text(entry(uid="project.todo", regex=r"\bTODO\b", severity="warn",
                                             before="# TODO later\n", after="# done\n", problem="Untracked."))
        sh(self.f.integ, "git", "add", "-A")
        sh(self.f.integ, "git", "commit", "-qm", "practice layer")
        r = self.f.plan([unit(u, [f"src/{u}/**"]) for u in "abc"])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.prompts = {d["unit"]: d["prompt"] for d in self.f.dispatch()["dispatch"]}
        self.base = json.loads(Path(self.prompts["a"].split()[1]).read_text())["base"]

    def stop(self, uid, text):
        wt = self.f.worker(self.base)
        self.f.commit(wt, f"src/{uid}/x.py", text)
        self.assertEqual(self.f.gate(wt, self.prompts[uid]).returncode, 0)
        return self.f.verdict(uid)

    def test_practice_reds_are_covered_and_findings_are_recorded(self):
        self.assertEqual(self.stop("a", "def f():\n    print(1)\n")["verdict"], "red")
        self.assertEqual(self.stop("b", "def g():\n    print(2)\n    print(3)\n")["verdict"], "red")
        self.stop("c", "# TODO later\n")  # green, or red by the warn ratchet where measures exist
        rows = ledger.read(ledger.project_key(self.f.integ), self.f.home / "ledger.sqlite")
        self.assertEqual(sorted((r["unit"], r["kind"], r["entry_id"], r["count"]) for r in rows
                                if r["entry_id"].startswith("project.") and (r["unit"] != "c" or r["kind"] == "finding")),
                         [("a", "finding", "project.no-print", 1), ("a", "red", "project.no-print", 1),
                          ("b", "finding", "project.no-print", 2), ("b", "red", "project.no-print", 1),
                          ("c", "finding", "project.todo", 1)])
        r = self.f.lng("practice", "propose", "--root", str(self.f.integ), "--json")
        self.assertEqual((r.returncode, json.loads(r.stdout)), (0, []), r.stderr)


class FinishTest(unittest.TestCase):
    """gate.finish gives the same verdict whether the ledger works or not."""

    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.tmp = Path(self.t.name)
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        sh(self.repo, "git", "init", "-q", "-b", "main")
        sh(self.repo, "git", "-c", "user.email=t@example.invalid", "-c", "user.name=t", "commit", "-q",
           "--allow-empty", "-m", "init")
        self.base = sh(self.repo, "git", "rev-parse", "HEAD")
        patcher = mock.patch.object(common, "HOME", self.tmp / "home")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.t.cleanup)

    def finish(self, attempt=1):
        unit_dir = self.tmp / "home" / "runs" / "r" / "units"
        unit_dir.mkdir(parents=True, exist_ok=True)
        ctx = {"unit": {"run": "r", "id": "u", "base": self.base, "forbidden_roots": [str(self.repo)]},
               "unit_dir": unit_dir, "lang": "en", "attempt": attempt}
        red = {"run": "r", "unit": "u", "attempt": attempt, "at": "2026-11-26T00:00:00+0000", "verdict": "red",
               "reason": "check x failed: make test (exit 2)", "evidence": "boom", "scope": "s"}
        with mock.patch.object(gate, "evaluate", return_value=dict(red)):
            v = gate.finish(ctx, {"agent_id": "a1"})
        saved = json.loads((unit_dir / "u.verdict.json").read_text())
        return v, saved

    def test_a_working_ledger_records_and_leaves_the_verdict(self):
        v, saved = self.finish()
        self.assertEqual((v["verdict"], v["reason"]), ("red", "check x failed: make test (exit 2)"))
        rows = ledger.read(ledger.project_key(self.repo))
        self.assertEqual([(r["kind"], r["unit"], r["signature"]) for r in rows],
                         [("red", "u", "check x failed: make test (exit )")])

    def test_a_ledger_that_fails_in_any_way_gives_the_same_verdict(self):
        _, good = self.finish()
        (self.tmp / "home" / "ledger.sqlite").unlink()
        (self.tmp / "home" / "ledger.sqlite").mkdir()
        _, saved = self.finish()
        self.assertEqual(saved, good)
        for broken in (mock.patch.object(ledger, "write", side_effect=RuntimeError("disk full")),
                       mock.patch.object(ledger, "sqlite3", None),
                       mock.patch.object(ledger, "project_key", side_effect=OSError("no git"))):
            with broken:
                _, saved = self.finish()
            self.assertEqual(saved, good)
        with mock.patch.object(common, "trace", side_effect=OSError("read-only")), \
                mock.patch.object(ledger, "write", side_effect=RuntimeError("x")):
            _, saved = self.finish()
        self.assertEqual(saved, good)

    def test_the_exhausted_attempt_has_the_same_signature(self):
        for n in (1, 2, 3):
            v, _ = self.finish(attempt=n)
            if n == 2:
                skipped = {"for": {"attempt": 2, "at": v["at"], "head": None}, "status": "skipped", "reason": "x"}
                (self.tmp / "home/runs/r/units/u.advice.json").write_text(json.dumps([skipped]))
        self.assertEqual(v["verdict"], "exhausted")
        rows = ledger.read(ledger.project_key(self.repo))
        self.assertEqual({r["hash"] for r in rows}, {rows[0]["hash"]})
        self.assertEqual([r["attempt"] for r in rows], [1, 2, 3])


class ConcurrencyTest(unittest.TestCase):
    def test_writers_in_several_processes_do_not_fail(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "home" / "ledger.sqlite"
            code = (
                "import sys\n"
                f"sys.path.insert(0, {str(SCRIPTS)!r})\n"
                "from lng import practice_ledger as l\n"
                "who = sys.argv[1]\n"
                "for i in range(60):\n"
                "    sig = l.signature(f'check {who} failed (exit {i})')\n"
                "    l.write([{'project': 'p', 'run': 'r', 'unit': who, 'attempt': i + 1, 'kind': 'red',\n"
                "              'signature': sig, 'hash': l.sig_hash(sig), 'example': 'x', 'at': 't'}],\n"
                f"            {str(path)!r})\n")
            procs = [subprocess.Popen([sys.executable, "-I", "-c", code, f"w{n}"], stderr=subprocess.PIPE,
                                      text=True, env={**os.environ, "LNG_HOME": str(Path(tmp) / "home")})
                     for n in range(4)]
            errors = [(p.wait(timeout=120), p.stderr.read()) for p in procs]
            for p in procs:
                p.stderr.close()
            self.assertEqual([e for e in errors if e[0]], [])
            self.assertEqual(len(ledger.read("p", path)), 240)


if __name__ == "__main__":
    unittest.main()
