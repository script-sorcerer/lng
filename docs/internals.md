# lng internals: module seams

The core (`gate.py`, `graph.py`, `adapter.py`, `runners.py`, `common.py`, `cli.py`) calls the modules below through fixed functions. A ticket fills its own module and its own tests; it does not edit the core unless the seam itself is wrong.

## Entry points

- `plugins/lng/bin/lng` → `python3 -I scripts/lng_cli.py` → `lng.cli.main`.
- `cli.py` imports the core modules and, if present, `integrity`, `services`, `setup`, `runner_manual`, `runner_ssh`, `runner_ci`, `mutation`. Each module may define `register(sub)` to add subcommands to the argparse subparsers.
- The hook: `hooks/hooks.json`, `SubagentStop` on `^lng:(worker|test-author)$`, runs `lng gate`.

## Gate context `ctx`

A dict built by `gate.cmd_gate` and filled during `gate.evaluate`:

| Key | Value |
|---|---|
| `unit` | the contract (`units/<id>.json`): `run, id, title, goal, done, scope, checks, risk, tests, kind, base, planned_lane, inputs, forbidden_roots`, optional `interface, blind, tests_from` |
| `adapter` | the adapter snapshot of the run (`runs/<run>/adapter.json`, read-only) |
| `lang` | `en` or `ru`, from the adapter |
| `attempt` | 1-based attempt number |
| `cwd`, `root` | the hook's cwd, and the worktree root after the structure checks |
| `head`, `files`, `lane` | checked commit, changed files (`--no-renames`), actual lane |
| `run_dir`, `unit_dir` | `~/.cache/lng/runs/<run>` and its `units/` |
| `agent_type`, `transcript`, `event` | `lng:worker` or `lng:test-author`, the transcript path, the raw hook event |

`graph.cmd_merge` and `graph.cmd_final` call runners with a smaller ctx: `root, head, unit, adapter, run_dir`.

## Gate order

structure → lane → `services.bootstrap(ctx)` → `integrity.before_checks(ctx)` → adapter checks through `runners.run_checks` (each check with `services` first calls `services.ensure(ctx, check)`) → pending manual checks give `manual-pending` → `integrity.after_checks(ctx, results)` → `integrity.decide(ctx, v)`.

`gate.finish(ctx, base_v, cache)` runs `evaluate`, counts red attempts and writes the verdict. `gate.resume(run_dir, unit_id)` rebuilds `ctx` from the saved verdict (its `worktree` and `head`; refuses if the worktree moved), reuses checks that already passed for that head, and runs the same order again. `lng recheck --run R --unit U` exposes it. Use it after `lng evidence`, after a CI push is allowed, after a `busy` verdict, and when a `waiting-tests` unit's tests are ready. A red result on resume blocks no one (the worker is not stopping): `collect` reports it and the orchestrator sends `lng retry`.

Adapter checks with `suite: true` are skipped for tests units (`kind: tests`).

A "problem" is `{"reason", "evidence", "scope"?, "verdict"?}`. Its default verdict is `red`, which counts an attempt and blocks the worker with the return text. A problem may set another verdict (for example `waiting-tests`); then the worker is not blocked.

## Runners — `runners.py`, `runner_<kind>.py`

- `runners.run_one(ctx, check)` dispatches by `check["runner"]`: `local` is built in; otherwise it imports `runner_manual`, `runner_ssh` or `runner_ci` and calls `run(ctx, check)`.
- `run(ctx, check)` returns `{"rc", "text", "status", "note"?}` with `status` in `pass`, `fail`, `pending`. Only `pending` is allowed for a check waiting on a person. A lost connection or timeout is `fail`, never `pass`.
- A missing runner module is `fail` ("not implemented").
- `runners.Busy` is raised when the heavy lock is not free in `LNG_LOCK_WAIT` seconds; the gate writes `busy` and spends no attempt.
- Merge and final re-run only `local` checks on the integration branch; remote and manual results apply to the exact commit the gate checked.

## Test-first split in the graph

- `lng merge` on a `kind: tests` unit does not merge. It sets status `handed-off` with the checked `head`.
- An edge from a handed-off tests unit counts as satisfied. `graph.base_for` gives the implementation unit a base that contains the integration tip and every handed-off tests head (fast-forward when possible, otherwise a synthesized merge commit under `refs/lng/<run>/<unit>-base`). The contract lists them in `tests_from`.
- When the implementation merges, its handed-off tests units become `merged` too.
- A handed-off tests unit can be reopened with `lng retry` (survivors, re-approval); the implementation then waits (`waiting-tests`, set by integrity) and gets a new base through `lng retry`.

## Services — `services.py`

- `ensure(ctx, check)` → `None` or a problem text. Starts the check's services once per machine (shared by worktrees), waits for `health`.
- `bootstrap(ctx)` → `None` or a problem text. Runs the adapter's `bootstrap` entries whose `when` matches and whose `creates` is missing in the worktree.
- Stopping: only services lng started; the CLI subcommand is the ticket's choice.

## Integrity — `integrity.py`

- `validate_unit(unit, adapter)` → list of extra plan errors.
- `before_checks(ctx)` → problem or `None`: red first, pass to pass, test count, static rules, stubs, trace, blind audit, frozen test hashes.
- `after_checks(ctx, results)` → problem or `None`: mutations.
- `decide(ctx, v)` → `green`, `hold` or `tests-review` for a unit whose checks all passed. The core default is `hold` for lane 3, else `green`.
- `approved(run_dir, unit_id, v)` → `True` when a `tests-review` verdict has a valid approval (`<id>.approval.json` matching the current test blobs).

### Modules

| Module | Owns |
|---|---|
| `integrity.py` | the seams above, messages (en, ru), the order of steps, `tests` block validation |
| `integrity_run.py` | report parsers (junit, unittest, libtest), scratch worktrees, the graft commit, git helpers |
| `integrity_static.py` | pack-driven line rules, deleted tests, assertions, snapshots, code and harness rules |
| `integrity_python.py` | `ast` rules: assertions, weakened tests, stubs, `enclosing(text, line)` for symbol mapping |
| `integrity_split.py` | interface files, the generic brace-stack stub check, the trace file |
| `integrity_blind.py` | the transcript audit of the test author |
| `integrity_review.py` | `decide`, `lng approve`, `lng review`, approvals, frozen tests |

### Steps

- A tests unit (`kind: tests`): blind audit → only test files, interface files and the trace change → stubs → trace format → static rules → runs → trace check.
- Any other unit: frozen tests (with `tests_from`) → static rules → runs.
- Runs happen in throwaway detached worktrees: the head, the base, and without the split a graft of the base tree plus the head's test files. Git runs with `core.hooksPath=/dev/null` and `core.quotePath=false`; the environment adds `PYTHONDONTWRITEBYTECODE=1` and `CI=true`.
- Red first counts only `fail` and `stub` outcomes. An import or collection error is `load`, never red first. Without the split a test of a brand-new symbol fails to import on the base, so new APIs need the split.
- Pass to pass: every test that passed on the base passes on the head. That covers the unit's own test files, the upstream tests of `tests_from` (they must all pass, and the tests unit's `new` ids must be present) and, without a `suite: true` check, every runnable test file.
- The verdict carries `tests`: `mode`, `files`, `new`, `red_first` and, for a tests unit, `trace`.

### Stubs

- Python (`ast`): every new function is a declaration whose body is one not-implemented raise (or `...` under `@overload`/`@abstractmethod`); module and class statements are imports, docstrings, annotations, literal constants, type aliases, `TypeVar`/`NewType`/`auto`/`field`, `if TYPE_CHECKING:` imports. Every base function (by qualified name and position), base statement and class header survives unchanged.
- Other packs: the head file is cut into statements at `{`, `}` and `;` after comments and the pack's `erase` patterns are blanked. A stack of blocks (`functions`, `containers`, `records` regexes) decides what an added statement may be: inside a function body only a stub form; in a container or at the top only `declarations`; in a record anything but a `computed` value. A new function body without a stub form is red. Removed lines are red.

### Trace

`.lng/trace/<unit>.json` (or `tests.trace` with `{unit}`) maps every `done` criterion to test ids. Ids are normalized (`::` and `/` become `.`, `.py` dropped). Every criterion needs an id that no other criterion lists, every id must be a new test that fails on the stubs, and no key may be outside `done`.

### Blind audit

The transcript JSONL is read for `tool_use` blocks. Tops are the repository and every worktree from `git worktree list`; a path outside them counts when its nearest `.git` ancestor shares the root commit.
- `Read`, `Edit`, `Write`, notebook tools: the path, resolved and with symlinks followed.
- `Grep`, `Glob`, `LS`: absolute masks of the area, matched against every hidden file in every top.
- `Bash`: a hidden path anywhere in the command; recursive searches (`rg`, `ag`, `ack`, `grep -r`, `git grep`, `find`, `fd`, `tree`, `git log -p`) over their path arguments or the whole tree, with `-name`, `-g` and `--include` as filters; other words as paths, with `cd` followed inside one command.
- `TodoWrite` and other bookkeeping tools are skipped; every other tool is red, and so is anything naming `~/.claude/projects`.
- A blind hit cannot be repaired by the same agent; the message tells it to stop with `BLOCKED`.

### Mechanism B

- `decide`: the effective planned lane is the unit's own (from `plan.json`) and its actual lane, and for a tests unit also the lanes of its users. A tests unit in lane 2+ → `tests-review`; an implementation in actual lane 3 → `hold`; lane 2+ with `tests: none` → `hold`; lane 2+ without `tests_from` → `tests-review`; else `green`. The reason the person sees is in `v["why"]` (the core writes its fixed `reason`).
- `lng review --run R --unit U` prints the test diff against the last approved head (or the base), removed test files, `why`, the trace, the red-first outcomes and any `equivalent` marks, and records what it showed in `units/<U>.reviewed.json`.
- `lng approve --run R --unit U --quote "<words>"` needs a `tests-review` verdict, a non-empty quote and a review that showed exactly the current head and blobs. It appends `{quote, at, head, tests, extra, done}` to `units/<U>.approval.json`: `tests` are the blobs of every file at the head matching the test patterns or the pack's `harness`, `extra` the trace file and interface files, `done` the contract's criteria.
- `approved` needs the latest approval to have the verdict's head and the same `tests`, `extra` and `done`.
- Frozen tests, at the gate of an implementation with `tests_from`: a tests unit that is not handed off, or whose head is not in the implementation's base, gives `waiting-tests` (no attempt spent). Otherwise every test or harness file at the implementation's base keeps its blob, and the files a tests unit changed keep the blob of the approval for its handed-off head.
- An implementation with `tests_from` in lane 2+ whose tests units have no approval for their handed-off heads gets `tests-review` itself.

### Mutations — `mutation.py`, `mutation_gen.py`, `mutation_tools.py`

`after_checks` runs them for an implementation unit in mode `mutation` (never for `kind: tests`), after every adapter check passed. Frozen tests (mechanism B) run earlier, in `before_checks`, and give `waiting-tests` while a tests unit is reopened; mutations give the same verdict when they send survivors back, so the two agree.
- Changed lines: the lines added between the contract's base and the head in the unit's non-test files that match the pack's `sources` and not its `harness`. With the split, `I`'s base already holds `T`'s stubs, so only the implementation is mutated. An added line matching the pack's `mutation.suppress` (`pragma: no mutate`, `Stryker disable`, `mutants::skip`) is red. Changed code lines that give no mutant at all are red too: the tests cannot be judged, and such a unit belongs in mode `required`.
- Tests per mutant: the unit's own changed test files plus the test files handed off by its `tests_from` units, run with `tests.run`.
- Tool: `tests.mutation.tool` in the adapter, else the pack's `mutation.tool`, else `builtin`. The adapter may override `cmd`, `outcomes`, `timeout`, `budget` (seconds, default 1500, below the hook's 3600) and `threshold` (above 0, at most 1, default 0.8). A tool binding is `cmd` (placeholders `{diff}` patch of the changed files, `{out}` temp dir, `{files}` comma list, `{ranges}` `file:a-b` list, `{tests}` test file args, `{runner}` the quoted test command) and `outcomes` (the report path, relative to the throwaway worktree or under `{out}`; deleted before the run). The packs bind `cargo-mutants --in-diff` (rust; checked once on a real crate), Stryker `--mutate` with line ranges (node) and mutmut 2 `--use-patch-file` with untested and suspicious mutants reported as failures (python); the last two are not verified against the real tools. A tool that fails or leaves no readable report is red; an unknown status counts as survived.
- Built-in mutator: Python files through `tokenize` and `ast` (comparisons, binary arithmetic, `and`/`or`, `True`/`False`, integer constants, `return x` → `return None`, a call statement → `pass`, `raise`/assignment → `pass`; a mutant that does not compile is never run; a BOM is kept out of the parse and written back). Other files line by line, outside strings and comments, with `return` and call removal only where the pack gives `mutation.builtin.none` / `nothing`.
- Running: one throwaway worktree at the head (`integrity_run.scratch` plus `services.bootstrap`), never the worker's worktree. The mutated files are `--skip-worktree` in that index, so `git status` does not show the edit. The unmutated tests run first and must pass completely, or the gate is red. Before each mutant, untracked files that are not ignored are cleaned; each mutant rewrites one file, runs the tests with a timeout derived from the baseline, and restores the file with its mtime. After the last mutant the unmutated tests run again and must still pass, so a test that reacts to having run before cannot fake kills. The whole loop stops red when it exceeds `budget`.
- Outcome: `killed` when a test that passed on the baseline fails or errors (for Python also when a module stops loading); `timeout` counts as killed; `survived` when every test still passes, skips or is missing; `unviable` when nothing ran or, outside Python, a load or compile error shows. Score = killed / (all − unviable − equivalent). Every mutant unviable is red.
- Below the threshold:
  - without the split: `red` to the same unit, each survivor with file, line, operator, kind, id and source line;
  - with the split: each survivor is mapped to an `interface` symbol of a `tests_from` unit (`mutation_gen.symbol`). Mapped survivors are written into `units/<T>.verdict.json` (`verdict: red`, `reason`, `evidence` = `<symbol>: <kind>, and no test noticed`, `returned`; other keys kept), only while `T` is handed off at a head that `I` contains. `lng retry --unit T` prints that reason and evidence; it never shows paths, lines, operators or ids. `I` gets the problem verdict `waiting-tests` with the full evidence (or, if no tests unit could take them, `waiting-tests` that says why);
  - a survivor outside every listed symbol makes `I`'s verdict `interface-gap` (full evidence, for the orchestrator): the plan's interface is incomplete. Neither verdict counts an attempt or blocks the worker, and neither is mergeable.
- Equivalent marks: `lng equivalent --run R --unit U` lists the last survivors and marks; `--mutant ID --reason "..."` marks one (only a survivor of the last verdict, reason required), `--remove` drops one. Marks live in `units/<U>.equivalent.json` (read-only file, a list of `{id, reason, at, what}`; `lng review` prints them), survive `lng retry`, and are tied to content: the id hashes the file, the enclosing function, the source line, the column within it and the mutation, so an edited line drops the mark and the same line in another function gets another id. When the threshold is reached only because of marks, the verdict is `hold`: a person confirms the marks at merge. Mutant outcomes are reused only by `lng recheck` (`gate.resume`), never on a worker's stop, when head, base, tool settings, test command, test files and changed files are the same.
- Verdict: `mutation` = `{head, base, tool, threshold, score, counts, equivalent: [{id, reason, at, what}], mutants: [...]}`.
- Symbol ranges per pack (`symbols`): `python` through `ast`: the chain of enclosing defs and classes, kept from the outside in while every name is listed, so a private class or function is never named; `braces` (node, rust built-in) through the pack's `functions`, `containers` and `records` patterns and brace matching, best effort; cargo-mutants reports the enclosing function itself (`function.function_name`). A mutant that cannot be mapped is treated as outside the interface, so nothing leaks to `T`.
- Not covered: the run directory is readable by any agent, so a test author could read `I`'s verdict there (the blind audit covers repository paths only), and a worker could call `lng equivalent` itself; the `hold` on marks is the check for the second.

## Packs — `packs.py`, `packs/<stack>/*.json`

`packs.load_pack(name)` merges every JSON file in `packs/<name>/` under its file stem: `packs/python/setup.json` → `pack["setup"]`, `packs/python/tests.json` → `pack["tests"]`. Setup owns `setup.json` (detectors, check templates, lanes); integrity owns `tests.json` (report parser, static rules, stub forms, mutation binding). The adapter's `tests.static` names the pack whose `tests.json` applies.

## Tests

`plugins/lng/tests/fixture.py` builds a throwaway repo with an integration worktree, writes the adapter outside the repo, and drives the CLI as a subprocess with `LNG_HOME` in a temp dir. One test file per module: `test_<module>.py`. Run all: `python3 -m unittest discover -s plugins/lng/tests`.
