import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from fixture import CLI, PLUGIN, sh

sys.path.insert(0, str(PLUGIN / "scripts"))

from lng import adapter as adapters  # noqa: E402
from lng import setup as lng_setup  # noqa: E402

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
            "name: ci\non: push\njobs:\n  t:\n    steps:\n"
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
        workflow = ("on: [push]\njobs:\n  t:\n    steps:\n      - run: python -m pip install pytest ruff\n"
                    "      - run: make test --features \"a b\"  # all\n"
                    "      - run: >\n          make lint\n          --strict\n")
        checks = detect(make_repo(root, {".github/workflows/ci.yml": workflow}))["checks"]
        cmds = sorted(c["cmd"] for c in checks.values())
        self.assertEqual(cmds, ['make lint --strict', 'make test --features "a b"'])
        self.assertTrue(all(c["when"] for c in checks.values()))

    def test_gitea_ci_and_unknown_command_become_a_ci_check(self):
        root = Path(self.t.name) / "g"
        root.mkdir()
        files = dict(STACKS["rust"]["files"], **{".gitea/workflows/ci.yml": "on: pull_request\njobs:\n  t:\n    steps:\n      - run: make check-structure\n"})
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


class ProfileDataTest(unittest.TestCase):
    """Tool names live in the language profiles, not in the setup code."""

    def test_setup_code_names_no_profile_tool(self):
        scripts = Path(CLI).parent / "lng"
        words = set()
        for setup in sorted((scripts.parent.parent / "packs").glob("*/setup.json")):
            data = json.loads(setup.read_text())
            forms = data.get("command_forms", {})
            words |= set(forms.get("check_words", []) + forms.get("suite_words", []) + forms.get("script_runners", [])
                         + [w.split()[0] for w in forms.get("wrappers", [])]) - set(forms.get("interpreters", []))
        self.assertTrue(words)
        for name in ("setup.py", "ci.py"):
            text = (scripts / name).read_text()
            named = [w for w in sorted(words) if re.search(r"(?<![\w-])" + re.escape(w) + r"(?![\w-])", text)]
            self.assertEqual(named, [], name)


CLIENT_CI = """name: checks
on:
  workflow_call:
jobs:
  linux:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - name: Checks
        run: |
          . /opt/env.sh
          cargo fmt -p app -- --check
          python3 tools/check-structure.py
          python3 desktop/qt/tools/check_theme_colors.py
          cargo test --locked -p app
          cat versions.json | jq -r '.[]
            | select(test("^v0\\\\.1$"))'
      - name: Build
        run: Run cargo build for the release
"""
WINDOWS_CI = """on:
  push:
    branches: [main]
jobs:
  kit:
    runs-on: windows
    defaults:
      run:
        shell: powershell
    steps:
      - run: cargo test --locked
  other:
    runs-on: ubuntu-latest
    steps:
      - shell: pwsh
        run: cargo clippy --locked
      - run: |
          & .\\build.ps1 -Test
          if ($LASTEXITCODE -ne 0) { throw "failed" }
      - run: cargo fmt --check
"""
RELEASE_CI = """on:
  push:
    tags: ["v*"]
jobs:
  r:
    runs-on: ubuntu-latest
    steps:
      - run: cargo test --release
"""
DISPATCH_CI = """on:
  workflow_dispatch:
jobs:
  r:
    runs-on: ubuntu-latest
    steps:
      - run: cargo test --locked
"""
SERVER_CI = """on:
  push:
    branches: [main]
  pull_request:
jobs:
  gateway:
    runs-on: ubuntu-latest
    defaults:
      run:
        shell: bash
        working-directory: gateway
    steps:
      - name: Tools
        working-directory: /
        run: apt-get install -y git
      - run: |
          uv run --frozen ruff check .
          uv run --frozen mypy
      - run: uv run --frozen pytest -q
  admin:
    runs-on: ubuntu-latest
    defaults:
      run:
        working-directory: admin
    steps:
      - run: pnpm install --frozen-lockfile
      - run: |
          pnpm check
          pnpm test
"""


def steps(run, extra=""):
    return "on: push\njobs:\n  t:\n    runs-on: ubuntu-latest\n" + extra + "    steps:\n      - run: |\n" + "".join(
        "          " + line + "\n" for line in run.splitlines())


class CiParsingTest(unittest.TestCase):
    def cmds(self, text):
        sys.path.insert(0, str(Path(CLI).parent))
        from lng import ci
        return [(d, c) for d, c, _ in ci.workflow_commands(text, "ci.yml")]

    def test_cd_scopes_following_lines_until_cd_up(self):
        got = self.cmds(steps("cd web\nnpm test\ncd ..\ncargo test\ncd ./x/ && make lint"))
        self.assertEqual(got, [("web", "npm test"), ("", "cargo test"), ("x", "make lint")])

    def test_cd_to_unknown_places_drops_commands(self):
        self.assertEqual(self.cmds(steps("cd /abs && make test\ncd $DIR\nmake lint")), [])

    def test_operators_quotes_and_heredocs(self):
        run = ("cargo fmt --check &&\n  cargo clippy\n"
               "python3 -c \"\nimport sys\nprint('tests passed')\n\"\n"
               "cat <<EOF\npytest tests\nEOF\nmake test")
        self.assertEqual(self.cmds(steps(run)), [("", "cargo fmt --check && cargo clippy"), ("", "make test")])

    def test_working_directory_dot_and_multiline_scalars(self):
        text = ("on: push\njobs:\n  t:\n    defaults:\n      run:\n        working-directory: .\n    steps:\n"
                "      - run: cargo test\n          --all\n      - run: cargo fmt --check\n")
        self.assertEqual(self.cmds(text), [("", "cargo test --all"), ("", "cargo fmt --check")])


class RealWorldCiTest(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.root = Path(self.t.name) / "r"
        self.root.mkdir()

    def tearDown(self):
        self.t.cleanup()

    def propose(self, files):
        return detect(make_repo(self.root, files))

    def cmds(self, adapter):
        return {n: c["cmd"] for n, c in adapter["checks"].items()}

    def test_non_commands_and_powershell_are_not_checks(self):
        files = dict(STACKS["rust"]["files"], **{".github/workflows/a.yml": CLIENT_CI})
        cmds = self.propose(files)["checks"]
        text = json.dumps(cmds)
        for bad in ("select(", "jq", "Run cargo", "env.sh"):
            self.assertNotIn(bad, text)
        self.assertEqual(self.cmds({"checks": cmds})["test"], "cargo test --locked -p app")

    def test_windows_and_powershell_steps_are_skipped(self):
        files = dict(STACKS["rust"]["files"], **{".github/workflows/ci.yml": WINDOWS_CI})
        adapter = self.propose(files)
        sources = {n: c["source"] for n, c in adapter["checks"].items()}
        self.assertEqual(adapter["checks"]["fmt"]["source"], "ci:.github/workflows/ci.yml")
        self.assertEqual(adapter["checks"]["fmt"]["cmd"], "cargo fmt --check")
        self.assertEqual(adapter["checks"]["test"]["source"], "marker:Cargo.toml")
        self.assertEqual(adapter["checks"]["clippy"]["source"], "marker:Cargo.toml")
        self.assertNotIn("ps1", json.dumps(adapter))
        self.assertNotIn("LASTEXITCODE", json.dumps(adapter))
        self.assertEqual(len(sources), 4)

    def test_release_and_dispatch_workflows_are_not_sources(self):
        files = dict(STACKS["rust"]["files"], **{".github/workflows/tags.yml": RELEASE_CI,
                                                ".github/workflows/manual.yml": DISPATCH_CI,
                                                ".github/workflows/client-release.yml": WINDOWS_CI.replace("windows", "ubuntu-latest")})
        adapter = self.propose(files)
        self.assertTrue(all(c["source"].startswith("marker:") for c in adapter["checks"].values()))

    def test_working_directory_and_subfolder_stacks(self):
        files = {"gateway/pyproject.toml": "[tool.pytest.ini_options]\n[tool.ruff]\n[tool.mypy]\n",
                 "gateway/uv.lock": "", "gateway/tests/test_a.py": "x\n",
                 "admin/package.json": json.dumps({"scripts": {"check": "svelte-check", "test": "vitest", "build": "vite build"}}),
                 "admin/pnpm-lock.yaml": "", ".github/workflows/server.yml": SERVER_CI}
        adapter = self.propose(files)
        cmds = self.cmds(adapter)
        self.assertEqual(cmds["gateway-test"], "cd gateway && uv run --frozen pytest -q")
        self.assertEqual(adapter["checks"]["gateway-test"]["when"], ["gateway/**"])
        self.assertEqual(adapter["checks"]["gateway-test"]["source"], "ci:.github/workflows/server.yml")
        self.assertEqual(cmds["gateway-lint"], "cd gateway && uv run --frozen ruff check .")
        self.assertEqual(cmds["gateway-typecheck"], "cd gateway && uv run --frozen mypy")
        self.assertEqual(cmds["admin-test"], "cd admin && pnpm test")
        self.assertEqual(cmds["admin-build"], "cd admin && pnpm run build")
        self.assertEqual(cmds["ci-pnpm-check"], "cd admin && pnpm check")
        self.assertNotIn("apt-get", json.dumps(cmds))
        self.assertNotIn("install", json.dumps(cmds))
        for check in adapter["checks"].values():
            self.assertNotEqual(check.get("when"), ["**"])
        boot = {b["cmd"]: b for b in adapter["bootstrap"]}
        self.assertEqual(boot["cd gateway && uv sync --frozen"]["creates"], "gateway/.venv")
        self.assertIn("pnpm install", " ".join(boot).replace("cd admin && ", ""))
        self.assertIn("gateway/uv.lock", adapter["lanes"]["wide"])
        self.assertIn("admin/pnpm-lock.yaml", adapter["lanes"]["wide"])
        self.assertIn(".github/**", adapter["lanes"]["hold"])
        self.assertIn("gateway/**/tests/**", adapter["tests"]["patterns"])
        self.assertEqual(lng("adapter", "check", self.write(adapter)).returncode, 0)

    def test_subfolder_lane_masks_are_scoped_except_ci_dirs(self):
        files = {"app/Cargo.toml": "[package]\n", "app/src/a.rs": "x\n"}
        lanes = self.propose(files)["lanes"]
        self.assertIn("app/.cargo/**", lanes["wide"])
        self.assertIn(".github/**", lanes["hold"])

    def test_subfolder_tests_run_from_their_folder(self):
        files = {"app/Cargo.toml": "[package]\n", "app/src/a.rs": "x\n"}
        self.assertTrue(self.propose(files)["tests"]["run"].startswith("cd app && "))

    def write(self, adapter):
        path = Path(self.t.name) / "p.json"
        path.write_text(json.dumps(adapter))
        return str(path)

    def test_masks_always_and_names(self):
        files = dict(STACKS["rust"]["files"], **{".github/workflows/a.yml": CLIENT_CI})
        adapter = self.propose(files)
        checks = adapter["checks"]
        self.assertEqual(adapter["always"], ["check-structure"])
        self.assertNotIn("when", checks["check-structure"])
        self.assertEqual(checks["check-theme-colors"]["when"], ["desktop/qt/**"])
        self.assertEqual(checks["test"]["when"], STACK_WHEN["rust"])
        self.assertEqual(checks["fmt"]["cmd"], "cargo fmt -p app -- --check")
        for name in checks:
            self.assertFalse(name.endswith("-"), name)

    def test_long_commands_are_cut_at_a_word_boundary(self):
        workflow = "on: push\njobs:\n  t:\n    steps:\n      - run: make check-installation-of-everything-here\n"
        adapter = self.propose({".github/workflows/a.yml": workflow})
        name = next(iter(adapter["checks"]))
        self.assertEqual(name, "ci-make-check-installation-of")


STACK_WHEN = {"rust": ["**/*.rs", "Cargo.toml", "**/Cargo.toml", "Cargo.lock"]}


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

    def test_a_long_check_with_a_faster_one_on_its_paths_becomes_final(self):
        root = make_repo(Path(self.t.name), {"src/a.txt": "a\n", "docs/b.txt": "b\n"})
        adapter = {"version": 1, "checks": {"quick": {"cmd": "true", "when": ["src/**"]},
                                            "long": {"cmd": "sleep 0.6", "when": ["src/**"]},
                                            "alone": {"cmd": "sleep 0.6", "when": ["docs/**"]}}}
        r, out = self.calibrate(root, adapter, "--final-secs", "0.3", "--heavy-secs", "100")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        checks = json.loads(out.read_text())["checks"]
        self.assertTrue(checks["long"]["final"])
        self.assertNotIn("final", checks["alone"], "no faster check watches docs/: it stays at the gate")
        self.assertNotIn("final", checks["quick"])
        self.assertRegex(r.stdout, r"long: ok \(0\.\ds\) final, parallel\n")
        self.assertRegex(r.stdout, r"alone: ok \(0\.\ds\) gate, parallel\n")
        self.assertEqual(lng("adapter", "check", str(out)).stdout.count("warning:"), 0)

    def test_the_longest_gate_checks_are_deferred_until_the_rest_fit_the_hook(self):
        root = make_repo(Path(self.t.name), {"a.txt": "a\n"})
        adapter = {"version": 1, "checks": {"a": {"cmd": "sleep 0.6", "when": ["**"]},
                                            "b": {"cmd": "sleep 0.3", "when": ["**"]},
                                            "c": {"cmd": "true", "when": ["**"]}}}
        r, out = self.calibrate(root, adapter, "--hook-secs", "0.5", "--heavy-secs", "100")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        checks = json.loads(out.read_text())["checks"]
        self.assertEqual([n for n, c in checks.items() if c.get("defer")], ["a"])
        self.assertRegex(r.stdout, r"a: ok \(0\.\ds\) deferred, parallel\n")
        self.assertRegex(r.stdout, r"b: ok \(0\.\ds\) gate, parallel\n")

    def test_default_thresholds_leave_quick_checks_at_the_gate(self):
        root = make_repo(Path(self.t.name), {"a.txt": "a\n"})
        adapter = {"version": 1, "checks": {"a": {"cmd": "sleep 0.6", "when": ["**"]},
                                            "b": {"cmd": "true", "when": ["**"]}}}
        r, out = self.calibrate(root, adapter)
        checks = json.loads(out.read_text())["checks"]
        self.assertEqual(checks["a"], {"cmd": "sleep 0.6", "when": ["**"], "heavy": True})
        self.assertRegex(r.stdout, r"a: ok \(0\.\ds\) gate, heavy\n")

    @unittest.skipUnless((os.cpu_count() or 1) > 1, "one processor: calibration leaves parallel off")
    def test_light_checks_that_pass_together_set_parallel(self):
        root = make_repo(Path(self.t.name), {"a.txt": "a\n", "tools/slow.py": SLOW})
        adapter = {"version": 1, "checks": {"a": {"cmd": "true", "when": ["**"]},
                                            "b": {"cmd": "true", "when": ["**"]},
                                            "slow": {"cmd": "python3 tools/slow.py", "when": ["**"]}}}
        r, out = self.calibrate(root, adapter)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        final = json.loads(out.read_text())
        self.assertEqual(final["parallel"], 2, "the heavy check is not one of them")
        self.assertRegex(r.stdout, r"a: ok \(0\.\ds\) gate, parallel\n")
        self.assertRegex(r.stdout, r"slow: ok \(0\.\ds\) gate, heavy\n")
        self.assertIn("parallel: 2 (the light checks passed while running together)", r.stdout)
        self.assertEqual(lng("adapter", "check", str(out)).returncode, 0)

    def test_checks_that_fail_only_together_leave_parallel_off(self):
        root = make_repo(Path(self.t.name), {"a.txt": "a\n"})
        alone = "mkdir .only-one 2>/dev/null || exit 1; sleep 0.4; rmdir .only-one"
        adapter = {"version": 1, "parallel": 4, "checks": {"a": {"cmd": alone, "when": ["**"]},
                                                           "b": {"cmd": alone, "when": ["**"]}}}
        r, out = self.calibrate(root, adapter, "--heavy-secs", "100")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        final = json.loads(out.read_text())
        self.assertEqual(sorted(final["checks"]), ["a", "b"], "both pass alone: neither is excluded")
        self.assertNotIn("parallel", final, "a parallel the proposal carried is taken out when it is disproved")
        self.assertRegex(r.stdout, r"parallel: off \([ab] passed alone and not while the others ran\)")
        self.assertRegex(r.stdout, r"a: ok \(0\.\ds\) gate\n")

    @unittest.skipUnless((os.cpu_count() or 1) > 1, "one processor: calibration leaves parallel off")
    def test_a_check_that_fails_twice_is_flaky_and_the_rest_stay_parallel(self):
        root = make_repo(Path(self.t.name), {"a.txt": "a\n"})
        seen = Path(self.t.name) / "seen"
        first_only = f'test ! -f "{seen}" || exit 1; touch "{seen}"'
        adapter = {"version": 1, "checks": {"a": {"cmd": "true", "when": ["**"]},
                                            "b": {"cmd": "true", "when": ["**"]},
                                            "f": {"cmd": first_only, "when": ["**"]}}}
        r, out = self.calibrate(root, adapter)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        final = json.loads(out.read_text())
        self.assertEqual(final["excluded"]["f"]["kind"], "flaky")
        self.assertEqual(final["parallel"], 2)

    def test_one_light_check_gets_no_parallel_even_when_the_proposal_carried_it(self):
        root = make_repo(Path(self.t.name), {"a.txt": "a\n"})
        r, out = self.calibrate(root, {"version": 1, "parallel": 4, "checks": {"a": {"cmd": "true", "when": ["**"]}}})
        self.assertNotIn("parallel", out.read_text())
        self.assertNotIn("parallel", r.stdout)

    def test_a_check_that_needs_what_another_leaves_behind_keeps_parallel_off(self):
        root = make_repo(Path(self.t.name), {"a.txt": "a\n"})
        adapter = {"version": 1, "checks": {"gen": {"cmd": "sleep 0.3; mkdir -p gen; touch gen/x", "when": ["**"]},
                                            "use": {"cmd": "test -f gen/x", "when": ["**"]}}}
        r, out = self.calibrate(root, adapter, "--heavy-secs", "100")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        final = json.loads(out.read_text())
        self.assertEqual(sorted(final["checks"]), ["gen", "use"])
        self.assertNotIn("parallel", final, "the checks run together in a worktree none of them has touched")
        self.assertIn("parallel: off (use passed alone and not while the others ran)", r.stdout)
        self.assertEqual(sh(root, "git", "worktree", "list").count("\n"), 0)

    def test_a_kept_light_check_was_not_proven_beside_the_others(self):
        root = make_repo(Path(self.t.name), {"a.txt": "a\n"})
        adapter = {"version": 1, "checks": {n: {"cmd": "true", "when": ["**"]} for n in ("a", "b", "k")}}
        r, out = self.calibrate(root, adapter, "--keep", "k")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("parallel", json.loads(out.read_text()))
        self.assertIn("parallel: off (k did not run here beside the others)", r.stdout)

    def test_stdout_gets_the_adapter_without_out(self):
        root = make_repo(Path(self.t.name), {"a.txt": "a\n"})
        path = Path(self.t.name) / "in.json"
        path.write_text(json.dumps({"version": 1, "checks": {"a": {"cmd": "true", "when": ["**"]}}}))
        r = lng("setup", "calibrate", "--root", str(root), "--adapter", str(path))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout.split("adapter:\n", 1)[1])["checks"]["a"]["cmd"], "true")


class PlaceTest(unittest.TestCase):
    FILES = ["src/a.py", "src/deep/b.py", "docs/c.md"]

    def place(self, checks, timed, always=(), final_secs=10, hook_secs=None):
        final = {"checks": json.loads(json.dumps(checks)), "always": list(always)}
        lng_setup.place(final, timed, self.FILES, final_secs, hook_secs)
        return {n: sorted(k for k in ("final", "defer") if c.get(k)) for n, c in final["checks"].items()}

    def test_final_needs_a_faster_check_on_every_watched_file(self):
        checks = {"unit": {"when": ["src/*.py"]}, "full": {"when": ["src/**"]}}
        self.assertEqual(self.place(checks, {"unit": 1, "full": 60}), {"unit": [], "full": []},
                         "src/deep/b.py would lose its only check")
        checks["unit"]["when"] = ["src/**"]
        self.assertEqual(self.place(checks, {"unit": 1, "full": 60})["full"], ["final"])

    def test_a_slower_or_untimed_check_does_not_guard_the_path(self):
        checks = {"a": {"when": ["src/**"]}, "b": {"when": ["src/**"]}, "ci": {"when": ["src/**"], "runner": "manual"}}
        self.assertEqual(self.place(checks, {"a": 60, "b": 90}), {"a": [], "b": ["final"], "ci": []})

    def test_a_final_check_does_not_guard_a_slower_one(self):
        checks = {"quick": {"when": ["src/**"]}, "mid": {"when": ["**"]}, "slow": {"when": ["docs/**"]}}
        placed = self.place(checks, {"quick": 1, "mid": 20, "slow": 40})
        self.assertEqual(placed, {"quick": [], "mid": [], "slow": ["final"]}, "mid stays: docs/ has no faster check")

    def test_an_always_check_needs_a_faster_check_on_every_file(self):
        checks = {"guard": {}, "sweep": {}, "unit": {"when": ["src/**"]}}
        self.assertEqual(self.place(checks, {"guard": 1, "sweep": 60, "unit": 2}, always=["guard", "sweep"])["sweep"],
                         ["final"])
        self.assertEqual(self.place(checks, {"sweep": 60, "unit": 2}, always=["sweep"])["sweep"], [],
                         "docs/c.md would lose its only check")

    def test_what_place_makes_final_draws_no_warning_from_adapter_check(self):
        final = {"version": 1, "always": ["sweep"],
                 "checks": {"sweep": {"cmd": "true"}, "unit": {"cmd": "true", "when": ["**"]}}}
        lng_setup.place(final, {"sweep": 60, "unit": 2}, self.FILES, 10, None)
        self.assertTrue(final["checks"]["sweep"]["final"])
        self.assertEqual(adapters.unguarded(final, self.FILES), [])
        final["checks"]["unit"]["when"] = ["src/**"]
        self.assertEqual(adapters.unguarded(final, self.FILES), [
            "checks.sweep: final and always, and 1 files have no gate check (for example docs/c.md)"])

    def test_a_check_covered_from_the_gate_does_not_become_final(self):
        checks = {"lint": {"cmd": "true", "when": ["src/**"]}, "unit": {"cmd": "true", "when": ["src/**"]},
                  "all": {"cmd": "true", "when": ["**"], "covers": ["unit"]}}
        timed = {"lint": 5, "unit": 400, "all": 900}
        self.assertEqual(self.place(checks, timed, final_secs=300), {"lint": [], "unit": [], "all": []},
                         "all stays at the gate for docs/, so the unit suite it covers cannot leave")
        final = {"version": 1, "checks": json.loads(json.dumps(checks)), "always": []}
        lng_setup.place(final, timed, self.FILES, 300, None)
        self.assertEqual(adapters.validate(final), [])
        checks["lint"]["when"] = ["**"]
        self.assertEqual(self.place(checks, timed, final_secs=300), {"lint": [], "unit": ["final"], "all": ["final"]},
                         "one final check may cover another")

    def test_a_check_that_watches_no_file_stays(self):
        checks = {"quick": {"when": ["**"]}, "gone": {"when": ["legacy/**"]}}
        self.assertEqual(self.place(checks, {"quick": 1, "gone": 60})["gone"], [])

    def test_flags_from_the_proposal_stay_and_count(self):
        checks = {"a": {"when": ["**"], "defer": True}, "b": {"when": ["**"]}, "c": {"when": ["**"], "final": True}}
        placed = self.place(checks, {"a": 500, "b": 200, "c": 900}, final_secs=1000, hook_secs=300)
        self.assertEqual(placed, {"a": ["defer"], "b": [], "c": ["final"]}, "only b is left at the gate, and it fits")

    def test_defer_takes_the_longest_first(self):
        checks = {n: {"when": ["**"]} for n in "abcd"}
        placed = self.place(checks, {"a": 200, "b": 150, "c": 100, "d": 5}, final_secs=None, hook_secs=120)
        self.assertEqual(placed, {"a": ["defer"], "b": ["defer"], "c": [], "d": []})


if __name__ == "__main__":
    unittest.main()
