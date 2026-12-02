import json
import tempfile
import unittest
from pathlib import Path

from fixture import Case, base_adapter, sh, unit

PLAY = {"when": ["src/**"], "runner": "manual", "ask": "drive one lap"}


class ManualCase(Case):
    scope = ["src/**"]

    def setUp(self):
        super().setUp()
        adapter = base_adapter()
        adapter["checks"]["play"] = dict(PLAY, when=self.scope)
        self.f.set_adapter(adapter)
        self.f.plan([unit("a", self.scope)])
        self.prompt = self.f.dispatch()["dispatch"][0]["prompt"]
        contract = json.loads(Path(self.prompt.split()[1]).read_text())
        self.wt = self.f.worker(contract["base"])

    def finish(self, rel="src/a.txt", text="good\n"):
        self.f.commit(self.wt, rel, text)
        return self.f.gate(self.wt, self.prompt)

    def evidence(self, *args):
        return self.f.lng("evidence", "--run", "r1", "--unit", "a", "--check", "play", *args)

    def merge(self, *args):
        return self.f.lng("merge", "--run", "r1", "--unit", "a", *args)


class ManualTest(ManualCase):
    def test_missing_evidence_is_pending_with_the_ask_text_and_blocks_merge(self):
        r = self.finish()
        self.assertEqual(r.stdout.strip(), "")
        v = self.f.verdict("a")
        self.assertEqual(v["verdict"], "manual-pending")
        play = [c for c in v["checks"] if c["name"] == "play"][0]
        self.assertEqual((play["status"], play["note"]), ("pending", "drive one lap"))
        self.assertEqual(self.merge().returncode, 1)
        self.assertIn("waiting for manual evidence", self.f.lng("collect", "--run", "r1", "--unit", "a").stdout)

    def test_pass_evidence_turns_green_and_allows_merge(self):
        self.finish()
        r = self.evidence("--pass", "--note", "one lap, fine")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("a: green", r.stdout)
        self.assertEqual(self.f.verdict("a")["verdict"], "green")
        self.assertEqual(self.merge().returncode, 0)

    def test_fail_evidence_is_red(self):
        self.finish()
        r = self.evidence("--fail", "--note", "car clips the wall")
        self.assertIn("a: red", r.stdout)
        v = self.f.verdict("a")
        self.assertEqual(v["verdict"], "red")
        self.assertIn("car clips the wall", v["evidence"])
        self.assertEqual(self.merge().returncode, 1)

    def test_evidence_files_are_copied_beside_the_record(self):
        self.finish()
        shot = Path(self.t.name) / "shot.png"
        shot.write_bytes(b"png")
        self.evidence("--pass", "--note", "ok", "--file", str(shot))
        head = self.f.verdict("a")["head"]
        base = self.f.home / "runs/r1/units/a.evidence"
        record = json.loads((base / f"play.{head}.json").read_text())
        self.assertEqual((record["result"], record["files"]), ("pass", ["shot.png"]))
        self.assertEqual((base / f"play.{head}.files/shot.png").read_bytes(), b"png")

    def test_evidence_for_an_old_head_does_not_count_for_a_new_head(self):
        self.finish()
        self.evidence("--pass", "--note", "ok")
        first = self.f.verdict("a")["head"]
        self.f.commit(self.wt, "src/a.txt", "better\n")
        self.f.gate(self.wt, self.prompt)
        v = self.f.verdict("a")
        self.assertNotEqual(v["head"], first)
        self.assertEqual(v["verdict"], "manual-pending")
        self.assertEqual(self.merge().returncode, 1)
        self.evidence("--pass", "--note", "again")
        self.assertEqual(self.f.verdict("a")["verdict"], "green")

    def test_old_fail_does_not_count_for_a_new_head(self):
        self.finish()
        self.evidence("--fail", "--note", "bad")
        self.f.commit(self.wt, "src/a.txt", "fixed\n")
        self.f.gate(self.wt, self.prompt)
        self.assertEqual(self.f.verdict("a")["verdict"], "manual-pending")

    def test_evidence_for_a_non_manual_check_or_missing_unit_is_refused(self):
        self.finish()
        r = self.f.lng("evidence", "--run", "r1", "--unit", "a", "--check", "guard", "--pass")
        self.assertEqual(r.returncode, 1)
        self.assertIn("not a manual check", r.stderr)
        r = self.f.lng("evidence", "--run", "r1", "--unit", "zz", "--check", "play", "--pass")
        self.assertEqual(r.returncode, 1)
        r = self.f.lng("evidence", "--run", "r1", "--unit", "../a", "--check", "play", "--pass")
        self.assertEqual(r.returncode, 1)

    def test_missing_evidence_file_writes_nothing(self):
        self.finish()
        r = self.evidence("--pass", "--file", "/nonexistent/x.png")
        self.assertEqual(r.returncode, 1)
        self.assertEqual(self.f.verdict("a")["verdict"], "manual-pending")

    def test_pass_and_fail_are_exclusive_and_one_is_required(self):
        self.finish()
        self.assertNotEqual(self.evidence().returncode, 0)
        self.assertNotEqual(self.evidence("--pass", "--fail").returncode, 0)

    def test_fail_after_pass_for_the_same_head_turns_red(self):
        self.finish()
        self.evidence("--pass", "--note", "ok")
        self.assertEqual(self.f.verdict("a")["verdict"], "green")
        self.evidence("--fail", "--note", "changed my mind")
        self.assertEqual(self.f.verdict("a")["verdict"], "red")

    def test_corrupt_evidence_counts_as_missing(self):
        self.finish()
        head = self.f.verdict("a")["head"]
        path = self.f.home / f"runs/r1/units/a.evidence/play.{head}.json"
        path.parent.mkdir(parents=True)
        path.write_text("{trunc")
        self.assertEqual(self.f.lng("recheck", "--run", "r1", "--unit", "a").returncode, 0)
        self.assertEqual(self.f.verdict("a")["verdict"], "manual-pending")


class ManualLaneThreeTest(ManualCase):
    scope = ["lib/secret/**"]

    def test_pass_evidence_on_lane_three_ends_in_hold_not_green(self):
        self.finish("lib/secret/k.txt", "x\n")
        self.assertEqual(self.f.verdict("a")["verdict"], "manual-pending")
        self.evidence("--pass", "--note", "ok")
        self.assertEqual(self.f.verdict("a")["verdict"], "hold")
        self.assertEqual(self.merge().returncode, 1)
        self.assertEqual(self.merge("--approved", "--quote", "yes").returncode, 0)


if __name__ == "__main__":
    unittest.main()
