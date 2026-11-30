import json
import sys
import tempfile
import unittest
from pathlib import Path

from fixture import Fixture, PLUGIN, unit
from test_setup import lng, make_repo

sys.path.insert(0, str(PLUGIN / "scripts"))

from lng import packs  # noqa: E402
from lng.adapter import select_checks, unguarded, validate  # noqa: E402

EXAMPLE = PLUGIN.parent.parent / "docs" / "examples" / "unreal.lng.json"

FILES = {
    "Game.uproject": json.dumps({"FileVersion": 3, "Modules": [{"Name": "Game"}]}),
    "Source/Game/Game.cpp": "int x;\n",
    "Source/Game/Game.Build.cs": "// build\n",
    "Plugins/Fx/Source/Fx/Fx.cpp": "int y;\n",
    "Config/DefaultEngine.ini": "[x]\n",
    "Content/Characters/hero.uasset": "bin\n",
    "Content/Maps/start.umap": "bin\n",
    "Content/Maps/readme.txt": "text\n",
}


def example():
    return json.loads(EXAMPLE.read_text())


class UnrealExampleTest(unittest.TestCase):
    """Unreal is not a language profile: it ships as an example adapter in docs/examples."""

    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.root = make_repo(self.t.name, FILES)
        self.adapter = example()

    def tearDown(self):
        self.t.cleanup()

    def test_no_unreal_profile_in_the_plugin(self):
        self.assertNotIn("unreal", packs.names())
        r = lng("setup", "detect", "--root", str(self.root))
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)

    def test_example_has_build_automation_package_and_playtest(self):
        checks = self.adapter["checks"]
        self.assertEqual(sorted(checks), ["automation", "automation-full", "editor-build", "package", "playtest"])
        build, auto, play = checks["editor-build"], checks["automation"], checks["playtest"]
        self.assertIn("Build.sh", build["cmd"])
        self.assertIn("${UE_PROJECT}Editor", build["cmd"])
        self.assertIn("$UE_PROJECT.uproject", build["cmd"])
        self.assertIn("UnrealEditor-Cmd", auto["cmd"])
        self.assertIn("Automation RunTests $UE_SMOKE", auto["cmd"])
        self.assertIn("Automation RunTests Project", checks["automation-full"]["cmd"])
        for flag in ("-unattended", "-nullrhi"):
            self.assertIn(flag, auto["cmd"])
        self.assertTrue(auto["suite"])
        self.assertIn("RunUAT.sh", checks["package"]["cmd"])
        self.assertIn("BuildCookRun", checks["package"]["cmd"])
        for check in (build, auto):
            self.assertEqual(check["when"], ["Source/**", "*.uproject", "Plugins/**/Source/**"])
            self.assertTrue(check["env"]["UE_ROOT"].startswith("<"))
            self.assertTrue(check["env"]["UE_PROJECT"].startswith("<"))
            self.assertTrue(check["heavy"])
        self.assertEqual(play["runner"], "manual")
        self.assertTrue(play["ask"])
        self.assertEqual(self.adapter["lanes"]["exclusive"], ["Content/**/*.uasset", "Content/**/*.umap"])
        self.assertEqual(validate(self.adapter), [])
        self.assertEqual(lng("adapter", "check", str(EXAMPLE)).returncode, 0)

    def names(self, files):
        return sorted(c["name"] for c in select_checks(self.adapter, files))

    def test_source_edit_selects_build_and_automation(self):
        self.assertEqual(self.names(["Source/Game/Game.cpp"]), ["automation", "editor-build"])
        self.assertEqual(self.names(["Plugins/Fx/Source/Fx/Fx.cpp"]), ["automation", "editor-build"])
        self.assertEqual(self.names(["Game.uproject"]), ["automation", "editor-build", "package"])

    def test_the_whole_project_suite_runs_once_at_the_end(self):
        full = self.adapter["checks"]["automation-full"]
        self.assertTrue(full["final"])
        self.assertEqual(full["covers"], ["automation"])
        at_final = sorted(c["name"] for c in select_checks(self.adapter, ["Source/Game/Game.cpp"], final=True))
        self.assertEqual(at_final, ["automation-full", "editor-build"], "the full suite replaces the fast filter")
        self.assertEqual(unguarded(self.adapter), [], "every path of the final suite has a gate check")

    def test_asset_edit_selects_only_the_playtest(self):
        self.assertEqual(self.names(["Content/Maps/start.umap"]), ["playtest"])
        self.assertEqual(self.names(["Content/Characters/hero.uasset"]), [])
        self.assertEqual(self.names(["README.md"]), [])

    def test_calibrate_does_not_run_unfilled_engine_checks(self):
        out = Path(self.t.name) / "out.json"
        r = lng("setup", "calibrate", "--root", str(self.root), "--adapter", str(EXAMPLE), "--out", str(out))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        final = json.loads(out.read_text())
        self.assertEqual(list(final["checks"]), ["playtest"])
        for name in ("editor-build", "automation", "automation-full", "package"):
            self.assertEqual(final["excluded"][name]["kind"], "env")


class UnrealExclusiveTest(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.f = Fixture(self.t.name, example(), FILES)

    def tearDown(self):
        self.t.cleanup()

    def test_two_units_on_assets_are_serialized(self):
        a = unit("a", ["Content/Characters/**"])
        b = unit("b", ["Content/Maps/**"])
        c = unit("c", ["Source/**"])
        r = self.f.plan([a, b, c])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("serialized: a and b", r.stdout)
        self.assertEqual([d["unit"] for d in self.f.dispatch()["dispatch"]], ["a", "c"])
        self.assertEqual(self.f.dispatch()["exclusive_wait"], ["b"])


if __name__ == "__main__":
    unittest.main()
