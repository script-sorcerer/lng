# Where the time and the tokens of the document-methods runs went (2026-12-01 to 2026-12-04)

Source: the transcripts of four Claude Code sessions on adam-ai-server and their 56 subagents.
- **Parent session:** on Fable. It wrote the spec, ran protocol probes, reviewed and gave delegated approvals.
- **Three orchestrators:** on Opus, following `skills/graph/SKILL.md`. Runs `dm` to `dm9` covered tickets 01–12, 16–19 and 22–25 of the document-methods spec; ticket 20 ran outside lng.
- **Run state:** `~/.cache/lng/runs/dm*/`.

Times are local (+05:00). Token figures are input context per model call (cache reads plus cache writes), summed over calls; output tokens are small beside them.

## Time

The lng part lasted 60 hours, from 2026-12-02 01:43 to 2026-12-04 13:46.

| What | Hours |
|---|---|
| Anything running (any session or agent) | 29 |
| lng workers and test authors running (union) | 12 |
| Their sum: about 1.2 at a time | 14.2 |
| Nothing running at all | 31 |

Nobody worked at night for 23.6 hours:

| Night | Hours | Cause |
|---|---|---|
| 2026-12-02 06:12–11:52 | 5.7 | Run `dm` finished the tickets that had no open questions. The rest waited for the owner's answers, and the parent ended on a blocking question. |
| 2026-12-03 02:51–10:11 | 7.3 | The Claude app updated and relaunched (`pmset`: "Preparing to relaunch"; transcripts go from 2.1.331 to 2.1.334). It cut the orchestrator's model call that should have relayed a `tests-review` verdict. Nothing resumed the session until the parent woke it in the morning. The machine did not sleep. |
| 2026-12-04 00:08–10:43 | 10.6 | After ticket 24 the parent stopped on a question about rebuilding a stand. Ticket 25 started only when the person asked. |

Gate checks are not the bottleneck: the project's suite took 55–93 s per attempt.

## Tokens

| Who | Model | Calls | Context per call | Total |
|---|---|---|---|---|
| Parent session | Fable | 1352 | about 228k | 308M |
| Parent's own general-purpose subagents (probes, searches) | Fable, inherited | 735 | about 209k | 154M |
| Three orchestrators | Opus | 1342 | 200–230k | 289M |
| Workers and test authors (with ticket 20's two general-purpose agents) | Opus | 2429 | 160–200k | 436M |
| Workers | Sonnet | 325 | about 104k | 34M |
| `lng:advisor` | Fable | 46 | — | 1M |

- **Parent session:** 501 of its calls were wake-ups for a message or a finished turn of an orchestrator. It went through 17 compactions.
- **Orchestrators:** the largest share of their context is their own long tool inputs: messages to the parent, notes, plan JSON and approval quotes (22–28%). Worker hand-backs make 4–10%. Parent messages make 4–7%. `lng collect` output is about 2.5%.

## Findings

### 1. Every unit of dm5–dm9 was `risky`, and `risky` costs a person's review and Opus

- **Observed:** in `dm` and `dm2`, regular units went green in lane 1 and merged by themselves. From `dm5` on, every implementation unit was `risk: risky` (12 of 12). Each one, or its tests unit, stopped at `tests-review` (lane 2), and all ran on Opus.
  - The plans give no reason. In run `dm`, the orchestrator's notes say ticket 03 got Opus only by being marked `risky`, because `dispatch` picks the model from `risk` and `kind` alone; the 12-02 issues file says the same.
  - Each review was a round trip through the parent session. 25 `lng approve` calls were made across the runs, and several units came back for the reviewer's findings: copy-tests 3 reviews, accept-tests 4, pptx-live 3.
- **Fix should make true:** a unit names its model apart from its risk. The skill says what `risky` costs, so it is kept for what a person must read.

### 2. Units ran one at a time

- **Observed:**
  - Workers averaged 1.2 at a time against the skill's limit of four.
  - Each ticket or pair of tickets was its own run (`dm5`–`dm9`), started after the previous one ended.
  - The parent also held units back ("must not start before the parent's word").
- **Fix should make true:** the skill says that several tickets go into one plan, so independent units run in parallel.

### 3. A green waited for an outside reviewer

- **Observed:** the parent's brief to the orchestrators asked for its word before any merge. Green lane 1 units (csv, xlsx-suggest, marked-suggest) waited for the parent to read their diffs. The parent then ran its own live checks and asked for documentation-only commits.
- **Fix should make true:** the skill names the only places where a person is waited for. Every other verdict is acted on at once.

### 4. An app restart leaves a run without a wake-up

- **Observed:** the third row of the table of nights above. The gate verdict was written; the orchestrator never saw it.
- **Fix should make true:** the skill names `lng status` as the way back after a restart. A wake-up from outside the session is needed to make use of it; lng cannot provide that.

### 5. A worker re-ran a minutes-long live check many times

- **Observed:** unit `pptx-live` took 403 turns. The project's live check (3+ minutes against a Collabora container) was in its `checks`, and its Bash calls named that check 22 times over its attempts. `pptx-mark-live` and `mark-live-cases` took 310–340 turns.
- **Fix should make true:** the worker runs a long check at most once before it stops and once per return; the gate runs it anyway.

### 6. Frozen tests that the next ticket had to change

- **Observed:**
  - ticket 07 was merged by hand outside the gate;
  - the deletion of a superseded test in `marked-suggest-tests` was refused;
  - one approved test of `xlsx-suggest-tests` could not pass with any implementation, and the tests unit had to be reopened and approved again.
- **Fix:** ticket 32 covers the first two (a test whose assertion a ticket ends on purpose, a unit merged by hand). The third is not in it: a frozen test that no implementation can pass is found only when the implementation unit stops `blocked`.

## Not lng

These belong to how the runs were launched, not to the plugin:
- the parent stopping on blocking questions at night;
- delegated approvals through a long-lived Fable session (an open question in section 14 of the spec);
- general-purpose subagents inheriting Fable;
- the app's automatic update.
