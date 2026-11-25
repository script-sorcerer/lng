import json
from pathlib import Path
import unittest

from fixture import Case, base_adapter, sh, unit


class AdapterCheckTest(Case):
    def check(self, adapter):
        self.f.set_adapter(adapter)
        return self.f.lng("adapter", "check", str(self.f.adapter_path))

    def test_valid_adapter_passes(self):
        r = self.check(base_adapter())
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("adapter ok: 2 checks", r.stdout)

    def test_invalid_adapters_are_rejected_with_a_reason(self):
        cases = [
            ({"version": 2}, "version: must be 1"),
            ({"language": "de"}, "language"),
            ({"checks": {}}, "checks: a non-empty object"),
            ({"always": ["nope"]}, "always: unknown check nope"),
            ({"checks": {"x": {"cmd": ""}}}, "checks.x.cmd"),
            ({"checks": {"x": {"cmd": "true", "runner": "ssh:box"}}}, "checks.x.runner"),
            ({"checks": {"x": {"runner": "manual"}}}, "checks.x.ask"),
            ({"checks": {"x": {"cmd": "true", "timeout": 0}}}, "checks.x.timeout"),
            ({"checks": {"x": {"cmd": "true", "services": ["pg"]}}}, "unknown service pg"),
            ({"services": {"pg": {"up": "x"}}}, "services.pg: needs up and health"),
            ({"lanes": {"exclusive": "Content/**"}}, "lanes.exclusive"),
            ({"tests": {"patterns": ["t/**"], "run": "pytest"}}, "tests.run: a command with {files}"),
            ({"tests": {"patterns": [], "run": "x {files}"}}, "tests.patterns"),
            ({"tests": {"patterns": ["t/**"], "run": "x {files}", "mutation": {"threshold": 2}}}, "tests.mutation"),
        ]
        for patch, expected in cases:
            with self.subTest(expected=expected):
                adapter = base_adapter()
                for key, value in patch.items():
                    if key == "checks":
                        adapter["checks"] = value or {}
                        adapter["always"] = [] if value is not None else adapter["always"]
                        if not value:
                            adapter["checks"] = {}
                    else:
                        adapter[key] = value
                r = self.check(adapter)
                self.assertEqual(r.returncode, 1, r.stdout)
                self.assertIn(expected, r.stdout)

    def test_manual_and_remote_runners_are_valid(self):
        adapter = base_adapter()
        adapter["checks"]["play"] = {"runner": "manual", "ask": "drive one lap"}
        adapter["checks"]["win"] = {"cmd": "dotnet build", "runner": "remote:ssh:winbox"}
        adapter["checks"]["ci"] = {"cmd": "ci", "runner": "remote:ci:gitea"}
        self.assertEqual(self.check(adapter).returncode, 0)

    def test_invalid_adapter_stops_plan(self):
        adapter = base_adapter()
        adapter["version"] = 7
        self.f.set_adapter(adapter)
        r = self.f.plan([unit("a", ["src/**"])])
        self.assertEqual(r.returncode, 1)
        self.assertIn("version", r.stderr)


class DriftTest(Case):
    def test_mask_without_files_warns_on_plan(self):
        adapter = base_adapter()
        adapter["checks"]["gone"] = {"when": ["desktop/qt/**"], "cmd": "true"}
        self.f.set_adapter(adapter)
        r = self.f.plan([unit("a", ["src/**"])])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("drift: checks.gone.when: desktop/qt/** matches no tracked file", r.stdout)
        self.assertNotIn("checks.src.when", r.stdout)

    def test_adapter_check_reports_drift_in_a_repo(self):
        adapter = base_adapter()
        adapter["checks"]["gone"] = {"when": ["old/**"], "cmd": "true"}
        path = self.f.repo / ".claude/lng.json"
        path.parent.mkdir()
        path.write_text(json.dumps(adapter))
        r = self.f.lng("adapter", "check", str(path))
        self.assertEqual(r.returncode, 0)
        self.assertIn("drift: checks.gone.when: old/**", r.stdout)


class ExclusiveTest(Case):
    adapter = dict(base_adapter(), lanes={"exclusive": ["Content/**/*.uasset", "Content/**/*.umap"]})

    def test_units_sharing_exclusive_files_are_serialized(self):
        a = unit("a", ["Content/Characters/**"])
        b = unit("b", ["Content/Maps/**"])
        c = unit("c", ["src/**"])
        r = self.f.plan([a, b, c])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("serialized: a and b", r.stdout)
        first = [d["unit"] for d in self.f.dispatch()["dispatch"]]
        self.assertEqual(first, ["a", "c"])
        self.assertEqual(self.f.dispatch()["exclusive_wait"], ["b"])

    def test_released_after_merge(self):
        a = unit("a", ["Content/Characters/**"])
        b = unit("b", ["Content/Maps/**"])
        self.f.plan([a, b])
        d = self.f.dispatch()["dispatch"][0]
        wt = self.f.worker(json.loads(Path(d["prompt"].split()[1]).read_text())["base"])
        self.f.commit(wt, "Content/Characters/hero.uasset", "bin\n")
        self.f.gate(wt, d["prompt"])
        self.assertEqual(self.f.lng("merge", "--run", "r1", "--unit", "a").returncode, 0)
        self.assertEqual([x["unit"] for x in self.f.dispatch()["dispatch"]], ["b"])

    def test_units_with_an_edge_are_not_reported(self):
        a = unit("a", ["Content/Characters/**"])
        b = unit("b", ["Content/Maps/**"])
        r = self.f.plan([a, b], [{"from": "a", "to": "b", "carries": "Content/Characters/hero.uasset"}])
        self.assertNotIn("serialized", r.stdout)


if __name__ == "__main__":
    unittest.main()
