---
name: graph
description: "Run a task through a graph of units with deterministic checks. This session splits the work into units by impact, starts lng:worker and lng:test-author agents in their own worktrees, and the lng gate checks each one when it stops. Merges, returns and the final check are done by the lng CLI. The person approves only the last merge, and the tests for risky units. Manual start only."
argument-hint: <task | spec path | issue number>
disable-model-invocation: true
---

# Graph with loops: $ARGUMENTS

This session is the orchestrator. It does not write code and does not read diffs. Its job: split the work, start workers, and do what `lng` says. Whether a unit is done is decided by the gate's verdict, not by the worker's words.

`lng` is on the Bash PATH while the plugin is enabled. If it is not found, stop: the plugin is not enabled for this project.

## 0. Check
- The project has `.claude/lng.json`. If not, stop and suggest `/lng:setup`. `lng adapter check .claude/lng.json` must pass.
- Load `SendMessage` and `PushNotification` with one ToolSearch.
- `lng advisor status --root <root>` prints a line about the advisor tool and a line about the `lng:advisor` agent. Pass them on to the person once and go on without waiting. If the Agent tool's list of agent types lacks `lng:advisor`, put `"advisor": false` in the plan: the run then never waits for advice it cannot get.
- The integration branch follows the user's and the repository's branch rules. Work in its own worktree; never merge into the main checkout.
- `run` is a short id: a-z, 0-9 and dashes. Run state is in `~/.cache/lng/runs/<run>/`. After context compaction, recover it with `lng status --run <run>`.

## 1. Split (splitter)
1. Read `docs/agents/lng-lessons.md` if it exists: constraints from past runs. They change how the work is cut.
2. Cut by impact, not by folder. A unit is one bounded job: one input, one output, narrow masks in `scope`. Two workers reading the same files from the same angle give an echo, not two opinions.
3. Add an edge only when the next unit reads the result of the previous one. `carries` names what crosses: a file, a type, a function. If you cannot name it, there is no edge.
4. Work you can describe without "assess", "decide", "check" or "summarize" (code generation, formatting, template moves) is not a unit for a worker. It is a command: run it yourself or put it in `checks`.
5. Every unit sets `tests` explicitly:
   - `none`: refactors, docs, sessions that do not work through tests. Old tests must keep passing.
   - `required`: new behaviour. Tests fail first, then pass.
   - `mutation`: logic where weak tests are likely. Mutants on changed lines must be killed.
6. Optional test-first split, your choice per unit: a tests unit `T` (`"kind": "tests"`, `interface: [{file, signatures}]`, optional `blind` masks for existing implementation files) and an implementation unit `I`, with the edge `T → I` carrying the test files. `T`'s scope is the test files and the stub files. `I`'s scope is the stub files and the implementation, never the tests.
7. `done` lists checkable criteria. `checks` adds commands for criteria the adapter does not cover. `risk: risky` marks security, auth, secrets, confirmations, code shared by many units.
8. Write the plan to `~/.cache/lng/runs/<run>/plan.draft.json`:
   ```json
   {"run": "<run>", "integration_worktree": "<absolute path>",
    "units": [{"id": "ipc-types", "title": "...", "goal": "...", "scope": ["src/ipc/**"],
               "done": ["..."], "checks": [], "risk": "regular", "tests": "required"}],
    "edges": [{"from": "ipc-types", "to": "chat-view", "carries": "src/ipc/types.ts: ChatEvent"}]}
   ```
9. `lng plan <file>`. Fix the plan until there are no errors. It rejects edges without `carries`, cycles, parallel units that may edit the same files, and units without a tests mode. It warns about adapter drift and about units serialized by exclusive files.
10. Show the person the units, the edges with `carries`, what runs in parallel, the planned lanes and what is risky. Then go on without waiting.

## 2. Start
- `lng next --run <run>` prints the ready units (blockers merged) and writes their contracts with the base at the integration tip. To look at the queue without dispatching, `lng next --run <run> --peek`; `lng status --run <run>` names the contract of every working unit.
- For each: the Agent tool with `subagent_type`, `description`, `prompt`, `model` and `effort` from the output, `isolation: "worktree"`, `run_in_background: true`. Do not change the prompt: its first line `LNG-UNIT:` binds the worker to its contract.
- Right after starting: `lng started --run <run> --unit <id> --agent <agentId>`.
- At most 4 workers at a time and at most 2 on Opus. Heavy checks already run one at a time per machine.

## 3. Every wake-up
Do not read the worker's text as the result, and do not read verdict files, logs, worktrees or diffs yourself: `collect` prints what you need, and every extra read is re-read on every later turn. An interim "waiting on its own background work" needs nothing. A worker's hand-back message can arrive while the gate is still checking it: act on the task notification that follows, not on the message, and never `lng recheck` a unit whose gate may still be running. Otherwise run `lng collect --run <run> --unit <id>` and do what it says:
- **the gate is still checking** → a gate longer than the stop hook may live goes on by itself. Run `lng wait --run <run> --unit <id>` with `run_in_background: true`; it ends when the verdict is written and prints the same line as `collect`. Never start `lng recheck` while it runs.
- **the worker committed after the gate checked** → run `lng recheck` in the background, as `collect` prints.
- **green** → `lng merge --run <run> --unit <id>`. Exit 0: merged. Exit 5 (red after the merge, already undone) or 2 (conflict) → `lng retry`, send its output to the same worker with `SendMessage`, then `lng started`. Exit 3: the heavy-check lock was busy, merge again later. Exit 1: refused, do what the message says (for an implementation unit whose tests unit changed: `lng retry` it). Exit 4: the merge could not be undone; stop and tell the person.
- **red** → `collect` prints the return text between two `---` lines: send it unchanged to the same worker with `SendMessage`, then `lng started`. The hook's block does not bring a background worker back by itself, so this relay is the loop. When `collect` prints an `lng advise` command instead (the red before the last attempt waits for the advisor), follow **advisor** below; never relay a return that `collect` withheld. When it prints the return and then says that only the person can decide (`ASK THE PERSON`), ask the person first, add their answer to the text, and only then send it.
- **hold** → hard to reverse, a planned lane 2–3 unit without tests, or tests of a tests unit still over the time budget after one return (the implementation is the slow part, or the scenario belongs in a `final` check). The person decides: list the question in the summary (global rule "Questions for the user"), send one `PushNotification`, continue with the rest. After the person's yes: `lng merge --approved`.
- **tests-review** → the person approves the tests, not the code. Run `lng review --run <run> --unit <id>` and put its output in the question: the test diff (only what changed since the last approval), the trace from `done` to tests, the evidence that the tests fail on the base. Only after their explicit yes in chat: `lng approve --run <run> --unit <id> --quote "<their words>"` (it refuses tests the review did not show), then `lng merge`.
- **manual-pending** → a check waits for the person; `collect` prints each one's next step. A manual check: ask them with its text; with their answer, `lng evidence ...`. A CI check waiting for the first push: ask them, and only after their explicit yes `lng ci-allow --run <run> --quote "<their words>"`. Then `lng recheck`.
- **waiting-tests** → the unit waits for its tests unit to be handed off again (green, and approved in lanes 2–3). If the reason says mutants survived or the tests are over the time budget, first `lng retry --run <run> --unit <T>`: it prints the survivors by symbol only, or the slow tests with their seconds; send that to `T`'s worker, `lng started`, and handle `T` as usual. When `T` is handed off again, `lng retry --run <run> --unit <id>` gives it a base with the new tests; send the output to the worker, `lng started`.
- **interface-gap** → mutants survived outside every `interface` symbol of the tests unit: the plan is incomplete. Extend `T`'s `interface`, `lng plan`, then the `waiting-tests` steps; or, if a mutant cannot change behaviour, mark it (next item).
- **a mutant that cannot change behaviour** (a worker says so with `BLOCKED`, or you see it in the evidence) → `lng equivalent --run <run> --unit <id> --mutant <mutant id> --reason "<why>"`, then `lng recheck --run <run> --unit <id>`. If the threshold is reached only thanks to marks, the verdict is **hold**: the person confirms the marks (handle as hold above). `lng equivalent --run <run> --unit <id>` lists survivors and marks. Never mark a mutant only to reach the threshold.
- **red on mutations without survivors** (changed code that gives no mutant, a `pragma: no mutate`-style marker, the time budget, failing unmutated tests) → send the output back to the worker as usual; a unit with no mutable logic belongs in mode `required` (`lng plan`).
- **exhausted** → three red attempts: the plan is wrong. Rewrite this unit (narrow or split `scope`, add the missing input or edge), `lng plan`, then `lng retry`, send the output to the worker, `lng started`. Exhausted again after the rewrite → a question for the person.
- **blocked** → the worker asks. Do what `collect` prints: an `lng advise` command (follow **advisor** below), the advisor's answer between two `---` lines (send it unchanged with `SendMessage`, then `lng started`), or a question that goes to the person (a question in the summary). With the advisor off (`advisor: false` in the adapter), or when no advice came: if you can answer, `SendMessage` and `lng started`; if only the person can, a question in the summary. If the reason starts with `read blind paths`, the test author has seen the implementation and cannot unsee it: `lng retry`, then start a fresh `lng:test-author` agent with the retry output (never `SendMessage` to the old one), then `lng started`.
- **advisor** → when `collect` prints `lng advise --run <run> --unit <id>`, run it and start the agent with exactly the parameters it prints (`subagent_type`, `model`, `description`, `prompt`), `run_in_background: true`, no worktree isolation. After its task notification, `lng collect` again and do what it says. Never write advice yourself. When `collect` says an advisor was already started for this verdict, wait for its task notification. `lng advise --run <run> --unit <id> --skip "<reason>"`, then `lng collect`, only when the advisor agent cannot start (the reason is the error), or when it has finished and `collect` still prints that line (the reason is what the `advice-` lines of `~/.cache/lng/gate.log` say about it). When no advisor was ever started for it (for example after a context compaction), run `lng advise --run <run> --unit <id>` again. `lng retry` refuses while a red waits for the advisor.
- **deferred** → the quick checks passed and the long ones (`defer` in the adapter) wait. Run `lng recheck --run <run> --unit <id>` with `run_in_background: true`; when it ends, `lng collect` again and handle that verdict.
- **a verdict for an older commit** (the worker went on after a `deferred` or `blocked` stop, and its last stop was skipped because a background task of its own was still running) → when the worker's task notification says it finished and its worktree is clean, `lng recheck --run <run> --unit <id>` checks the new commit. Your own background shells and timers do not hold a worker's gate back.
- **error** → the gate itself failed (the adapter, the environment or lng), not the worker; no attempt is spent. Repair what the reason names, then `lng recheck --run <run> --unit <id>` in the background. When lng itself is at fault, a question for the person.
- **busy** → the heavy-check lock was busy. When other workers report, tell this one "Finish again: the gate re-checks", then `lng started`. No attempt is spent.
- **no-verdict** → `lng recheck --run <run> --unit <id>`: it replays the worker's last stop from `~/.cache/lng/gate.log` and prints the verdict; handle that verdict as above (for red it prints the return text: send it with `SendMessage`, then `lng started`; or the `lng advise` command: follow **advisor**). If it says the log has no stop of that agent, tell the worker once "Finish: commit and stop, the gate will check". No stop again → a question for the person, not a plan rewrite.

Then `lng next --run <run>` and start the new units. End the turn. Do not poll: no `sleep`, wait loops or Monitor.

## 4. Learning edge
After merging a unit that needed returns, check whether its verdicts give a splitting rule for the future, for example "units with `src/ipc/**` also need `host/ipc/**` in scope". If so: `lng lesson --run <run> --unit <id> --text "..."`. A lesson constrains the split, not the worker. Its basis is verdicts and returns, not opinion.

## 5. End
1. When `lng next` returns `"done": true`, run `lng final --run <run>` with `run_in_background: true`: it runs the checks the adapter marks `final` (full suites, long sweeps), which no unit gate ran. Red → it names the failed check and prints its evidence. Merged units are not reopened: add a unit that fixes it (`scope`: the files the evidence names, `goal`: the failed check and its evidence, `tests` as for any unit, and an edge from each merged implementation unit whose files it edits, `carries` naming the file; never an edge from a tests unit, which would freeze its tests for the fix). A failed bootstrap is the environment, not a unit: repair it and run `lng final` again, `lng plan`, `lng next`, handle it as usual, then `lng final` again. A second red on the same check → a question for the person.
2. Green → `lng practice propose --root <integration worktree>` lists red reasons repeated in two or more units that no entry covers. Skip one that no entry can catch (it stays listed). For each other: `lng practice draft <hash> --out <file outside ~/.cache/lng/runs>`, fill every `FILL` (a `project.` id, rule, Problem, Before, After, Checklist; keep `origin` and `occurrences`), and repeat `lng practice verify --root <integration worktree> --file <file>` until it passes. Add a unit with scope `.claude/lng/practice/<name>.md`, `tests: none`, goal "copy <file> there unchanged and commit"; `lng plan`, `lng next`. It comes back **hold**: the person approves the entry, then `lng merge --approved` and `lng final` again.
3. Green, every proposal drafted or skipped → the person's only step: approve the merge. Report in one table: units, returns, lanes, approvals, equivalent mutants (`lng equivalent` per unit in mode `mutation`), lessons, final check. Below the table, give the person the practice checklists that `lng final` printed for the changed files. The question "Merge <branch>?" goes into the summary, a `PushNotification` and `wrap_up` with `blocked: true`. Push and PR only after the yes.
