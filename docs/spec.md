# lng — loops and graphs for Claude Code

Status: draft, 2026-11-25. Local plugin only (not published).

## 1. Problem

Agents check their own work, and a second model reading the first model's output is "two optimists agreeing". The person ends up checking every step. lng moves the decision "is this unit done?" from a model to a program, and the decision "which units exist and in what order" into a graph that a program validates. The person approves only the last step: the merge. For risky work, they also approve the tests.

The engine must be universal. A desktop client, a Python server, a game and a Revit plugin are checked by very different commands. That difference lives in one data file per project, written once by a setup command and confirmed by the person.

## 2. Goals and non-goals

Goals:
- A deterministic gate that runs once, when a worker stops, never on every edit.
- A graph whose edges must name what crosses them. Parallel units must not edit the same files.
- One adapter file per project. It is detected and calibrated once, confirmed by the person, and committed.
- Runners: `local`, `remote` (`ssh`, `ci`) and `manual`.
- Test integrity: red first, mutations on changed lines, an independent test author, and human approval of tests in lanes 2 and 3.
- The test-first split (tests unit → implementation unit) is optional. The splitter chooses it per unit.

Non-goals:
- Guessing checks at run time. The gate reads only the adapter.
- A security boundary against a hostile worker. lng stops honest mistakes and shortcuts. It is not a sandbox.
- Publishing the plugin. For now it is installed from a local directory.

## 3. Terms

| Term | Meaning |
|---|---|
| run | One pass of a task through a graph. Its id uses a-z, 0-9 and dashes. |
| unit | One bounded job: one input, one output, a `scope` (path masks it may change), `done` criteria. |
| edge | `from → to` with `carries`: the file, type or function that crosses. No name, no edge. |
| contract | The unit as given to its worker. It is read-only and lives outside the repo. |
| gate | The deterministic check run when a worker stops. Writes a verdict. |
| verdict | `green`, `red`, `exhausted`, `hold`, `tests-review`, `blocked`, `busy`, `manual-pending`. |
| lane | Risk class from changed paths: 1 contained, 2 wide, 3 hard to reverse. |
| adapter | `.claude/lng.json` in the project: checks, lanes, runners, services, test settings. |
| language profile (former pack) | Syntax and detection data for one language (Rust, Node, Python, ...): test masks, report format, comment and stub forms, load-error and declaration patterns, setup presets, mutation tool binding. A framework or engine (Unreal, ...) is not a profile: it is an example adapter in `docs/examples/`. |
| runner | Where a check runs: `local`, `remote:ssh:<host>`, `remote:ci:<name>`, `manual`. |
| advisor | A stronger model (Fable) that a worker or the orchestrator asks when work is stuck. It advises; it never changes a verdict (section 10.1). |

## 4. Architecture

Four layers. The core knows nothing about any stack.

| Layer | Contents | Lives in |
|---|---|---|
| Core | `lng.py` (gate and graph commands), worker and test-author agents, orchestrator and setup skills, hooks | the plugin |
| Language profiles (former packs) | syntax and detection only: test masks, report format, comment, suppression and stub forms, load-error and declaration patterns, detection presets for setup, mutation tool bindings; the test-integrity static rules stay here until ticket 19 moves them into the catalog | the plugin (`packs/<language>/`) |
| Practice | the anti-pattern catalog and measures, the same for every project (section 13) | the plugin (`practice/`) plus the project layer |
| Adapter | the project's checks and policy, as data | `.claude/lng.json` in the project repo |

The model takes part in three places only: it proposes an adapter during setup (calibration then checks the proposal), it splits work into units (`lng plan` then validates the graph), and a stronger model advises a worker that is stuck (section 10.1). Advice changes no verdict: the gate decides as before. Everything else is a program.

### 4.1 Plugin layout

The repository `~/Projects/lng` is a local marketplace that holds one plugin:

```
~/Projects/lng/
  .claude-plugin/marketplace.json   name, owner, plugins: [{"name": "lng", "source": "./plugins/lng"}]
  docs/spec.md
  docs/internals.md                 module seams
  docs/examples/unreal.lng.json     example adapter for an Unreal project (not a profile)
  plugins/lng/
    .claude-plugin/plugin.json      {"name": "lng", "version": ...}
    hooks/hooks.json                SubagentStop "^lng:(worker|test-author)$" → lng gate, "^lng:advisor$" → lng advised;
                                    no hooks on every tool call
    agents/worker.md                lng:worker — implements one unit; isolation: worktree
    agents/test-author.md           lng:test-author — writes tests for one unit, never sees its implementation
    agents/advisor.md               lng:advisor — reads one red or blocked verdict and advises; model: fable, read-only
    skills/graph/SKILL.md           /lng:graph — orchestrator
    skills/setup/SKILL.md           /lng:setup — detect, calibrate, write the adapter
    bin/lng                         on the Bash PATH while the plugin is enabled; runs scripts/lng_cli.py
    scripts/lng/                    CLI: gate, plan, next, started, collect, merge, retry, approve, evidence, final, lesson, status, adapter,
                                    advise, advised, advisor
    packs/<language>/setup.json     language profile, detection: markers, command forms, check presets, lanes, test masks
    packs/<language>/tests.json     language profile, syntax: report format, stub, comment and declaration forms,
                                    load-error patterns, parser capability, mutation binding (and, until ticket 19, static rules)
    tests/                          engine tests on throwaway git repos
```

Facts from the Claude Code plugin docs that shape this layout:
- Plugin agents ignore `hooks`, `mcpServers` and `permissionMode` in their frontmatter. So the gate is registered in `hooks/hooks.json`, with a matcher on the plugin-scoped names (`^lng:worker$`) and a command through `${CLAUDE_PLUGIN_ROOT}`. `isolation: worktree` is supported for plugin agents.
- `${CLAUDE_PLUGIN_ROOT}` and `${CLAUDE_PLUGIN_DATA}` reach hook processes, but not commands run through the Bash tool. The orchestrator therefore calls `lng` from `bin/`, and the CLI finds its state by a fixed path (section 11), not by environment.
- A relative-path plugin in a local marketplace loads in place: edits take effect at the next session start or after `/reload-plugins`.
- Install once on the machine (`claude plugin marketplace add ~/Projects/lng`, then `claude plugin install lng@lng`). Enable it per project through `enabledPlugins` in that project's `.claude/settings.json`. Projects that do not enable it are not affected.

A worker cannot replace the gate or the adapter in its own worktree. `lng plan` copies the adapter into the run directory, read-only, and the gate reads that copy and the code from the installed plugin. A changed adapter takes effect at the next `lng plan`.

## 5. Adapter `.claude/lng.json`

```json
{
  "version": 1,
  "language": "ru",
  "always": ["structure"],
  "parallel": 3,
  "checks": {
    "structure": {"cmd": "python3 tools/check-structure.py", "timeout": 300},
    "host":  {"when": ["desktop/host/**", "Cargo.lock"], "cmd": "cargo test --locked -p adam-host",
              "timeout": 2400, "heavy": true, "env": {"ADAM_SERVER": "https://adam.dev.ai-hr.kz"}},
    "win-build": {"when": ["src/**/*.cs"], "cmd": "dotnet build -c Release", "runner": "remote:ssh:winbox"},
    "playtest": {"when": ["Content/Maps/**"], "runner": "manual", "ask": "Open the level, drive one lap, attach a screenshot"}
  },
  "services": {
    "pg-test": {"up": "docker compose -f adam-gateway/tests/compose.yaml up -d --wait",
                "health": "pg_isready -h 127.0.0.1 -p 55432", "shared": true}
  },
  "bootstrap": {"when": ["package-lock.json"], "cmd": "npm ci"},
  "tests": {
    "patterns": ["**/tests/**", "**/*.test.ts", "**/test_*.py"],
    "run": "pytest -q {files} --junitxml={report}",
    "report": "junit",
    "static": "python",
    "stubs": ["raise NotImplementedError"],
    "mutation": {"tool": "mutmut", "threshold": 0.8},
    "budget": {"test": 2, "run": 120},
    "author_model": "opus"
  },
  "lanes": {
    "hold": [".github/**", "**/migrations/**", "deploy/**"],
    "wide": ["*.lock", "package.json", "tools/**"],
    "wide_files": 25,
    "exclusive": ["Content/**/*.uasset", "Content/**/*.umap"]
  }
}
```

Rules:
- A check runs when any changed file matches its `when`, or when it is listed in `always`.
- Selected checks run in the adapter's order, light ones before `heavy` ones, and stop at the first failure, so a cheap red returns to the worker without waiting for a build.
- A `heavy` check takes a machine-wide lock. The wait is bounded; after that the verdict is `busy` and no attempt is spent.
- `exclusive` files cannot be merged as text. Two units whose scopes can reach the same exclusive files never run in parallel, even without an overlapping mask.
- A check may need a service. A service is started once, shared by all worktrees, and stopped only if lng started it.
- A `pure` check depends on the committed tree only. Its pass is kept per tree for the run, so `lng merge` and `lng final` do not run it again on a tree the gate or an earlier merge already checked. A check that reads anything outside the tree (a service, the machine's state, an ignored file) is not pure.
- `inputs` lists the masks of the files a `pure` check reads. Its pass is then kept per the content of those files, not per whole tree, so a merge that changed only other files (a server change under a client build) reuses it. Without `inputs` the key is the whole tree. A mask too narrow reuses a stale pass: list everything the command reads, the build scripts included.
- A gate that outlives the hook's wait goes on detached (section 8), so a long gate no longer dies with the hook. `defer` still returns a quick verdict first.
- A `defer` check is too long for the stop hook: the harness ends an agent whose hook stays silent for about ten minutes, and the gate dies with it. The hook runs the other checks and gives the verdict `deferred`; the orchestrator runs `lng recheck` in the background, which runs the deferred checks and gives the final verdict. A quick red still returns from the hook at once.
- `covers` names other checks this one includes (a full suite covers the smoke suite). When both are selected, the covered ones are dropped.
- A `final` check runs once per run, in `lng final`, on the whole diff of the run. The gate and `lng merge` do not run it, and drop it before `covers` is applied, so a final full suite that covers the smoke suite still leaves the smoke suite to every unit. It is for checks too long to repeat per unit (a full suite, a cook, long sweeps). A final check runs locally: `lng final` has no remote or manual step. `lng adapter check` warns when files of a final check have no gate check, since units that change them would merge unchecked. A check that is not final cannot `covers` a final one.
- `parallel: N` lets the gate, `lng recheck`, `lng merge` and `lng final` run up to N selected checks at once. Only the adapter's local checks that are not `heavy` and need no service run this way; the others, and the checks a unit brings from the plan, run one at a time after them, as before. The first red kills the checks still running, so a cheap red still returns at once; a killed check has no result. Without the key, checks run one at a time. Only calibration sets the key, after the checks passed while running together; a `parallel` written into the proposal by hand does not survive it.
- `advisor: false` turns the advisor's part of the graph off (section 10.1): no advice is required before the last attempt, and `lng collect` prints what it printed before the advisor existed. The key is absent by default, which means on. It takes no other value: the advisor is always Fable.
- A check that can split its own work (shards, worker processes) does that inside its command, and stays one check with one exit code. lng does not split a check: it cannot prove that the parts together are the whole.
- `bootstrap` prepares a fresh worktree (for example `npm ci`, `uv sync`). Build caches are shared through the adapter's `env`.
- `tests.git: true` runs the tests in a detached worktree instead of a `git archive` export. `lng adapter check` warns when test files call git while the key is off.
- The suite run at the base for the comparison is kept in `runs/<run>/suite-base/`, keyed by the base commit, the test files, the `tests` settings and the bootstrap. Every unit cut from the same base, and every retry, compares against that one run.

## 6. Runners

| Runner | How | Notes |
|---|---|---|
| `local` | subprocess in the worker's worktree, own process group, timeout kills the group | default |
| `remote:ssh:<host>` | the host gets the commit by `git bundle` over ssh, or fetches it from the adapter's `remotes.<host>.fetch` (a git remote the host can reach); it checks it out in a scratch dir, verifies it, then runs the command; a pass needs the host's confirmation of the exact commit and exit 0 | host is a name from `~/.ssh/config`; never a raw address in the adapter |
| `remote:ci:<name>` | pushes the commit to `refs/lng/ci/<run>/<unit>` on the git remote named in the adapter's `ci.<name>`, waits for that pipeline's result through the adapter's `status` command template, reads its log through `log` | a push is outward-facing: `ci.<name>.allow_push` must be `true`, and the first push of a run waits (`pending`) for `lng ci-allow --run R --quote "<their words>"` |
| `manual` | verdict `manual-pending` with the adapter's `ask` text; the person answers with `lng evidence --run R --unit U --check C --pass|--fail --note "..."` and optional `--file`s; the answer is stored for the checked commit only, so a new commit asks again | for playtests, hardware, visual approval |

A remote or manual check never turns a red local result green. All checks of a unit must pass.

## 7. Setup and calibration — `/lng:setup`

1. Detect. Sources, by trust:
   - CI configuration (what the team already relies on);
   - the "checks" section of `AGENTS.md` or `README`;
   - stack markers from the language profiles: `Cargo.toml`, `package.json` scripts, `pyproject.toml`/`uv.lock`. Tools a profile names (test runners, linters, package managers) are data in its `setup.json`, not code.
   - Frameworks and engines have no profile. An Unreal project starts from the example adapter `docs/examples/unreal.lng.json`.
2. Propose an adapter. For each check: `cmd`, `when`, `runner`, `services`, lanes per stack (migrations, CI, release files, binary assets), test patterns, the report parser and the mutation tool.
3. Calibrate. Run every check on a clean HEAD twice:
   - fails on a clean HEAD → excluded, with the reason;
   - differs between the two runs → `flaky`, reported, not used as a gate until fixed;
   - cannot run here (missing toolchain) → `requires` with another runner proposed.
   The measured times then place each check, so the person does not sort checks by hand:
   - longer than `--heavy-secs` (60) → `heavy`;
   - longer than `--final-secs` (300), while every tracked file it watches is also watched by a faster check that stays at the gate → `final`. A check that would leave a file with no gate check stays;
   - the stop hook dies after about ten minutes of silence, so while the gate checks together take longer than `--hook-secs` (300), the longest of them gets `defer`. The sum is the worst case, a unit that touches everything: checks with separate masks are still added up. A flag the proposal already carries stays: calibration only adds;
   - the second run of the checks that are local, not heavy and need no service is made with all of them at once, in a second worktree that no check has touched yet, so that no check passes on what another left behind. All pass → `parallel` is set to their number, at most the number of processors. One fails → it runs alone once more: a pass means the checks disturb or need each other and `parallel` stays off; a second failure is `flaky`. A local check kept without calibration (`--keep`) was not proven beside the others, so `parallel` stays off.
4. Show the result once: each check with its time and its place (gate, deferred, final, parallel), and what was excluded. After the person's yes, write `.claude/lng.json` and suggest a commit.

The person is asked before calibration only about commands that start services or reach the network. A slow check is not a question: calibration measures it and places it.

Drift: on every run, `lng plan` warns when a `when` mask matches no file in the repo. That means the adapter is stale (for example after a stack migration), and setup should run again.

## 8. Gate

Registered as `SubagentStop` for `lng:worker` and `lng:test-author`. Steps:

1. Find the contract through the line `LNG-UNIT: <path>` in the worker's first message. No line, or a different agent type → skip, and record the skip in `gate.log`.
2. The worker still has background tasks of its own → skip (interim stop). The payload lists the whole session's tasks: the orchestrator's shells and monitors, and every subagent. Subagents never count; a shell or monitor counts only when the stopping agent's transcript names its id (the tool result that started it does). An unreadable transcript counts every running one.
3. The worker's last word starts with `BLOCKED` → verdict `blocked`, let it stop. The last word is the stop event's `last_assistant_message` when it is non-empty and, stripped, equals none of the words the transcript holds (assistant text blocks and `SubagentHandback` messages alike); otherwise it is the later of the transcript's last non-empty assistant text block and last non-empty `message` of a `SubagentHandback` tool call (the desktop app delivers the final report that way). The payload can win because the transcript file may be behind the stop when the hook runs. The answer comes through the advisor (section 10.1).
4. Structure checks, no model:
   - the work is in the worker's own worktree, not the integration checkout;
   - HEAD contains the contract's base;
   - the tree is clean;
   - there are commits after the base;
   - every changed path matches `scope` (`--no-renames`, so a move from outside the scope counts).
5. Lane from changed paths.
   Then the practice step (section 13.5): new anti-pattern findings against the base and the measures marked `gate`.
6. Test integrity for the unit's mode (section 9).
7. Checks selected by the adapter, through their runners.
8. Red → `{"decision":"block","reason":...}` in the fixed `UNIT / VERDICT / REASON / EVIDENCE / SCOPE` form. A background worker that already handed back does not continue on the block alone (live probe, 2026-11-25: the text lands in its transcript after the handback): `collect` prints the same text and the orchestrator sends it with `SendMessage`. The second red is the exception: the hook does not block, and the return waits for the advisor's entry (section 10.1). Third red → `exhausted`: the plan is wrong, not the code.
9. Write the verdict with the SHA of the checked commit. Only that commit is ever merged.

How the gate runs inside the hook:
- The gate runs in a child process in a session of its own. The hook waits for it at most `LNG_HOOK_WAIT` seconds (420): the harness ends an agent whose stop hook is silent for about ten minutes, and a gate inside the hook would die with it. A longer gate goes on detached, writes its verdict, and the hook returns without a decision. `lng collect` then says the gate is still checking, and `lng wait --run R --unit U`, run in the orchestrator's background, ends when the verdict is written and prints what `collect` prints. A quick red within the wait still blocks as before.
- One gate per unit at a time: a lock `units/<id>.gate.lock` is held while a gate (hook, replay or `lng recheck`) checks the unit. A stop that finds it held for two seconds is skipped, so a worker that stops again while its gate runs never starts a second gate; `lng recheck` refuses and names `lng wait`.
- A gate that raises (any exception, a failing git call) writes the verdict `error` with the traceback as evidence. It spends no attempt: the adapter, the environment or lng failed, not the worker. `lng recheck` replays the stop after the repair. A bootstrap step reads the tracked files without git in the scratch tree. When the lock file shows a gate began but no gate runs and no verdict exists (the process was killed), `lng collect` says the gate stopped without a verdict and names `lng recheck`.
- Commits after the base that are older than the unit's first dispatch mean the worktree began at another commit (the main clone's HEAD) and carries its history. Their own reason names them and `git reset --hard <base>`, before the scope check would list the foreign files.
- The run-state audit judges each command of a shell line by itself (split at unquoted `;`, `&&`, `||`, `&` and newlines; a pipeline stays one command; redirections to `/dev/null` or a descriptor are not writes), so reading the own contract beside a `git merge ... 2>&1` is not red. When a command that names run state sets a variable or changes the directory, or the line holds a heredoc, a subshell, a substitution, a loop, a condition, `find`, `xargs` or `eval`, the whole line is judged. A plain read of another unit's state (`cat`, `head`, `tail`, `jq`, `grep`, `ls` and the like, outside such constructs) reported in one red is not reported again for the same call: the transcript keeps the call for good, and the worker cannot undo it. Every other hit, and an `lng` command in command position, is reported every time; the next attempt starts clean. A script or heredoc that names the own contract counts as a write, because the gate cannot tell what it does. Since such a red can never clear for the same agent, its return text says to stop, not to undo, and `lng collect` tells the orchestrator to stop the worker, run `lng retry` and start a fresh agent. The agent files say to read the contract with the Read tool only and to write the trace file with the Write tool.
- The first return already names the way out of two dead ends. A `deleted-test` red adds that a renamed test counts as deleted: keep the name, change the body, add the new case as a new test. A red for new tests that pass at the base adds that a criterion guarding against a regression passes there by design and belongs inside a test that first asserts the new behaviour.
- A red whose evidence says `not a git repository`, while the adapter lacks `tests.git`, adds that the suite may need the repository and `tests.git: true`.

## 9. Test integrity

### 9.1 Modes

The splitter sets `tests` for every unit explicitly. There is no default: not every session works test-first, and `lng plan` rejects a unit without a mode.

| Mode | Checks |
|---|---|
| `none` | old tests still pass; the number of tests does not drop. For refactors, docs, and sessions that do not work through tests. |
| `required` | red first, static rules, old tests pass, count does not drop. |
| `mutation` | everything in `required`, plus mutations on changed lines with the adapter's threshold. |

### 9.2 Test-first split is optional

The splitter may cut a unit into a tests unit `T` and an implementation unit `I`, with the edge `T → I` carrying the test files. This is a choice, not a rule. Without the split, one unit writes both, and the checks below run in their single-unit form.

With the split:
- `T` runs as `lng:test-author`. Its `scope` is the test files plus signature-only stubs of the public interface that the contract lists in `interface` (file and signatures).
- A stub has a declaration and a body that only raises "not implemented" in the stack's form (`todo!()`, `raise NotImplementedError`, `throw new NotImplementedException()`). The pack lists these forms, and the adapter may add more in `tests.stubs`. The gate of `T` rejects a stub body that does anything else.
- `I` runs as `lng:worker`. Its `scope` is the stub files and the implementation, not the tests, so it cannot weaken them. The structure check already enforces this.
- `T` never merges into the integration branch on its own: its tests fail by design and would turn every other unit red. `lng merge` on a green (or approved) `T` records a hand-off at `T`'s checked head. `I` starts from a base that contains that head (a merge commit of the integration tip and `T`, kept under `refs/lng/<run>/`), and `T`'s commits reach the integration branch with `I`'s merge.
- Adapter checks marked `suite: true` run the whole test suite. The gate of `T` skips them; red first checks `T`'s tests instead.

### 9.3 Red first

A test that passes without the implementation proves nothing.
- With the split: the gate of `T` runs the new tests on `T`'s base, where the implementation does not exist yet. Each new test must fail.
- Without the split: the gate builds a throwaway worktree at the base, copies in only the head's test files, and runs them. Each new test must fail there and pass on the head.
- Failing for the right reason: on the stubs of a tests unit (9.2), the pack's report parser must classify the result as a test failure (pytest `failed`, JUnit `<failure>`), including a failure raised by a stub; a collection, import or compile error does not count, since the stubs make the tests load. Without the split, a test of a new name cannot load at the base, so there a load or import error counts as red first too; only a test that passes or is skipped at the base is red. The first live run showed why: the stricter rule pushed the worker to import the new name lazily with a fallback, which is a worse test.
- Pass to pass: tests that existed at the base keep passing, and the number of collected tests does not drop.

### 9.4 Static rules

Each language profile lists cheap, deterministic rules for test files:
- a test with no assertion, or `assert True`;
- new `skip`, `xfail` or `.only`;
- a blanket catch of all exceptions;
- a mock of the module under test;
- deleted tests;
- mass-updated snapshots.

A hit is red, with the rule and line as evidence. The line rules (skip and `.only`, a blanket catch, trivial assertions in Node and Rust, the framework in product code, product code importing tests, hooks on test outcomes) live in the practice catalog as entries with an `integrity` field (13.2, 13.11). Test integrity reads them from the run's catalog copy, with the base layer for an id the copy lacks; an id in `practice.off` is off here too. It keeps its own file selection: the added lines of test files (`integrity.files: tests`, modes `required` and `mutation`), of other changed files (`code`), or of harness files and test files (`harness`), comments stripped, the regex of the `tests.static` profile, reported under `integrity.name`. Assertions, mocks of the module under test, deleted tests and snapshots stay in the profile: they are not line rules.

### 9.5 Mutations on changed lines

In mode `mutation`, the gate of the implementation mutates only changed lines with the pack's tool:
- `cargo-mutants --in-diff`;
- Stryker with line ranges;
- mutmut on changed files, filtered to changed lines;
- for languages without a tool, a small built-in mutator over the diff (comparisons, constants, returns, removed calls).

Below the threshold → red. Survivors mean weak tests, not a bad implementation:
- Without the split, they go back to the same unit, with the full evidence: "`>` to `>=` at `foo.py:42` survived".
- With the split, they go back to `T` through a correction edge. The test author must stay blind, so its evidence names only the public symbol from `interface` that encloses the mutant and the kind of mutation ("`parse_amount`: a boundary comparison changed and no test noticed"). It shows no source lines or paths of the implementation. A survivor outside every listed symbol goes to the orchestrator instead: the interface in the plan is incomplete.
- While `T` reworks, `I` waits with status `waiting-tests`. When `T` is green again (and approved, if 9.7 applies), the orchestrator tells `I` to merge the new tip and finish, and the gate of `I` runs again.

A mutant that does not change behaviour is marked in `equivalent` with a reason. These marks appear in the merge report and in the tests review.

### 9.6 Mechanism A: independent test author

The tests are written by a different agent from the implementation, in a different context, from the spec and the `done` criteria, without seeing the implementation.
- Different agent: `lng:test-author` in unit `T`, `lng:worker` in unit `I`. They never share a context.
- Blind by order: with the split, `T` runs before `I`, so the implementation is not in `T`'s base.
- Blind by paths, for tests on existing code: the unit may list `blind` masks. There is no hook on every read. When `T` stops, its gate reads `T`'s transcript and finds `Read`, `Grep` and `Glob` calls on blind paths, and `Bash` commands that name them. Any hit is red: "the test author read the implementation". This is an audit after the fact, and `Bash` coverage is best effort.
- Different model: the adapter's `tests.author_model` may differ from the implementer's model, to reduce correlated mistakes.
- Traceability: `T` writes a trace file that maps every `done` criterion to test ids. The gate checks that every criterion has at least one test, that every listed test exists, and that each one fails on the base.

### 9.7 Mechanism B: the person approves tests in lanes 2 and 3

For risky work, the person reads the tests, not the code. Tests are shorter, and they are the spec.
- Planned lane: at plan time, lng computes the lane of the implementation from its `scope` masks against the adapter's lanes. `risk: risky` counts as at least lane 2.
- With the split: when `T` is green and the planned lane is 2 or 3, its verdict is `tests-review`. The orchestrator records a question for the person with:
  - the test diff;
  - the trace from `done` to tests;
  - the evidence that the tests fail on the base.
- The person approves in chat. Only after their explicit yes does the orchestrator run `lng approve --run R --unit T --quote "<their words>"`. lng records the quote, the time and the blob hash of every test file. Only then is `T` handed off and `I` starts. The program cannot tell who typed the command. The approval rests on the person's words in the conversation, and the quote keeps them next to the hashes.
- Frozen tests: the gate of `I` checks that the test blobs equal the approved hashes. A later change to the tests, for example `T` adding tests for surviving mutants, needs approval again. That review shows only the new diff.
- Without the split: a unit in lane 2 or 3 gets `tests-review` before merge, with the test diff shown separately from the code.
- A unit in planned lane 2 or 3 with `tests: none` has no tests to approve. It gets `hold` before merge instead, and the person reviews the whole diff.
- The actual lane of `I` can exceed the planned one. Then the usual lane 3 `hold` still applies at merge.
- A `hold` merges only with `lng merge --approved --quote "<the person's words>"`. The words, the head and the held files go into `units/<id>.approval.json` with kind `hold`, beside the tests approvals. The `collect` line for a hold names the files that matched the hold lanes first.

### 9.8 What this does not guarantee

Red first and mutations prove that tests are sensitive to the implementation, not that they check the right behaviour. If the test author misreads the spec, the tests and the implementation can be wrong together. Only mechanisms A and B address that, and B only for lanes 2 and 3.

Known gaps, found by a red team and left open on purpose:
- Trust boundary. Workers run as the same user as lng. The gate audits each worker's transcript and is red when it touches the run directory (other than reading its own contract) or runs an orchestrator command (`lng merge`, `approve`, `equivalent`, `evidence` and so on). A script that writes there without naming the path still gets through. lng stops mistakes and lazy gaming, not a worker that sets out to forge a verdict.
- Old tests whose expected values change. In lane 1, a worker can rewrite an old assertion to match broken code: no person reads that diff. Lanes 2–3 show it in `tests-review`, and mode `mutation` often catches it.
- Static rules are pattern lists. Framework patching through computed names (`getattr(__import__("unit" + "test"), ...)`) passes them.
- A test that checks the source text, or a hash of it, instead of behaviour passes red first and kills mutants. Only mechanisms A and B catch it.
- Python stubs that bind a real callable (`parse = float`, re-exports, decorators) pass the stub check. The tests unit still has to fail on its stubs, so this gains little.
- An implementation unit's scope is not checked against test patterns. The planner keeps test files out of `I`'s scope; frozen tests cover only test files that exist at `I`'s base.
- Moving a test file in mode `none` is red ("tests that existed at the base are gone"), because ids carry the module path and renames are not followed.
- The suite at the base runs at every gate that runs tests. For a slow suite, `tests.compare_suite: false` turns that off, and with it the check for tests that vanish from unchanged files.
- The hook timeout is 3600 s. A gate that waits for the heavy lock and runs long checks, red first and mutations can pass it; then there is no verdict, `collect` says `no-verdict` and nothing merges.
- Test runs use a tree without `.git`. A suite that needs git sets `tests.git: true`, and a test can then tell the red-first graft from the head.
- The blind-path audit reads git's global options, but not aliases: `git -c alias.x=show x HEAD:<blind path>` is not seen as a read.

### 9.9 Time budget for new tests

Workers write many tests, and the gate runs them at every stop, so a slow new test taxes every later unit. `tests.budget` bounds them:
- `test`: seconds one new test may take. It needs per-test times, which only the `junit` report carries; with another report the verdict records the budget as `skipped` with the reason, never as passed.
- `run`: seconds the run of the unit's test files may take, measured around the command, so it includes the runner's start. It works with every report, `exit` included. When the same files were over the limit at the base already, that time is not the unit's: the run counts only when it adds more than the limit on top.

Each value is a positive number of seconds; either key may be absent.

Rules:
- Only tests new against the base are judged, and only in a run where they pass, in every tests mode (`none` included: a unit may add tests without being asked). The red-first run times stubs and is not judged.
- Timing is noisy on a loaded machine and a red costs one of three attempts. An overrun is measured once more in a fresh run, and the verdict is red only when both runs are over the budget.
- With the split, the tests of `T` fail on stubs, so `T`'s gate does not judge them. The gate of `I` does, on `T`'s tests at `I`'s head. `I` cannot edit tests: an overrun goes back to `T` the way surviving mutants do, as test ids and seconds only, and `I` gets `waiting-tests`. A slow implementation looks the same as a slow test, so a tests unit gets one return, whichever implementation sent it: when `T` has been through its gate again and its tests are still over, `I` ends in `hold` and the person decides. For `run`, `T`'s files are run alone, and against a run of the same files at `T`'s base. A tests unit that is already merged is not judged again: its tests are not new for a later unit.
- The verdict's `tests.budget` holds, per key, the limit and `pass`, `over`, `skipped` (with the reason) or `none` when no new passing test was there to judge.
- The contract carries the budget, and both agent prompts say how to stay inside it: no sleeps or real waiting, no network, small fixtures built in memory, no state shared between tests, so the tests can run in any order and at the same time.
- A scenario that cannot be fast is not a unit test: it belongs in a check marked `final`.

## 10. Graph

- `lng plan <file>` validates the graph:
  - unique ids;
  - every edge has `carries`;
  - no cycles;
  - no two parallel units with overlapping scopes or shared exclusive files;
  - every unit has `scope` and `done`;
  - every unit has an explicit tests mode, and units with the split list their `interface`;
  - `model`, when a unit sets it, is `opus` or `sonnet`;
  - adapter drift.
- `lng next` releases units whose blockers are merged, with the base set to the integration tip. It names the agent's model: the unit's own `model` when set; otherwise `tests.author_model` (default `opus`) for a tests unit, `opus` for a risky unit and `sonnet` for the rest. Effort is high for a tests unit, a risky unit and any unit on Opus. `model` changes neither the planned lane nor `risk`: a hard unit that no person needs to review gets `model: "opus"` and stays `regular`. `lng next --peek` lists the ready units and changes nothing; `lng status` names the contract of every working unit.
- `lng plan` lists every pair of parallel units with overlapping scopes in one pass. A unit that is already merged runs in parallel with nothing. `"advisor": false` in the plan turns the advisor off for that run (the session may not list `lng:advisor`).
- `lng merge` and `lng final` run their checks in the run's own detached worktree `runs/<run>/check`, never in the integration worktree, so edits there survive. A red merge is undone with `git reset --keep`. `lng final` removes the check worktree when it is green.
- A heavy check that waits for the machine-wide lock prints one line naming the holder (check, worktree, unit).
- Return paths:
  - correction: the gate returns the worker itself, up to three times. After a merge, `lng merge` re-runs the checks on the integration branch and undoes its own merge if they are red. `lng retry` prepares the return message for that one unit. A bootstrap that fails in `lng merge`, or a service that does not start there, is the environment and not the unit's red: the merge is undone, the unit keeps its status and its attempts, and `lng merge` exits with its own code (6) and is run again after the repair;
  - learning: `lng lesson` appends a constraint derived from the verdicts to `docs/agents/lng-lessons.md` in the project, and commits it. The splitter reads it, not the workers.
- `lng final` runs the selected checks on the whole diff of the run, the `final` ones included. The person's one step at the end is approving the merge.
- A red `lng final` names the failed check and prints its evidence. Merged units are not reopened: the fix is a new unit in the plan, with an edge from each merged implementation unit whose files it edits (`lng plan`, `lng next`), and `lng final` runs again. The fix takes no edge from a tests unit: that edge would freeze the tests the fix may have to change. A bootstrap that fails in `lng final`, or a service that does not start there, is the environment and needs no unit. Passes of `pure` checks are kept, so the second run repeats only what the fix touched.

### 10.1 Advisor

`lng next` puts workers on Opus or Sonnet. A stronger model, Fable, advises them. Advice changes no verdict: the gate decides as before, and a green is green whatever the advice said. The advisor is always Fable; the adapter can only turn its part off (`"advisor": false`).

The advisor takes part in three places.

**1. Inside the worker's own turn.** Claude Code has an `advisor` tool. It is off until the person sets `"advisorModel": "fable"` in the settings, types `/advisor fable`, or starts `claude --advisor fable`; subagents inherit it. It takes no arguments and forwards the caller's own transcript, so a test author shows the advisor nothing it has not already seen.
- Both agent prompts say: when you have a tool named `advisor`, call it when two readings of the contract differ, after a red return before you change the approach, and before you stop with `BLOCKED`; at most three calls per unit, because each call sends the whole transcript. Without the tool, work as before.
- `lng advisor status --root <root>` prints two lines. The first: the advisor model the settings name, or how to turn it on. The second: the `agents/advisor.md` of the plugin the CLI runs from, or that it lacks one, and what to do when the session does not list `lng:advisor`. It reads `CLAUDE_CODE_DISABLE_ADVISOR_TOOL`, then `.claude/settings.local.json` and `.claude/settings.json` in the project, then `settings.json` in the user's Claude directory. It cannot see a session's `/advisor`, so the line says so, and it never blocks. `/lng:setup` and step 0 of `/lng:graph` run it.
- This part is a rule in a prompt. Nothing checks that a worker called the tool.

**2. A question the worker cannot resolve.** The worker stops with `BLOCKED`, the verdict is `blocked`, and no attempt is spent (section 8). `lng collect` prints the question and the `lng advise` command instead of asking the orchestrator to answer. With the advisor's entry, `lng collect` prints the answer between two lines for `SendMessage`, then `lng started`. When the advice starts with `ASK THE PERSON`, `lng collect` says that the question goes to the person and prints the advisor's wording of it.

**3. Before the last attempt.** A unit has three attempts. The red of the second one needs the advisor's entry before the return reaches the worker. This part is enforced by the program:
- The stop hook does not answer that red with `decision: block`, so the return text reaches the worker on no path before the entry exists. This also holds for a stop that repeats the same head within seconds. The reason stays in `gate.log`, for the person.
- `lng collect` and `lng recheck` print the `lng advise` command instead of the return text. With the entry, `lng collect` prints the return text, then `ADVICE` and the advisor's text when the entry is `given`, or one line that says no advice came and why.
- That red leaves a debt in `units/<id>.advice-owed.json`: the attempt, `at` and head of the latest red of the second attempt. The debt is owed while no entry answers it. While it is owed, a red that would be the last attempt stays the second and takes over the debt, and needs an entry in turn (someone relayed the return by hand, or the worker stopped `blocked`, `busy` or `deferred` in between: no other verdict clears the debt). A green is green. Only a changed contract (`lng retry` after `lng plan`) removes the debt, together with the attempt count.
- `lng retry` refuses while the unit's verdict is a red that waits for the advisor, and prints the same line as `lng collect`. `lng recheck`, `lng evidence`, `lng ci-allow` and `lng review` print the `lng advise` step instead of the red's reason.

Mechanics of parts 2 and 3:
- `lng advise --run R --unit U` works on the unit's current verdict when it is `red` or `blocked`, on any attempt; only the second red requires it. Each call writes a request file of its own, `units/<id>.advice-request-<token>.json`, and prints the start parameters the way `lng next` does: `subagent_type: "lng:advisor"`, `model: "fable"`, a description, and a prompt whose first line is `LNG-ADVISE: <request path>`. The request names the verdict it is for (attempt, `at`, head, kind), the contract, the verdict file, the rules the advised agent works under (`rules`: the absolute path of `agents/worker.md`, or `agents/test-author.md` for a tests unit, in the plugin the CLI runs from; the prompt names it too), the worker's worktree and the logs of the failed checks.
- `lng:advisor` (`agents/advisor.md`, `model: fable`) only reads: the request, the contract, the verdict, the rules, the logs, and `git diff <base>..<head>` in the worker's worktree. Its last word (section 8, step 3) is the advice, whichever way the session delivers the final report: what is wrong and what to do next inside the unit's scope, in at most 40 lines; or one line `ASK THE PERSON: <question>` when only a person can decide.
- While a request for exactly the current verdict exists and no entry answers it, `lng collect` (red and `blocked`), and `lng retry` when it refuses, say that an advisor was already started for this verdict: wait for its task notification; if it has finished and the line is still printed, the hook left no entry, and the orchestrator runs `lng advise --skip` with what the `advice-` lines of `gate.log` say; if no advisor was ever started for it (for example after a context compaction), it runs `lng advise` again. `lng recheck` writes a new verdict, so an advisor in flight for the old one becomes stale, and `lng collect` asks for `lng advise` again.
- A second `SubagentStop` hook, on `^lng:advisor$`, runs `lng advised`. It finds the request through the `LNG-ADVISE` line (an advisor started for an older verdict reads its own request), checks that the unit's verdict is still the one the request names, and appends an entry to `units/<id>.advice.json`: `for` (attempt, `at`, head, verdict), `status`, `model`, `text`, `at`, `agent_id`. It is not the gate: it writes no verdict, spends no attempt, and always lets the advisor stop. An advisor that stops for a verdict that has changed meanwhile leaves no entry. When the hook fails after it found a current request and before it wrote an entry, the entry is `rejected` with the error as the reason; it never writes a second entry, and it exits 0 even when it cannot write `gate.log` or the entries file is corrupt (that file is then left as it is).
- `status` is one of:
  - `given`: the text is the advisor's last word, cut at 6000 characters;
  - `rejected`: the advisor's transcript names a model that is not Fable; the advisor of a tests unit read a blind path (the reason then says only how many); its last word is empty; the transcript of a tests unit's advisor cannot be audited; or the hook failed. The text is not stored and never relayed;
  - `skipped`: `lng advise --run R --unit U --skip "<reason>"`, for an advisor that cannot run here (the platform, the credits). The reason is required and is kept.
- The model is read from the advisor's transcript, where every answer carries the model id. A transcript without a readable id gives `model: "unknown"`, and the entry is still `given`: the final report shows it.
- An entry answers one verdict: it matches by attempt, `at` and head. A later verdict needs its own entry, so advice for an older head is never relayed. The latest matching entry counts, and every status releases the return: an advisor that is unavailable, fails or is rejected never leaves a unit stuck. Entries are kept for the whole run, across `lng retry`.
- Tests units: the advisor must not carry the implementation to the test author. Its request holds only that unit's contract, verdict and rules, its prompt lists the blind paths, and `lng advised` runs the blind-path audit of section 9.6 on the advisor's transcript. A hit makes the entry `rejected`.
- `lng final` lists every entry in `final.json` under `advice` (with `"advisor": false` and no entries the key is absent) and prints one line per entry: unit, attempt, verdict, status, model, and the reason of a `skipped` or `rejected` one.
- With `"advisor": false` nothing above applies: the hook blocks on every red, and `lng collect` prints the return text and the old `blocked` line. `lng advise` then says the advisor is off.

## 11. State

`~/.cache/lng/runs/<run>/`:
- `plan.json`, `state.json`;
- `units/<id>.json` (contract, read-only), `<id>.verdict.json`, `<id>.attempts`;
- `<id>.approval.json` (tests approval);
- `<id>.advice-request-<token>.json` (one per `lng advise`), `<id>.advice.json` (the advisor's entries), `<id>.advice-owed.json` (the debt of the second red), section 10.1;
- `<id>.gate.lock` (held while a gate checks the unit), `<id>.run-state-seen.json` (run-state reads already returned);
- `suite-base/`, the suite runs at a base kept for the comparison;
- `check/`, the detached worktree where merge and final run their checks;
- logs, `final.json`.

Machine-wide: `~/.cache/lng/heavy.lock`, `~/.cache/lng/gate.log`. Nothing is written into the project except the adapter, the lessons file and commits.

State is not kept in `${CLAUDE_PLUGIN_DATA}`. That variable does not reach Bash-tool commands, and the directory is deleted when the plugin is uninstalled.

## 12. Migration from `adam-ai-client` `tools/loop`

The prototype on branch `spec/agent-loops-graphs` (`tools/loop/loop.py`, 20 tests) becomes the core of `scripts/lng.py`. Its `checks.json` becomes the client's `.claude/lng.json`. The branch then holds only the adapter, not a copy of the engine.

## 13. Practice: anti-pattern catalog and measures

The gate already answers "does it work, and are the tests honest". Practice answers "is it written well". It applies one set of rules to every project, and it is not tied to any library or framework. The model takes part in one place only: it drafts a new catalog entry from a repeated finding, and the entry still has to pass `verify` and the person's approval (13.10). Everything else is a program.

The design follows the dictionary, retrieval, mechanical verification and checklist stages of Google's ECO (Lin et al., OSDI '26), as gov-platform's ADR 0026 did. It does not adopt ECO's profiling filter or its LLM edit stage. Compared with ADR 0026 it adds three things: entries reach the worker before it writes code, findings are compared with the unit's base instead of failing on legacy code, and repeated findings are counted so that they become entries.

### 13.1 Layers after this change

| Layer | Contents | Stack knowledge |
|---|---|---|
| Core | graph, gate, merge, runners, test integrity, practice engine | none |
| Language profiles (former packs) | test file masks, report format, comment and suppression forms, stub forms, load-error patterns, declaration patterns, detection presets for setup | syntax only, never a framework or library |
| Practice | the base catalog `lng.*`, built-in measures | none: an entry names the languages it applies to |
| Adapter | the project's check commands, lanes, measures, project entries `project.*` | the project's facts |

The Unreal pack leaves the plugin and becomes an example adapter in `docs/examples/`. The Node, Python and Rust packs stay as profiles. Their framework-specific static rules move into catalog entries (13.11).

### 13.2 Entry format

One markdown file per entry. The frontmatter is one JSON object between `---` lines, so the standard library parses it and lng gains no YAML dependency. The body has the sections `Problem`, `Before`, `After` and `Checklist`. `Before` and `After` are fenced examples whose info string names a file, for example ```` ```py file=src/x.py ````, so that `verify` can place them.

Fields:
- `id`: lowercase kebab, scoped: `lng.` for the base catalog, `project.` for project entries;
- `title`;
- `languages`: profile names, or `["any"]`;
- `paths` and optional `exclude`: globs;
- `severity`: `error` (a new finding is red), `warn` (counted, held by the ratchet in 13.8), or `review` (checklist only);
- `engine`: exactly one, from 13.3;
- `rule`: the engine's options, with a fixed shape per engine;
- `origin`: where the class was seen (a review note, issue, commit, run id). Required;
- `occurrences`: the observed count. A class is two occurrences; a single occurrence needs `justification`;
- `integrity` (optional, pattern entries only): `{files: "tests"|"code"|"harness", name}`. The entry is also a static rule of test integrity (9.4), reported there under `name`. The whole-tree step (13.5) leaves an entry of `code` or `harness` to test integrity always, because only the adapter's `tests.patterns` tell those files from tests, and an entry of `tests` when the adapter names `tests.static`. Severity governs only the whole-tree step: in test integrity a hit is red.

Discovery reads every `*.md` in a layer directory except `README.md` and directories that start with `_`. A file without valid frontmatter is an error, never silently skipped.

### 13.3 Engines

| Engine | `rule` | What it does |
|---|---|---|
| `pattern` | `{regex, flags?}` | A line regex over the files that match `paths` minus `exclude`, run in-process. `regex` may be an object of profile name to regex (each name in `languages`): a file gets the regexes of the profiles whose sources match it, and a file of no listed profile gets none. This keeps one id for a class whose forms differ per language. |
| `structural` | `{language, rule}` (an ast-grep rule as JSON) | Runs `ast-grep` with JSON output. One rule format covers more than twenty languages through tree-sitter. Optional tool: without it, the entry is `skipped` with the reason, never `pass`. `practice.require: ["structural"]` in the adapter makes a missing tool red. |
| `command` | `{cmd, parse}` | Any project tool (a linter, a script). `parse` is a regex with the groups `file`, `line` and `msg`. This is how a project linter feeds the same baseline and suppression logic. |
| `review` | none | No mechanical check. The checklist reaches the worker and the final report. |

The engines scan files tracked by git at the checked commit. They skip binary files, files over 1 MiB and symlinks, and report the skipped count.

### 13.4 Verify

`lng practice verify` checks every `pattern`, `structural` and `command` entry: its `Before` example must produce at least one finding, and its `After` example must produce none. It runs in a scratch directory, with each example at the file name its fence gives. The plugin's tests run it over the base catalog. `lng adapter check` and `lng plan` refuse a project layer with a failing entry. The gate never runs an entry that has not been verified; results are cached by the entry's content hash.

### 13.5 The gate step

The step runs after the structure checks and the lane, before test integrity and the adapter's checks, on every stop of `lng:worker` and `lng:test-author` and on `lng recheck`:
1. Scan the whole tree at the worker's head, not only the diff: a diff can change behaviour in code it does not touch (ADR 0026's reason).
2. Scan the whole tree at the unit's base. Base results are cached per base commit and catalog digest, so this runs once per base.
3. Compare by finding key: entry id, path (mapped through git rename detection from base to head), the matched line with whitespace normalized, and the occurrence index of that text in the file. A line number is not part of the key, so moved code is not new.
4. A key at the head that is not at the base, with severity `error` → red. The reason names the entry, the location and the matched line; the evidence is the entry's `Problem` and `After`.
5. Findings already at the base are not the worker's. The final report lists them as a count per entry.

This replaces the choice between "added lines only" (misses regressions outside the diff) and "the whole codebase" (red on every legacy repository).

### 13.6 Suppressions

A finding is suppressed only by `lng-allow: <id> <reason>` on the same line or the line before. The id must be a known entry, and the reason must not be empty. A suppression that breaks this is itself a finding of `lng.suppression-without-reason`.

The same base entry also catches foreign suppressions without a reason text, in every profile's comment forms: `noqa`, `type: ignore`, `eslint-disable`, `@ts-ignore`, `@ts-expect-error`, `#[allow(...)]`, `NOLINT`, `//nolint`, `@SuppressWarnings`, `#pragma warning disable`. The reason is text after the suppression on the same line (ESLint's `-- reason`, Rust's `reason = "..."`); a suppression with nothing after it is a finding. Like any finding, only new ones are red. The number of suppressions is also a built-in measure (13.8): a unit that adds a reasoned `lng-allow` is not red but `hold`, so the person decides on every new suppression.

Malformed `lng-allow` markers are found by lng itself, not by the entry's regex. When the entry is scanned, they count only in the files the entry applies to, so its `exclude` keeps documentation (`**/*.md`) and the catalog out; when `practice.off` turns it off, they do not count; without the entry (or when it is not verified) they count in every file.

### 13.7 Layers and no weakening

The base catalog lives in the plugin under `practice/`. The project layer lives in `.claude/lng/practice/` and only adds entries: its ids must start with `project.`. A base entry that does not fit a project is turned off in the adapter, `practice.off: [{"id", "reason"}]`, and the reason is required. `.claude/lng.json` and `.claude/lng/practice/**` are in lane `hold` by default, so turning a rule off, or adding one, always passes through the person. `lng plan` copies both layers into the run directory with the adapter. A worker cannot change the rules it is checked by.

### 13.8 Measures with a ratchet

`measures` in the adapter: `{name: {cmd, parse, better: "lower"|"higher", tolerance, when: "gate"|"final", timeout?, runner?}}`. `parse` is a regex with a `value` group; the first match is the value. `tolerance` is a number (default 0) or a percent of the base value, such as `"5%"`. A measure runs at the base in a scratch tree, where its value is cached, and at the head in the tree being checked (the worker's worktree, or the integration worktree in `lng final`). A head value worse than the base by more than `tolerance` is red. A command that fails, times out or prints no value is `skipped`, never a pass, and red when `practice.require` lists `measures`. Built-in measures need no tool and are always on in the gate with tolerance 0: findings per `warn` entry, and the number of suppressions (valid `lng-allow` plus findings of `lng.suppression-without-reason`). Both come from the practice step's scan. Setup proposes external measures when the tool is installed: `lizard` for complexity (many languages) and `jscpd` for duplication. Calibration runs them twice, like the checks. Heavy measures use `when: "final"` and run only in `lng final`.

### 13.9 Index and retrieval

The markdown files are the only source of truth. A derived SQLite index is built with the standard library's `sqlite3` (checked here: SQLite 3.53.4, FTS5, bm25, Cyrillic with `unicode61 remove_diacritics 2`). It lives at `~/.cache/lng/practice/<digest>.sqlite`, where the digest covers the paths and content hashes of both layers, and it is rebuilt when the digest changes. Without FTS5 the commands scan the files in memory and print a one-line notice.

Commands:
- `lng practice for <paths>`: the entries whose `paths`, `exclude` and `languages` match. Deterministic: sorted by severity, then id.
- `lng practice search <query>`: FTS5 with bm25.
- `lng practice show <id>`.
- `lng practice verify`.

`lng next` puts `lng practice for <unit scope>` into the contract: the ids, titles and `After` examples, up to a cap (the rest by id). The worker therefore sees the rules before it writes code. `lng final` adds the `review` checklists for the changed files to the report for the person.

### 13.10 Learning from repeated findings

Every red reason and every gate finding goes into a ledger, `~/.cache/lng/ledger.sqlite`, keyed by project. Its signature is the reason with paths, numbers, hashes and quoted identifiers removed. Counting is a program:
- `lng practice propose` lists signatures seen in at least two units that no entry covers, with their examples.
- The orchestrator drafts a `project.` entry from one (the model writes the draft). `lng practice verify` must pass on it. The entry goes in as a unit in lane `hold`, so the person approves it.
- `origin` is the run and the units, and `occurrences` is the ledger count.
- Moving a project entry into the base catalog is a manual change in the plugin repository.

### 13.11 Base catalog

Each entry is checked by `verify` and by a planted-violation test.

| Id | Engine | Severity |
|---|---|---|
| `lng.suppression-without-reason` | pattern | error |
| `lng.skipped-test` | pattern, per profile forms | error |
| `lng.focused-test` (`.only`, `fit`, `fdescribe`) | pattern | error |
| `lng.stub-left` (`NotImplementedError`, `todo!()`, `unimplemented!()`, "not implemented" throws) outside test stubs | pattern | error |
| `lng.todo-without-ticket` (`TODO`, `FIXME`, `XXX`, `HACK` without an issue reference or URL) | pattern | warn |
| `lng.empty-catch` | structural, with a pattern fallback for the common forms | error |
| `lng.sleep-in-tests` | pattern over test masks | error |
| `lng.wait-without-timeout` (from gov-platform `common.compose-wait-without-timeout`) | pattern | error |
| `lng.secret-literal` (private key headers, well-known token prefixes, assigned password literals) | pattern | error |
| `lng.ignored-failure` (`\|\| true`, `--no-verify`, `continue-on-error: true`, `set +e`) in scripts and CI files | pattern | error |
| `lng.debug-output` (`console.log`, `print(`, `dbg!`, `println!` outside tests and CLI entry points) | pattern | warn |
| `lng.fixed-loopback-port` (from gov-platform) | review | review |
| `lng.test-outcome-hook`, `lng.test-framework-in-code`, `lng.code-imports-tests` | pattern, per profile | error |

The last row comes from `packs/*/tests.json` (`rules`, `code_rules`, `harness_rules`). Test integrity (section 9) then reads its static rules from the catalog, so there is one rule system. `tests/test_redteam.py` stays green unchanged.

As built (ticket 19):
- The former `rules` are `lng.skipped-test` (`skip`), `lng.focused-test` (`only`), `lng.test-catch-all` (`catch-all`, severity `warn` in the whole-tree step: a test that catches one error to inspect it has the same line form) and `lng.test-trivial-assertion` (`trivial-assertion`), with `integrity.files: tests`. The former `code_rules` and `harness_rules` are the last row, with `integrity.files` `code` and `harness`; the whole-tree step never scans them (13.2).
- `lng.empty-catch` is a pattern entry: one-line empty handlers only. A structural entry would be `skipped` on every machine without ast-grep and add a "Not checked" line to every unit; a project with the tool can add one.
- `lng.stub-left` is not counted in the interface files of a `kind: tests` unit: there the stubs are the point (9.2).
- A comment on the same line counts as the reason for `lng.ignored-failure` and `lng.empty-catch`, as for suppressions.
- The cost on `adam-ai-client` and on this repository is in `docs/internals.md` (Practice, Cost).

### 13.12 Not adopted and known limits

- Compiling entries into ESLint, clippy or ruff configuration (ADR 0026): it is tied to one tool each. A project's linter is a `command` check, or a `command` entry when its findings need the baseline.
- ECO's profiling filter and LLM edit stage; embeddings in the index.
- Regex entries have false positives. The baseline and `lng-allow` keep them from blocking legacy code, and `practice.off` is the way out, through the person.
- Two identical lines in one file are told apart only by occurrence index, so deleting the first and adding a violation elsewhere can hide one finding.
- The whole-tree scan costs time on large repositories. The pattern engine runs in-process, base results are cached, and ticket 19 measures the cost on the client repository.

### 13.13 Learning from lng's own failures

Section 13.10 learns about the project's code. lng's own process also fails in ways that repeat: a run-state red that can never clear, a gate that raises, a gate that dies without a verdict, an advisor that can only say "ask the person". Until now a person noticed these and wrote an issue file by hand (`docs/issues/2026-12-01-probes-quality-run.md`, `docs/issues/2026-12-02-document-methods-run.md`), which became tickets 29 and 30. The ledger already holds most of the evidence; `lng practice propose --process` counts it and writes the draft of such a file. lng never changes itself: the draft goes to the person, and a fix is a spec change, a ticket and a branch like any other.

The split follows Exo (arXiv 2611.00463, Krentsel et al., 2026), which keeps a small protected mechanism (an append-only execution history annotated with cost, the versioned store, and a guardian that decides whether a replacement policy becomes active) apart from a large editable policy (prompts, tools, context, the procedure for self-improvement). Exo's default guardian checks that the replacement builds; the part of the paper read for this section names no person in that loop. In lng:
- The mechanism is the gate, the verdicts, the ledger and this command. `--process` only reads the ledger and writes only the file named by `--out`. No row is ever changed or deleted by it.
- The policy is what a fix usually touches: the agent files, the graph skill, the return texts, the adapter hints.
- The guardian is stronger than Exo's: the person reads the draft, writes the "fix should make true" lines, and approves the spec section and the ticket; the full suite and the ticket's done line check the change; the merge into `main` waits for the person's yes. A fix to the mechanism itself (the gate, the ledger) gets its own spec section, as here.

What the ledger records beside 13.10's rows:
- `process` rows, one table of their own (`kind` is `error`, `dead` or `ask`), so `lng practice propose` and `lng practice draft` can never see them:
  - `error`: a gate that raised (section 8). Written where the `error` verdict is written, with the reason and the traceback.
  - `dead`: `lng collect` found a gate that began and stopped without a verdict. The lock's modification time is the row's time, so collecting the same dead gate again adds nothing.
  - `ask`: an advisor entry that is `given` and starts with `ASK THE PERSON`. The example is the advisor's question; the evidence is the verdict it was asked about. An ask about a red is grouped by that red; every ask about a worker's `BLOCKED` question is one group, `ask:blocked`, since each question is worded anew.
- `costs` rows: one per verdict of a gate that ran its checks (every verdict of `gate.finish` but `busy`, and `error`; a `blocked` stop runs no checks and has none) with the attempt, the verdict, the agent id, the gate's seconds from its start to its verdict, and, when the agent's transcript carries usage, its tokens: input (with cache writes), cache reads and output, each assistant message counted once by its id. A transcript is the agent's whole history up to the stop, so a unit's tokens are the largest value per agent, summed over its agents; the transcript can lag the stop, so this is a lower bound. A unit's cost is its highest attempt, its summed gate seconds and those tokens.
- Every write keeps the rule of 13.10: it never raises and never changes a verdict, a collect line or an advisor entry.

`lng practice propose --process [--min 2] [--since YYYY-MM-DD] [--known <dir>] [--json] [--out <file> [--force]]`:
- It reads every project in the ledger, not one, and needs no project root: lng's process is the same in every project.
- Groups, each with a key: a process red by its message key (`red:run_state`, `red:tree_moved`, ...; both languages give one key; `red:bootstrap` for `bootstrap failed`). A process red is known by the first clause of its message, up to the first `;`, not by its whole text: ticket 30 reworded the advice after that `;` in the run-state message, and the older rows must stay in the group and out of 13.10's proposals. Then `error:<hash>` and `ask:<hash>` by the signature of the error or of the red asked about (`ask:run_state` when that red is itself a process red), `ask:blocked`, and `dead`. A group is kept when it spans `--min` distinct units (`run/unit`, per project). The check reds of 13.10 are never in it.
- Each group gives its key, kind, count, units, runs and projects, the dates of its first and last row, up to three examples taken from distinct units, one from each of the newest runs first (reason, attempt and evidence; two run-state reds with the same text are still two examples), and the cost of the units it touched. Units whose rows are older than cost recording are said to have none, not a cost of zero.
- Retiring a group: a file in `--known` (by default the `docs/issues` folder of the repository the plugin runs from, when it exists) that holds the line `lng-process: <key>` and whose name starts with a date `YYYY-MM-DD` retires the rows of that key up to and including that date. A row after it brings the group back: the fix did not hold. `--since` leaves out rows before a date.
- `--out` writes the draft issue in the shape of the two hand-written files: a title and a source line (runs, projects, dates), then one numbered item per group with **Observed** (what happened, the count, the units and the examples quoted), **Cost**, **Workaround** (`FILL`), **Fix should make true** (`FILL`), **Touches** (`FILL`: policy or mechanism) and its `lng-process: <key>` line. It refuses an existing file without `--force`. The person fills the `FILL`s, moves the file to `docs/issues`, and the spec and ticket follow.
- Step 5.3 of the graph skill runs `lng practice propose --process` after a green `lng final`, names the keys it lists to the person, and writes the draft only on their yes.

## 14. Open questions

- `remote:ci`: chosen: the scratch ref is `refs/lng/ci/<run>/<unit>` on the adapter's remote, and CI systems are reached only through adapter command templates, so no vendor is built in. Still open: the concrete `status` and `log` commands for Gitea Actions and GitHub.
- The docs do not state the `subagent_type` string for a plugin agent in the Agent tool. `lng:worker` is the likely form; ticket 1 checks it.
- Mapping a mutant to its enclosing public symbol needs per-stack symbol ranges. Which packs can do it cheaply (Python `ast`, Rust via `syn` or the compiler's JSON, TypeScript via the compiler API) is decided in ticket 11. Decided: Python maps exactly through `ast` from the standard library. Rust needs no parser: cargo-mutants names the enclosing function of every mutant (`function.function_name` in `outcomes.json`). Node/TypeScript (Stryker) and the built-in mutator on brace languages use a best-effort brace matcher over the pack's declaration patterns; the compiler API would need Node at gate time and is not used. A mutant that cannot be mapped goes to the orchestrator, never to `T`.

- A reviewer other than the person: on 2026-12-02–04 a parent session gave «delegated» tests approvals and holds in the person's place, in 25 `lng approve` calls across runs dm–dm9, each one a round trip through a long session. Section 9.7 rests an approval on the person's own words. Open: whether lng should name a reviewer agent whose approval counts for lanes 2–3, and what the quote then proves.

## 15. Tickets

| # | Ticket | Blocked by | Done when |
|---|---|---|---|
| 1 | Plugin skeleton and core port: `marketplace.json`, `plugin.json`, `hooks.json` (SubagentStop for `lng:worker`), `agents/worker.md`, `skills/graph`, `bin/lng`, `scripts/lng.py` from `tools/loop`, state in `~/.cache/lng` | — | the ported tests pass; `claude plugin validate` passes; the plugin installs from the local marketplace; a live probe shows the gate blocking a real `lng:worker` once and then writing `green`, and records the `subagent_type` string that works |
| 2 | Adapter schema: `lng adapter check`, drift warning, `exclusive` in `plan` | 1 | invalid adapters are rejected with a reason; drift and exclusive overlap are tested |
| 3 | `/lng:setup` with Rust, Node and Python packs and calibration | 2 | on a fixture repo of each stack: the proposed adapter, the excluded failing check, the flaky check and `heavy` marking |
| 4 | Runner `manual` and `lng evidence` | 2 | `manual-pending` blocks merge until evidence; a fail is red |
| 5 | Runner `remote:ssh` | 2 | runs the exact commit on a host from `~/.ssh/config`; timeout and lost connection are red, never green |
| 6 | Runner `remote:ci` | 5 | first push of a run asks the person; the pipeline result becomes the check result |
| 7 | Services and bootstrap | 2 | a shared service starts once for parallel workers; lng stops only what it started |
| 8 | Test integrity: modes, red first (with and without the split), pass to pass, count, static rules for the three packs | 3 | fixtures: a test that passes on the base is red; an import error is not "red first"; a removed test is red |
| 9 | Mechanism A: `lng:test-author`, stubs check, trace check, blind-path audit of the transcript, `author_model` | 8 | a criterion without a test is red; a stub with real logic is red; a `Read` of a blind path in `T`'s transcript is red |
| 10 | Mechanism B: planned lane, `tests-review`, `lng approve`, frozen test hashes, incremental re-approval | 8 | `I` does not start before approval; a changed test blob after approval is red until approved again |
| 11 | Mutations on changed lines: bindings for cargo-mutants, Stryker and mutmut, built-in fallback, survivors back to `T` by symbol only, `waiting-tests`, `equivalent` marks | 8, 9 | a deliberately weak test leaves a survivor that returns to `T` without implementation lines; threshold respected |
| 12 | Adapters for `adam-ai-client` and `adam-ai-server`; `tools/loop` removed from `spec/agent-loops-graphs` | 3, 7 | `/lng:setup` output confirmed by the person on both repos |
| 13 | Unreal pack: build, automation tests headless, `exclusive` assets | 3, 4 | on the game project: an edit in `Source/**` runs the build and automation tests; two units on linked assets are serialized |
| 14 | Language profiles: packs keep only syntax and detection; the Unreal pack becomes `docs/examples/unreal.lng.json`; section 4 table | — | all tests pass; no framework name in `scripts/lng/`; setup on the fixture repos gives the same proposals |
| 15 | Catalog format and layers: loader, JSON frontmatter, id scopes, `origin`/`occurrences` rules, `practice.off` with reason, `.claude/lng/practice/**` in lane hold, both layers copied into the run; `lng practice show/for/verify` | — | a file without valid frontmatter is an error; a project entry with an `lng.` id is refused; `verify` fails an entry whose `Before` does not trigger or whose `After` does |
| 16 | Engines `pattern`, `structural` (ast-grep, optional), `command`; skipped is never pass; `practice.require` | 15 | each engine finds its planted violation; without ast-grep a structural entry is `skipped`, and red when required |
| 17 | Gate step: whole tree at head against the base, finding keys with rename mapping, base cache, red text with `Problem` and `After`; `lng-allow` suppressions | 16 | a new violation is red; one already at the base is not; moved code is not new; a suppression without a reason is red |
| 18 | Index and retrieval: SQLite FTS5 derived index with digest rebuild and scan fallback, `search`; `lng next` puts matching entries into the contract; `lng final` adds checklists | 15 | the contract of a unit lists the entries for its scope; a changed entry rebuilds the index; without FTS5 the scan gives the same `for` result |
| 19 | Base catalog (13.11) and migration of the test-integrity rules into it; cost measured on `adam-ai-client` | 14, 17 | every base entry passes `verify` and a planted-violation test; `tests/test_redteam.py` passes unchanged; the scan time on the client repository is recorded |
| 20 | Measures with a ratchet: adapter `measures`, built-in counts, `when: final`; setup proposes lizard and jscpd when installed | 17 | a head worse than the base beyond tolerance is red; a missing tool is `skipped` |
| 21 | Ledger and `lng practice propose`; graph skill steps for drafting an entry as a hold unit | 17, 18 | the same red reason in two units yields one proposal; a drafted entry that fails `verify` is refused |
| 22 | Thin adapters for `adam-ai-client` and `adam-ai-server`; a live probe of the practice gate on `lng-probe` | 19, 20, 21 | both adapters hold only commands, lanes, measures and project entries; a live worker that adds a base violation gets it back and fixes it |
| 23 | Final-stage checks: `final` on a check; the gate and `lng merge` drop it before `covers`; `lng final` runs it and names a failed check with its evidence; `adapter check` rejects a final check with a remote or manual runner and warns about paths with no gate check; graph skill: `lng final` in the background, a red final is fixed by a new unit | — | a final check does not run at the gate or at merge and runs at final; a final suite that covers the smoke suite leaves the smoke suite at the gate; after a red final a fix unit merges and final is green |
| 24 | Time budget for new tests (9.9): `tests.budget`, per-test times from junit, the second run before red, `skipped` without times, the return to `T` in a split, the budget in the contract and both agent prompts | — | a new test over `test` is red and names the test; a slow test that existed at the base is not; an overrun in one run only is green; with the `unittest` report `test` is `skipped` and `run` is judged |
| 25 | Setup in one pass: calibration places checks by measured time (`heavy`, `final`, `defer`), the report shows time and place, the skill asks only about services and the network; the Unreal example gets a final full suite | 23 | on a fixture repo: a long check with a faster one on its paths becomes final, one without stays at the gate, the longest gate checks are deferred until the rest fit the hook; thresholds are arguments |
| 26 | Parallel checks: adapter `parallel`, concurrent run of local light checks without services in the gate, merge and final, kill of the siblings on the first red, results in adapter order with the failed check last; calibration proves it with a concurrent second run | 25 | two sleeping checks finish in about the time of one; a red check ends a longer sibling early; checks that fail only together leave `parallel` off; a check that fails twice is flaky |
| 27 | Advisor (10.1): `advisor` rules in both agent prompts and `lng advisor status`; `lng:advisor` on Fable, `lng advise`, the `lng advised` stop hook and `units/<id>.advice.json`; the second red waits for an entry in the hook, `lng collect` and `lng recheck`; `blocked` is answered through the advisor; blind audit for tests units; adapter `advisor: false`; the entries in `lng final` | — | the hook does not block on the second red and `lng collect` withholds the return until an entry exists; an entry for another attempt or head does not release it; a red without an entry does not spend the last attempt; advice from a model that is not Fable, or from an advisor that read a blind path, is `rejected` and not relayed; `--skip` releases the return and keeps the reason; with `advisor: false` every output is as before; `final.json` lists the entries |
| 28 | Blind audit, how a shell command is read: wrapper option clusters read letter by letter against complete valued-option tables (`env -vu X`, `sudo -nu root`, `env -vC <dir>`, `env -P`); `git grep` words that are revisions by git's rule (before `--` none is a path), so a search over a revision with no path searches the tree; `<rev>:` with an empty path reads the whole tree; `xargs`, `timeout` and `stdbuf` options parsed like the other wrappers; redirections split off before the program is read, with descriptor digits only when they touch the operator; only leading assignments dropped; git pathspec wildcards cross `/`; substitutions and `sh -c` strings audited as commands; `-E` valued only for `rg` and `fd`; `git archive` is never quiet and its paths follow the tree-ish; brace expansion bounded and iterative; a newline ends a command and a backslash before one joins the lines; `cd` to a target that expands, and a search path that expands, read by their literal head from each current directory, else by their literal tail from the cwd and the root; leading shell keywords (`do`, `then`, `if`, `!`, `{` and the like), `function NAME` and wrappers dropped in any order; comments found by the scan, so a backslash or apostrophe in one changes nothing; a word past the brace bound also read as a wildcard, and search, copy and content paths brace-expanded; `cd -`, `pushd` and `popd` follow the directory history; a copier's expanding path read by its head or tail; a heredoc in a `git commit -m` substitution is prose; git wildcards match whole paths only; `{name}>` is a descriptor; a wildcard in a heredoc body not fed to a shell is read only when it names a place; a variable is never resolved, so a search whose path is only a variable searches the tree | 27 | `env -vu X -S 'git log -p'`, `env -iu X git log -p`, `sudo -nu root git log -p`, `git grep BLINDWORD HEAD~1`, `git grep BLINDWORD $REV`, `git diff HEAD~1: HEAD:`, `git archive HEAD:`, `git grep BLINDWORD tests --`, `rg BLINDWORD 2>/dev/null`, `xargs git log -p`, `git archive --format=tar HEAD`, `2>/dev/null git log -p`, `git grep BLIND '*.py'`, `echo "$(git log -p)"`, `bash -c "git log -p"` and `timeout 5 git log -p`, `echo hi` + newline + `git log -p`, `cd "$(git rev-parse --show-toplevel)" && rg BLIND`, `rg BLIND $W/src/impl`, `rg BLIND {fd}>/dev/null`, `rg BLIND src/$d`, `for x in 1; do git log -p; done`, `time ! git log -p`, `# note \` + newline + `git log -p`, `echo a#b; git log -p`, `rg BLIND {tests,src}`, `cd tests && pushd ../src && grep -rn BLIND .` `cp -r $W/src ~/o/c` a heredoc body with `glob.glob('src/**/*.py')`, `W=tests; rg -n foo $W`, `D=tests; rg -n foo "$D"`, `W=$ROOT/tests; grep -rn foo $W`, `W=tests; bash -c 'rg BLIND $W'`, `W=tests; f() { rg BLIND $W; }; W=src; f`, `W=src; { W=tests; } | cat; rg BLIND $W`, `export W=tests; env -u W bash -c 'rg BLIND $W'` and `python3 -c "…glob.glob('*/impl/core.py')…"` are hits; no command makes the audit raise or hang (generated commands with brace groups and JSON words, 1,200 `{}` groups, a 200 KB `bash -c` string), and a 200-object JSON fixture written with `echo`, `cat <<'EOF'` or `python3 -` is judged green in under a second; `cat < <blind file>` stays a hit; `env -u X python3 -m unittest`, `git grep foo HEAD~1 tests`, `git grep foo HEAD~1 -- tests`, `git grep -e foo -n HEAD~1:tests`, `rg foo tests 2>/dev/null`, `git diff HEAD~1 -- tests > out.txt`, `rg -m 2 > out BLINDWORD tests`, `grep -rn -E 'foo|bar' tests`, `git archive HEAD tests`, `cd $W/tests && rg foo .`, `git grep BLIND -- 'sr?'`, `rg foo tests/$f`, `if [ -f tests/a.py ]; then cat tests/a.py; fi` `echo "issue #12"`, `cd tests && cd - && python3 -m unittest` a heredoc commit message that names `src/impl`, and heredoc bodies with `/** doc */`, `{"when": ["**"]}`, `def f(*args, **kwargs)` or `x = 2 ** 8` and `W=tests; rg -n foo tests` stay green; every earlier audit test is unchanged, except that the generated commands of the no-raise test also draw brace groups, JSON words, `{fd}>`, `$W/src` and a backslash before a newline |
| 29 | Defects from the 2026-12-01 runs (`docs/issues/2026-12-01-probes-quality-run.md`) and run cost: own background work by task id in the transcript; the gate in a child process with `LNG_HOOK_WAIT`, detached past it, `lng wait`, one gate per unit by lock; verdict `error` for a gate that raises; bootstrap file list without git; commits older than the unit named as a wrong start; per-command run-state audit and no repeated hit; the `tests.git` hint in the gate and `adapter check`; `lng:advisor` agent line and `"advisor": false` in the plan; heavy-lock holder line; `next --peek`, contracts in `status`; all overlaps at once and merged units not parallel; merge and final in the run's check worktree; the base suite run kept per base; `lng.timing-window`; worker and test-author: `tools` list, reset to the base, foreground commands, stop once; graph skill: `lng wait`, `error`, no file reads | 28 | an orchestrator shell does not skip a worker's gate and the worker's own shell does; a gate past the wait detaches, a second stop starts no second gate and `lng wait` prints green; a gate that raises writes `error` with no attempt spent; a `creates` bootstrap runs in the scratch tree; a merged foreign branch is named as a wrong start; `git merge x 2>&1; grep <contract>` is green, `F=<contract>; chmod 644 $F` is red, the same run-state read is red once and a write every time; a suite that runs git gets the `tests.git` hint and `adapter check` names its files; `next --peek` marks nothing; plan lists every overlap and accepts a merged unit's scope; merge and final leave the integration worktree untouched; a second unit from the same base does not run the base suite again; a gate that raised and was repaired turns green on `lng recheck`; a commit after the verdict makes `collect` ask for `lng recheck`; a shell loop, subshell or heredoc that touches run state is red every time |
| 30 | Defects from the 2026-12-02 document-methods run (`docs/issues/2026-12-02-document-methods-run.md`): `collect` names a gate that stopped without a verdict; a run-state red asks for a fresh agent and `collect` names `lng retry`; the agent files say Read for the contract and Write for the trace; the first `deleted-test` and not-red-at-base returns name the way out; `merge --approved --quote` records a hold's approval; the hold line names held files first; the skill starts every dispatched unit and uses `next --max`; the `plan` line names the tip new units start at; `approve` counts the unit's changed test files; the advisor prompt names blind paths only when there are some | 29 | `tests/test_methods_run.py` passes; a live run with a tests-first unit on `lng-probe` gets the test author green without touching run state |
| 31 | Process learning (13.13): `process` and `costs` tables in the ledger; `error` rows where the gate writes the verdict `error`, `dead` rows from `lng collect`, `ask` rows from `lng advised`; cost rows for every verdict of `gate.finish` but `busy`, and for `error`, with gate seconds and transcript tokens; `lng practice propose --process` across projects with `--min`, `--since`, `--known`, `--json` and `--out` | 30 | the run-state reds of two runs give one group and one draft with an example from each run; process reds, `error`, `dead` and `ask` rows never reach `lng practice propose` or `draft`, and `--process` lists no check red; a broken ledger leaves the `error` verdict, the `collect` line and the advisor entry unchanged; a cost row has the attempt, the gate seconds and the tokens of a transcript whose messages repeat an id; an issue file naming the key retires the group until a later row; the full suite passes |
| 32 | Not built; recorded on 2026-12-02 for a later pass. Defects from runs `dm2` and `dm3` (`docs/issues/2026-12-02-document-methods-run.md`, items 8–12): a contract can name a test whose assertion the ticket ends on purpose, shown at the tests review, and for that test the base-pass, `deleted-test` and `weakened-test` rules do not apply; `lng plan` rejects a test file in an implementation unit's scope; a unit merged by hand can be recorded as merged, so the run goes on; the adapter can name helper files of the test suite that a tests unit may change and that are frozen with its tests; `lng plan` rewrites the contracts of units that are not running, or names the ones it left, and the skill names the way back from `tests-review` with findings; the hand-off of a tests unit lists source names its tests use that no stub and no scope of the implementation unit covers; a failed service `up` command is named in the return, and the adapter can give a second `up` command | 31 | each item has a test that reproduces the red quoted in the issues file and passes after the change; a live run on `lng-probe` retires one asserted behaviour without a manual merge |
| 39 | Cost of the 2026-12-02–04 document-methods runs (`docs/issues/2026-12-04-document-methods-cost.md`): a unit's own `model` in the plan, checked by `lng plan` and used by `lng next`, without touching the lane; the graph skill says what `risky` costs, that several tickets go into one plan, that a verdict is acted on at once unless lng names a step for the person, and that `lng status` recovers a run after an app restart; the worker runs a minutes-long check at most once before it stops and once per return. Numbers 33–38 are the OpenCode port in `docs/opencode-port.md` | — | `tests/test_core.py` covers a regular unit on Opus in lane 1, a tests unit whose `model` beats `author_model`, and a refused model; the full suite passes |

Tickets 33–38, the OpenCode port, are in `docs/opencode-port.md`.
