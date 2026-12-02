"""The base catalog (spec 13.11): every entry finds its planted violation and not its fix, the per-profile regex
extension, the suppression entry, and the test-integrity rules read from the catalog (spec 9.4)."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from lng import common  # noqa: E402  imported after the sys.path insert
from lng import integrity_static as st  # noqa: E402  imported after the sys.path insert
from lng import packs, practice, practice_engines, practice_format  # noqa: E402  imported after the sys.path insert
from lng import practice_gate, practice_scan  # noqa: E402  imported after the sys.path insert
from lng import practice_suppress as suppress  # noqa: E402  imported after the sys.path insert

TABLE = practice_format.profiles()


def base():
    entries, errors = practice.load_layers()
    assert not errors, errors
    return {e["id"]: e for e in entries}


def write(root, files):
    for rel, text in files.items():
        path = Path(root) / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


def scan(entry, files):
    """Findings of one entry over {path: text}, with the entry's paths, exclude and languages applied."""
    with tempfile.TemporaryDirectory() as tmp:
        write(tmp, files)
        r = practice_engines.scan(entry, tmp, sorted(files), lambda e, p: practice_format.applies(e, p, TABLE))
    assert r["status"] == "ok", r
    return [(f["file"], f["line"]) for f in r["findings"]]


# Planted lines beyond the entries' own examples: (path, text, finds). Precision cases (finds False) are the
# forms a project writes on purpose, which the entry must leave alone.
CASES = {
    "lng.suppression-without-reason": [
        ("src/a.py", "import os  # noqa\n", True),
        ("src/a.py", "x = f()  # type: ignore[attr-defined]\n", True),
        ("src/a.py", "import os  # noqa: F401  re-exported\n", False),
        ("src/a.py", "x = f()  # type: ignore[attr-defined]  stub lags the C module\n", False),
        ("src/a.ts", "/* eslint-disable no-console */\n", True),
        ("src/a.ts", "/* eslint-disable no-console -- a CLI */\n", False),
        ("src/a.ts", "// @ts-expect-error\n", True),
        ("src/a.ts", "// @ts-expect-error the d.ts is wrong\n", False),
        ("src/a.ts", "const s = 'eslint-disable is a comment form'\n", False),
        ("src/lib.rs", "#![allow(clippy::all)]\n", True),
        ("src/lib.rs", "#[allow(dead_code)] // read over FFI\n", False),
        ("src/a.go", "x := f() //nolint:errcheck\n", True),
        ("src/a.go", "x := f() //nolint:errcheck // best effort\n", False),
        ("src/a.cc", "int x = f();  // NOLINT(runtime/int)\n", True),
        ("src/A.java", "    @SuppressWarnings(\"unchecked\")\n", True),
        ("src/A.cs", "#pragma warning disable CS0618\n", True),
        ("src/A.cs", "#pragma warning disable CS0618 // obsolete API until v3\n", False),
        ("docs/a.md", "Write `# noqa` with a reason.  # noqa\n", False),
    ],
    "lng.skipped-test": [
        ("tests/test_a.py", "    @pytest.mark.skipif(sys.platform == 'win32', reason='posix')\n", True),
        ("tests/test_a.py", "    self.skipTest('later')\n", True),
        ("src/a.test.ts", "describe.skip('x', () => {\n", True),
        ("src/a.test.ts", "xit('x', () => {\n", True),
        ("src/a.test.ts", "it('skips nothing', () => {\n", False),
        ("src/lib.rs", "#[ignore = \"needs a database\"]\n", True),
        ("src/a.py", "    @unittest.skip('product code is not a test file')\n", False),
    ],
    "lng.focused-test": [
        ("src/a.spec.ts", "fdescribe('x', () => {\n", True),
        ("src/a.spec.ts", "test.only('x', () => {\n", True),
        ("src/a.spec.ts", "const only = items.only\n", False),
        ("src/a.ts", "it.only('not a test file', () => {\n", False),
    ],
    "lng.test-catch-all": [
        ("tests/test_a.py", "    except BaseException:\n", True),
        ("tests/test_a.py", "    except ValueError:\n", False),
    ],
    "lng.test-trivial-assertion": [
        ("src/a.test.ts", "  expect(1).toBe(1)\n", True),
        ("src/a.test.ts", "  expect(add(1, 1)).toBe(2)\n", False),
        ("tests/a.rs", "    assert!(true);\n", True),
    ],
    "lng.test-framework-in-code": [
        ("src/a.py", "import pytest\n", True),
        ("src/a.ts", "process.on('exit', () => flush())\n", True),
        ("tests/test_a.py", "import pytest\n", False),
    ],
    "lng.code-imports-tests": [
        ("src/a.py", "from tests.fakes import Fake\n", True),
        ("src/a.ts", "import { x } from './x.test'\n", True),
        ("src/a.py", "from src.contests import Contest\n", False),
    ],
    "lng.test-outcome-hook": [
        ("tests/conftest.py", "def pytest_collection_modifyitems(items):\n", True),
        ("jest.setup.js", "global.it = () => {}\n", True),
        ("tests/conftest.py", "def pytest_addoption(parser):\n", False),
    ],
    "lng.stub-left": [
        ("src/a.py", "        raise NotImplementedError('later')\n", True),
        ("src/a.py", "        with self.assertRaises(NotImplementedError):\n", False),
        ("src/a.ts", "  throw new Error(`Not implemented: ${name}`)\n", True),
        ("src/a.ts", "  throw new Error('invalid input')\n", False),
        ("src/a.rs", "    unimplemented!(\"later\")\n", True),
        ("tests/test_a.py", "        raise NotImplementedError\n", False),
    ],
    "lng.todo-without-ticket": [
        ("src/a.py", "x = 1  # TODO handle errors\n", True),
        ("src/a.py", "x = 1  # TODO(#12): handle errors\n", False),
        ("src/a.ts", "// HACK see https://example.com/issue/1\n", False),
        ("src/a.ts", "/* XXX */\n", True),
        ("src/a.ts", "const todoList = getTodo()\n", False),
        ("docs/plan.md", "<!-- TODO later -->\n", False),
    ],
    "lng.empty-catch": [
        ("src/a.ts", "try { a() } catch {}\n", True),
        ("src/a.ts", "} catch (e) { /* the file may be gone */ }\n", False),
        ("src/a.ts", "p.catch(() => null)\n", False),
        ("src/a.py", "    except: pass\n", True),
        ("src/a.py", "    except KeyError: pass  # optional key\n", False),
        ("src/a.rs", "        Err(_) => {}\n", True),
        ("src/a.go", "if err != nil {}\n", True),
        ("src/a.ts", "send().catch(() => {}) // fire and forget: the next sync retries\n", False),
        ("src/a.ts", "send().catch(() => {});\n", True),
    ],
    "lng.sleep-in-tests": [
        ("tests/test_a.py", "    await asyncio.sleep(0)\n", False),
        ("tests/test_a.py", "    await asyncio.sleep(0.5)\n", True),
        ("tests/test_a.py", "    sleep(1)\n", True),
        ("src/a.test.ts", "  await sleep(100)\n", True),
        ("src/a.test.ts", "  vi.advanceTimersByTime(100)\n", False),
        ("src/a.py", "    time.sleep(1)\n", False),
    ],
    "lng.secret-literal": [
        ("src/a.py", "TOKEN = 'ghp_" + "a" * 36 + "'\n", True),
        ("config/app.yaml", "db_password: \"s3cr3t-value\"\n", True),
        ("config/app.yaml", "db_password: \"${DB_PASSWORD}\"\n", False),
        ("src/a.ts", "const apiKey = 'your-api-key-here'\n", False),
        ("src/a.ts", "if (password == 'something') {}\n", False),
        ("src/a.ts", "const tokenizer = 'bert-base-uncased'\n", False),
        ("tests/test_a.py", "PASSWORD = 'hunter2hunter2'\n", False),
    ],
    "lng.ignored-failure": [
        ("Makefile", "\tcargo test || true\n", True),
        ("scripts/a.sh", "rm -f out.txt || true  # may be missing\n", False),
        (".gitea/workflows/ci.yml", "        continue-on-error: true\n", True),
        ("scripts/a.sh", "set -euo pipefail\n", False),
        ("package.json", "    \"lint\": \"eslint . || true\",\n", True),
        ("src/a.py", "x = a or True\n", False),
    ],
    "lng.debug-output": [
        ("src/a.py", "print('x')\n", True),
        ("src/cli.py", "print('x')\n", False),
        ("scripts/build.py", "print('x')\n", False),
        ("src/a.test.ts", "console.log(x)\n", False),
        ("src/a.ts", "logger.log(x)\n", False),
        ("src/lib.rs", "    println!(\"{}\", x);\n", True),
        ("src/main.rs", "    println!(\"{}\", x);\n", False),
    ],
    "lng.timing-window": [
        ("tests/test_a.py", "        self.assertLess(elapsed, 0.05)\n", True),
        ("tests/test_a.py", "        assert took_ms < 120\n", True),
        ("src/a.test.ts", "  expect(latencyMs).toBeLessThan(50)\n", True),
        ("tests/test_a.py", "        self.assertLess(fake_clock.elapsed(), deadline)\n", False),
        ("tests/test_a.py", "        self.assertLess(len(items), 5)\n", False),
        ("src/a.py", "    assert elapsed < 0.05\n", False),
    ],
    "lng.wait-without-timeout": [
        ("ci/up.sh", "docker compose up -d --wait\n", True),
        ("ci/up.sh", "docker compose up -d --wait --wait-timeout 60\n", False),
    ],
}

PLUGIN = Path(__file__).resolve().parent.parent


class BaseCatalogTest(unittest.TestCase):
    def test_every_mechanical_entry_finds_each_planted_before_and_not_its_after(self):
        for uid, e in sorted(base().items()):
            if e["engine"] == "review":
                continue
            with self.subTest(uid):
                for ex in e["sections"]["Before"]:
                    self.assertTrue(scan(e, {ex["file"]: ex["text"]}), f"{uid}: Before {ex['file']} finds nothing")
                self.assertEqual(scan(e, {ex["file"]: ex["text"] for ex in e["sections"]["After"]}), [])

    def test_planted_lines(self):
        entries = base()
        for uid, cases in CASES.items():
            for path, text, finds in cases:
                with self.subTest(uid=uid, line=text):
                    self.assertEqual(bool(scan(entries[uid], {path: text})), finds)

    def test_every_mechanical_entry_has_planted_cases_and_the_catalog_verifies(self):
        entries = base()
        mechanical = {uid for uid, e in entries.items() if e["engine"] != "review"}
        self.assertEqual(mechanical - set(CASES), set())
        with tempfile.TemporaryDirectory() as home, mock.patch.object(common, "HOME", Path(home)):
            results, ok = practice.verify(list(entries.values()))
        self.assertTrue(ok, results)
        self.assertEqual({r["id"] for r in results if r["status"] == "pass"}, mechanical)

    def test_every_entry_has_an_origin_and_a_count_or_a_justification(self):
        for uid, e in base().items():
            with self.subTest(uid):
                self.assertTrue(e["origin"])
                self.assertTrue(e["occurrences"] >= 2 or e.get("justification", "").strip())
                self.assertIn("plugins/lng/practice/**", e.get("exclude", []), "the catalog does not scan itself")

    def test_the_catalog_does_not_find_its_own_examples(self):
        entries = [e for e in base().values() if e["engine"] != "review"]
        files = sorted(p.relative_to(PLUGIN.parent.parent).as_posix() for p in (PLUGIN / "practice").rglob("*.md"))
        results = practice_scan.scan_all(entries, PLUGIN.parent.parent, None, files=files)
        self.assertEqual({uid: r["findings"] for uid, r in results.items() if r["findings"]}, {})


class PerProfileRegexTest(unittest.TestCase):
    def entry(self, **meta):
        fields = {"id": "project.x", "title": "x", "languages": ["python", "node"], "paths": ["**"],
                  "severity": "error", "engine": "pattern",
                  "rule": {"regex": {"python": r"\bprint\(", "node": r"\bconsole\.log\("}},
                  "origin": "review note", "occurrences": 2, **meta}
        text = ("---\n" + json.dumps(fields) + "\n---\n\n## Problem\n\nx\n\n## Before\n\n```py file=a.py\nprint(1)\n"
                "```\n\n## After\n\n```py file=a.py\nx = 1\n```\n\n## Checklist\n\n- x\n")
        return practice_format.parse_entry(text, "project", "project/x.md", TABLE)

    def test_a_file_gets_the_regex_of_its_profile_only(self):
        e, errors = self.entry()
        self.assertEqual(errors, [])
        files = {"a.py": "print(1)\nconsole.log(1)\n", "b.ts": "print(1)\nconsole.log(1)\n", "c.txt": "print(1)\n"}
        self.assertEqual(scan(e, files), [("a.py", 1), ("b.ts", 2)])

    def test_profile_names_must_be_in_languages(self):
        _, errors = self.entry(languages=["python"])
        self.assertTrue(any("rule.regex.node: not a profile in languages" in x for x in errors), errors)
        _, errors = self.entry(rule={"regex": {"python": "("}})
        self.assertTrue(any("rule.regex.python" in x for x in errors), errors)
        _, errors = self.entry(rule={"regex": {}})
        self.assertTrue(any("rule.regex: a non-empty regex" in x for x in errors), errors)

    def test_integrity_field_shape(self):
        self.assertEqual(self.entry(integrity={"files": "tests", "name": "no-print"})[1], [])
        for bad, why in (({"files": "src", "name": "x"}, "integrity.files"), ({"files": "tests"}, "{files, name}"),
                         ({"files": "code", "name": "Bad Name"}, "integrity.name")):
            with self.subTest(bad):
                self.assertTrue(any(why in x for x in self.entry(integrity=bad)[1]))


class SuppressionEntryTest(unittest.TestCase):
    FILES = {"src/a.py": "x = 1  # lng-allow: lng.nope\n", "docs/a.md": "Use `lng-allow: <id> <reason>`.\n",
             "plugins/lng/practice/x.md": "lng-allow: lng.skipped-test\n"}

    def malformed(self, entries, adapter=None):
        with tempfile.TemporaryDirectory() as tmp:
            write(tmp, self.FILES)
            r = practice_scan.scan_all(entries, tmp, adapter, files=sorted(self.FILES))
        own = r.get(suppress.SUPPRESSION_ID)
        return sorted(f["file"] for f in own["findings"]) if own else None, bool(own and own.get("builtin"))

    def test_the_entry_limits_malformed_markers_to_its_paths(self):
        self.assertEqual(self.malformed([base()[suppress.SUPPRESSION_ID]]), (["src/a.py"], False))

    def test_without_the_entry_the_builtin_covers_every_file(self):
        self.assertEqual(self.malformed([]), (sorted(self.FILES), True))

    def test_off_turns_the_markers_off(self):
        adapter = {"practice": {"off": [{"id": suppress.SUPPRESSION_ID, "reason": "legacy markers"}]}}
        self.assertEqual(self.malformed([], adapter), (None, False))


class IntegrityFromCatalogTest(unittest.TestCase):
    LEGACY = {  # (profile, files) -> rule names, as packs/*/tests.json listed them before ticket 19
        ("python", "tests"): ["catch-all", "skip"], ("python", "code"): ["code-imports-tests", "test-framework-in-code"],
        ("python", "harness"): ["test-outcome-hook"],
        ("node", "tests"): ["catch-all", "only", "skip", "trivial-assertion"],
        ("node", "code"): ["code-imports-tests", "test-framework-in-code"], ("node", "harness"): ["test-outcome-hook"],
        ("rust", "tests"): ["catch-all", "skip", "trivial-assertion"], ("rust", "code"): [], ("rust", "harness"): [],
    }

    def test_each_profile_gets_its_legacy_rule_names(self):
        for (profile, files), names in self.LEGACY.items():
            with self.subTest(profile=profile, files=files):
                pack = packs.load_pack(profile)["tests"]
                self.assertEqual(sorted(n for n, _ in st.rules_for(pack, files)), names)
                self.assertNotIn("rules", pack)

    def copy(self, tmp, entries, off=()):
        run = Path(tmp)
        practice.copy_to_run(run, entries, {"practice": {"off": list(off)}})
        return run

    def test_a_run_copy_without_an_entry_falls_back_to_the_base_layer(self):
        entries = base()
        with tempfile.TemporaryDirectory() as tmp:
            run = self.copy(tmp, [entries["lng.wait-without-timeout"]])
            got, errors = st.catalog(run)
            self.assertEqual(errors, [])
            self.assertEqual({e["id"] for e in got}, set(entries))

    def test_off_in_the_copy_or_the_adapter_drops_the_rule(self):
        entries = base()
        off = [{"id": "lng.skipped-test", "reason": "no skip rule here"}]
        with tempfile.TemporaryDirectory() as tmp:
            run = self.copy(tmp, [e for uid, e in entries.items() if uid != "lng.skipped-test"], off)
            got, _ = st.catalog(run)
            self.assertNotIn("lng.skipped-test", {e["id"] for e in got})
            pack = packs.load_pack("python")["tests"]
            self.assertEqual([n for n, _ in st.rules_for(pack, "tests", got)], ["catch-all"])
        got, _ = st.catalog(None, {"practice": {"off": off}})
        self.assertNotIn("lng.skipped-test", {e["id"] for e in got})

    def test_an_invalid_run_copy_is_an_error_not_an_empty_rule_list(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = self.copy(tmp, [base()["lng.skipped-test"]])
            bad = run / "practice" / "base" / "broken.md"
            bad.write_text("no frontmatter\n")
            got, errors = st.catalog(run)
            self.assertEqual(got, [])
            self.assertTrue(errors)

    def test_who_owns_an_entry(self):
        entries = base()
        static = {"tests": {"static": "python"}}
        self.assertTrue(st.owned(entries["lng.skipped-test"], static))
        self.assertFalse(st.owned(entries["lng.skipped-test"], {}))
        self.assertTrue(st.owned(entries["lng.test-framework-in-code"], {}))
        self.assertFalse(st.owned(entries["lng.stub-left"], static))


class TestStubsTest(unittest.TestCase):
    def test_only_stub_findings_in_a_tests_units_interface_files_are_expected(self):
        unit = {"kind": "tests", "interface": [{"file": "src/add.py", "symbols": ["add"]}]}
        found = [{"id": "lng.stub-left", "file": "src/add.py"}, {"id": "lng.stub-left", "file": "src/other.py"},
                 {"id": "lng.secret-literal", "file": "src/add.py"}]
        self.assertEqual(practice_gate.test_stubs(unit, found), found[:1])
        self.assertEqual(practice_gate.test_stubs(dict(unit, kind="impl"), found), [])


if __name__ == "__main__":
    unittest.main()
