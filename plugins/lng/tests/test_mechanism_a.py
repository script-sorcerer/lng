import json
import random
import shlex
import tempfile
import time
import unittest
from pathlib import Path

from fixture import sh, unit
from test_integrity import CALC, STUB, GateCase, packs, py, test_module

from lng import integrity_blind as blind  # noqa: E402
from lng import integrity_split as split  # noqa: E402

TEST_ADD = "    def test_add(self):\n        self.assertEqual(add(2, 3), 5)\n"
TEST_NEG = "    def test_neg(self):\n        self.assertEqual(add(-2, -3), -5)\n"


def tests_unit(done=("adds",), scope=("tests/test_add.py", "src/add.py", ".lng/trace/t.json"), **kw):
    return unit("t", list(scope), tests="required", kind="tests", done=list(done),
                interface=[{"file": "src/add.py", "signatures": ["def add(a, b)"]}], **kw)


def tool(name, **args):
    return {"type": "assistant", "message": {"role": "assistant",
                                             "content": [{"type": "tool_use", "id": "x", "name": name, "input": args}]}}


class TraceAndStubsTest(GateCase):
    def run_t(self, trace, body=TEST_ADD, stub=STUB, done=("adds",), extra=()):
        d = self.start([tests_unit(done)])["t"]
        wt = self.worktree(d)
        self.f.commit(wt, "src/add.py", stub)
        self.f.commit(wt, "tests/test_add.py", test_module("Add", body, "from src.add import add"))
        if trace is not None:
            self.f.commit(wt, ".lng/trace/t.json", json.dumps(trace))
        for rel, text in extra:
            self.f.commit(wt, rel, text)
        return self.gate(wt, d, agent="lng:test-author")

    def test_traced_tests_failing_on_stubs_are_green(self):
        v, out = self.run_t({"adds": ["tests/test_add.py::Add::test_add"]})
        self.assertEqual(v["verdict"], "green", out)
        self.assertEqual(v["tests"]["trace"], {"adds": ["tests.test_add.Add.test_add"]})

    def test_criterion_without_a_test_is_red(self):
        v, out = self.run_t({"adds": ["tests.test_add.Add.test_add"]}, done=("adds", "adds negatives"))
        self.assertEqual(v["verdict"], "red")
        self.assertIn("no test for: adds negatives", out["reason"])

    def test_listed_test_must_exist(self):
        v, out = self.run_t({"adds": ["tests.test_add.Add.test_add", "tests.test_add.Add.test_gone"]})
        self.assertEqual(v["verdict"], "red")
        self.assertIn("tests.test_add.Add.test_gone is not a new test", out["reason"])

    def test_missing_trace_is_red(self):
        v, out = self.run_t(None)
        self.assertEqual(v["verdict"], "red")
        self.assertIn(".lng/trace/t.json is missing", out["reason"])

    def test_stub_with_real_logic_is_red(self):
        v, out = self.run_t({"adds": ["tests.test_add.Add.test_add"]}, stub="def add(a, b):\n    return a + b\n")
        self.assertEqual(v["verdict"], "red")
        self.assertIn("stub-has-logic: src/add.py:1:", out["reason"])

    def test_tests_unit_cannot_change_other_files(self):
        self.f.plan([tests_unit(scope=("tests/**", "src/**", ".lng/trace/t.json"))])
        d = self.f.dispatch()["dispatch"][0]
        wt = self.worktree(d)
        self.f.commit(wt, "src/add.py", STUB)
        self.f.commit(wt, "src/calc.py", CALC + "\n")
        self.f.commit(wt, "tests/test_add.py", test_module("Add", TEST_ADD, "from src.add import add"))
        self.f.commit(wt, ".lng/trace/t.json", json.dumps({"adds": ["tests.test_add.Add.test_add"]}))
        v, out = self.gate(wt, d, agent="lng:test-author")
        self.assertEqual(v["verdict"], "red")
        self.assertIn("src/calc.py", out["reason"])

    def test_plan_requires_trace_and_interface_in_scope(self):
        r = self.f.plan([tests_unit(scope=("tests/**",))])
        self.assertEqual(r.returncode, 1)
        self.assertIn("trace file .lng/trace/t.json: add it to scope", r.stdout)
        self.assertIn("interface file src/add.py must be in scope", r.stdout)


class WeakAuthorTest(GateCase):
    def test_deleting_existing_code_and_one_test_for_all_criteria_is_red(self):
        done = ["multiplies", "keeps the limit", "signs"]
        t = unit("t", ["tests/test_mul.py", "src/calc.py", ".lng/trace/t.json"], tests="required", kind="tests",
                 done=done, interface=[{"file": "src/calc.py", "signatures": ["def mul(a, b)"]}])
        d = self.start([t])["t"]
        wt = self.worktree(d)
        self.f.commit(wt, "src/calc.py", "LIMIT = 99\n\n\ndef add(a, b):\n    return a + b\n\n\n"
                                         "def mul(a, b):\n    raise NotImplementedError\n")
        self.f.commit(wt, "tests/test_mul.py", test_module("Mul", "    def test_mul(self):\n"
                                                                  "        self.assertEqual(mul(2, 3), 6)\n",
                                                           "from src.calc import mul"))
        self.f.commit(wt, ".lng/trace/t.json", json.dumps({c: ["tests.test_mul.Mul.test_mul"] for c in done}))
        v, out = self.gate(wt, d, agent="lng:test-author")
        self.assertEqual(v["verdict"], "red")
        self.assertIn("stub-removes-existing: src/calc.py:5:", out["reason"])

    def test_one_test_for_all_criteria_is_red(self):
        gaps = split.trace_gaps({"a": ["x"], "b": ["x"], "c": ["x", "y"]}, ["a", "b", "c"], {"x": "stub", "y": "fail"})
        self.assertEqual(gaps, ["a: needs a test of its own; its tests also cover other criteria",
                                "b: needs a test of its own; its tests also cover other criteria"])

    def test_done_must_be_distinct_strings(self):
        r = self.f.plan([unit("t", ["tests/**"], done=["a", "a"])])
        self.assertEqual(r.returncode, 1)
        self.assertIn("done must be a list of distinct non-empty strings", r.stdout)


class BlindTest(GateCase):
    def run_t(self, *calls, path=None):
        t = unit("t", ["tests/test_calc_sign.py", ".lng/trace/t.json"], tests="required", kind="tests",
                 done=["negative numbers give -1"], blind=["src/calc.py"],
                 interface=[{"file": "src/calc.py", "signatures": ["def sign(x)"]}])
        r = self.f.plan([t])
        self.assertEqual(r.returncode, 1, r.stdout)
        t["scope"].append("src/calc.py")
        d = self.start([t])["t"]
        wt = self.worktree(d)
        self.f.commit(wt, "tests/test_calc_sign.py", test_module("Sign", "    def test_neg(self):\n"
                                                                         "        self.assertEqual(sign(-2), -1)\n"))
        self.f.commit(wt, ".lng/trace/t.json", json.dumps({"negative numbers give -1": ["tests.test_calc_sign.Sign.test_neg"]}))
        calls = [c(wt) if callable(c) else c for c in calls]
        transcript = self.f.transcript(d["prompt"], [tool(name, **args) for name, args in calls])
        r = self.f.gate(wt, d["prompt"], agent_type="lng:test-author", said="DONE t", transcript=transcript)
        return self.f.verdict("t"), (json.loads(r.stdout) if r.stdout.strip() else None)

    def test_reading_a_blind_path_is_red(self):
        v, out = self.run_t(lambda wt: ("Read", {"file_path": str(wt / "src/calc.py")}))
        self.assertEqual(v["verdict"], "red")
        self.assertIn("the test author read the implementation", out["reason"])
        self.assertIn("src/calc.py", out["reason"])

    def test_reading_own_contract_is_not_a_run_state_hit(self):
        own = lambda wt: ("Read", {"file_path": str(self.f.home / "runs/r1/units/t.json")})
        v, _ = self.run_t(own)
        self.assertNotIn("run state", v.get("reason", ""))

    def test_reading_other_units_run_state_is_red(self):
        v, out = self.run_t(("Bash", {"command": f"cat {self.f.home}/runs/r1/units/i.verdict.json"}))
        self.assertEqual(v["verdict"], "red")
        self.assertIn("lng run state", out["reason"])

    def test_reading_the_blind_path_in_another_checkout_is_red(self):
        v, out = self.run_t(("Read", {"file_path": str(self.f.repo / "src/calc.py")}))
        self.assertEqual(v["verdict"], "red")
        self.assertIn("read the implementation", out["reason"])

    def test_grep_over_the_whole_tree_and_bash_cat_are_red(self):
        for call in (("Grep", {"pattern": "def sign"}), ("Bash", {"command": "cat src/calc.py | head"}),
                     ("Bash", {"command": "grep -rn sign src/"}), ("Glob", {"pattern": "src/*.py"})):
            with self.subTest(call=call):
                self.t.cleanup()
                self.setUp()
                v, out = self.run_t(call)
                self.assertEqual(v["verdict"], "red", call)

    def test_reading_tests_and_contract_is_green(self):
        v, out = self.run_t(lambda wt: ("Read", {"file_path": str(wt / "tests/test_calc.py")}),
                            ("Grep", {"pattern": "assert", "path": "tests"}),
                            ("Glob", {"pattern": "tests/**/*.py"}), ("Bash", {"command": "python3 -m unittest -v tests/test_calc_sign.py"}))
        self.assertEqual(v["verdict"], "green", out)

    def test_unreadable_transcript_is_not_a_pass(self):
        self.assertIsNone(blind.audit("/nonexistent/t.jsonl", self.f.repo, {"src/calc.py"}, ["src/calc.py"]))


class StubRulesTest(unittest.TestCase):
    FORMS = packs.load_pack("python")["tests"]["stubs"]

    def hits(self, head, base=None):
        return py.stub_hits(head, base, self.FORMS)

    def test_python_stub_forms(self):
        good = ('"""Parse."""\nfrom dataclasses import dataclass\n\n\n@dataclass\nclass Amount:\n    value: int\n'
                '    unit: str = "kzt"\n\n    def scaled(self, k):\n        """Scale."""\n        raise NotImplementedError\n\n\n'
                'def parse(text: str) -> Amount:\n    raise NotImplementedError("parse")\n')
        self.assertEqual(self.hits(good), [])

    def test_python_logic_is_flagged(self):
        self.assertEqual(self.hits("def f(x):\n    if x:\n        raise NotImplementedError\n"), [("stub-has-logic", 1)])
        self.assertEqual(self.hits("CACHE = load()\n\n\ndef f(x):\n    raise NotImplementedError\n"),
                         [("stub-has-logic", 1)])
        self.assertEqual(self.hits("def f(x=load()):\n    raise NotImplementedError\n"), [("stub-has-logic", 1)])

    def test_changing_an_existing_body_is_flagged(self):
        base = "def f(x):\n    return x + 1\n"
        self.assertEqual(self.hits("def f(x):\n    raise NotImplementedError\n", base), [("stub-changes-existing", 1)])
        self.assertEqual(self.hits(base + "\n\ndef g(x):\n    raise NotImplementedError\n", base), [])

    def generic(self, pack, text, added=None, removed=()):
        lines = text.splitlines()
        diff = {"removed": list(removed), "added": [(i, x) for i, x in enumerate(lines, 1) if added is None or i in added]}
        return [h[:2] for h in split.generic_stub_hits(text, diff, [], packs.load_pack(pack)["tests"])]

    def test_generic_stubs(self):
        rust = ("use std::{fmt, io};\n#[derive(Debug)]\npub struct Amount {\n    pub value: i64,\n}\n"
                "pub enum Shape { A, B(i32), C { x: i32 }, D = 3 }\npub const MAX: usize = 10;\n"
                "impl<T> Wrap<T> where T: Clone {\n    pub fn new(x: T) -> Self { todo!() }\n}\n"
                "pub fn parse(\n    s: &str,\n) -> Result<Amount, String> {\n    todo!(\"parse\")\n}\n")
        self.assertEqual(self.generic("rust", rust), [])
        node = ("import { a } from './x';\n/** Docs.\n * @param s text\n */\nexport interface Opts {\n  f: (x: number) => void;\n}\n"
                "export enum Color {\n  Red,\n  Green = 2,\n}\nexport const MAX = 10;\n"
                "export const add = (a: number, b: number): number => {\n  throw new Error('not implemented');\n};\n"
                "export class Box<T> {\n  constructor(private x: number) {}\n  get value(): number {\n"
                "    throw new Error('not implemented');\n  }\n}\n")
        self.assertEqual(self.generic("node", node), [])

    def test_generic_logic_is_flagged(self):
        self.assertIn(("stub-has-logic", 2), self.generic("rust", "pub fn f(a: i32) -> i32 {\n    #[allow(unused)] let s = a + 1;\n    todo!()\n}\n"))
        self.assertIn(("stub-has-logic", 1), self.generic("rust", "pub fn scale(a: Amount) -> i64 { a.value * 2 }\n"))
        self.assertIn(("stub-has-logic", 2), self.generic("node", "export function add(a, b) {\n  x: return a + b;\n}\n"))
        self.assertIn(("stub-has-logic", 2), self.generic("node", "export function add(a, b) {\n  return (a + b)\n}\n"))
        self.assertEqual(self.generic("node", "export const Y = compute();\n"), [("stub-has-logic", 1)])
        self.assertEqual(self.generic("node", "export enum E { A = f() }\n"), [("stub-has-logic", 1)])
        base = "export function sub(a, b) {\n  return a - b;\n}\n"
        head = base + "export function add(a, b) {\n  throw new Error('not implemented');\n}\n"
        self.assertEqual(self.generic("node", head, added={4, 5, 6}), [])
        self.assertEqual(self.generic("node", head, added={4, 5, 6}, removed=[(2, "  return a + b;")]),
                         [("stub-changes-existing", 2)])

    def test_python_shapes_and_removals(self):
        good = ("from typing import Protocol, TypeVar, overload, TYPE_CHECKING\nfrom abc import abstractmethod\n"
                "from enum import Enum, auto\nfrom dataclasses import dataclass, field\nif TYPE_CHECKING:\n    import os\n"
                "T = TypeVar('T')\nPair = tuple[int, int]\nclass P(Protocol[T]):\n    @abstractmethod\n    def m(self) -> T: ...\n"
                "class C(Enum):\n    RED = auto()\n@dataclass(frozen=True)\nclass D:\n    xs: list = field(default_factory=list)\n"
                "@overload\ndef f(x: int) -> int: ...\n@overload\ndef f(x: str) -> str: ...\n"
                "def f(x):\n    raise NotImplementedError from None\n")
        self.assertEqual(self.hits(good), [])
        self.assertEqual(self.hits("F = lambda x: x + 1\n"), [("stub-has-logic", 1)])
        base = ("LIMIT = 10\n\ndef sign(x):\n    return 1\n\nclass K:\n    @property\n    def v(self):\n        return 1\n"
                "    @v.setter\n    def v(self, x):\n        pass\n")
        self.assertEqual(self.hits(base + "\ndef mul(a, b):\n    raise NotImplementedError\n", base), [])
        self.assertEqual(sorted(self.hits(base.replace("LIMIT = 10", "LIMIT = 99").replace("def sign(x):\n    return 1\n", ""), base)),
                         [("stub-removes-existing", 1), ("stub-removes-existing", 3)])
        self.assertEqual(self.hits(base.replace("class K:", "class K(dict):"), base), [("stub-removes-existing", 6)])


class BlindPathTest(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.root = Path(self.t.name).resolve() / "w"
        (self.root / "src/impl").mkdir(parents=True)
        (self.root / "tests").mkdir()
        sh(self.root, "git", "init", "-q", "-b", "main")
        sh(self.root, "git", "-c", "user.email=a@b", "-c", "user.name=a", "commit", "-q", "--allow-empty", "-m", "i")
        self.scope = blind.Scope(self.root, ["src/impl/core.py"], ["src/impl/**"])

    def tearDown(self):
        self.t.cleanup()

    def hit(self, name, **args):
        return blind.hit(self.scope, name, args)

    def test_areas(self):
        w = str(self.root)
        self.assertTrue(self.hit("Grep", pattern="x"))
        self.assertTrue(self.hit("Grep", pattern="x", glob="*.py"))
        self.assertIsNone(self.hit("Grep", pattern="x", path=f"{w}/tests"))
        self.assertTrue(self.hit("Grep", pattern="x", path=str(self.root.parent)))
        self.assertTrue(self.hit("Glob", pattern="**/*.{py,ts}"))
        self.assertIsNone(self.hit("Glob", pattern="tests/**"))
        self.assertTrue(self.hit("Read", file_path=f"{w}/tests/../src/impl/core.py"))

    def test_bash(self):
        bash = lambda cmd: self.hit("Bash", command=cmd)
        for cmd in ("git show HEAD:src/impl/core.py", f"sed -n 1,20p {self.root}/src/impl/core.py", "cat src/impl/*.py",
                    "cat src/impl/core.py|head", "python3 -c \"print(open('src/impl/core.py').read())\"",
                    "cd src/impl && cat core.py", "rg -n 'def '", "grep -rn parse .", "git grep parse",
                    "git log -p", "find . -name '*.py' -exec cat {} +", "cat $PWD/src/impl/core.py",
                    "git show HEAD", "git diff HEAD~1 HEAD", "git log -U3", "git log --patch-with-stat",
                    "git archive HEAD | tar -xO", "cp -r src /tmp/x"):
            with self.subTest(cmd=cmd):
                self.assertTrue(bash(cmd))
        for cmd in ("ls /tmp/src", "python3 -m unittest -v tests/test_a.py", "PYTHONPATH=src python3 -m unittest",
                    "git add src tests", "mkdir -p src", "rg parse tests", "find . -name 'test_*.py'",
                    "grep -n parse tests/test_a.py", "git log --oneline",
                    'git commit -qm "tests for src/impl/core.py"', "git diff --stat", "git diff -- tests",
                    "git show --stat HEAD", "cp tests/a.py tests/b.py"):
            with self.subTest(cmd=cmd):
                self.assertIsNone(bash(cmd))

    def test_git_global_options_never_make_a_command_greener(self):
        w = str(self.root)
        for cmd in ('git -C "$WT" diff -- src/impl', 'git -C "$WT" diff HEAD~1 -- "src/impl/*.py"',
                    "W=x; git -C $W diff HEAD~1 HEAD", 'git -C "$(pwd)" log -p -- src/impl',
                    "git -C tests show HEAD:src/impl/", "git -p show", f"git -C {w} -p show",
                    f"cd /tmp && git --git-dir={w}/.git --work-tree={w} diff HEAD -- src/impl", "/usr/bin/git show",
                    f"git -C {w} diff HEAD~1..HEAD", f"git --no-pager -C {w} log -p --all",
                    f"git --config-env=a.b=C --attr-source=HEAD -C {w} show HEAD~1",
                    f"xargs -C {w} git diff HEAD~1"):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.hit("Bash", command=cmd))
        for cmd in (f"git -C {w} status", f"git -C {w} diff -- tests/", f"git -C {w} log --oneline",
                    f"git -C {w} diff -C -- tests/", f"git -C {w} log -C --oneline", f"git -C {w} commit -C HEAD",
                    f"git -C {w} show HEAD:tests/x", f"git -C {w} show --stat", f"git -C {w} log -p -- tests/",
                    f"git -C {w}/tests log -p -- ."):
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.hit("Bash", command=cmd))

    def test_work_trees_git_dirs_and_wrappers_never_make_a_command_greener(self):
        w = str(self.root)
        (self.root / "tests/deep").symlink_to(self.root / "src/impl")
        for cmd in ("cd src && git --work-tree=.. diff HEAD~1 -- impl", "git -C src --work-tree=.. diff HEAD~1 -- impl",
                    "cd tests && git --work-tree=.. diff HEAD~1 -- ../src",
                    f"cd /tmp && git --git-dir={w}/.git diff HEAD~1 HEAD -- src",
                    f"cd /tmp && git --git-dir={w}/.git log -p -- src",
                    f"cd /tmp && GIT_DIR={w}/.git GIT_WORK_TREE={w} git diff HEAD~1 -- src",
                    "cd /tmp && git -C $W diff HEAD~1 -- src", 'cd /tmp && git -C "$(git rev-parse x)" log -p -- src',
                    f"cd /tmp && env -C {w} git diff HEAD~1 -- src", f"cd /tmp && env --chdir={w} git diff HEAD~1 -- src",
                    "nice -n 5 git log -p", "time -p git log -p", "sudo -u me git log -p",
                    "cd tests && git -C deep/.. diff -- impl", "git stash show -p", "git stash show -p stash@{0}",
                    "git -C tests diff HEAD~1 -- :/src", "git -C tests log -p -- ':(top)src'",
                    f"git -C {w} show HEAD:src/impl/x.py"):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.hit("Bash", command=cmd))
        for cmd in (f"git -C {w} status", f"git -C {w} diff -- tests/", f"git -C {w}/tests log -p -- .",
                    f"env X=1 git -C {w} log --oneline", f"nice -n 5 git -C {w} diff -- tests/", "git stash list",
                    f"git -C {w} log --oneline --grep 'feat:src' -- tests", "git stash show"):
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.hit("Bash", command=cmd))

    def test_an_allowed_file_is_no_blind_read(self):
        path = str(self.root / "src/impl/core.py")
        bash = lambda cmd: blind.hit(self.scope, "Bash", {"command": cmd}, allowed=[path])
        self.assertIsNone(blind.hit(self.scope, "Read", {"file_path": path}, allowed=[path]))
        self.assertTrue(blind.hit(self.scope, "Read", {"file_path": path}))
        for cmd in (f"cat {path}", f"cat {path} {self.root}/tests/x.py"):
            with self.subTest(cmd=cmd):
                self.assertIsNone(bash(cmd))
        for cmd in (f"cat {path}.orig", f"cat {path}~", f"cat {path}*", f"cat {path}.orig {path}"):
            with self.subTest(cmd=cmd):
                self.assertTrue(bash(cmd))

    def test_option_values_env_split_strings_and_pathspec_magic(self):
        w = str(self.root)
        for cmd in ("git grep -e BLIND -n HEAD~1:src", "git grep -e BLIND -o HEAD~1:src",
                    "env -S 'git log -p'", "env --split-string='git log -p'",
                    "git diff HEAD~1 -- ':(icase)SRC'", "git --icase-pathspecs diff HEAD~1 -- SRC",
                    "git diff HEAD~1 -- ':(glob)src/**'", "git diff HEAD~1 -- ':(attr:x)src'"):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.hit("Bash", command=cmd))
        for cmd in (f"git -C {w} log --oneline --grep 'feat:src' -- tests", f"git -C {w} grep 'x:src/impl' -- tests",
                    f"git -C {w} log -n 3 --oneline", f"git -C {w} diff -- ':(glob)tests/**'"):
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.hit("Bash", command=cmd))

    def test_env_clusters_the_icase_variable_and_exclude_pathspecs(self):
        w = str(self.root)
        for cmd in ("env -vS 'git log -p'", "env -iS 'git log -p'", "GIT_ICASE_PATHSPECS=1 git diff HEAD~1 -- SRC",
                    "env GIT_ICASE_PATHSPECS=true git diff HEAD~1 -- SRC", "git diff HEAD~1 -- ':(exclude)tests'"):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.hit("Bash", command=cmd))
        for cmd in (f"env -i git -C {w} log --oneline", "GIT_ICASE_PATHSPECS=0 git diff HEAD~1 -- tests",
                    "git diff HEAD~1 -- tests ':(exclude)src'", "git log -p -- tests ':!src'",
                    "git log -p -- tests ':^src'"):
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.hit("Bash", command=cmd))

    def test_a_joined_grep_pattern_keeps_the_rev_path_word(self):
        for cmd in ("git grep -eBLIND HEAD~1:src", "git grep --regexp=BLIND HEAD~1:src"):
            with self.subTest(cmd=cmd):
                [words] = list(blind.commands(cmd, "/home", str(self.root)))
                words, _, _ = blind.program(words, str(self.root), str(self.root))
                self.assertTrue(str(blind.rev_path_hit(self.scope, words)).endswith("src/impl/core.py"))

    def test_wrapper_option_clusters_and_valued_options(self):
        w = str(self.root)
        for cmd in ("env -vu X -S 'git log -p'", "env -iu X git log -p", f"cd /tmp && env -vC {w} git diff HEAD~1 -- src/impl",
                    f"cd /tmp && env -C{w} git diff HEAD~1 -- src/impl", f"cd /tmp && env --chdir {w} git diff HEAD~1 -- src/impl",
                    f"cd /tmp && sudo -nD {w} git diff HEAD~1 -- src/impl", "env -P /usr/bin git log -p",
                    "env -a x git log -p", "env --argv0 x git log -p", "sudo -nu root git log -p", "sudo -R / git log -p",
                    "nice -n5 git log -p", "nice -n 5 git log -p", "exec -a x git log -p"):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.hit("Bash", command=cmd))
        for cmd in ("env -u X python3 -m unittest", f"env -i git -C {w} log --oneline", "env -vu X -S 'git log --oneline'",
                    "env -iu X git diff HEAD~1 -- tests", f"cd /tmp && env -vC {w} git diff HEAD~1 -- tests",
                    "env --block-signal --default-signal=INT git log --oneline", "sudo -C 3 git diff HEAD~1 -- tests",
                    "nice -5 git diff HEAD~1 -- tests", "time -p git log --oneline"):
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.hit("Bash", command=cmd))

    def test_git_grep_over_a_revision_and_an_empty_rev_path(self):
        for cmd in ("git grep BLINDWORD HEAD~1", "git grep -e BLINDWORD HEAD~1", "git grep -eBLINDWORD HEAD~1",
                    "git grep --regexp=BLINDWORD HEAD~1", "git grep -n BLINDWORD HEAD~1 HEAD", "git grep BLINDWORD $REV",
                    "git grep BLINDWORD HEAD~1 -- src/impl", "cd tests && git grep BLINDWORD -- :/",
                    "git grep BLINDWORD HEAD~1:", "git grep BLINDWORD stash@{0}", "git grep BLINDWORD ':!tests'",
                    "git grep BLINDWORD HEAD~1 -- ':!tests'", "git diff HEAD~1: HEAD:",
                    "git archive HEAD:", "git show HEAD~1:"):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.hit("Bash", command=cmd))
        for cmd in ("git grep foo tests", "git grep foo -- tests", "git grep foo HEAD~1 -- tests", "git grep foo HEAD~1 tests",
                    "git grep -e foo -n HEAD~1:tests", "git grep foo HEAD~1 'tests/*.py'", "git grep foo HEAD~1: -- tests",
                    "cd tests && git grep BLINDWORD HEAD~1", "cd tests && git grep BLINDWORD HEAD~1:",
                    "git diff HEAD~1: HEAD: -- tests", "git grep foo $REV tests", "git grep foo tests ':!tests/x'"):
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.hit("Bash", command=cmd))

    def test_redirections_xargs_options_words_before_dashes_and_archive_formats(self):
        w = str(self.root)
        for cmd in ("rg BLINDWORD 2>/dev/null", "rg BLINDWORD > out.txt 2>&1", "grep -r BLINDWORD 2>/dev/null",
                    "git grep BLINDWORD 2>/dev/null", "git grep BLINDWORD HEAD~1 2>/dev/null",
                    "git grep BLINDWORD HEAD~1 &>/dev/null", "find . -name '*.py' 2>/dev/null", "cat < src/impl/core.py",
                    "grep foo < src/impl/core.py", "git grep BLINDWORD tests --", "git grep -- BLINDWORD",
                    "git grep BLINDWORD HEAD~1 -- ':!tests' 2>&1", "xargs git log -p", "xargs -n 1 git log -p",
                    "xargs -I {} git show {}", f"xargs -C {w} git diff HEAD~1", "xargs -0 -P4 git diff HEAD~1",
                    "git archive --format=tar HEAD", "git archive --format=zip -o x.zip HEAD"):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.hit("Bash", command=cmd))
        for cmd in ("rg foo tests 2>/dev/null", "git grep foo tests 2>/dev/null", "git grep foo HEAD~1 -- tests 2>&1",
                    "git diff HEAD~1 -- tests > out.txt", "git log --oneline 2>/dev/null", "python3 -m unittest 2>&1",
                    "git grep foo tests -- tests", "git grep foo HEAD~1 -- tests", "git grep -- foo tests",
                    "xargs -n 1 git show --stat HEAD", "xargs -I {} git log --oneline {}",
                    "git archive --format=tar HEAD:tests", "rg foo tests >/dev/null 2>&1"):
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.hit("Bash", command=cmd))

    def test_no_command_text_makes_the_audit_raise(self):
        fixed = ["(cd tests && python3 -m pytest -q) > out.txt", "> out.txt", "exec >&2", "time > x", "xargs < list.txt",
                 "cat > tests/test_y.py <<'EOF'\nclass T:\n    def test(self):\n        self.assertTrue(len(x) > 1)\nEOF",
                 "env", "env -S", "timeout", "bash -c", "echo \"$(\"", "echo `", "2>", "|| >&2", "$( $( $(", "cat <(", ")>("]
        parts = ["git", "log", "-p", "grep", "rg", "env", "-S", "-u", "-C", "sudo", "nice", "-n", "xargs", "timeout", "stdbuf",
                 "-o0", "bash", "-c", "-lc", "cd", "tests", "src", "HEAD~1", "HEAD:", "--", "'", '"', "`", "$(", ")", "(",
                 "<(", ">", ">>", "2>", "2>&1", "&>", "<", "<<", "<<<", "|", "&&", ";", "&", "X=1", "*.py", ":/", ":(top)",
                 "-e", "-E", "--glob-pathspecs", "\n", "EOF", "{}", "\\", "[", "]", "[!", "[z-a]", "'*.py'", "<<'EOF'",
                 "<<-EOF", "$((", "))"]
        rng = random.Random(28)
        generated = [" ".join(rng.choice(parts) for _ in range(rng.randint(1, 12))) for _ in range(400)]
        parts += ["{a,b}", "{a,{b,c}}", "{}", "{", "}", '[{"id":1,"ok":true},{"id":2}]', '{"k":[1,2],"v":{"x":"y"}}',
                  "{fd}>", "$W/src", "\\\n"]
        generated += [" ".join(rng.choice(parts) for _ in range(rng.randint(1, 12))) for _ in range(400)]
        for cmd in fixed + generated:
            with self.subTest(cmd=cmd):
                blind.bash_hit(self.scope, cmd, str(self.root))

    def test_redirections_before_the_program_and_descriptor_digits(self):
        for cmd in ("cd tests && rg BLIND -A 1 >&2 ../src", "cd tests && rg BLIND -C 1 > out ../src",
                    "cd tests && grep -rn BLIND -m 1 >&2 ../src", "2>/dev/null git log -p", "</dev/null git log -p",
                    "git 2>/dev/null log -p", "env 2>/dev/null git log -p", "nice 2>/dev/null git log -p",
                    "git log 2>/dev/null -p", "cat < src/impl/core.py", "< src/impl/core.py", "rg BLIND 2>/dev/null"):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.hit("Bash", command=cmd))
        for cmd in ("rg -m 2 > out BLINDWORD tests", "2>/dev/null git log --oneline", "git 2>/dev/null diff -- tests",
                    "rg foo tests 2>&1 | head", "git grep BLIND 2>/dev/null HEAD~1 -- tests", "> out.txt"):
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.hit("Bash", command=cmd))

    def test_leading_assignments_timeout_stdbuf_and_grep_flags(self):
        for cmd in ("env -S 'FOO=1 git log -p'", "X=1 Y=2 git log -p", "sudo -u root FOO=1 git log -p",
                    "timeout 5 git log -p", "timeout -s KILL -k 1 5 git log -p", "timeout --foreground 5 git log -p",
                    "stdbuf -o0 git log -p", "stdbuf -o 0 -e L git log -p", "stdbuf --output=0 git log -p"):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.hit("Bash", command=cmd))
        for cmd in ("rg foo=bar tests", "timeout 60 python3 -m unittest", "timeout 5 git diff HEAD~1 -- tests",
                    "grep -rn -E 'foo|bar' tests", "git grep -E foo tests", "grep -rn -T foo tests", "grep -r -M foo tests",
                    "egrep -r -E foo tests"):
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.hit("Bash", command=cmd))

    def test_git_pathspec_wildcards_cross_slashes(self):
        for cmd in ("git grep BLIND '*.py'", "git grep BLIND HEAD~1 '*.py'", "cd tests && git grep BLIND HEAD~1 -- '../*.py'",
                    "git diff HEAD~1 -- '*.py'", "git log -p -- '*.py'", "git diff HEAD~1 -- '*/core.py'",
                    "git diff HEAD~1 -- 'src?impl?core.py'", "git diff HEAD~1 -- 'src/impl/[^x]ore.py'", "git grep BLIND -- 'sr*'"):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.hit("Bash", command=cmd))
        for cmd in ("git diff HEAD~1 -- 'tests/*.py'", "git grep foo -- 'tests/*.py'", "git grep foo HEAD~1 'tests/*.py'",
                    "git --glob-pathspecs diff HEAD~1 -- '*/core.py'", "GIT_GLOB_PATHSPECS=1 git diff HEAD~1 -- '*/core.py'",
                    "git diff HEAD~1 -- ':(glob)*/core.py'", "git --literal-pathspecs diff HEAD~1 -- '*.py'",
                    "GIT_LITERAL_PATHSPECS=1 git diff HEAD~1 -- '*.py'", "git diff HEAD~1 -- ':(literal)*.py'"):
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.hit("Bash", command=cmd))

    def test_command_text_inside_words_and_shells(self):
        deep = "git log --oneline"
        for _ in range(blind.NESTING + 1):
            deep = "sh -c " + shlex.quote(deep)
        for cmd in ('echo "$(git log -p)"', 'X="$(git show HEAD~1)"', 'echo "`git log -p`"', "cat <(git log -p)",
                    'bash -c "git log -p"', "sh -c 'git log -p'", 'zsh -lc "git log -p"', "dash -c 'git log -p'",
                    "bash -o pipefail -c 'git log -p'", 'echo "$(echo "$(git log -p)")"', "diff <(git log -p) tests/a.py",
                    "echo `git log -p`", "cat > tests/x.txt <<EOF\n$(git log -p)\nEOF", "cat <<EOF\n`git log -p`\nEOF",
                    "bash --rcfile x -c 'git log -p'", "time X=1 git log -p", "time -p X=1 git log -p", deep,
                    "bash <<'EOF'\ngit log -p\nEOF", "sh <<< 'git log -p'", "bash -s <<\"EOF\"\n$(git log -p)\nEOF"):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.hit("Bash", command=cmd))
        for cmd in ('N="$(git log --oneline | wc -l)"', 'bash -c "cd tests && python3 -m unittest"',
                    'echo "$(git diff --stat HEAD~1)"', "git commit -m \"$(cat <<'EOF'\nfeat: tests for the parser\nEOF\n)\"",
                    "diff <(git show HEAD~1:tests/a.py) tests/a.py", "echo '$(git log -p)'", "echo $((1 + 2))",
                    "git commit -m \"$(cat <<'EOF'\nfix: run `find` and `tree` only over tests (tree)\nEOF\n)\"",
                    "git commit -F - <<'EOF'\nfix: run `find` only\nEOF",
                    "cat > tests/test_y.py <<'EOF'\ndef test():\n    \"\"\"Calls `find`, $(tree) and `rg`.\"\"\"\nEOF",
                    "cat > tests/test_y.py <<-\"EOF\"\n\tx = '$(git log -p)'\n\tEOF"):
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.hit("Bash", command=cmd))

    def test_git_archive_paths_after_the_tree(self):
        for cmd in ("git archive HEAD", "git archive HEAD src/impl", "git archive --format tar HEAD",
                    "git archive -o x.tar HEAD -- src"):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.hit("Bash", command=cmd))
        for cmd in ("git archive --format=tar HEAD tests", "git archive HEAD tests", "git archive -o x.tar HEAD tests",
                    "git archive --format tar HEAD tests", "git archive HEAD -- tests"):
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.hit("Bash", command=cmd))

    def test_brace_expansion_is_bounded(self):
        data = json.dumps([{"id": i, "name": f"n{i}", "tags": ["a", "b"]} for i in range(200)], separators=(",", ":"))
        for cmd in (f"echo '{data}' > tests/data.json", f"cat > tests/data.json <<'EOF'\n{data}\nEOF",
                    f"python3 - <<'EOF'\nimport json\njson.dump({data}, open('tests/data.json', 'w'))\nEOF"):
            with self.subTest(cmd=cmd[:40]):
                start = time.monotonic()
                self.assertIsNone(self.hit("Bash", command=cmd))
                self.assertLess(time.monotonic() - start, 1)
        big = json.dumps([{"id": i, "v": {"x": [i, i + 1]}} for i in range(6000)], separators=(",", ":"))
        for cmd in ("echo " + "{}" * 1200, "bash -c " + shlex.quote(f"echo '{big}' > tests/data.json"),
                    "python3 -c 'x=[" + "{}," * 1200 + "]'", "cat src/" + "{a,b}" * 40 + "/x.py"):
            with self.subTest(cmd=cmd[:40]):
                start = time.monotonic()
                blind.bash_hit(self.scope, cmd, str(self.root))
                self.assertLess(time.monotonic() - start, 10)
        for cmd in ("cat src/{impl,x}/core.py", "cat src/impl/{core,x}.py", "cat src/{x,{y,impl}}/core.py"):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.hit("Bash", command=cmd))
        self.assertTrue(self.hit("Glob", pattern="src/{a,impl}/*.py"))

    def test_newlines_end_commands(self):
        for cmd in ("echo hi\ngit log -p", "cd src\ngrep -rn BLIND .", "cat > tests/t.py <<'EOF'\nx = 1\nEOF\ngit log -p",
                    "cat <<A <<'B'\na\nA\nb\nB\ngit log -p", "cat <<-EOF > tests/t.txt\n\tfoo\n\tEOF\ngit log -p",
                    "# run the log\ngit log -p", "echo hi # note\ngit log -p", "echo hi &&\ngit log -p",
                    "cd tests\ncd ../src && grep -rn BLIND ."):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.hit("Bash", command=cmd))
        for cmd in ("python3 -m unittest \\\n  tests.test_x 2>&1 | tail -30", "cd tests\npython3 -m unittest",
                    "cd tests\nrg foo .", 'git commit -m "test: cover the parser\n\nAdds cases for empty input."',
                    "for f in tests/*.py; do\n  echo $f\ndone", "rg foo \\\n  tests", "echo 'a\ngit log -p'",
                    'echo "a\ngit log -p"'):
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.hit("Bash", command=cmd))

    def test_unresolved_directories_and_paths(self):
        for cmd in ('cd "$(git rev-parse --show-toplevel)" && rg BLIND', "cd $(git rev-parse --show-toplevel) && git grep BLIND",
                    "rg BLIND $(echo src)", "cd $W && rg BLIND", "rg BLIND $W/src/impl", "cd $W/src && grep -rn BLIND .",
                    "cd $(git rev-parse --show-toplevel)/src && grep -rn BLIND .", "cd `pwd` && rg BLIND",
                    "cd $W/src\ncd impl && rg BLIND .", "echo $(cd $PWD/src && grep -rn BLIND .)",
                    "git diff HEAD~1 -- $W/src/impl", "cd tests && rg BLIND ${ROOT}/src"):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.hit("Bash", command=cmd))
        for cmd in ("cd $W/tests && rg foo .", "rg foo $W/tests", 'rg foo "$TESTS/unit"', "W=/abs/path; git -C $W status",
                    'cd "$(git rev-parse --show-toplevel)" && python3 -m unittest',
                    'cd "$(git rev-parse --show-toplevel)" && git diff HEAD~1 -- tests', "fd '\\.py$' tests",
                    "rg -e 'x$' tests", "find tests \\( -name '*.py' \\)", "cd $W/tests\ncd ../tests && rg foo .",
                    f"cd $W && cd {self.root}/tests && rg foo .", 'cp tests/a.py "$TMPDIR"', 'tar -czf "$OUT" tests',
                    'rsync -a tests/ "$DEST"'):
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.hit("Bash", command=cmd))

    def test_literal_heads_of_expanding_paths(self):
        for cmd in ("rg BLIND src/$d", "cd src/$d && rg BLIND .", 'git diff HEAD~1 -- "src/impl/$f"',
                    "rg BLIND src/impl/$(echo x)", 'rg foo "$f"', "rg foo $(git ls-files tests)",
                    "for f in a b; do rg BLIND \"src/$f\"; done"):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.hit("Bash", command=cmd))
        for cmd in ("rg foo tests/$f", 'git diff HEAD~1 -- "tests/$f"', "cd tests/$d && rg foo .",
                    'for f in a b; do rg foo "tests/$f"; done', "rg foo $W/tests", "rg foo tests/unit/$d/x",
                    "cd tests/$d\nrg foo ."):
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.hit("Bash", command=cmd))

    def test_shell_keywords_before_a_command(self):
        for cmd in ("for x in 1; do git log -p; done", "if true; then git log -p; fi", "while read f; do rg BLIND; done",
                    "! git log -p", "{ git log -p; }", "if ! git log -p; then :; fi", "until git log -p; do :; done",
                    "if false; then :; elif git log -p; then :; fi", "if false; then :; else git log -p; fi"):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.hit("Bash", command=cmd))
        for cmd in ('for f in tests/*.py; do python3 -m py_compile "$f"; done',
                    "if git diff --quiet HEAD~1 -- tests; then echo same; fi",
                    'while read f; do echo "$f"; done < tests/list.txt', "if [ -f tests/a.py ]; then cat tests/a.py; fi",
                    "{ rg foo tests; }", "case x in a) echo a;; esac"):
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.hit("Bash", command=cmd))

    def test_comments_end_at_the_newline(self):
        for cmd in ("ls tests\n# note \\\ncat src/impl/core.py", "# comment \\\ngit log -p", "echo a#b; git log -p",
                    "x=1#2; git log -p", "echo hi # don't\ngit log -p", "echo x \\# y; git log -p",
                    "echo hi # c \\\ngit log -p", "echo '#' \\\n&& git log -p", "echo $#; git log -p",
                    "echo ${#x} ${x#y}; git log -p"):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.hit("Bash", command=cmd))
        for cmd in ("# run the tests (don't touch \"src\" \\ here)\ncd tests  # it's the test dir\n"
                    "python3 -m unittest  # 'quoted' and \\ backslash\n# done",
                    'echo "issue #12"', "git log --format='%h#%s' -- tests", "cd tests && cd - && python3 -m unittest",
                    "echo a #b git log -p", "rg foo tests # rg BLIND src"):
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.hit("Bash", command=cmd))

    def test_over_bound_brace_words_and_brace_areas(self):
        many = ",".join(f"a{i}" for i in range(300))
        for cmd in (f"cat src/{{{many},impl}}/core.py", "rg BLIND {tests,src}", "grep -rn BLIND {tests,src}",
                    "git diff HEAD~1 -- {tests,src/impl}", "cp -r {tests,src} /tmp/x"):
            with self.subTest(cmd=cmd[:40]):
                self.assertTrue(self.hit("Bash", command=cmd))
        for cmd in (f"cat tests/{{{many}}}/core.py", "rg foo {tests,docs}", "git diff HEAD~1 -- {tests,docs}"):
            with self.subTest(cmd=cmd[:40]):
                self.assertIsNone(self.hit("Bash", command=cmd))
        slow = "cat src/impl/" + "".join("{a,b}l" for _ in range(64)) + "/core.py"
        start = time.monotonic()
        blind.bash_hit(self.scope, slow, str(self.root))
        self.assertLess(time.monotonic() - start, 1)

    def test_keywords_and_wrappers_in_any_order_and_functions(self):
        for cmd in ("time ! git log -p", "! time git log -p", "nice ! git log -p", "function f { git log -p; }; f",
                    "function f() { git log -p; }; f", "f() { git log -p; }; f"):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.hit("Bash", command=cmd))
        for cmd in ("time ! python3 -m unittest", "function f { rg foo tests; }; f"):
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.hit("Bash", command=cmd))

    def test_directory_history(self):
        for cmd in ("cd $A && cd src && cd - && grep -rn BLIND .", "cd tests; cd ../src; cd -; cd -; grep -rn BLIND .",
                    "cd tests && pushd ../src && grep -rn BLIND .", "cd src && cd ../tests && cd - && rg BLIND .",
                    "cd src && pushd ../tests && popd && rg BLIND .", "cd src && cd ../tests && pushd && rg BLIND ."):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.hit("Bash", command=cmd))
        for cmd in ("cd tests && cd - && python3 -m unittest", "cd tests && pushd ../tests && rg foo .",
                    "cd tests && cd - && cd tests && rg foo tests"):
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.hit("Bash", command=cmd))

    def test_copiers_with_an_expanding_path(self):
        for cmd in ("cp -r $W/src ~/o/c", "tar -cf - $W/src | tar -xO", 'rsync -a "$W"/src/ dest',
                    "cp -r src/$d /tmp/x", "cp -r $W/src/impl /tmp/x"):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.hit("Bash", command=cmd))
        for cmd in ('cp tests/a.py "$TMPDIR"', 'tar -czf "$OUT" tests', 'rsync -a tests/ "$DEST"', "cp -r $W/tests /tmp/x",
                    "cp tests/$f /tmp/x"):
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.hit("Bash", command=cmd))

    def test_wildcards_in_heredoc_bodies_are_not_shell_globs(self):
        wide = blind.Scope(self.root, ["src/impl/core.py", "src/x.py"], ["src/**"])
        honest = ("cat > tests/t.js <<'EOF'\n/** doc */\nfunction f() {}\nEOF",
                  "python3 - <<'EOF'\ns = '\t/** The sticker */'\nEOF",
                  "cat > tests/p.py <<'EOF'\nad = {\"a\": {\"when\": [\"**\"]}}\nEOF",
                  "cat > tests/p.py <<'EOF'\nad = {n: {\"cmd\": n, \"when\": [\"**\"]} for n in \"abc\"}\nEOF",
                  "python3 - <<'EOF'\nx = 2 ** 8\nprint(a * b)\nEOF",
                  "cat > tests/t.py <<'EOF'\nimport glob\nfor p in glob.glob('tests/**/*.py', recursive=True): pass\nEOF",
                  "cat > tests/t.md <<'EOF'\n**bold** and *em* and a/* b\nEOF",
                  "cat > tests/t.c <<'EOF'\n/* comment */\nint x = a */ 2;\nEOF",
                  "python3 - <<'EOF'\nd = {**a, **b}\nEOF",
                  "cat > tests/t.py <<'EOF'\ndef f(*args, **kwargs):\n    return g(*args, **kwargs)\nEOF",
                  "python3 - <<'EOF'\nimport re\nre.sub(r'a.*?b', '', s)\nEOF",
                  "cat > tests/t.py <<EOF\nx = ['*', '**', '/**', '*/', '**/', '*.py', 'a*b', '../*', './*']\nEOF")
        for scope in (self.scope, wide):
            for cmd in honest:
                with self.subTest(cmd=cmd, blind=scope.blind):
                    self.assertIsNone(blind.bash_hit(scope, cmd, str(self.root)))
            for cmd in ("cat > tests/t.py <<'EOF'\nimport glob\nfiles = glob.glob('src/**/*.py')\nEOF",
                        "python3 - <<'EOF'\nprint(open('src/impl/core.py').read())\nEOF",
                        "cat > tests/t.py <<'EOF'\nfor p in glob.glob('src/impl/*.py'): pass\nEOF",
                        "cat > tests/t.py <<'EOF'\nx = './src/impl/*'\nEOF", "bash <<EOF\ncat src/impl/*\nEOF",
                        "cat */*/*", "cat src/impl/*", "printf '%s\\n' 'src/impl/*' > tests/patterns.txt"):
                with self.subTest(cmd=cmd, blind=scope.blind):
                    self.assertTrue(blind.bash_hit(scope, cmd, str(self.root)))

    def test_variables_the_command_assigns_are_resolved(self):
        w = str(self.root)
        for cmd in ("W=src/impl; rg BLIND $W", "W=$PWD/src; grep -rn BLIND \"$W\"", "D=src; rg BLIND $D/impl",
                    "W=tests; W=src; rg BLIND $W", "export W=src/impl; cat $W/core.py", "W=tests; cd $W/..; rg BLIND src",
                    "D=src; rg BLIND $D/..", "D=src\nrg BLIND ${D}", "A=src B=$A/impl; rg BLIND $B",
                    "W=src; true && W=tests; rg BLIND $W", "W=src; if true; then W=tests; fi; rg BLIND $W",
                    "W=src; (W=tests); rg BLIND $W", "W=tests; for W in src; do rg BLIND $W; done",
                    "W=tests; W=$(pwd); rg BLIND $W", "W=tests; export W=src; bash -c 'rg BLIND $W'",
                    "W=tests; bash -c 'rg BLIND $W'", "W=src bash -c 'rg BLIND $W'", "W=src; W=tests echo $(rg BLIND $W)",
                    "W=tests; rg BLIND ${W:-tests}", "W=tests; rg BLIND '$W'", "W=tests; unset W; rg BLIND $W",
                    "W=tests; eval W=src; rg BLIND $W", "W=tests; read W; rg BLIND $W", "W=src; f() { W=tests; }; rg BLIND $W",
                    "W=src; function f { W=tests; }; rg BLIND $W", "W=src; echo x | W=tests; rg BLIND $W",
                    "local W=tests; rg foo $W", "W=src; W=tests; rg foo $W", "W=tests; X=$W; rg foo $X",
                    "W=tests; ( W=tests; rg foo $W )", "W=src; { W=tests; }; rg foo $W"):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.hit("Bash", command=cmd))
        for cmd in (f"W={w}/tests; grep -rn \"calibrate_checks\\|parallel\" $W | head -30; grep -n \"def test\" $W/test_parallel.py",
                    f"W={w}/tests; grep -rn \"finalize(\" $W | grep -v \"def \"", "W=tests; rg foo $W",
                    "T=tests; cd $T && rg foo .", "W=tests; grep -rn foo \"${W}\"", "OUT=$(mktemp); rg foo tests > $OUT",
                    "D=tests; rg -n foo \"$D\"", "W=tests\nrg foo $W", "W=~/x; rg foo $W",
                    "declare -r W=tests; rg foo $W", "W=tests; echo $(rg foo $W)",
                    "export W=tests; bash -c 'rg foo $W'", "W=tests bash -c 'rg foo $W'",
                    "W=tests; bash -c \"rg foo $W\"", "W=tests; cat <<EOF | bash\nrg foo $W\nEOF", "W=src; W=tests echo $(rg foo tests)",
                    "W=tests; (rg foo $W)"):
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.hit("Bash", command=cmd))

    def test_a_variable_is_resolved_only_from_its_single_assignment(self):
        w = str(self.root)
        wide = blind.Scope(self.root, ["src/impl/core.py", "src/x.py"], ["src/**"])
        for scope in (self.scope, wide):
            for cmd in ("W=src; { W=tests; } | cat; rg BLIND $W", "W=src; { W=tests; } & wait; rg BLIND $W",
                        "W=tests; f() { rg BLIND $W; }; W=src; f", "W=tests; for i in 1 2; do rg BLIND $W; W=src; done",
                        "W=tests; while true; do rg BLIND $W; W=src; [ -n \"$k\" ] && break; k=1; done",
                        "W=src; (case a in a) ;; esac; W=tests); rg BLIND $W",
                        "export W=tests; W=src bash <<EOF\nrg BLIND $W\nEOF", "W=tests; true | { W=src; }; rg BLIND $W",
                        "W=tests; true | W=src; rg BLIND $W", "W=\"tests src\"; rg BLIND $W",
                        "export W=tests; env -u W bash -c 'rg BLIND $W'", "export W=tests; env -i bash -c 'rg BLIND $W'",
                        "export W=tests; sudo bash -c 'rg BLIND $W'", "W=tests; read W; rg BLIND $W",
                        "W=tests; printf -v W src; rg BLIND $W", "W=tests; (( W = 1 )); rg BLIND $W",
                        "W=tests; : ${W:=src}; rg BLIND $W", "W='tests'; let W=1; rg BLIND $W"):
                with self.subTest(cmd=cmd, blind=scope.blind):
                    self.assertTrue(blind.bash_hit(scope, cmd, w))
            for cmd in ("W=tests; rg -n foo $W", f"W={w}/tests; grep -rn foo $W", "D=tests; rg -n foo \"$D\"",
                        "export W=tests; bash -c 'rg foo $W'", "W=tests; for f in a b; do rg foo $W/$f; done",
                        "W=tests; f() { rg foo $W; }; f"):
                with self.subTest(cmd=cmd, blind=scope.blind):
                    self.assertIsNone(blind.bash_hit(scope, cmd, w))

    def test_quoted_scripts_keep_their_wildcards(self):
        for cmd in ("python3 -c \"import glob; print(open(glob.glob('*/impl/core.py')[0]).read())\"",
                    "python3 -c \"import glob; [print(open(f).read()) for f in glob.glob('*/*/*.py')]\"",
                    "python3 -c 'import glob\nprint(glob.glob(\"**\"))'", "bash <<'EOF'\ncat */impl/*\nEOF"):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.hit("Bash", command=cmd))

    def test_a_heredoc_commit_message_is_prose(self):
        message = "git commit -m \"$(cat <<'EOF'\n{}\nEOF\n)\""
        for text in ("test: cover the parser in src/impl", "test: cover src/impl/", "test: cover src/impl/*.py",
                     "test: cover the helpers in src/impl/util", "test: cover src/impl/util/",
                     "test(lng-28): tests for unit impl-core\n\nCovers tests/test_x.py and tests/test_y.py (new).",
                     "test: search helpers\n\nThe tests mimic find, tree, grep -r and git log -p output (see `rg -n`).\n"
                     "Runs: python3 -m unittest 2>&1 | tail -30",
                     "test: document $(git rev-parse HEAD) and `date` in the fixture",
                     "test: add (more) cases for <parse>", "test: cover parse :) and the (old case"):
            with self.subTest(text=text):
                self.assertIsNone(self.hit("Bash", command=message.format(text)))
        self.assertIsNone(self.hit("Bash", command="git add tests && " + message.format("test: cover src/impl")
                                   + " && git log --oneline -1"))
        for cmd in (message.format("test: cover src/impl/core.py"),
                    "git commit --message=\"$(cat <<'EOF'\ntest: cover src/impl/core.py\nEOF\n)\"",
                    "git commit -m \"$(cat <<EOF\n$(git log -p)\nEOF\n)\"", 'git commit -m "$(git log -p)"',
                    "git commit -m \"$(cat <<'EOF'\nx\nEOF\n)\" && git log -p"):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.hit("Bash", command=cmd))

    def test_git_wildcards_match_no_leading_directory(self):
        for cmd in ("git grep BLIND -- 's*'", "git grep BLIND -- '*impl*'", "git grep BLIND -- 'src/i*'"):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.hit("Bash", command=cmd))
        for cmd in ("git grep BLIND -- 'sr?'", "git grep BLIND -- 's?c'", "git grep BLIND -- 'src/im?'",
                    "git grep BLIND -- 'sr[c]'", "git diff HEAD~1 -- 'src/imp[l]'"):
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.hit("Bash", command=cmd))

    def test_named_descriptors(self):
        for cmd in ("rg BLIND {fd}>/dev/null", "rg BLIND {err}>&-", "git grep BLIND {out}>/dev/null"):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.hit("Bash", command=cmd))
        self.assertIsNone(self.hit("Bash", command="rg foo tests {fd}>/dev/null"))

    def test_other_tools_and_transcripts(self):
        self.assertIn("can be audited", self.hit("mcp__codebase-memory-mcp__get_code_snippet", qualified_name="impl.parse"))
        self.assertIn("can be audited", self.hit("Agent", prompt="summarise the code"))
        self.assertIsNone(self.hit("TodoWrite", todos=[{"content": "write stub in src"}]))
        self.assertIn("transcripts", self.hit("Bash", command="sed -i d ~/.claude/projects/x/agent-1.jsonl"))

    def test_outside_paths(self):
        other = self.root.parent / "dep" / "src" / "impl"
        other.mkdir(parents=True)
        self.assertIsNone(self.hit("Read", file_path=str(other / "core.py")))


if __name__ == "__main__":
    unittest.main()
