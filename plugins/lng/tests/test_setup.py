import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from fixture import CLI, sh

OK = "import sys\nsys.exit(0)\n"
FAIL = "import sys\nprint('boom: broken on clean HEAD')\nsys.exit(1)\n"
FLAKY = ("import os, sys\n"
         "if os.path.exists('.flaky-seen'):\n    sys.exit(0)\n"
         "open('.flaky-seen', 'w').close()\nsys.exit(1)\n")
SLOW = "import time\ntime.sleep(0.8)\n"

STACKS = {
    "rust": {
        "files": {"Cargo.toml": "[package]\nname = \"x\"\n", "Cargo.lock": "", "src/main.rs": "fn main() {}\n"},
        "checks": {"build": "cargo build --locked --all-targets", "test": "cargo test --locked",
                   "clippy": "cargo clippy --locked --all-targets -- -D warnings", "fmt": "cargo fmt --check"},
        "bootstrap": None,
    },
    "node": {
        "files": {"package.json": json.dumps({"scripts": {"test": "vitest run", "lint": "eslint .",
                                                          "typecheck": "tsc --noEmit", "build": "vite build"}}),
                  "package-lock.json": "{}", "src/a.ts": "export {}\n"},
        "checks": {"test": "npm run test", "lint": "npm run lint", "typecheck": "npm run typecheck",
                   "build": "npm run build"},
        "bootstrap": "npm ci",
    },
    "python": {
        "files": {"pyproject.toml": "[tool.pytest.ini_options]\n[tool.ruff]\n[tool.mypy]\n", "uv.lock": "",
                  "app/a.py": "x = 1\n", "tests/test_a.py": "def test_a(): pass\n"},
        "checks": {"test": "uv run pytest -q", "lint": "uv run ruff check .", "typecheck": "uv run mypy ."},
        "bootstrap": "uv sync --frozen",
    },
}


def make_repo(tmp, files):
    root = Path(tmp) / "repo"
    root.mkdir()
    sh(root, "git", "init", "-q", "-b", "main")
    sh(root, "git", "config", "user.email", "t@example.invalid")
    sh(root, "git", "config", "user.name", "t")
    write(root, files)
    sh(root, "git", "add", "-A")
    sh(root, "git", "commit", "-qm", "init")
    return root


def write(root, files):
    for rel, text in files.items():
        target = Path(root) / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)


def lng(*args, cwd=None):
    env = {**os.environ, "LNG_HOME": tempfile.gettempdir() + "/lng-test-home"}
    return subprocess.run([sys.executable, "-I", str(CLI), *args], capture_output=True, text=True, cwd=cwd, env=env)


def detect(root):
    r = lng("setup", "detect", "--root", str(root))
    assert r.returncode == 0, r.stdout + r.stderr
    return json.loads(r.stdout)


class DetectTest(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.t.cleanup()

    def test_each_stack_gets_its_checks_lanes_and_sources(self):
        for stack, spec in STACKS.items():
            with self.subTest(stack=stack):
                base = Path(self.t.name) / stack
                base.mkdir()
                root = make_repo(base, spec["files"])
                adapter = detect(root)
                self.assertEqual({n: c["cmd"] for n, c in adapter["checks"].items()}, spec["checks"])
                for check in adapter["checks"].values():
                    self.assertTrue(check["source"].startswith("marker:"))
                    self.assertTrue(check["when"])
                self.assertIn(".github/**", adapter["lanes"]["hold"])
                self.assertTrue(adapter["lanes"]["wide"])
                suites = [n for n, c in adapter["checks"].items() if c.get("suite")]
                self.assertEqual(suites, ["test"])
                boot = [b["cmd"] for b in adapter.get("bootstrap", [])]
                self.assertEqual(boot, [spec["bootstrap"]] if spec["bootstrap"] else [])
                self.assertTrue(adapter["tests"]["patterns"])

    def test_proposed_adapter_passes_the_validator(self):
        for stack, spec in STACKS.items():
            root = Path(self.t.name) / stack
            root.mkdir()
            make_repo(root, spec["files"])
            path = Path(self.t.name) / f"{stack}.json"
            path.write_text(json.dumps(detect(root / "repo")))
            self.assertEqual(lng("adapter", "check", str(path)).returncode, 0, stack)

    def test_no_stack_is_an_error(self):
        root = Path(self.t.name) / "empty"
        root.mkdir()
        r = lng("setup", "detect", "--root", str(root))
        self.assertEqual(r.returncode, 1)
        self.assertIn("checks", r.stderr)

    def test_node_without_test_script_and_pnpm(self):
        root = Path(self.t.name) / "n"
        root.mkdir()
        files = {"package.json": json.dumps({"scripts": {"test": "echo \"Error: no test specified\" && exit 1",
                                                          "lint": "eslint ."}}), "pnpm-lock.yaml": ""}
        adapter = detect(make_repo(root, files))
        self.assertEqual({n: c["cmd"] for n, c in adapter["checks"].items()}, {"lint": "pnpm run lint"})
        self.assertEqual(adapter["bootstrap"][0]["cmd"], "pnpm install --frozen-lockfile")

    def test_ci_commands_win_over_markers_and_are_recorded(self):
        root = Path(self.t.name) / "c"
        root.mkdir()
        workflow = (
            "name: ci\njobs:\n  t:\n    steps:\n"
            "      - uses: actions/checkout@v4\n"
            "      - run: cargo test --workspace\n"
            "      - name: lint\n        run: |\n          cargo clippy --all-targets -- -D warnings\n"
            "          cargo build --release \\\n            --locked\n"
            "          echo done\n"
            "      - run: npm ci\n"
            "      - run: ${{ matrix.cmd }} test\n"
            "      - run: cargo publish\n"
        )
        files = dict(STACKS["rust"]["files"], **{".github/workflows/ci.yml": workflow})
        adapter = detect(make_repo(root, files))
        checks = adapter["checks"]
        self.assertEqual(checks["test"]["cmd"], "cargo test --workspace")
        self.assertEqual(checks["test"]["source"], "ci:.github/workflows/ci.yml")
        self.assertTrue(checks["test"]["suite"])
        self.assertEqual(checks["clippy"]["cmd"], "cargo clippy --all-targets -- -D warnings")
        self.assertEqual(checks["build"]["cmd"], "cargo build --release --locked")
        self.assertEqual(checks["fmt"]["source"], "marker:Cargo.toml")
        self.assertEqual(len(checks), 4)

    def test_ci_quoting_folding_installs_and_no_stack(self):
        root = Path(self.t.name) / "q"
        root.mkdir()
        workflow = ("steps:\n  - run: python -m pip install pytest ruff\n"
                    "  - run: make test --features \"a b\"  # all\n"
                    "  - run: >\n      make lint\n      --strict\n")
        checks = detect(make_repo(root, {".github/workflows/ci.yml": workflow}))["checks"]
        cmds = sorted(c["cmd"] for c in checks.values())
        self.assertEqual(cmds, ['make lint --strict', 'make test --features "a b"'])
        self.assertTrue(all(c["when"] for c in checks.values()))

    def test_gitea_ci_and_unknown_command_become_a_ci_check(self):
        root = Path(self.t.name) / "g"
        root.mkdir()
        files = dict(STACKS["rust"]["files"], **{".gitea/workflows/ci.yml": "steps:\n  - run: make check-structure\n"})
        adapter = detect(make_repo(root, files))
        extra = [c for n, c in adapter["checks"].items() if n.startswith("ci-")]
        self.assertEqual(len(extra), 1)
        self.assertEqual(extra[0]["cmd"], "make check-structure")
        self.assertEqual(extra[0]["source"], "ci:.gitea/workflows/ci.yml")
        self.assertTrue(extra[0]["when"])

    def test_readme_checks_section(self):
        root = Path(self.t.name) / "d"
        root.mkdir()
        readme = ("# X\n\n```sh\nmake deploy-all\n```\n\n## Checks\n\n```sh\n$ make test-all\n# comment\n"
                  "pip install -e .\n```\n\n## Other\n\n```sh\nmake lint-other\n```\n")
        files = dict(STACKS["python"]["files"], **{"README.md": readme})
        adapter = detect(make_repo(root, files))
        docs = [c for c in adapter["checks"].values() if c["source"] == "docs:README.md"]
        self.assertEqual([c["cmd"] for c in docs], ["make test-all"])


def fake_adapter(root, stack):
    adapter = detect(root)
    names = sorted(adapter["checks"])
    scripts = [OK, FAIL, FLAKY, SLOW]
    for i, name in enumerate(names):
        adapter["checks"][name]["cmd"] = f"python3 tools/fake{i}.py"
        adapter["checks"][name].pop("suite", None)
    files = {f"tools/fake{i}.py": text for i, text in enumerate(scripts[:len(names)])}
    return adapter, names, files


class CalibrateTest(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.t.cleanup()

    def calibrate(self, root, adapter, *extra):
        path = Path(self.t.name) / "in.json"
        path.write_text(json.dumps(adapter))
        out = Path(self.t.name) / "out.json"
        r = lng("setup", "calibrate", "--root", str(root), "--adapter", str(path), "--out", str(out),
                "--heavy-secs", "0.5", *extra)
        return r, out

    def test_failing_flaky_and_slow_checks_per_stack(self):
        for stack, spec in STACKS.items():
            with self.subTest(stack=stack):
                base = Path(self.t.name) / stack
                base.mkdir()
                root = make_repo(base, spec["files"])
                adapter, names, files = fake_adapter(root, stack)
                write(root, files)
                sh(root, "git", "add", "-A")
                sh(root, "git", "commit", "-qm", "tools")
                r, out = self.calibrate(root, adapter)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                final = json.loads(out.read_text())
                ok, bad, flaky = names[0], names[1], names[2]
                self.assertIn(ok, final["checks"])
                self.assertNotIn("heavy", final["checks"][ok])
                self.assertEqual(final["excluded"][bad]["kind"], "fails")
                self.assertIn("boom", final["excluded"][bad]["reason"])
                self.assertEqual(final["excluded"][flaky]["kind"], "flaky")
                self.assertNotIn(bad, final["checks"])
                self.assertNotIn(flaky, final["checks"])
                if len(names) > 3:
                    self.assertTrue(final["checks"][names[3]]["heavy"])
                self.assertIn(f"{bad}: excluded (fails)", r.stdout)
                self.assertIn(f"{flaky}: excluded (flaky)", r.stdout)
                self.assertEqual(lng("adapter", "check", str(out)).returncode, 0)
                self.assertFalse((root / ".flaky-seen").exists())
                self.assertFalse((root / ".claude/lng.json").exists())
                self.assertEqual(sh(root, "git", "worktree", "list").count("\n"), 0)
                self.assertEqual(sh(root, "git", "status", "--porcelain"), "")

    def test_slow_check_is_marked_heavy(self):
        root = make_repo(Path(self.t.name), {"tools/slow.py": SLOW, "tools/ok.py": OK})
        adapter = {"version": 1, "checks": {"slow": {"cmd": "python3 tools/slow.py", "when": ["**"]},
                                            "quick": {"cmd": "python3 tools/ok.py", "when": ["**"]}}}
        r, out = self.calibrate(root, adapter)
        final = json.loads(out.read_text())
        self.assertTrue(final["checks"]["slow"]["heavy"])
        self.assertNotIn("heavy", final["checks"]["quick"])
        self.assertIn("slow: ok", r.stdout)

    def test_missing_command_gets_requires_and_a_proposed_runner(self):
        root = make_repo(Path(self.t.name), {"a.txt": "a\n", ".gitea/workflows/ci.yml": "x\n"})
        adapter = {"version": 1, "checks": {"t": {"cmd": "no-such-tool-xyz --go", "when": ["**"]},
                                            "u": {"cmd": "true", "when": ["**"]}}}
        r, out = self.calibrate(root, adapter)
        final = json.loads(out.read_text())
        self.assertEqual(final["excluded"]["t"]["kind"], "requires")
        self.assertEqual(final["excluded"]["t"]["requires"], "no-such-tool-xyz")
        self.assertEqual(final["excluded"]["t"]["propose_runner"], "remote:ci:gitea")
        self.assertIn("propose remote:ci:gitea", r.stdout)

    def test_bootstrap_runs_only_when_asked(self):
        root = make_repo(Path(self.t.name), {"a.txt": "a\n"})
        adapter = {"version": 1, "checks": {"a": {"cmd": "test -f ready", "when": ["**"]}},
                   "bootstrap": [{"when": ["a.txt"], "cmd": "touch ready", "creates": "ready"}]}
        r, out = self.calibrate(root, adapter)
        self.assertEqual(r.returncode, 1)
        r, out = self.calibrate(root, adapter, "--bootstrap")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertEqual(sh(root, "git", "status", "--porcelain"), "")

    def test_manual_check_is_kept_and_not_run(self):
        root = make_repo(Path(self.t.name), {"a.txt": "a\n"})
        adapter = {"version": 1, "checks": {"play": {"runner": "manual", "ask": "drive a lap"},
                                            "u": {"cmd": "true", "when": ["**"]}}}
        r, out = self.calibrate(root, adapter)
        self.assertIn("play", json.loads(out.read_text())["checks"])

    def test_skip_and_unset_env_placeholders(self):
        root = make_repo(Path(self.t.name), {"a.txt": "a\n"})
        adapter = {"version": 1, "checks": {"a": {"cmd": "true", "when": ["**"]},
                                            "b": {"cmd": "true", "env": {"UE_ROOT": "<engine path>"}},
                                            "c": {"cmd": "true"}}}
        r, out = self.calibrate(root, adapter, "--skip", "c")
        final = json.loads(out.read_text())
        self.assertEqual(sorted(final["checks"]), ["a"])
        self.assertEqual(final["excluded"]["b"]["kind"], "env")
        self.assertEqual(final["excluded"]["c"]["kind"], "skipped")

    def test_nothing_left_is_an_error_and_writes_nothing(self):
        root = make_repo(Path(self.t.name), {"tools/fail.py": FAIL})
        adapter = {"version": 1, "checks": {"a": {"cmd": "python3 tools/fail.py"}}}
        r, out = self.calibrate(root, adapter, "--write")
        self.assertEqual(r.returncode, 1)
        self.assertFalse(out.exists())
        self.assertFalse((root / ".claude/lng.json").exists())

    def test_write_only_when_asked(self):
        root = make_repo(Path(self.t.name), {"a.txt": "a\n"})
        adapter = {"version": 1, "checks": {"a": {"cmd": "true", "when": ["**"]}}}
        r, _ = self.calibrate(root, adapter)
        self.assertFalse((root / ".claude/lng.json").exists())
        r, _ = self.calibrate(root, adapter, "--write")
        written = json.loads((root / ".claude/lng.json").read_text())
        self.assertEqual(list(written["checks"]), ["a"])

    def test_stdout_gets_the_adapter_without_out(self):
        root = make_repo(Path(self.t.name), {"a.txt": "a\n"})
        path = Path(self.t.name) / "in.json"
        path.write_text(json.dumps({"version": 1, "checks": {"a": {"cmd": "true", "when": ["**"]}}}))
        r = lng("setup", "calibrate", "--root", str(root), "--adapter", str(path))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout.split("adapter:\n", 1)[1])["checks"]["a"]["cmd"], "true")


if __name__ == "__main__":
    unittest.main()
