"""Ticket 31: lng learns from its own process failures (spec 13.13). Process reds, gate errors, dead gates and
"ask the person" advice are grouped across runs and projects into a draft issue; cost is recorded per verdict."""
import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from fixture import CLI, Case, sh, unit
from test_advice import AdvisorCase
from test_hook_gate import OneUnit
from test_practice_ledger import RC_CHECK, adapter as rc_adapter

sys.path.insert(0, str(CLI.parent))
from lng import common, gate, process_ledger  # noqa: E402
from lng import practice_ledger as ledger  # noqa: E402

RUN_STATE_EN = common.MESSAGES["en"]["run_state"].format(n=1)
RUN_STATE_RU = common.MESSAGES["ru"]["run_state"].format(n=1)


def red(project, run, uid, reason, attempt=1, at="2026-12-02T10:00:00+0000", evidence=""):
    sig = ledger.signature(reason)
    return {"project": project, "run": run, "unit": uid, "attempt": attempt, "kind": "red", "signature": sig,
            "hash": ledger.sig_hash(sig), "example": reason, "evidence": evidence, "entry_id": "", "count": 1,
            "at": at}


def contract_chmod(prompt):
    own = prompt.split()[1]
    return [{"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": "x1", "name": "Bash", "input": {"command": f"chmod 644 {own}"}}]}}]


class GroupsTest(unittest.TestCase):
    def test_run_state_reds_of_two_runs_in_two_languages_are_one_group_with_an_example_from_each(self):
        reds = [red("p1", "r1", "a", RUN_STATE_EN, evidence="chmod 644 /c/a.json"),
                red("p1", "r1", "a", RUN_STATE_EN, attempt=2, evidence="chmod 644 /c/a.json"),
                red("p2", "dm", "suggest", RUN_STATE_RU, evidence="python3 - <<EOF")]
        found = process_ledger.groups(reds, [], [])
        self.assertEqual([g["key"] for g in found], ["red:run_state"])
        g = found[0]
        self.assertEqual((g["count"], g["units"], g["runs"]), (3, ["p1/r1/a", "p2/dm/suggest"], ["r1", "dm"]))
        self.assertEqual(len(g["projects"]), 2)
        self.assertEqual([ex["unit"] for ex in g["examples"]], ["p1/r1/a", "p2/dm/suggest"])
        self.assertEqual([ex["evidence"] for ex in g["examples"]], ["chmod 644 /c/a.json", "python3 - <<EOF"])

    def test_a_reworded_advice_after_the_first_clause_keeps_older_rows_in_the_group(self):
        old = RUN_STATE_EN.split(";")[0] + "; only the orchestrator does that. Undo any change there and finish again"
        reds = [red("p", "r1", "a", old), red("p", "r2", "b", RUN_STATE_EN)]
        self.assertNotEqual(reds[0]["hash"], reds[1]["hash"])
        self.assertEqual([(g["key"], len(g["units"])) for g in process_ledger.groups(reds, [], [])],
                         [("red:run_state", 2)])
        self.assertEqual(ledger.proposals([], reds + [dict(reds[0], unit="c")]), [])

    def test_a_check_red_that_only_starts_like_a_process_word_is_no_process_red(self):
        self.assertIsNone(ledger.process_name(ledger.signature("dirty-flag check failed (exit 1)")))
        self.assertEqual(ledger.process_name(ledger.signature("uncommitted changes")), "dirty")
        self.assertEqual(ledger.process_name(ledger.signature("bootstrap failed")), "bootstrap")

    def test_one_unit_is_not_a_group_and_min_raises_the_bar(self):
        reds = [red("p", "r1", "a", RUN_STATE_EN), red("p", "r1", "a", RUN_STATE_EN, attempt=2)]
        self.assertEqual(process_ledger.groups(reds, [], []), [])
        self.assertEqual(len(process_ledger.groups(reds, [], [], minimum=1)), 1)
        reds.append(red("p", "r2", "a", RUN_STATE_EN))
        self.assertEqual(len(process_ledger.groups(reds, [], [])), 1)
        self.assertEqual(process_ledger.groups(reds, [], [], minimum=3), [])

    def test_check_reds_never_reach_process_groups(self):
        reds = [red("p", "r1", "a", "check rc failed: make (exit 3)"),
                red("p", "r1", "b", "check rc failed: make (exit 4)")]
        self.assertEqual(process_ledger.groups(reds, [], [], minimum=1), [])
        self.assertEqual(len(ledger.proposals([], reds)), 1, "13.10 still proposes them")

    def test_process_events_group_by_their_key(self):
        events = [process_ledger.event_row("p", "r1", "a", 1, "dead", process_ledger.DEAD_TEXT, "", "t1"),
                  process_ledger.event_row("p", "r2", "b", 1, "dead", process_ledger.DEAD_TEXT, "", "t2")]
        found = process_ledger.groups([], events, [])
        self.assertEqual([(g["key"], g["kind"], len(g["units"])) for g in found], [("dead", "dead", 2)])

    def test_an_ask_about_a_process_red_takes_that_reds_key(self):
        self.assertEqual(process_ledger.ask_key(RUN_STATE_RU), "ask:run_state")
        self.assertEqual(process_ledger.ask_key("check x failed (exit 3)"),
                         "ask:" + ledger.sig_hash(ledger.signature("check x failed (exit 9)")))

    def test_an_issue_file_retires_a_key_until_a_later_row(self):
        reds = [red("p", "r1", "a", RUN_STATE_EN, at="2026-12-01T10:00:00+0000"),
                red("p", "r2", "b", RUN_STATE_EN, at="2026-12-02T09:00:00+0000")]
        with tempfile.TemporaryDirectory() as tmp:
            known = Path(tmp)
            (known / "2026-12-02-dm-run.md").write_text("# x\n\nlng-process: red:run_state\n")
            (known / "notes.md").write_text("lng-process: dead\n")
            marks = process_ledger.known_marks(known)
            self.assertEqual(marks, {"red:run_state": "2026-12-02"}, "a file without a date retires nothing")
            self.assertEqual(process_ledger.groups(reds, [], [], known=marks), [])
            later = reds + [red("p", "r3", "c", RUN_STATE_EN, at="2026-12-03T08:00:00+0000")]
            self.assertEqual(process_ledger.groups(later, [], [], known=marks), [])
            later.append(red("p", "r4", "d", RUN_STATE_EN, at="2026-12-04T08:00:00+0000"))
            found = process_ledger.groups(later, [], [], known=marks)
            self.assertEqual([g["units"] for g in found], [["p/r3/c", "p/r4/d"]], "only rows after the fix count")

    def test_since_leaves_out_older_rows(self):
        reds = [red("p", "r1", "a", RUN_STATE_EN, at="2026-11-01T10:00:00+0000"),
                red("p", "r2", "b", RUN_STATE_EN, at="2026-12-02T09:00:00+0000")]
        self.assertEqual(process_ledger.groups(reds, [], [], since="2026-12-01"), [])

    def test_cost_of_a_group_sums_its_units(self):
        reds = [red("p", "r1", "a", RUN_STATE_EN), red("p", "r2", "b", RUN_STATE_EN)]
        costs = [process_ledger.cost_row("p", "r1", "a", 1, "red", "ag1", 10.0, (100, 50, 5), "t1"),
                 process_ledger.cost_row("p", "r1", "a", 2, "red", "ag1", 12.5, (300, 80, 9), "t2"),
                 process_ledger.cost_row("p", "r1", "a", 3, "green", "ag2", 2.5, (40, 0, 1), "t3"),
                 process_ledger.cost_row("p", "r2", "b", 1, "red", "ag3", 5.0, None, "t4"),
                 process_ledger.cost_row("p", "r9", "z", 1, "red", "ag9", 999.0, (9, 9, 9), "t5")]
        g = process_ledger.groups(reds, [], costs)[0]
        self.assertEqual(g["cost"], {"attempts": 4, "gate_secs": 30.0, "tokens_in": 340, "tokens_cached": 80,
                                     "tokens_out": 10, "units_with_cost": 2, "units_with_tokens": 1})

    def test_examples_come_from_the_newest_runs_first(self):
        reds = [red("p", f"r{n}", "a", RUN_STATE_EN, at=f"2026-12-0{n}T10:00:00+0000") for n in range(1, 6)]
        reds.append(red("p", "r5", "b", RUN_STATE_EN, at="2026-12-06T10:00:00+0000"))
        g = process_ledger.groups(reds, [], [])[0]
        self.assertEqual([ex["unit"] for ex in g["examples"]], ["p/r3/a", "p/r4/a", "p/r5/b"])


class TokensTest(unittest.TestCase):
    def test_each_message_counts_once_by_its_id_and_the_last_usage_wins(self):
        def line(mid, i, o, cr=0, cw=0):
            return {"type": "assistant", "message": {"id": mid, "role": "assistant", "usage": {
                "input_tokens": i, "output_tokens": o, "cache_read_input_tokens": cr,
                "cache_creation_input_tokens": cw}}}
        lines = [{"type": "user", "message": {"role": "user", "content": "LNG-UNIT: x"}},
                 line("m1", 2, 10, cr=100, cw=1000), line("m1", 2, 81, cr=100, cw=1000), line("m2", 3, 7, cr=1100),
                 {"type": "assistant", "message": {"role": "assistant", "content": []}}, "not json"]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "t.jsonl"
            path.write_text("".join((x if isinstance(x, str) else json.dumps(x)) + "\n" for x in lines))
            self.assertEqual(process_ledger.tokens(path), (1005, 1200, 88))
            empty = Path(tmp) / "e.jsonl"
            empty.write_text(json.dumps(lines[0]) + "\n")
            self.assertIsNone(process_ledger.tokens(empty))
            self.assertIsNone(process_ledger.tokens(Path(tmp) / "missing.jsonl"))


class FinishCostTest(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.addCleanup(self.t.cleanup)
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

    def test_a_verdict_writes_one_cost_row_with_attempt_seconds_and_tokens(self):
        unit_dir = self.tmp / "home" / "runs" / "r" / "units"
        unit_dir.mkdir(parents=True)
        transcript = self.tmp / "t.jsonl"
        usage = {"input_tokens": 5, "output_tokens": 20, "cache_read_input_tokens": 0,
                 "cache_creation_input_tokens": 100}
        transcript.write_text("".join(json.dumps({"type": "assistant", "message": {"id": "m1", "usage": usage}})
                                      + "\n" for _ in range(3)))
        ctx = {"unit": {"run": "r", "id": "u", "base": self.base, "forbidden_roots": [str(self.repo)]},
               "unit_dir": unit_dir, "lang": "en", "attempt": 1, "transcript": str(transcript)}
        green = {"run": "r", "unit": "u", "attempt": 1, "at": "2026-12-02T10:00:07+0000", "verdict": "green"}
        ended = datetime.strptime("2026-12-02T10:00:07+0000", process_ledger.TIME_FORMAT).timestamp()
        with mock.patch.object(gate, "evaluate", return_value=dict(green)), \
                mock.patch.object(process_ledger, "clock", return_value=ended):
            gate.finish(ctx, {"agent_id": "a1", "at": "2026-12-02T10:00:00+0000"})
        rows = process_ledger.read_all()["costs"]
        self.assertEqual([(r["unit"], r["attempt"], r["verdict"], r["agent_id"], r["gate_secs"], r["tokens_in"],
                           r["tokens_cached"], r["tokens_out"]) for r in rows],
                         [("u", 1, "green", "a1", 7.0, 105, 0, 20)])


class GateErrorTest(OneUnit):
    def break_snapshot(self):
        snapshot = self.f.home / "runs" / "r1" / "adapter.json"
        broken = json.loads(snapshot.read_text())
        broken["checks"]["guard"] = {"timeout": 30}
        snapshot.chmod(0o644)
        snapshot.write_text(json.dumps(broken))

    def test_a_gate_that_raises_leaves_an_error_row_and_a_cost_row(self):
        self.f.commit(self.wt, "lib/b.txt", "x\n")
        self.break_snapshot()
        self.f.gate(self.wt, self.prompt)
        v = self.f.verdict("a")
        self.assertEqual(v["verdict"], "error")
        data = process_ledger.read_all(self.f.home / "ledger.sqlite")
        self.assertEqual([(e["kind"], e["unit"], e["example"]) for e in data["events"]],
                         [("error", "a", v["reason"])])
        self.assertTrue(data["events"][0]["key"].startswith("error:"))
        self.assertIn("cmd", data["events"][0]["evidence"])
        self.assertEqual([c["verdict"] for c in data["costs"]], ["error"])

    def test_a_broken_ledger_leaves_the_error_verdict(self):
        (self.f.home / "ledger.sqlite").mkdir(parents=True)
        self.f.commit(self.wt, "lib/b.txt", "x\n")
        self.break_snapshot()
        self.f.gate(self.wt, self.prompt)
        v = self.f.verdict("a")
        self.assertEqual(v["verdict"], "error")
        self.assertTrue(v["reason"].startswith("the gate failed"))
        self.assertFalse((self.f.home / "runs/r1/units/a.attempts").exists())


class DeadGateTest(OneUnit):
    def test_a_dead_gate_is_recorded_once_however_often_it_is_collected(self):
        (self.f.home / "runs/r1/units/a.gate.lock").write_text("{}")
        first = self.collect().stdout
        self.assertIn("stopped without a verdict", first)
        self.collect()
        events = process_ledger.read_all(self.f.home / "ledger.sqlite")["events"]
        self.assertEqual([(e["kind"], e["key"], e["unit"]) for e in events], [("dead", "dead", "a")])

    def test_a_broken_ledger_leaves_the_collect_line(self):
        (self.f.home / "runs/r1/units/a.gate.lock").write_text("{}")
        good = self.collect()
        (self.f.home / "ledger.sqlite").unlink()
        (self.f.home / "ledger.sqlite").mkdir()
        bad = self.collect()
        self.assertEqual((bad.returncode, bad.stdout), (good.returncode, good.stdout))


class AskTest(AdvisorCase):
    def test_ask_the_person_is_recorded_with_the_red_it_was_about(self):
        self.reds(2)
        reason = self.f.verdict("a")["reason"]
        self.advised(self.advise(), last="ASK THE PERSON: may the unit change lib/?")
        events = process_ledger.read_all(self.f.home / "ledger.sqlite")["events"]
        self.assertEqual([(e["kind"], e["key"], e["example"]) for e in events],
                         [("ask", process_ledger.ask_key(reason), "ASK THE PERSON: may the unit change lib/?")])
        self.assertEqual(events[0]["evidence"], reason)

    def test_asks_about_blocked_questions_are_one_group(self):
        self.blocked()
        self.advised(self.advise(), last="ASK THE PERSON: may the unit read the production config?")
        events = process_ledger.read_all(self.f.home / "ledger.sqlite")["events"]
        self.assertEqual([(e["kind"], e["key"]) for e in events], [("ask", "ask:blocked")])
        self.assertIn("which file holds the config", events[0]["evidence"])

    def test_plain_advice_is_not_recorded(self):
        self.reds(2)
        self.advised(self.advise())
        self.assertEqual(process_ledger.read_all(self.f.home / "ledger.sqlite")["events"], [])

    def test_a_broken_ledger_leaves_the_entry_given(self):
        self.reds(2)
        (self.f.home / "ledger.sqlite").unlink()
        (self.f.home / "ledger.sqlite").mkdir()
        self.assertEqual(self.advised(self.advise(), last="ASK THE PERSON: may it?").returncode, 0)
        self.assertEqual([e["status"] for e in self.entries()], ["given"])


class ProposeProcessTest(Case):
    """The done line: the run-state reds of two runs give one draft with both examples; 13.10 never sees them."""

    def setUp(self):
        super().setUp()
        self.known = self.f.tmp / "known"
        self.known.mkdir()
        self.prompts = {}
        for run in ("r1", "r2"):
            r = self.f.plan([unit("a", ["src/**", "lib/b.txt"])], run=run)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.prompts[run] = self.f.dispatch(run)["dispatch"][0]["prompt"]
        base = json.loads(Path(self.prompts["r1"].split()[1]).read_text())["base"]
        for run, prompt in self.prompts.items():
            wt = self.f.worker(base)
            self.f.commit(wt, "lib/b.txt", f"{run}\n")
            self.f.gate(wt, prompt, transcript=self.f.transcript(prompt, contract_chmod(prompt)))
            self.assertEqual(self.f.verdict("a", run)["verdict"], "red")

    def lng_outside(self, *args):
        """The command reads every project, so it runs from a folder that is no repository."""
        return subprocess.run([sys.executable, "-I", str(CLI), *args], capture_output=True, text=True,
                              env=self.f.env, cwd=self.f.tmp)

    def process(self, *more):
        r = self.lng_outside("practice", "propose", "--process", "--known", str(self.known), *more)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r

    def test_two_runs_give_one_draft_with_both_examples(self):
        found = json.loads(self.process("--json").stdout)
        self.assertEqual([g["key"] for g in found], ["red:run_state"])
        g = found[0]
        self.assertEqual([u.split("/", 1)[1] for u in g["units"]], ["r1/a", "r2/a"])
        self.assertEqual(sorted(ex["unit"].split("/", 1)[1] for ex in g["examples"]), ["r1/a", "r2/a"])
        self.assertEqual(g["cost"]["attempts"], 2)

        out = self.f.tmp / "drafts" / "process.md"
        self.process("--out", str(out))
        text = out.read_text()
        self.assertIn("lng-process: red:run_state", text)
        self.assertIn("**Observed:**", text)
        self.assertIn("**Fix should make true:** FILL", text)
        self.assertIn("r1/a", text)
        self.assertIn("r2/a", text)
        self.assertEqual(text.count("chmod 644"), 2, "the evidence of both examples is quoted")
        r = self.lng_outside("practice", "propose", "--process", "--known", str(self.known), "--out", str(out))
        self.assertEqual(r.returncode, 1, "an existing draft is not replaced without --force")
        self.process("--out", str(out), "--force")

        (self.known / "2999-01-01-fixed.md").write_text(text)
        self.assertEqual(json.loads(self.process("--json").stdout), [], "the filed issue retires its key")

    def test_process_reds_never_reach_catalog_proposals(self):
        r = self.f.lng("practice", "propose", "--root", str(self.f.integ), "--json")
        self.assertEqual((r.returncode, json.loads(r.stdout)), (0, []), r.stderr)
        h = ledger.sig_hash(ledger.signature(RUN_STATE_EN))
        r = self.f.lng("practice", "draft", h, "--out", str(self.f.tmp / "d.md"), "--root", str(self.f.integ))
        self.assertNotEqual(r.returncode, 0)
        self.assertFalse((self.f.tmp / "d.md").exists())

    def test_text_output_names_the_group_and_the_way_to_a_draft(self):
        out = self.process().stdout
        self.assertIn("red:run_state", out)
        self.assertIn("--out", out)


class CheckRedsAreNotProcessTest(Case):
    adapter = rc_adapter()

    def test_check_reds_in_two_units_give_no_process_group(self):
        self.assertIn("rc.txt", RC_CHECK)
        self.assertEqual(self.f.plan([unit("a", ["src/a/**"]), unit("b", ["src/b/**"])]).returncode, 0)
        prompts = {d["unit"]: d["prompt"] for d in self.f.dispatch()["dispatch"]}
        base = json.loads(Path(prompts["a"].split()[1]).read_text())["base"]
        for uid, rc in (("a", 3), ("b", 4)):
            wt = self.f.worker(base)
            self.f.commit(wt, f"src/{uid}/rc.txt", f"{rc}\n")
            self.f.gate(wt, prompts[uid])
            self.assertEqual(self.f.verdict(uid)["verdict"], "red")
        r = self.f.lng("practice", "propose", "--root", str(self.f.integ), "--json")
        self.assertEqual(len(json.loads(r.stdout)), 1, r.stderr)
        r = self.f.lng("practice", "propose", "--process", "--json", "--known", str(self.f.tmp))
        self.assertEqual((r.returncode, json.loads(r.stdout)), (0, []), r.stderr)


del AdvisorCase, OneUnit

if __name__ == "__main__":
    unittest.main()
