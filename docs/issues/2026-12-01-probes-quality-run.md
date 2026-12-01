# Defects found while running two lng runs on 2026-12-01

Source: runs `pq-srv` (25 units, adam-ai-server) and `pq-qa` (8 units, qa-tools), orchestrated from one Claude Code desktop session. Each item says what happened, how it was worked around, and what a fix should make true.

## 1. The stop gate is skipped while the orchestrator has a background task

- **Observed:** a worker stopped, and the SubagentStop gate reported "background tasks still running" and wrote no verdict, although the background task belonged to the orchestrator (another worker or a background shell), not to the stopping worker.
- **Workaround:** `lng recheck --run <run> --unit <id>` by hand after every worker stop.
- **Fix should make true:** the gate looks only at the stopping agent's own children, so two workers can run in parallel and each still gets its verdict on stop.

## 2. A gate longer than ten minutes is cut by the agent watchdog

- **Observed:** in qa-tools the suite takes about 7.5 minutes and the gate runs it at the base and at the head. The hook ran inside the worker's stop, the harness saw no progress for 600 s and failed the agent ("Agent stalled: no progress for 600s"). No verdict was written. One worker then looped: it re-sent the same final report six times while its hook gate kept restarting.
- **Workaround:** `lng recheck` in a background shell with a 600 s timeout (a background command survives longer), and `lng merge` in the background too, because it reruns the suite.
- **Fix should make true:** a gate that can exceed the harness limit runs detached from the worker's stop (the stop returns at once with "verdict pending", the orchestrator collects it), or prints progress often enough to keep the watchdog quiet. A worker that is stopped again while its gate is still running does not start a second gate.

## 3. `bootstrap` with `creates` and `when` crashes in the scratch tree

- **Observed:** the adapter's `bootstrap` step ran in the gate's scratch tree, which is a `git archive` export without `.git`. The step crashed, the gate died silently and the unit had no verdict.
- **Workaround:** removed `bootstrap` from the adapter.
- **Fix should make true:** a failing bootstrap gives a red verdict with the step's output, never a silent exit.

## 4. The scratch tree is not a Git repository

- **Observed:** tests that call `git` in the tree under test (qa-tools commits fixtures in a temp repo and reads the tool's own commit) failed in the gate and passed in the worker's worktree.
- **Workaround:** `tests.git: true` in the adapter. The gate reads the run's adapter snapshot, so the change needed a new `lng plan`.
- **Fix should make true:** `lng adapter check` detects a suite that needs Git and says so, or the scratch tree is a real worktree by default.

## 5. A worker's worktree starts from the main clone's HEAD, not from the unit's base

- **Observed:** with the integration branch in a linked worktree of the repository, `isolation: "worktree"` created the worker's tree from the main clone's HEAD, an unrelated commit. A worker told to `git merge <integration branch>` pulled in 376 foreign files and the gate reported files outside the scope.
- **Workaround:** the worker prompt says `git reset --hard <base from the contract>` before any work.
- **Fix should make true:** the contract or the worker rules tell the worker to move to the contract's base itself, and the gate names "the worktree does not descend from the base" as its own reason instead of a scope violation.

## 6. Naming the contract path in a shell command is a permanent red

- **Observed:** a worker that ran `cat` on its contract got a red verdict from the transcript audit, and the red could not be cleared by fixing anything, because the transcript keeps the command.
- **Workaround:** every worker prompt repeats "read the contract only with the Read tool".
- **Fix should make true:** either reading the contract through the shell is allowed, or the red is tied to the attempt in which it happened and a retry starts clean.

## 7. `lng:advisor` is not registered in the session

- **Observed:** after the second red `lng collect` demanded `lng advise` and an agent of type `lng:advisor`. The session listed only `lng:worker` and `lng:test-author`, although `agents/advisor.md` exists in the plugin.
- **Workaround:** `lng advise --skip "<reason>"`.
- **Fix should make true:** `lng advisor status` reports a missing agent type before the run starts, and the demand is not made when the type cannot be started.

## 8. Heavy gates queue behind a global lock without saying so

- **Observed:** a recheck in one repository waited for a gate in another repository and printed nothing until it got the lock, which looks like a hang.
- **Fix should make true:** the waiting command prints one line naming the lock holder.

## 9. `lng next` marks units busy on a read

- **Observed:** a call of `lng next` made only to look at the queue marked the units as dispatched; the next call returned an empty dispatch list and the contract paths had to be found in the run folder.
- **Fix should make true:** a read-only way to list ready units (`lng next --peek` or `lng status` showing contract paths).

## 10. Plan validation reports overlapping scopes one pair at a time

- **Observed:** a new unit with the scope `tests/**` was refused for an overlap with one finished unit; after an edge was added, the next `lng plan` refused it for the next finished unit.
- **Fix should make true:** all overlaps are listed at once, and units that are already merged do not count as parallel.

## Not a defect, worth a rule

Timing-calibrated tests (a threshold a few milliseconds above a scripted delay) passed in the worker's worktree and failed in the gate under load three times. A practice entry for "a test asserts on wall-clock latency within a window narrower than N ms" would have caught them at the unit that introduced them.

## 11. `lng final` discards uncommitted changes in the integration worktree

- **Observed:** `lng final --run pq-qa` ran while the integration worktree held uncommitted edits (two modified files and one new test file). After it finished the tree was clean and the edits were gone, without a warning; no stash entry was left.
- **Workaround:** commit before every `lng final`, and never edit the integration worktree while it runs.
- **Fix should make true:** `lng final` refuses to start on a dirty integration worktree, or checks a scratch export and never writes to the worktree.
