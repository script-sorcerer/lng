"""The advisor (spec 10.1): the red before the last attempt waits for an entry, blocked questions go through it."""
import json
import sys
import unittest
from pathlib import Path

from fixture import CLI, Case, base_adapter, unit
from test_integrity import GateCase, test_module

sys.path.insert(0, str(CLI.parent))
from lng import adapter as adapters  # noqa: E402
from lng import advice  # noqa: E402
from lng import gate  # noqa: E402
from lng import integrity_blind as blind  # noqa: E402
from lng import practice_ledger as ledger  # noqa: E402
from lng.common import MAX_ATTEMPTS  # noqa: E402

UNIT_A = unit("a", ["src/**"])
FABLE = "claude-fable-5-2"
SECOND = MAX_ATTEMPTS - 1


def said(model, text):
    return {"type": "assistant", "message": {"role": "assistant", "model": model,
                                             "content": [{"type": "text", "text": text}]}}


def used(model, name, **args):
    return {"type": "assistant", "message": {"role": "assistant", "model": model, "content": [
        {"type": "tool_use", "id": "x", "name": name, "input": args}]}}


def answered(text="ok"):
    return {"type": "user", "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "x", "content": text}]}}


def told(text):
    return {"type": "user", "message": {"role": "user", "content": text}}


def handed(model, message):
    return used(model, "SubagentHandback", message=message)


STALE_BLOCKED = ("BLOCKED a: which db?", "Use sqlite.", "DONE a")
STALE_DONE = ("DONE a", "FIX x", "BLOCKED a: cannot")


class AdvisorCase(Case):
    def setUp(self):
        super().setUp()
        self.start()

    def start(self, adapter=None):
        if adapter is not None:
            self.f.set_adapter(adapter)
        self.assertEqual(self.f.plan([UNIT_A]).returncode, 0)
        d = self.f.dispatch()["dispatch"][0]
        self.prompt = d["prompt"]
        self.wt = self.f.worker(json.loads(Path(self.prompt.split()[1]).read_text())["base"])
        self.f.commit(self.wt, "src/a.txt", "bad\n")

    def lng(self, *args):
        return self.f.lng(*args[:1], "--run", "r1", "--unit", "a", *args[1:])

    def red(self):
        return self.f.gate(self.wt, self.prompt)

    def reds(self, n):
        return [self.red() for _ in range(n)]

    def collect(self):
        return self.lng("collect").stdout

    def advise(self):
        r = self.lng("advise")
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def advised(self, params, *entries, last="Fix the check: src/a.txt must not say bad.", agent_type="lng:advisor"):
        transcript = self.f.transcript(params["prompt"], entries or [said(FABLE, last)])
        event = {"hook_event_name": "SubagentStop", "agent_type": agent_type, "agent_id": "adv1",
                 "agent_transcript_path": str(transcript), "cwd": str(self.f.integ), "last_assistant_message": last}
        return self.f.lng("advised", stdin=json.dumps(event))

    def entries(self):
        path = self.f.home / "runs/r1/units/a.advice.json"
        return json.loads(path.read_text()) if path.exists() else []

    def gate_log(self):
        return [json.loads(x) for x in (self.f.home / "gate.log").read_text().splitlines()]

    def request_file(self, params):
        return Path(params["prompt"].splitlines()[0].split(": ", 1)[1])

    def blocked(self):
        self.f.gate(self.wt, self.prompt, said="BLOCKED a: which file holds the config?")
        self.assertEqual(self.f.verdict("a")["verdict"], "blocked")

    def owed(self):
        return json.loads((self.f.home / "runs/r1/units/a.advice-owed.json").read_text())


class SecondRedTest(AdvisorCase):
    def test_the_hook_blocks_the_first_red_but_not_the_second(self):
        first, second = self.reds(2)
        self.assertEqual(json.loads(first.stdout)["decision"], "block")
        self.assertEqual(second.stdout.strip(), "")
        self.assertEqual(self.f.verdict("a")["verdict"], "red")
        self.assertEqual(self.f.verdict("a")["attempt"], SECOND)

    def test_a_repeated_stop_on_the_same_head_does_not_block_the_second_red(self):
        self.reds(2)
        at = self.f.verdict("a")["at"]
        self.f.env["LNG_DEDUPE_SECS"] = "3600"
        self.assertEqual(self.red().stdout.strip(), "")
        self.assertEqual(self.f.verdict("a")["at"], at)
        self.assertTrue(any(x.get("why") == "same head checked seconds ago" for x in self.gate_log()))

    def test_collect_withholds_the_return_and_prints_the_advise_command(self):
        self.reds(2)
        out = self.collect()
        self.assertIn("lng advise --run r1 --unit a", out)
        self.assertNotIn("VERDICT red", out)
        self.assertNotIn("SendMessage", out)

    def test_review_withholds_the_return(self):
        self.reds(2)
        r = self.lng("review")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("a: red on attempt 2 of 3; the return waits for the advisor.", r.stdout)
        self.assertNotIn("check src failed", r.stdout)

    def test_recheck_withholds_the_return(self):
        self.reds(2)
        r = self.lng("recheck")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("lng advise --run r1 --unit a", r.stdout)
        self.assertNotIn("VERDICT red", r.stdout)
        self.assertNotIn("check src failed", r.stdout)
        self.assertEqual(self.f.verdict("a")["attempt"], SECOND)

    def test_recheck_that_replays_the_last_stop_withholds_the_return(self):
        self.reds(2)
        self.assertEqual(self.lng("started", "--agent", "a1").returncode, 0)
        (self.f.home / "runs/r1/units/a.verdict.json").unlink()
        r = self.lng("recheck")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("lng advise --run r1 --unit a", r.stdout)
        self.assertNotIn("check src failed", r.stdout)
        self.assertEqual((self.f.verdict("a")["verdict"], self.f.verdict("a")["attempt"]), ("red", SECOND))

    def test_retry_refuses_a_withheld_red_and_deletes_nothing(self):
        self.reds(2)
        r = self.lng("retry")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("lng advise --run r1 --unit a", r.stderr)
        self.assertNotIn("REASON", r.stdout)
        self.assertEqual(self.f.verdict("a")["attempt"], SECOND)

    def test_verdict_line_hides_the_reason_of_a_withheld_red(self):
        self.reds(2)
        units = self.f.home / "runs/r1/units"
        line = advice.verdict_line(self.f.adapter, units, "r1", "a", self.f.verdict("a"))
        self.assertTrue(line.startswith("a: red"))
        self.assertNotIn("check src failed", line)
        self.lng("advise", "--skip", "no credits")
        self.assertIn("check src failed", advice.verdict_line(self.f.adapter, units, "r1", "a", self.f.verdict("a")))

    def test_an_entry_for_another_attempt_at_or_head_does_not_release(self):
        self.reds(2)
        key = advice.verdict_key(self.f.verdict("a"))
        others = [{**key, "attempt": 1}, {**key, "at": "2000-01-01T00:00:00+0000"}, {**key, "head": "0" * 40}]
        (self.f.home / "runs/r1/units/a.advice.json").write_text(json.dumps(
            [{"for": f, "status": "given", "model": FABLE, "text": "old advice"} for f in others]))
        out = self.collect()
        self.assertIn("lng advise", out)
        self.assertNotIn("old advice", out)

    def test_a_red_without_an_entry_keeps_the_attempt_and_one_with_an_entry_exhausts(self):
        self.reds(2)
        third = self.red()
        self.assertEqual(third.stdout.strip(), "")
        v = self.f.verdict("a")
        self.assertEqual((v["verdict"], v["attempt"]), ("red", SECOND))
        self.assertEqual((self.f.home / "runs/r1/units/a.attempts").read_text(), str(SECOND))
        self.assertIn(f"attempt {SECOND} of {MAX_ATTEMPTS}", self.collect())
        self.assertEqual(self.lng("advise", "--skip", "no credits here").returncode, 0)
        self.red()
        self.assertEqual(self.f.verdict("a")["verdict"], "exhausted")

    def test_green_after_a_withheld_red_is_green(self):
        self.reds(2)
        self.f.commit(self.wt, "src/a.txt", "good\n")
        self.assertEqual(self.red().stdout.strip(), "")
        self.assertEqual(self.f.verdict("a")["verdict"], "green")

    def test_given_advice_releases_the_return_with_an_advice_part(self):
        self.reds(2)
        params = self.advise()
        self.assertEqual((params["subagent_type"], params["model"]), ("lng:advisor", "fable"))
        request = self.request_file(params)
        self.assertEqual(request.parent, self.f.home / "runs/r1/units")
        self.assertRegex(request.name, r"^a\.advice-request-[0-9a-f]{16}\.json$")
        self.assertNotEqual(self.request_file(self.advise()), request)
        req = json.loads(request.read_text())
        self.assertEqual(req["for"], advice.verdict_key(self.f.verdict("a")))
        self.assertEqual(req["worktree"], str(self.wt.resolve()))
        self.assertTrue(req["logs"])
        self.assertEqual(self.advised(params).returncode, 0)
        [entry] = self.entries()
        self.assertEqual((entry["status"], entry["model"], entry["agent_id"]), ("given", FABLE, "adv1"))
        out = self.collect()
        self.assertIn("VERDICT red", out)
        block = out.split("\n---\n")[1]
        self.assertIn("ADVICE", block)
        self.assertIn("src/a.txt must not say bad", block)
        self.assertIn("lng started --run r1 --unit a", out)
        self.assertNotIn('"unit": "a"', json.dumps(self.gate_log()[-1]))

    def test_the_advice_text_is_cut(self):
        self.reds(2)
        self.advised(self.advise(), last="x" * (advice.TEXT_LIMIT + 50))
        self.assertEqual(len(self.entries()[0]["text"]), advice.TEXT_LIMIT)

    def test_advice_from_another_model_is_rejected_and_not_stored(self):
        self.reds(2)
        params = self.advise()
        self.advised(params, said(FABLE, "looking"), said("claude-sonnet-5-5", "secret advice"), last="secret advice")
        [entry] = self.entries()
        self.assertEqual(entry["status"], "rejected")
        self.assertIn("claude-sonnet-5-5", entry["reason"])
        self.assertNotIn("text", entry)
        out = self.collect()
        self.assertNotIn("secret advice", out)
        self.assertIn("VERDICT red", out)
        self.assertIn("no advice came (rejected", out.split("\n---\n")[-1])

    def test_a_transcript_without_a_model_gives_unknown_and_is_given(self):
        self.reds(2)
        params = self.advise()
        synthetic = said("<synthetic>", "x")
        plain = {"type": "assistant", "message": {"role": "assistant", "content": "advice"}}
        self.advised(params, synthetic, plain, last="advice")
        [entry] = self.entries()
        self.assertEqual((entry["status"], entry["model"]), ("given", "unknown"))

    def test_an_advisor_started_for_an_older_head_leaves_no_entry(self):
        self.reds(2)
        old = self.advise()
        self.f.commit(self.wt, "src/c.txt", "c\n")
        self.red()
        self.assertEqual((self.f.verdict("a")["verdict"], self.f.verdict("a")["attempt"]), ("red", SECOND))
        self.assertEqual(self.advised(old).returncode, 0)
        self.assertEqual(self.entries(), [])
        self.assertEqual(self.gate_log()[-1]["decision"], "advice-stale")
        self.assertIn("lng advise --run r1 --unit a", self.collect())
        self.advised(self.advise())
        self.assertIn("ADVICE", self.collect())

    def test_ask_the_person_on_a_red_goes_after_the_block(self):
        self.reds(2)
        self.advised(self.advise(), last="ASK THE PERSON: may the unit change lib/?")
        out = self.collect()
        head, block, tail = out.split("\n---\n")
        self.assertIn("VERDICT red", block)
        self.assertNotIn("ASK THE PERSON", block)
        self.assertIn("only the person can decide: ASK THE PERSON: may the unit change lib/?", tail)

    def test_a_line_of_dashes_in_the_advice_does_not_end_the_block(self):
        self.reds(2)
        self.advised(self.advise(), last="first\n---\nsecond")
        parts = self.collect().split("\n---\n")
        self.assertEqual(len(parts), 3)
        self.assertIn("first\n- - -\nsecond", parts[1])

    def test_an_advisor_already_started_is_awaited_then_skip_releases(self):
        self.reds(2)
        self.assertNotIn("already started", self.collect())
        self.advise()
        out = self.collect()
        self.assertIn("An advisor was already started for this verdict", out)
        self.assertIn('lng advise --run r1 --unit a --skip "<what the advice- lines of ~/.cache/lng/gate.log say>"', out)
        self.assertEqual(self.lng("advise", "--skip", "the hook left no entry").returncode, 0)
        self.assertIn("VERDICT red", self.collect())

    def test_a_hook_that_fails_on_a_current_request_rejects(self):
        self.reds(2)
        params = self.advise()
        contract = self.f.home / "runs/r1/units/a.json"
        contract.chmod(0o644)
        contract.write_text("{broken")
        self.assertEqual(self.advised(params).returncode, 0)
        [entry] = self.entries()
        self.assertEqual(entry["status"], "rejected")
        self.assertIn("the hook failed", entry["reason"])
        self.assertEqual((self.gate_log()[-1]["decision"], self.gate_log()[-1]["advice_for"]), ("advice-error", "a"))

    def test_a_request_outside_the_run_state_is_ignored(self):
        self.reds(2)
        params = self.advise()
        request = self.request_file(params)
        stray = self.f.tmp / request.name
        stray.write_text(request.read_text())
        old_name = request.with_name("a.advice-request.json")
        old_name.write_text(request.read_text())
        for path in (old_name, stray):
            r = self.advised({"prompt": f"LNG-ADVISE: {path}"})
            self.assertEqual((r.returncode, r.stdout), (0, ""))
        self.assertEqual(self.entries(), [])
        self.assertEqual(self.gate_log()[-1]["advice_for"], "a")
        self.assertEqual(self.advised(params, agent_type="lng:worker").stdout, "")
        self.assertEqual(self.entries(), [])

    def test_skip_needs_a_reason_and_keeps_it(self):
        self.reds(2)
        refused = self.lng("advise", "--skip", "  ")
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("reason", refused.stderr)
        self.assertEqual(self.entries(), [])
        self.assertEqual(self.lng("advise", "--skip", "the platform has no Fable").returncode, 0)
        [entry] = self.entries()
        self.assertEqual((entry["status"], entry["reason"]), ("skipped", "the platform has no Fable"))
        out = self.collect()
        self.assertIn("VERDICT red", out)
        self.assertIn("no advice came (skipped: the platform has no Fable)", out)

    def test_advise_refuses_a_verdict_that_is_not_red_or_blocked(self):
        self.f.commit(self.wt, "src/a.txt", "good\n")
        self.red()
        r = self.lng("advise")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("green", r.stderr)


class FirstRedTest(AdvisorCase):
    def test_the_first_red_blocks_and_collect_relays_as_before(self):
        out = json.loads(self.red().stdout)
        self.assertEqual(out["decision"], "block")
        relay = self.collect()
        self.assertIn(out["reason"], relay)
        self.assertNotIn("ADVICE", relay)
        self.assertNotIn("lng advise", relay)

    def test_advice_on_the_first_red_is_appended(self):
        self.red()
        self.advised(self.advise())
        relay = self.collect()
        self.assertIn("ADVICE", relay.split("\n---\n")[1])
        self.assertIn("must not say bad", relay)


class BlockedTest(AdvisorCase):
    def test_an_advisor_already_started_for_the_question_is_awaited(self):
        self.blocked()
        self.advise()
        out = self.collect()
        self.assertIn("which file holds the config?", out)
        self.assertIn("An advisor was already started for this verdict", out)

    def test_without_an_entry_collect_prints_the_question_and_the_advise_command(self):
        self.blocked()
        out = self.collect()
        self.assertIn("which file holds the config?", out)
        self.assertIn("lng advise --run r1 --unit a", out)

    def test_a_given_answer_goes_between_the_lines(self):
        self.blocked()
        self.advised(self.advise(), last="It is config/app.json.")
        out = self.collect()
        self.assertEqual(out.split("\n---\n")[1].strip(), "It is config/app.json.")
        self.assertIn("SendMessage", out)
        self.assertIn("lng started --run r1 --unit a", out)

    def test_ask_the_person_goes_to_the_person(self):
        self.blocked()
        self.advised(self.advise(), last="ASK THE PERSON: may the unit read the production config?")
        out = self.collect()
        self.assertIn("goes to the person", out)
        self.assertIn("ASK THE PERSON: may the unit read the production config?", out)
        self.assertNotIn("\n---\n", out)

    def test_skipped_keeps_the_old_line_and_says_why(self):
        self.blocked()
        self.lng("advise", "--skip", "no credits")
        out = self.collect()
        self.assertIn("Answer with SendMessage or ask the person", out)
        self.assertIn("no advice came (skipped: no credits)", out)


class AdvisorOffTest(AdvisorCase):
    def setUp(self):
        Case.setUp(self)
        self.start({**base_adapter(), "advisor": False})

    def test_the_hook_blocks_every_red_and_the_third_exhausts(self):
        for attempt in (1, 2):
            out = json.loads(self.red().stdout)
            self.assertIn(f"attempt {attempt} of 3", out["reason"])
        relay = self.collect()
        self.assertIn("VERDICT red", relay)
        self.assertNotIn("lng advise", relay)
        self.red()
        self.assertEqual(self.f.verdict("a")["verdict"], "exhausted")

    def test_recheck_spends_the_last_attempt_as_before(self):
        self.reds(2)
        r = self.lng("recheck")
        self.assertNotIn("lng advise", r.stdout)
        self.assertEqual(self.f.verdict("a")["verdict"], "exhausted")

    def test_blocked_prints_the_old_line(self):
        self.f.gate(self.wt, self.prompt, said="BLOCKED a: which file?")
        self.assertEqual(self.collect().strip(),
                         "a: the worker stopped with a question: BLOCKED a: which file?. "
                         "Answer with SendMessage or ask the person")

    def test_final_has_no_advice_without_entries(self):
        self.f.lng("final", "--run", "r1")
        self.assertNotIn("advice", json.loads((self.f.home / "runs/r1/final.json").read_text()))

    def test_advise_says_the_advisor_is_off(self):
        self.reds(2)
        r = self.lng("advise")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("advisor is off", r.stderr)


class RunWideTest(AdvisorCase):
    def test_entries_survive_retry(self):
        self.reds(2)
        self.lng("advise", "--skip", "no credits")
        self.assertEqual(self.lng("retry").returncode, 0)
        self.assertEqual([e["status"] for e in self.entries()], ["skipped"])

    def test_final_lists_every_entry(self):
        self.red()
        self.advised(self.advise(), said("claude-opus-5-5", "x"), last="x")
        self.red()
        self.lng("advise", "--skip", "no credits")
        r = self.f.lng("final", "--run", "r1")
        report = json.loads((self.f.home / "runs/r1/final.json").read_text())
        self.assertEqual(report["advice"], [
            {"unit": "a", "attempt": 1, "verdict": "red", "status": "rejected", "model": "claude-opus-5-5",
             "reason": "the advisor ran on claude-opus-5-5, not Fable"},
            {"unit": "a", "attempt": 2, "verdict": "red", "status": "skipped", "model": None, "reason": "no credits"}])
        self.assertIn("advice: a attempt 1 red: rejected, model claude-opus-5-5 (the advisor ran on", r.stdout)
        self.assertIn("advice: a attempt 2 red: skipped, model - (no credits)", r.stdout)


class HandbackTest(AdvisorCase):
    """A desktop session hands the final report back through a tool call; that message is the last word."""

    def handed_back(self, text_before, message):
        return self.f.transcript(self.prompt, [said("claude-sonnet-5-5", text_before),
                                               used("claude-sonnet-5-5", "SubagentHandback", message=message)])

    def stale(self, model, order):
        earlier, reply, later = order
        return [handed(model, earlier), answered(), told(reply), said(model, later)]

    def gate_with(self, entries, payload):
        self.f.gate(self.wt, self.prompt, said=payload, transcript=self.f.transcript(self.prompt, entries))
        return self.f.verdict("a")["verdict"]

    def test_a_payload_the_transcript_holds_leaves_the_later_word(self):
        for payload in ("", "DONE a", "BLOCKED a: which db?"):
            with self.subTest(payload=payload):
                self.assertEqual(self.gate_with(self.stale("claude-sonnet-5-5", STALE_BLOCKED), payload), "red")
        for payload in ("", "BLOCKED a: cannot", "DONE a"):
            with self.subTest(payload=payload):
                self.assertEqual(self.gate_with(self.stale("claude-sonnet-5-5", STALE_DONE), payload), "blocked")
        older_text = [said("claude-sonnet-5-5", "BLOCKED a: old"), told("go on"), said("claude-sonnet-5-5", "DONE a")]
        self.assertEqual(self.gate_with(older_text, " BLOCKED a: old "), "red")

    def test_a_payload_the_transcript_lacks_wins(self):
        self.assertEqual(self.gate_with(self.stale("claude-sonnet-5-5", STALE_BLOCKED), "BLOCKED a: new"), "blocked")
        self.assertEqual(self.gate_with([handed("claude-sonnet-5-5", "DONE a")], "BLOCKED a: new"), "blocked")

    def test_a_handback_after_a_text_in_one_stop_wins(self):
        entries = [said("claude-sonnet-5-5", "DONE a"), handed("claude-sonnet-5-5", "BLOCKED a: which file?")]
        self.assertEqual(self.gate_with(entries, "DONE a"), "blocked")

    def test_the_payload_counts_when_the_transcript_gives_no_word(self):
        self.assertEqual(self.gate_with([told("Use sqlite.")], "BLOCKED a: which db?"), "blocked")
        unreadable = self.f.tmp / "unreadable.jsonl"
        unreadable.mkdir()
        for event in ({"agent_transcript_path": str(self.f.tmp / "missing.jsonl"), "last_assistant_message": " DONE a "},
                      {"agent_transcript_path": str(unreadable), "last_assistant_message": "DONE a"},
                      {"last_assistant_message": "DONE a"}):
            with self.subTest(event=event):
                self.assertEqual(gate.last_word(event), "DONE a")

    def test_the_advisors_last_word(self):
        self.reds(2)
        params = self.advise()
        cases = [(self.stale(FABLE, STALE_BLOCKED), "", "DONE a"),
                 (self.stale(FABLE, STALE_BLOCKED), "BLOCKED a: which db?", "DONE a"),
                 (self.stale(FABLE, STALE_DONE), "DONE a", "BLOCKED a: cannot"),
                 (self.stale(FABLE, STALE_DONE), "BLOCKED a: cannot", "BLOCKED a: cannot"),
                 ([said(FABLE, "a draft"), handed(FABLE, "Restore src/a.txt.")], "a draft", "Restore src/a.txt."),
                 ([handed(FABLE, "old advice"), answered(), told("look again")], "new advice", "new advice"),
                 ([said(FABLE, "old text"), told("look again")], "new advice", "new advice"),
                 ([told("look again")], "new advice", "new advice")]
        for entries, payload, text in cases:
            with self.subTest(entries=entries, payload=payload):
                self.advised(params, *entries, last=payload)
                self.assertEqual(self.entries()[-1]["text"], text)

    def test_blocked_only_in_the_handback_is_blocked(self):
        self.f.gate(self.wt, self.prompt, said="", transcript=self.handed_back("DONE a", "BLOCKED a: which file?"))
        self.assertEqual(self.f.verdict("a")["verdict"], "blocked")

    def test_a_text_blocked_before_a_handback_done_is_not_blocked(self):
        self.f.gate(self.wt, self.prompt, said="", transcript=self.handed_back("BLOCKED a: which file?", "DONE a"))
        self.assertEqual(self.f.verdict("a")["verdict"], "red")

    def test_the_advice_is_the_handback_message(self):
        self.reds(2)
        self.advised(self.advise(), said(FABLE, "a note to myself"),
                     used(FABLE, "SubagentHandback", message="Restore src/a.txt to good."), last="")
        [entry] = self.entries()
        self.assertEqual((entry["status"], entry["text"]), ("given", "Restore src/a.txt to good."))

    def test_ask_the_person_in_a_handback(self):
        self.blocked()
        self.advised(self.advise(), used(FABLE, "SubagentHandback", message="ASK THE PERSON: which config?"), last="")
        self.assertIn("goes to the person:\nASK THE PERSON: which config?", self.collect())


class HookFailureTest(AdvisorCase):
    def test_an_unwritable_gate_log_still_records_one_entry(self):
        self.reds(2)
        params = self.advise()
        log = self.f.home / "gate.log"
        log.unlink()
        log.mkdir()
        r = self.advised(params)
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))
        self.assertEqual([e["status"] for e in self.entries()], ["given"])

    def test_a_corrupt_entries_file_is_left_alone(self):
        self.reds(2)
        params = self.advise()
        path = self.f.home / "runs/r1/units/a.advice.json"
        path.write_text("{bad")
        r = self.advised(params)
        self.assertEqual((r.returncode, r.stdout), (0, ""))
        self.assertEqual(path.read_text(), "{bad")
        self.assertEqual(self.gate_log()[-1]["decision"], "advice-error")


class LedgerTest(AdvisorCase):
    def test_the_ledger_sees_the_held_attempt(self):
        self.reds(3)
        rows = ledger.read(ledger.project_key(self.f.repo), self.f.home / "ledger.sqlite")
        self.assertEqual(sorted({r["attempt"] for r in rows if r["unit"] == "a"}), [1, SECOND])


class DebtTest(AdvisorCase):
    """The debt of an unanswered red at attempt MAX_ATTEMPTS - 1 outlives the verdicts written over it."""

    def assert_held(self):
        self.assertEqual(self.red().stdout.strip(), "")
        v = self.f.verdict("a")
        self.assertEqual((v["verdict"], v["attempt"]), ("red", SECOND))
        self.assertEqual(self.owed()["at"], v["at"])

    def test_a_blocked_stop_does_not_clear_the_debt(self):
        self.reds(2)
        self.blocked()
        self.assert_held()

    def test_retry_without_a_changed_contract_keeps_the_debt(self):
        self.reds(2)
        self.blocked()
        self.assertEqual(self.lng("retry").returncode, 0)
        self.assert_held()

    def test_a_changed_contract_clears_the_debt(self):
        self.reds(2)
        self.blocked()
        self.f.plan([unit("a", ["src/**", "lib/**"])])
        self.assertEqual(self.lng("retry").returncode, 0)
        self.assertFalse((self.f.home / "runs/r1/units/a.advice-owed.json").exists())
        out = json.loads(self.red().stdout)
        self.assertIn("attempt 1 of 3", out["reason"])

    def test_a_skip_for_the_owed_red_lets_the_next_red_exhaust(self):
        self.reds(2)
        self.lng("advise", "--skip", "no credits")
        self.blocked()
        self.red()
        self.assertEqual(self.f.verdict("a")["verdict"], "exhausted")


class DebtOverwriteTest(AdvisorCase):
    def setUp(self):
        Case.setUp(self)
        adapter = base_adapter()
        adapter["checks"]["src"].update(heavy=True)
        adapter["checks"]["slow"] = {"when": ["src/**"], "cmd": "test ! -f src/slow-fails.txt", "timeout": 30,
                                     "defer": True}
        self.start(adapter)

    def test_a_busy_verdict_does_not_clear_the_debt(self):
        import fcntl
        self.reds(2)
        self.f.env["LNG_LOCK_WAIT"] = "1"
        with open(self.f.home / "heavy.lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.red()
        self.assertEqual(self.f.verdict("a")["verdict"], "busy")
        self.red()
        v = self.f.verdict("a")
        self.assertEqual((v["verdict"], v["attempt"]), ("red", SECOND))

    def test_a_deferred_verdict_does_not_clear_the_debt(self):
        self.reds(2)
        self.f.commit(self.wt, "src/a.txt", "good\n")
        self.f.commit(self.wt, "src/slow-fails.txt", "x\n")
        self.red()
        self.assertEqual(self.f.verdict("a")["verdict"], "deferred")
        self.lng("recheck")
        v = self.f.verdict("a")
        self.assertEqual((v["verdict"], v["attempt"]), ("red", SECOND))
        self.assertIn("check slow failed", v["reason"])


class GitGlobalOptionsTest(GateCase):
    COMMANDS = ("git -C {wt} diff {base}..{head}", "git -C {wt} diff {base}..{head} -- src",
                "git -C {wt} log -p --all", "git -C {wt} show {head}~1")

    def red_tests_unit(self):
        t = unit("t", ["tests/test_calc_sign.py", ".lng/trace/t.json", "src/calc.py"], tests="required",
                 kind="tests", done=["negative numbers give -1"], blind=["src/calc.py"],
                 interface=[{"file": "src/calc.py", "signatures": ["def sign(x)"]}])
        d = self.start([t])["t"]
        wt = self.worktree(d)
        self.f.commit(wt, "tests/test_calc_sign.py", test_module("Sign", "    def test_neg(self):\n"
                                                                         "        self.assertEqual(sign(-2), -1)\n"))
        self.f.gate(wt, d["prompt"], agent_type="lng:test-author", said="DONE t")
        return self.f.verdict("t")

    def commands(self, v):
        return [c.format(wt=v["worktree"], base=v["base"], head=v["head"]) for c in self.COMMANDS]

    def test_a_test_author_reaching_blind_paths_through_git_c_is_caught(self):
        v = self.red_tests_unit()
        for command in self.commands(v):
            with self.subTest(command=command):
                transcript = self.f.transcript("x", [used(FABLE, "Bash", command=command)])
                files = {"src/calc.py", "tests/test_calc.py"}
                self.assertTrue(blind.audit(str(transcript), self.f.integ, files, ["src/calc.py"]), command)

    def test_an_unreadable_advisor_transcript_is_rejected(self):
        self.red_tests_unit()
        params = json.loads(self.f.lng("advise", "--run", "r1", "--unit", "t").stdout)
        req = json.loads(Path(params["prompt"].splitlines()[0].split(": ", 1)[1]).read_text())
        units = self.f.home / "runs/r1/units"
        status, _, _, reason = advice.judge(units, req, str(units / "missing.jsonl"), "advice")
        self.assertEqual((status, reason), ("rejected", "the advisor's transcript could not be audited"))

    def test_an_advisor_reaching_blind_paths_through_git_c_is_rejected(self):
        v = self.red_tests_unit()
        params = json.loads(self.f.lng("advise", "--run", "r1", "--unit", "t").stdout)
        for command in self.commands(v):
            with self.subTest(command=command):
                transcript = self.f.transcript(params["prompt"], [used(FABLE, "Bash", command=command)])
                event = {"agent_type": "lng:advisor", "agent_id": "adv", "agent_transcript_path": str(transcript),
                         "last_assistant_message": "advice"}
                self.f.lng("advised", stdin=json.dumps(event))
                entry = json.loads((self.f.home / "runs/r1/units/t.advice.json").read_text())[-1]
                self.assertEqual((entry["status"], entry["reason"]), ("rejected", "read 1 blind paths"))


class TestsUnitTest(GateCase):
    def blocked(self):
        t = unit("t", ["tests/test_calc_sign.py", ".lng/trace/t.json", "src/calc.py"], tests="required",
                 kind="tests", done=["negative numbers give -1"], blind=["src/calc.py"],
                 interface=[{"file": "src/calc.py", "signatures": ["def sign(x)"]}])
        d = self.start([t])["t"]
        wt = self.worktree(d)
        self.f.commit(wt, "tests/test_calc_sign.py", test_module("Sign", "    def test_neg(self):\n"
                                                                         "        self.assertEqual(sign(-2), -1)\n"))
        self.f.gate(wt, d["prompt"], agent_type="lng:test-author", said="BLOCKED t: is zero negative?")
        self.assertEqual(self.f.verdict("t")["verdict"], "blocked")
        r = self.f.lng("advise", "--run", "r1", "--unit", "t")
        self.assertEqual(r.returncode, 0, r.stderr)
        return wt, json.loads(r.stdout)

    def advised(self, params, *calls):
        transcript = self.f.transcript(params["prompt"], [used(FABLE, n, **a) for n, a in calls])
        event = {"agent_type": "lng:advisor", "agent_id": "adv", "agent_transcript_path": str(transcript),
                 "last_assistant_message": "Zero is not negative: test sign(0) == 0."}
        self.f.lng("advised", stdin=json.dumps(event))
        path = self.f.home / "runs/r1/units/t.advice.json"
        return json.loads(path.read_text())[-1]

    def test_the_request_carries_only_the_contract_the_verdict_and_the_blind_masks(self):
        _, params = self.blocked()
        req = json.loads(Path(params["prompt"].splitlines()[0].split(": ", 1)[1]).read_text())
        units = self.f.home / "runs/r1/units"
        self.assertEqual(set(req), {"run", "unit", "kind", "for", "contract", "verdict_file", "rules", "blind"})
        self.assertTrue(req["rules"].endswith("/agents/test-author.md") and Path(req["rules"]).is_file())
        self.assertIn(f"works under the rules in {req['rules']}", params["prompt"])
        self.assertEqual((req["blind"], req["contract"], req["verdict_file"]),
                         (["src/calc.py"], str(units / "t.json"), str(units / "t.verdict.json")))
        self.assertIn("never read, search, list or name paths that match src/calc.py", params["prompt"])
        diff = params["prompt"].split(" -- ", 1)[1]
        self.assertEqual(diff.split(), ["tests/test_calc_sign.py", ".lng/trace/t.json"])

    def test_the_diff_the_prompt_prints_passes_the_audit(self):
        t = unit("t", ["tests/test_calc_sign.py", ".lng/trace/t.json", "src/calc.py"], tests="required",
                 kind="tests", done=["negative numbers give -1"], blind=["src/calc.py"],
                 interface=[{"file": "src/calc.py", "signatures": ["def sign(x)"]}])
        d = self.start([t])["t"]
        wt = self.worktree(d)
        self.f.commit(wt, "tests/test_calc_sign.py", test_module("Sign", "    def test_neg(self):\n"
                                                                         "        self.assertEqual(sign(-2), -1)\n"))
        self.f.gate(wt, d["prompt"], agent_type="lng:test-author", said="DONE t")
        v = self.f.verdict("t")
        self.assertEqual(v["verdict"], "red")
        params = json.loads(self.f.lng("advise", "--run", "r1", "--unit", "t").stdout)
        paths = params["prompt"].split(" -- ", 1)[1]
        command = f"git -C {v['worktree']} diff {v['base']}..{v['head']} -- {paths}"
        entry = self.advised(params, ("Bash", {"command": command}))
        self.assertEqual(entry["status"], "given", entry)

    def test_reading_its_own_run_files_and_the_tests_is_given(self):
        wt, params = self.blocked()
        units = self.f.home / "runs/r1/units"
        request = params["prompt"].splitlines()[0].split(": ", 1)[1]
        entry = self.advised(params, ("Read", {"file_path": request}),
                             ("Read", {"file_path": str(units / "t.json")}),
                             ("Read", {"file_path": str(units / "t.verdict.json")}),
                             ("Read", {"file_path": str(wt / "tests/test_calc_sign.py")}))
        self.assertEqual(entry["status"], "given", entry)

    def test_a_blind_read_is_rejected_and_the_text_not_stored(self):
        wt, params = self.blocked()
        entry = self.advised(params, ("Read", {"file_path": str(wt / "src/calc.py")}))
        self.assertEqual(entry["status"], "rejected")
        self.assertEqual(entry["reason"], "read 1 blind paths")
        self.assertNotIn("text", entry)
        self.assertNotIn("calc.py", (self.f.home / "gate.log").read_text().splitlines()[-1])
        self.assertNotIn("calc.py", json.dumps([x for x in self.f.lng("final", "--run", "r1").stdout.splitlines()
                                                if x.startswith("advice:")]))
        self.assertNotIn("sign(0)", self.f.lng("collect", "--run", "r1", "--unit", "t").stdout)


class AdapterTest(unittest.TestCase):
    def test_advisor_is_a_boolean(self):
        a = base_adapter()
        for good in (True, False):
            self.assertEqual(adapters.validate({**a, "advisor": good}), [])
        for bad in ("fable", 0, None, {"model": "fable"}):
            self.assertEqual(adapters.validate({**a, "advisor": bad}),
                             ["advisor: true or false; absent means on, and the advisor is always Fable"])


class StatusTest(Case):
    def setUp(self):
        super().setUp()
        self.root = self.f.tmp / "project"
        self.user = self.f.tmp / "user-claude"
        (self.root / ".claude").mkdir(parents=True)
        self.user.mkdir()
        self.env = {"CLAUDE_CONFIG_DIR": str(self.user)}

    def write(self, path, data):
        path.write_text(data if isinstance(data, str) else json.dumps(data))

    def line(self, **env):
        return advice.status_line(self.root, {**self.env, **env})

    def test_the_adapter_turns_it_off_first(self):
        self.write(self.root / ".claude/lng.json", {"advisor": False})
        self.write(self.root / ".claude/settings.json", {"advisorModel": "fable"})
        self.assertIn("off in the adapter", self.line(CLAUDE_CODE_DISABLE_ADVISOR_TOOL="1"))

    def test_the_environment_disables_the_tool(self):
        self.write(self.user / "settings.json", {"advisorModel": "fable"})
        self.assertIn("disabled by the environment", self.line(CLAUDE_CODE_DISABLE_ADVISOR_TOOL="1"))
        self.assertIn("advisor: fable", self.line(CLAUDE_CODE_DISABLE_ADVISOR_TOOL="0"))

    def test_settings_are_read_local_then_project_then_user(self):
        self.write(self.user / "settings.json", {"advisorModel": "fable-user"})
        self.assertEqual(self.line(), f"advisor: fable-user ({self.user / 'settings.json'})")
        self.write(self.root / ".claude/settings.json", {"advisorModel": "fable-project"})
        self.assertIn("fable-project", self.line())
        self.write(self.root / ".claude/settings.local.json", {"advisorModel": "fable-local"})
        self.assertIn("fable-local", self.line())

    def test_invalid_settings_are_skipped(self):
        self.write(self.root / ".claude/settings.local.json", "{not json")
        self.write(self.root / ".claude/settings.json", ["a list"])
        self.write(self.user / "settings.json", {"advisorModel": "fable"})
        self.assertIn("advisor: fable", self.line())

    def test_another_model_or_none_says_how_to_turn_it_on(self):
        for settings in ({"advisorModel": "opus"}, {}):
            with self.subTest(settings=settings):
                self.write(self.user / "settings.json", settings)
                line = self.line()
                self.assertIn("/advisor fable", line)
                self.assertIn('"advisorModel": "fable"', line)
                self.assertIn("not visible to this check", line)
                self.assertIn("Work goes on without it", line)
                self.assertEqual(len(line.splitlines()), 1)

    def test_the_command_prints_the_tool_line_and_the_agent_line_and_exits_zero(self):
        self.write(self.root / ".claude/settings.json", "{broken")
        self.f.env["CLAUDE_CONFIG_DIR"] = str(self.user)
        self.f.env.pop("CLAUDE_CODE_DISABLE_ADVISOR_TOOL", None)
        r = self.f.lng("advisor", "status", "--root", str(self.root))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(r.stdout.splitlines()), 2)
        self.assertIn("/advisor fable", r.stdout.splitlines()[0])
        self.assertIn("lng:advisor", r.stdout.splitlines()[1])


class HooksTest(unittest.TestCase):
    def test_the_advisor_has_its_own_stop_hook(self):
        hooks = json.loads((CLI.parent.parent / "hooks/hooks.json").read_text())["hooks"]["SubagentStop"]
        entry = next(h for h in hooks if h["matcher"] == "^lng:advisor$")
        self.assertTrue(entry["hooks"][0]["command"].endswith("lng_cli.py\" advised"))


if __name__ == "__main__":
    unittest.main()
