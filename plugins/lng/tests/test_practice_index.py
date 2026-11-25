import json
import sqlite3
import unittest
from pathlib import Path

from fixture import sh, unit
from test_practice import PracticeCase, base_entries, base_for, entry, own

from lng import graph  # noqa: E402  (test_practice puts scripts/ on sys.path)

WAIT = "lng.wait-without-timeout"
RU_PROBLEM = ("## Problem\n\nОжидание без таймаута вешает проверку: сервис ждёт ответа вечно.\n\n"
              "## Before\n\n```py file=src/x.py\nprint('ждём')\n```\n\n"
              "## After\n\n```py file=src/x.py\nreturn 1\n```\n\n"
              "## Checklist\n\n- Есть ли таймаут у каждого ожидания?\n")


def layer_files():
    return {
        "a.md": entry(uid="project.zeta"),
        "b.md": entry(uid="project.alpha", severity="warn"),
        "c.md": entry(uid="project.beta", engine="review", severity="review", rule=None, languages=["any"],
                      body="## Problem\n\nRaw SQL strings.\n\n## Before\n\n```py file=src/x.py\nq = 'a' + b\n```\n\n"
                           "## After\n\n```py file=src/x.py\nq = bind(b)\n```\n\n## Checklist\n\n- Is SQL bound?\n"),
        "d.md": entry(uid="project.rusty", languages=["rust"], paths=["crates/**"], file="crates/x.rs",
                      body="## Problem\n\nRust only.\n\n## Before\n\n```rs file=crates/x.rs\nprint(1)\n```\n\n"
                           "## After\n\n```rs file=crates/x.rs\nok()\n```\n\n## Checklist\n\n- Rusty check?\n"),
        "ru.md": entry(uid="project.ru-timeout", title="ожидание без таймаута", severity="warn", body=RU_PROBLEM),
    }


class IndexCase(PracticeCase):
    def setUp(self):
        super().setUp()
        self.layer(layer_files())

    def run_practice(self, *args, no_fts=False):
        env = dict(self.f.env, LNG_NO_FTS="1") if no_fts else self.f.env
        old, self.f.env = self.f.env, env
        try:
            return self.practice(*args)
        finally:
            self.f.env = old

    def ids(self, *args, no_fts=False):
        r = self.run_practice(*args, "--json", no_fts=no_fts)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return [e["id"] for e in json.loads(r.stdout)], r.stderr

    def index(self):
        r = self.practice("index")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return Path(r.stdout.split()[1].rstrip(","))


class IndexTest(IndexCase):
    def test_index_has_the_schema_and_its_digest(self):
        path = self.index()
        self.assertEqual(path.parent, self.f.home / "practice")
        con = sqlite3.connect(path)
        self.assertEqual(con.execute("SELECT schema_version, digest FROM meta").fetchall(), [(1, path.stem)])
        count = len(base_entries()) + len(layer_files())
        self.assertEqual(con.execute("SELECT count(*) FROM entries").fetchone()[0], count)
        self.assertEqual(con.execute("SELECT count(*) FROM entries_fts").fetchone()[0], count)
        self.assertEqual(list(path.parent.glob("*.sqlite*")), [path])
        self.assertEqual(list(path.parent.glob("*.tmp")), [])

    def test_a_changed_entry_rebuilds_the_index(self):
        first = self.index()
        self.assertEqual(self.ids("search", "prints")[0], ["project.alpha", "project.zeta"])
        self.layer({"a.md": entry(uid="project.zeta", title="no echo",
                                  body="## Problem\n\nEchoes leak.\n\n## Before\n\n```py file=src/x.py\nprint(1)\n```"
                                       "\n\n## After\n\n```py file=src/x.py\nreturn 1\n```\n\n## Checklist\n\n- ok?\n")})
        hits, _ = self.ids("search", "echoes")
        self.assertEqual(hits, ["project.zeta"])
        self.assertEqual(self.ids("search", "prints")[0], ["project.alpha"])
        second = self.index()
        self.assertNotEqual(first, second)
        self.assertTrue(first.exists() and second.exists())
        con = sqlite3.connect(second)
        self.assertEqual(con.execute("SELECT digest FROM meta").fetchone()[0], second.stem)
        self.assertEqual(con.execute("SELECT title FROM entries WHERE id = 'project.zeta'").fetchone()[0], "no echo")

    def test_a_corrupt_index_is_rebuilt(self):
        path = self.index()
        path.chmod(0o644)
        path.write_bytes(b"not a database")
        self.assertEqual(self.ids("search", "prints")[0], ["project.alpha", "project.zeta"])
        self.assertEqual(sqlite3.connect(path).execute("SELECT digest FROM meta").fetchone()[0], path.stem)

    def test_search_takes_any_text_without_fts_syntax_errors(self):
        for query in ("up --wait-timeout", 'compose "up', "AND OR NOT", "x:y* NEAR(", ""):
            with self.subTest(query):
                r = self.practice("search", query)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.ids("search", "up --wait-timeout")[0], [WAIT])
        self.assertEqual(self.ids("search", "compose", "wait")[0], [WAIT])


class FallbackTest(IndexCase):
    def test_scan_gives_the_same_for_result_with_a_notice(self):
        for paths in (["src/x.py"], ["src/**"], ["crates/x.rs"], ["ci/up.sh"], ["docs/a.txt"], ["src/x.py", "crates/a.rs"]):
            with self.subTest(paths):
                fts, notice = self.ids("for", *paths)
                scan, scan_notice = self.ids("for", *paths, no_fts=True)
                self.assertEqual(scan, fts)
                self.assertEqual(notice, "")
                self.assertIn("LNG_NO_FTS=1", scan_notice)
                self.assertEqual(len(scan_notice.strip().splitlines()), 1)
        got = self.ids("for", "src/x.py")[0]
        self.assertEqual(own(got), ["project.zeta", "project.alpha", "project.ru-timeout", "project.beta"])
        self.assertEqual([i for i in got if i.startswith("lng.")], base_for("src/x.py"))
        self.assertIn(WAIT, got)

    def test_scan_search_finds_the_same_entries(self):
        for query in ("prints", "print leak", "compose wait", "таймаут", "bind"):
            with self.subTest(query):
                fts, _ = self.ids("search", query)
                scan, notice = self.ids("search", query, no_fts=True)
                self.assertTrue(fts, query)
                self.assertEqual(sorted(scan), sorted(fts))
                self.assertIn("scanning", notice)
        self.assertEqual(self.ids("search", "nothing-like-this")[0], [])
        self.assertEqual(own(self.ids("search", "print leak", no_fts=True)[0]), ["project.alpha", "project.zeta"])

    def test_an_unusable_index_dir_falls_back_to_the_scan(self):
        expected = self.ids("for", "src/x.py")[0], self.ids("search", "prints")[0]
        for p in sorted((self.f.home / "practice").glob("*"), reverse=True):
            p.unlink() if p.is_file() else p.rmdir()
        (self.f.home / "practice").rmdir()
        (self.f.home / "practice").write_text("not a dir")
        got = self.ids("for", "src/x.py"), self.ids("search", "prints")
        self.assertEqual((got[0][0], got[1][0]), expected)
        for _, notice in got:
            self.assertEqual(len(notice.strip().splitlines()), 1, notice)
            self.assertIn("cannot use", notice)

    def test_index_without_fts_fails_with_the_notice(self):
        r = self.run_practice("index", no_fts=True)
        self.assertEqual(r.returncode, 1)
        self.assertIn("LNG_NO_FTS=1", r.stderr)
        self.assertEqual(list((self.f.home / "practice").glob("*.sqlite")), [])

    def test_cyrillic_search(self):
        for no_fts in (False, True):
            for query in ("таймаут", "ТАЙМАУТА", "ожидание таймаут", "ждём"):
                with self.subTest(query=query, no_fts=no_fts):
                    self.assertEqual(self.ids("search", query, no_fts=no_fts)[0], ["project.ru-timeout"])
            self.assertEqual(self.ids("search", "таймаут rust", no_fts=no_fts)[0], [])

    def test_search_applies_practice_off(self):
        path = self.f.repo / ".claude/lng.json"
        path.write_text(json.dumps({"version": 1, "checks": {}, "practice": {
            "off": [{"id": WAIT, "reason": "no compose"}]}}))
        self.assertNotIn(WAIT, self.ids("search", "compose")[0])


class ContractTest(IndexCase):
    def setUp(self):
        super().setUp()
        self.layer(layer_files(), root=self.f.integ)

    def commit_layer(self, files=None):
        if files:
            self.layer(files, root=self.f.integ)
            self.layer(files)
        sh(self.f.integ, "git", "add", "-A")
        sh(self.f.integ, "git", "commit", "-qm", "practice")

    def contracts(self, units):
        r = self.f.plan(units)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return {d["unit"]: json.loads(Path(d["prompt"].splitlines()[0].split()[1]).read_text())
                for d in self.f.dispatch()["dispatch"]}

    def test_the_contract_lists_the_entries_for_its_scope(self):
        self.commit_layer()
        c = self.contracts([unit("a", ["src/**"]), unit("b", ["crates/**"]), unit("c", ["docs/a.txt"])])
        expected, _ = self.ids("for", "src/**")
        self.assertEqual([e["id"] for e in c["a"]["practice"]["entries"]], expected[:graph.PRACTICE_CAP])
        self.assertEqual(c["a"]["practice"]["more"], expected[graph.PRACTICE_CAP:])
        zeta = next(e for e in c["a"]["practice"]["entries"] if e["id"] == "project.zeta")
        self.assertEqual(zeta, {"id": "project.zeta", "title": "no print", "severity": "error",
                                "after": "def f():\n    return 1\n"})
        self.assertEqual(own(e["id"] for e in c["b"]["practice"]["entries"]), ["project.rusty"])
        self.assertIn(WAIT, [e["id"] for e in c["b"]["practice"]["entries"]])
        self.assertEqual(own(e["id"] for e in c["c"]["practice"]["entries"]), [])
        self.assertEqual([e["id"] for e in c["c"]["practice"]["entries"]], base_for("docs/a.txt"))

    def test_the_contract_caps_entries_and_truncates_after(self):
        long_after = "".join(f"x{i} = {i}\n" for i in range(60))
        many = {f"m{i:02}.md": entry(uid=f"project.m{i:02}", after=long_after) for i in range(14)}
        self.commit_layer(many)
        c = self.contracts([unit("a", ["src/**"])])["a"]["practice"]
        ids = [e["id"] for e in c["entries"]] + c["more"]
        expected, _ = self.ids("for", "src/**")
        self.assertEqual(ids, expected)
        self.assertEqual(len(c["entries"]), graph.PRACTICE_CAP)
        self.assertEqual(len(c["more"]), len(expected) - graph.PRACTICE_CAP)
        m = next(e for e in c["entries"] if e["id"] == "project.m00")
        lines = m["after"].splitlines()
        self.assertEqual(len(lines), 41)
        self.assertEqual(lines[:2], ["x0 = 0", "x1 = 1"])
        self.assertEqual(lines[-1], "... (20 more lines)")

    def test_retry_keeps_practice_and_attempts(self):
        self.commit_layer()
        c = self.contracts([unit("a", ["src/**"])])["a"]
        attempts = self.f.home / "runs/r1/units/a.attempts"
        attempts.write_text("2")
        r = self.f.lng("retry", "--run", "r1", "--unit", "a")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        again = json.loads((self.f.home / "runs/r1/units/a.json").read_text())
        self.assertEqual(again["practice"], c["practice"])
        self.assertEqual(attempts.read_text(), "2")

    def test_final_prints_checklists_for_the_changed_files(self):
        self.commit_layer()
        self.assertEqual(self.f.plan([unit("a", ["src/**"])]).returncode, 0)
        self.f.commit(self.f.integ, "src/x.py", "x = 1\n")
        self.f.commit(self.f.integ, "src/y.py", "y = 1\n")
        r = self.f.lng("final", "--run", "r1")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        lines = r.stdout.splitlines()
        self.assertTrue(lines[0].startswith("final: red"), r.stdout)
        self.assertIn("checklists for the 2 changed files", r.stdout)
        shown = [line.split()[1] for line in lines if line.split()[:1] in (["error"], ["warn"], ["review"])]
        self.assertEqual(own(shown), sorted(["project.zeta", "project.alpha", "project.beta", "project.ru-timeout"]))
        self.assertEqual([i for i in shown if i.startswith("lng.")], sorted(set(base_for("src/x.py", "src/y.py"))))
        self.assertIn("- Is SQL bound?", r.stdout)
        self.assertIn("- Does every `compose up` that uses `--wait` also set `--wait-timeout`?", r.stdout)
        self.assertNotIn("Rusty check?", r.stdout)
        final = json.loads((self.f.home / "runs/r1/final.json").read_text())
        self.assertEqual([c["id"] for c in final["checklists"]], shown)

    def test_final_without_matching_files_prints_no_checklists(self):
        self.commit_layer()
        self.assertEqual(self.f.plan([unit("a", ["docs/**"])]).returncode, 0)
        self.f.commit(self.f.integ, "docs/a.txt", "x\n")
        r = self.f.lng("final", "--run", "r1")
        self.assertNotIn("checklists", r.stdout)
        self.assertEqual(len(r.stdout.strip().splitlines()), 1, r.stdout)


if __name__ == "__main__":
    unittest.main()
