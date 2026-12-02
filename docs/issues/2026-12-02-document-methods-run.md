# What one lng run showed on 2026-12-02 (run `dm`, adam-ai-server)

Source: run `dm` on plugin commit `b1782cb` (branch `feat/lng`), 11 units for tickets 01–05, 16 and 17 of the document-methods spec. The orchestrator was a child Claude Code session on Opus that followed `skills/graph/SKILL.md`; a parent session reviewed diffs and answered holds. The orchestrator's own log with commands and outputs: `~/Library/Application Support/Claude/side-session-notes/local_6a4fb57e-060b-4fe7-9397-2ba867080f7a/dm-gate-bootstrap-bug.md`. Each item says what happened, how it was worked around, and what a fix should make true.

## Defects

### 1. `bootstrap` with `creates` kills the gate in the scratch tree (same as item 3 of 2026-12-01, not fixed)

- **Observed:** the first worker stopped, `gate.log` got a `start` line and nothing else, `lng collect` said "the gate is still checking" forever, `lng recheck` exited 1 with `git ls-files: fatal: not a git repository`. Stack: `integrity.before_checks → integrity.runs → in_scratch → services.bootstrap → should_run → adapter.tracked_files → git ls-files`. `integrity_run.scratch` builds the tree with `git archive` and no `.git` unless `tests.git` is true; `should_run` calls `git ls-files` for every bootstrap entry with `creates`. The `SystemExit` leaves no verdict and no log line. It also happens for a unit with `tests: none`.
- **Workaround:** `"git": true` in the adapter's `tests` section (a commit on the integration branch), then `lng plan` again to refresh the run's adapter copy.
- **Fix should make true:** `should_run` works in a tree without `.git`, and any exception in the gate ends in a verdict with the error text, never in silence. `collect` says "the gate died" when the log has a start and no process.

### 2. The run-state rule flags a worker that reads its own contract through Python, and the red can never clear

- **Observed (twice, two different test authors):** red "N tool calls touched lng run state or ran orchestrator commands". The calls were `python3 -I <scratchpad>/trace.py <own contract> <worktree>/.lng/trace/<unit>.json` and `python3 - <<EOF … json.load(open("<own contract>"))["done"] …`. They only read the unit's own contract to build the trace file. `integrity_blind.run_state_hits` says "Reading its own contract is fine", but `PYTHON_WRITES` matches `python3?\s+(?!-c\b)` and `write`, so any Python call that names the contract counts as a write. The audit reads the whole transcript, so "Undo any change there and finish again" cannot be followed: every later stop of the same agent is red until the unit is exhausted. lng's advisor reached the same diagnosis and could only say "ask the person".
- **Workaround:** `lng retry`, then a fresh `lng:test-author` that cherry-picks the first author's commits and is told: read the contract only with the Read tool, name no path under `~/.cache/lng` in any shell or Python call, write the trace with the Write tool. The skill names this path only for `read blind paths`. With those three sentences at the top of the prompt, the next test author went green on its first attempt.
- **Fix should make true:** reading the own contract is allowed however it is done, or the agent instructions of `lng:test-author` and `lng:worker` say how the trace file is to be written and that the contract is read with the Read tool only. A red caused by a transcript entry is tied to the attempt in which the entry appeared; the return text for it says "start a fresh agent", not "undo".

### 3. `deleted-test` and "no new test" cannot both be satisfied when a unit reverses one asserted value

- **Observed:** ticket 16 changes `dontSaveIfUnmodified=0` to `=1`. The worker rewrote and renamed the one test that asserted the old value: red `static test rules failed: deleted-test`. It restored the old name: red `tests required: no new test`. Only an added third test passed. The old test now has a name that contradicts its assertion (`…_and_saves_unmodified` asserts `=1`).
- **Workaround:** the advisor's advice after attempt 2: keep the old test, add a new one.
- **Fix should make true:** the first return already says that a renamed test counts as deleted and that an added test is the way, or a rename with a changed assertion in the same commit is accepted when a new test fails at the base.

### 4. A done criterion that is a non-regression cannot be its own test

- **Observed:** ticket 17 asks for "the same two changes as one `replace` of a longer phrase succeed", a guard that the new refusal does not over-reach. That test passes at the base by design: red `new tests do not fail at the base`.
- **Workaround:** the worker folded the check into a test that first asserts the new refusal.
- **Fix should make true:** a contract can mark a criterion as a guard (must pass before and after), or the return names the folding as the way.

### 5. A hold has no place for the approver's words

- **Observed:** for `tests-review`, `lng approve --quote` records the words. For `hold`, `lng approve` answers `verdict hold, approve needs tests-review` and `lng merge --approved` is a bare flag. The approval of a lane 3 unit with a migration is recorded nowhere in the run.
- **Fix should make true:** `lng merge --approved --quote "<words>"`, stored like the tests-review quote.

### 6. The hold reason lists source files but not the migration

- **Observed:** the lane 3 hold of unit `suggest` named `app.py`, `collabora.py`, `document_methods.py`, `docx_places.py`, `mcp.py` as "hard to reverse" and did not name `migrations/versions/0044_suggestion_edits.py`, the file that put the unit in the lane.
- **Fix should make true:** the reason names the files that match the hold lanes first.

### 7. A dispatched unit that the orchestrator holds back is "busy" with a stale base

- **Observed:** `lng next` offered `suggest-tests` and `flag-guard-tests` early; the orchestrator held them to keep one unit at a time. They stayed `working` in `state.json` with no agent, and kept the base of their first dispatch after other units merged. Only `lng retry` moved the base.
- **Fix should make true:** a command gives a dispatched unit back, or `lng started` is what makes a unit busy and fixes its base.

## Smaller notes

- The skill asks for `run_in_background: true` on the Agent tool; this harness has no such parameter (agents run in the background anyway).
- No adapter check covers `tools/**` or `docs/**`; the plan had to name the live check script as each unit's own check.
- A worker's hand-back message can arrive before its task notification; `collect` at that moment says the gate is still checking.
- `lng plan` keeps printing the first base in its summary line while contracts are written at the current tip.
- `lng plan` refused two "parallel" units with overlapping scopes although one of them was already merged; an edge from the merged unit was needed.
- The advisor prompt printed by `lng advise` for a unit with no blind paths says `never read, search, list or name paths that match , in any checkout`.
- `lng approve` printed `tests approved …: 63 test files` for a unit that changed two test files.
- The run cannot ask for a stronger model for one unit; marking it `risky` is the only way, and that also raises its lane.
- `lng retry` keeps the attempt counter: the fresh agent after a false red runs on attempt 3 of 3.

## What worked

- Detached gates of about 8 minutes (suite plus a live check against Collabora) ran without the 600 s watchdog cut seen on 2026-12-01.
- `lng plan` accepted new units while others were running and re-pointed edges (tickets 16 and 17 were added mid-run).
- The tests-first split caught what it is for: both risky tickets had their tests reviewed before the implementation, and the review added four cases to ticket 03.
- The advisor named the cause correctly both times it ran.
- Merges re-ran the checks, including the live check, and no merged unit broke the integration branch.

## Runs `dm2` and `dm3` on the same day (plugin commit `970cbfc`)

Source: runs `dm2` (tickets 18, 11, 07) and `dm3` (tickets 19, 06, 10, 12) of the same spec, same orchestrator and parent sessions. The orchestrator's log: `dm2-lng-notes.md` in the same notes folder.

### 8. A ticket that ends an asserted behaviour has no shape the gate accepts

- **Observed (ticket 07; the same trap as item 3):** an existing test asserted the refusal that ticket 07 replaces. Four shapes, four reds:
  1. The implementation unit changes the test (the file was added to its scope): `the tests of copy-tests changed after their review: adam-gateway/tests/test_document_suggest.py`. Every existing test file counts as frozen by the tests unit, so a test file in an implementation unit's scope is silently useless; `lng plan` accepts it.
  2. The tests unit changes the test's body to the new behaviour: `tests that passed at the base no longer pass` (the test fails on the stub with `NotImplementedError`).
  3. A rename: `static test rules failed: deleted-test`.
  4. Narrowing the test to the part that stays: `static test rules failed: weakened-test` (asserts per changed test function, 7 at the base, 4 at the head).
- The advisor, asked on the red of shape 4, advised shape 2, which the gate had already made red.
- **Workaround:** none inside lng. The owner allowed a manual merge of this one unit outside the gate, with a manual run of all checks. After it, `dm2` could not treat the unit as merged (`copy-tests` red, `copy` waiting for its tests unit, `lng next` dispatches nothing), so the remaining units moved to a new run `dm3`.
- **Fix should make true:** a contract can name a test whose assertion the ticket ends on purpose (an approved retirement, shown at the tests review); for that test the base-pass, `deleted-test` and `weakened-test` rules do not apply. `lng plan` rejects a test file in an implementation unit's scope, or the gate allows it. A unit merged by hand can be recorded as merged.

### 9. A tests unit cannot write a working test double outside `test_*.py`

- **Observed (ticket 06):** the tests needed a new method on the shared fake in `tests/fake_editor.py`. With the fake named as the interface: `interface stubs must only raise not-implemented: stub-has-logic`. With the interface moved to the source side: `a tests unit changes only test files, its interface stubs and .lng/trace/accept-tests.json: adam-gateway/tests/fake_editor.py`. Test files are only the adapter's `tests.patterns`.
- **Workaround:** the fake carries a bare stub with the contract in its doc comment; the implementation unit's goal carries the exact body, and the reviewer diffs the filled body against it. The test double is then written by the implementer, which the tests-first split is meant to prevent.
- **Fix should make true:** the adapter can name helper files of the test suite (for example `tests/fake_*.py`) that a tests unit may change and that are frozen with its tests.

### 10. `lng plan` does not refresh the contract of a unit in `tests-review` or `blocked`

- **Observed:** after `lng plan` with a changed interface or a wider scope, the contract of the waiting unit was unchanged; `lng retry` rewrote it. The skill does not say how review findings on `tests-review` go back to the author; `lng retry` plus a message to the same agent worked.
- **Fix should make true:** `lng plan` rewrites the contracts of units that are not running, or says which ones it left; the skill names the way back from `tests-review` with findings.

### 11. The tests of a tests unit can reach files outside the implementation unit's scope, and nothing warns

- **Observed (ticket 07):** a frozen test passed a new setting into `Settings`; `settings.py` was not in the implementation unit's scope. The worker stopped `BLOCKED`; the owner had to widen the scope.
- **Fix should make true:** at the hand-off of a tests unit, lng lists the source names its tests use that no stub and no scope of the implementation unit covers.

### 12. The gate cannot start its service on a machine without a Docker socket

- **Observed:** the adapter's `up` for the test database is `docker compose …`; this machine has Podman only. When the database container exited by itself during a merge, the gate could not start it; the first merge attempt was undone and the container restarted by hand.
- **Fix should make true:** the return names the failed `up` command as the cause; the adapter can give a second `up` command.

### Smaller notes of `dm2` and `dm3`

- A tests unit must list an interface file even when its tests go through HTTP only; a one-constant stub module was the workaround.
- A frozen test that reads state made by an earlier unit's code (a list of all participants) blocked the implementation; the tests review did not catch it. Nothing can be run at the tests review to show which earlier code a test passes through.
- A lane 1 unit merges with no reading at all; here the parent read every merged range, and the reading of the lane 1 unit for ticket 10 found three defects (a missing wire in `app.py`, an order-dependent result, a missing refusal).

### What worked in `dm2` and `dm3`

- `lng plan` named concrete fixes for a rejected plan and accepted new units while others ran.
- `lng retry` on a handed-off tests unit reopened it for the same author with its commits kept.
- The red-at-base rule gave proof of a real defect: a test added in review failed at the first implementation (HTTP 404 on the editor's save after a live accept) and passed after the fix.
- The implementation units of tickets 18, 11, 19, 06, 10 and 12 merged through the gate with at most one red return each; `lng final` of `dm3` was green.
- A lane 2 unit without a tests unit (ticket 12, it touched `uv.lock`) stopped at `tests-review` for its own tests, took review findings through `lng retry`, and merged after `lng approve`.
