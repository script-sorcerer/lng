# lng internals: module seams

The core (`gate.py`, `graph.py`, `adapter.py`, `runners.py`, `common.py`, `cli.py`) calls the modules below through fixed functions. A ticket fills its own module and its own tests; it does not edit the core unless the seam itself is wrong.

## Entry points

- `plugins/lng/bin/lng` → `python3 -I scripts/lng_cli.py` → `lng.cli.main`.
- `cli.py` imports the core modules and, if present, `integrity`, `services`, `setup`, `runner_manual`, `runner_ssh`, `runner_ci`, `mutation`, `practice`. Each module may define `register(sub)` to add subcommands to the argparse subparsers.
- The hook: `hooks/hooks.json`, `SubagentStop` on `^lng:(worker|test-author)$`, runs `lng gate`.

## Gate context `ctx`

A dict built by `gate.cmd_gate` and filled during `gate.evaluate`:

| Key | Value |
|---|---|
| `unit` | the contract (`units/<id>.json`): `run, id, title, goal, done, scope, checks, risk, tests, kind, base, planned_lane, inputs, forbidden_roots, practice`, optional `interface, blind, tests_from` |
| `adapter` | the adapter snapshot of the run (`runs/<run>/adapter.json`, read-only) |
| `lang` | `en` or `ru`, from the adapter |
| `attempt` | 1-based attempt number |
| `cwd`, `root` | the hook's cwd, and the worktree root after the structure checks |
| `head`, `files`, `lane` | checked commit, changed files (`--no-renames`), actual lane |
| `run_dir`, `unit_dir` | `~/.cache/lng/runs/<run>` and its `units/` |
| `agent_type`, `transcript`, `event` | `lng:worker` or `lng:test-author`, the transcript path, the raw hook event |

`graph.cmd_merge` and `graph.cmd_final` call runners with a smaller ctx: `root, head, unit, adapter, run_dir`.

## Gate order

structure → lane → `practice_gate.check(ctx)` → `practice_measures.check(ctx)` → `services.bootstrap(ctx)` → `integrity.before_checks(ctx)` → adapter checks through `runners.run_checks` (each check with `services` first calls `services.ensure(ctx, check)`) → pending manual checks give `manual-pending` → `integrity.after_checks(ctx, results)` → `integrity.decide(ctx, v)`.

`gate.finish(ctx, base_v, cache)` runs `evaluate`, counts red attempts and writes the verdict. `gate.resume(run_dir, unit_id)` rebuilds `ctx` from the saved verdict (its `worktree` and `head`; refuses if the worktree moved), reuses checks that already passed for that head (never `manual` ones: evidence is re-read every time), and runs the same order again. `lng recheck --run R --unit U` exposes it. Use it after `lng evidence`, after a CI push is allowed, after a `busy` verdict, and when a `waiting-tests` unit's tests are ready. A red result on resume blocks no one (the worker is not stopping). Neither does a live block reliably: a background worker ends at its handback. So `collect` prints the return text for every red and the orchestrator relays it with `SendMessage`.

Adapter checks with `suite: true` are skipped for tests units (`kind: tests`).

A "problem" is `{"reason", "evidence", "scope"?, "verdict"?}`. Its default verdict is `red`, which counts an attempt and blocks the worker with the return text. A problem may set another verdict (for example `waiting-tests`); then the worker is not blocked.

## Runners — `runners.py`, `runner_<kind>.py`

- `runners.run_one(ctx, check)` dispatches by `check["runner"]`: `local` is built in; otherwise it imports `runner_manual`, `runner_ssh` or `runner_ci` and calls `run(ctx, check)`.
- `run(ctx, check)` returns `{"rc", "text", "status", "note"?}` with `status` in `pass`, `fail`, `pending`. Only `pending` is allowed for a check waiting on a person. A lost connection or timeout is `fail`, never `pass`.
- A missing runner module is `fail` ("not implemented").
- `runners.Busy` is raised when the heavy lock is not free in `LNG_LOCK_WAIT` seconds; the gate writes `busy` and spends no attempt.
- Merge and final re-run only `local` checks on the integration branch; remote and manual results apply to the exact commit the gate checked.
- `adapter.select_checks(adapter, files, extra, final=False)` drops checks marked `final` before `covers` is applied. Only `graph.integration_checks` with no unit (`lng final`) passes `final=True`. `adapter.unguarded(adapter, files)` lists the paths that only final checks watch; `adapter check` prints them as warnings. With the tracked files it counts the files a final mask matches and no gate mask does; without them (no git) two overlapping masks count as guarded. `validate` rejects a check outside `lng final` that `covers` a final one: the final check would be dropped in the only stage that runs it. `cmd_final` tells a failed bootstrap (`rc: bootstrap`) from a failed check: only the second asks for a fix unit.

### `runner_manual.py`

- `lng evidence --run R --unit U --check C (--pass|--fail) [--note ...] [--file PATH ...]` writes `units/<U>.evidence/<C>.<head>.json` (`head` is the checked commit of the unit's verdict) and copies files to `<C>.<head>.files/`. Then it calls `gate.resume` and prints the new verdict.
- `run` looks only for a record of the same head. None (or a corrupt one) is `pending` with the check's `ask` as `note`; `pass` and `fail` follow the record. A record for an old head is never read, so a new commit asks again. Lane 3 still ends in `hold` through `integrity.decide`.

### `runner_ssh.py`

- `remote:ssh:<host>`: the host name must be a plain name (no leading dash). `ctx["head"]` is put under a temporary ref `refs/lng/ssh/<run>/<unit>`, bundled to a temp file, and streamed to `ssh -o BatchMode=yes ... -- <host> sh -c <script>`. The script checks the commit out in a scratch dir (removed on exit), verifies `rev-parse HEAD`, and runs `check["cmd"]` with `check["env"]`.
- If the adapter has `remotes.<host>.fetch`, the host runs `git fetch <that> <sha>` instead (no bundle).
- Pass needs all of: ssh exit 0, a nonce-marked line `HEAD <exact sha>`, a nonce-marked `EXIT 0`. Timeout (local kill of the ssh process group), exit 255 after success, a missing confirmation, a mismatching commit and every ssh error are `fail`.
- The host must have `git` and a POSIX `sh`.

### `runner_ci.py`

- Adapter section `ci.<name>`: `allow_push` (must be `true`), `remote` (a git remote name of the worktree), `status` (command template), optional `log` template and `poll` seconds. Placeholders, each shell-quoted: `{ref} {sha} {run} {unit} {job} {remote}`; `{job}` is the check's `cmd`. No vendor code: the status command is the adapter's.
- Order: adapter allows push, else `fail`; no `<run_dir>/ci-allow.json` → `pending` (note names `lng ci-allow`); else `git push +<head>:refs/lng/ci/<run>/<unit>`, then poll `status` until the check's `timeout` (default 1800 s).
- Status contract: exit 0 and the first word of stdout. `pending running queued waiting in_progress` keep waiting; `success passed pass` pass; any other word, empty output, a non-zero exit, a push error, or the deadline is `fail`. The `log` command output is appended to the text. A pass also needs the checked commit sha as a word in that first line (`success <sha>`), so a stale pipeline cannot pass a new commit.
- `lng ci-allow --run R --quote "<their words>" [--unit U]` stores the quote once per run, then calls `gate.resume` for every unit of the run whose verdict is `manual-pending` because of a CI check.

### Parallel checks

Spec 5, `parallel: N`. `run_checks` is the one place that knows about it, so the gate, `lng recheck`, `lng merge` and `lng final` all get it.
- `light(check)`: a local check without `heavy` and without `services`. With `parallel` over 1 and at least two light checks selected, `run_together` runs them first on a thread pool of N; the other checks follow one at a time, in their order. With one light check, or without the key, the run is the old loop.
- `Group` holds the running commands of the light checks. `shell(..., group)` registers the process, which leads its own session; the first failed check calls `group.stop()`, which kills every process group and any that registers later. A check that has not started returns without running.
- A killed check has no row: it neither passed nor failed. So the rows are the checks that finished before the failure, in the order of `checks`, then the failed one, last: `results[-1]` is the failure for every caller, as in the sequential run. Only the first failure is reported.
- The log is written under one lock, one block per finished check, in the order they finish.
- A kept pass (`cache`, spec 5 `pure`) is taken inside the group like anywhere else and runs nothing.
- `runners.Busy` cannot come from the group: only `heavy` checks take the machine lock.
- `adapter.validate`: `parallel` is a whole number from 1 (`true` is not a number here).

## Test-first split in the graph

- `lng merge` on a `kind: tests` unit does not merge. It sets status `handed-off` with the checked `head`.
- An edge from a handed-off tests unit counts as satisfied. `graph.base_for` gives the implementation unit a base that contains the integration tip and every handed-off tests head (fast-forward when possible, otherwise a synthesized merge commit under `refs/lng/<run>/<unit>-base`). The contract lists them in `tests_from`.
- When the implementation merges, its handed-off tests units become `merged` too.
- A handed-off tests unit can be reopened with `lng retry` (survivors, re-approval); the implementation then waits (`waiting-tests`, set by integrity) and gets a new base through `lng retry`.

## Services — `services.py`

- `ensure(ctx, check)` → `None` or a problem text (the check fails red). For each service in `check["services"]`: run `health`; if unhealthy, take `~/.cache/lng/services/<name>-<hash of health>.lock` (flock, bounded wait), re-check, run `up`, write `<key>.json` (name, health, `down`, `timeout`, `cwd`, time), poll `health` until `health_timeout`. The key includes a hash of the health command, so two projects with the same service name do not share one record. A failing `up` writes no record and keeps an older one. `up` and `down` must return promptly with output redirected (a backgrounded daemon holding the pipe stalls until the timeout). A health timeout keeps the record, because `up` did run.
- A service that is already healthy is never recorded, so `lng services stop` never touches it. Known limit: if lng started a service, a person stopped it and something else started it again, `stop` stops that one too.
- Adapter keys per service: `up`, `health` (required), `down`, `timeout` (seconds for `up` and `down`, default 300), `health_timeout` (default 60), `shared`.
- `lng services status` lists services lng started and their health. `lng services stop [--name N]` runs the recorded `down` in the recorded cwd (or `LNG_HOME` if that worktree is gone) under the same lock, then removes the record. A failed `down` or a missing `down` keeps the record and exits 1.
- `bootstrap(ctx)` → `None` or a problem text. Entries are `{when, cmd, creates, ...}` (a dict or a list), run in `ctx["root"]`. With `creates`: runs when that path is missing and `when` matches a tracked file of the worktree (`git ls-files`; no `when` matches always); after the command `creates` must exist. This is the case for a fresh worktree: after `npm ci` is needed, `package-lock.json` is tracked but is not in the unit's diff, so matching changed files would never fire. Without `creates` there is no way to know whether it ran, so it runs only when a changed file of the unit matches `when`. Bootstrap timeout is 1800 s.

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
| `integrity_static.py` | the catalog's static line rules (tests, code and harness classes), deleted tests, assertions, snapshots |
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

- Profiles with the `python-ast` parser (Python): every new function is a declaration whose body is one not-implemented raise (or `...` under `@overload`/`@abstractmethod`); module and class statements are imports, docstrings, annotations, literal constants, type aliases, `TypeVar`/`NewType`/`auto`/`field`, `if TYPE_CHECKING:` imports. Every base function (by qualified name and position), base statement and class header survives unchanged.
- Other profiles: the head file is cut into statements at `{`, `}` and `;` after comments and the pack's `erase` patterns are blanked. A stack of blocks (`functions`, `containers`, `records` regexes) decides what an added statement may be: inside a function body only a stub form; in a container or at the top only `declarations`; in a record anything but a `computed` value. A new function body without a stub form is red. Removed lines are red.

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
- Symbol ranges per profile (`symbols`, a capability): `python-ast` through the stdlib `ast`: the chain of enclosing defs and classes, kept from the outside in while every name is listed, so a private class or function is never named; `braces` (node, rust built-in) through the pack's `functions`, `containers` and `records` patterns and brace matching, best effort; cargo-mutants reports the enclosing function itself (`function.function_name`). A mutant that cannot be mapped is treated as outside the interface, so nothing leaks to `T`.
- Run state: `gate.evaluate` calls `integrity_blind.run_state_hits` for every unit, right after `structure`. A tool call that touches the run directory (other than reading its own contract) or runs an orchestrator `lng` command is red. It is best effort: a script that writes there without naming the path is not seen. Spec 9.8 lists the other known gaps.

## Language profiles — `packs.py`, `packs/<language>/*.json`

A profile (formerly a pack) holds the syntax and detection data of one language: `node`, `python`, `rust`. It names no framework the core has to know; tools appear only as data. Frameworks and engines are not profiles: Unreal ships as the example adapter `docs/examples/unreal.lng.json`.

`packs.load_pack(name)` merges every JSON file in `packs/<name>/` under its file stem: `packs/python/setup.json` → `pack["setup"]`, `packs/python/tests.json` → `pack["tests"]`. The adapter's `tests.static` names the profile whose `tests.json` applies.

- `setup.json` (setup owns it): `detect.markers` (file names or globs), `detect.scripts` (`{file, key}`: a JSON manifest whose named scripts a check's `{"script": ...}` detect rule reads), `commands` (tool words → the profile's `when` for a CI command), `command_forms`, `when`, `checks` (presets with `{prefix}`/`{run}` and `detect` rules), `prefixes` and `managers` (lock file → run prefix and a bootstrap entry), `bootstrap`, `lanes`, `tests` (masks, run, report, static).
- `command_forms`: how the language's commands look in CI and docs, merged over all installed profiles (also when none is detected): `check_words` and `suite_words` (tool names that make a command a check or a suite), `noise` (regexes of install and setup commands), `wrappers` (leading words stripped before naming a command, such as `uv run`), `script_runners` (tools whose second word is a script name), `interpreters` (a script path follows them), `skip_dirs` (folders never searched for markers). The generic words (`test`, `lint`, `build`, `sudo`, `curl`, `docker`, ...) stay in `setup.py`.
- `tests.json` (integrity owns it): report format, runnable and source masks, stub forms and markers, load-error patterns, `test_def`/`assertion`/`mock` patterns (with the `python-ast` parser: `assert_calls`, a regex on called names, and `same_value_asserts`, calls that compare their first two arguments), comment and quote forms, declaration patterns (`erase`, `prefixes`, `functions`, `containers`, `records`, `declarations`, `computed`), `raise_at`, `harness` and the mutation binding. `load_pack` adds `profile` (the folder name) to the `tests` part, so a bare tests dict still names its profile. The static line rules are practice entries now (Practice, below).
- Syntax capabilities (`packs.py`): `parser: "python-ast"` means the stdlib `ast` parses the profile's `.py` files (exact stubs, assertions, mutants; `packs.parses(pack, path)`); `symbols` is `python-ast` or `braces` (the declaration patterns and brace matching). A profile without them gets the generic line and brace handling.

## Practice — `practice.py`, `practice_format.py`, `practice_engines.py`, `practice/`

The anti-pattern catalog of spec section 13. `adapter.py` and `graph.py` import `practice` directly, so it is effectively core, not an optional module. Ticket 15 holds the format, the layers and verify; the gate step, the index and the other engines plug into the functions below.

- Layers: the base layer `plugins/lng/practice/` (ids `lng.`) and the project layer `<project>/.claude/lng/practice/` (ids `project.`). `practice_format.discover(dir)` takes every `*.md` under the dir except `README.md` and anything below a directory whose name starts with `_`.
- `practice_format.parse_entry(text, layer, source)` → `(entry, errors)`. The frontmatter is one JSON object between `---` lines; the body has exactly the sections `## Problem`, `## Before`, `## After`, `## Checklist` (headings inside a fence do not count). `Before` and `After` hold one or more fences, each with one relative `file=<path>` in the info string. The entry is the frontmatter plus `layer`, `source` (`base/<rel>` or `project/<rel>`), `text`, `hash` (sha256 of the text) and `sections` (`Problem`, `Checklist` as text; `Before`, `After` as `[{file, lang, text}]`).
- Field rules (`_fields`): required `id title languages paths severity engine origin occurrences`, optional `exclude rule justification integrity`, nothing else. `languages` is `["any"]` or profile names; `severity` is `error`, `warn` or `review`; `engine` is `pattern`, `structural`, `command` or `review`, with the rule shape of `practice_engines.validate_rule` (`pattern {regex, flags?}`, `structural {language, rule}`, `command {cmd, parse}` with groups `file line msg`, `review` no rule and severity `review`); `origin` a string or a list of strings; `occurrences` a positive count, below 2 only with a `justification`; `integrity` `{files: tests|code|harness, name}` (lowercase kebab) on a pattern entry only. A pattern `regex` that is an object needs every key to be a profile in `languages` (any profile for `["any"]`).
- `practice.load_layers(project_dir=None, base_dir=None)` → `(entries, errors)`. Every caller fails on any error: an invalid file is never skipped. Ids are unique across both layers.
- Languages: `practice_format.profiles()` maps profile names to `tests.sources` of the packs (`packs.load_pack(name)["tests"]["sources"]`). `languages_of(path)` and `applies(entry, path)` take a file or a mask (a unit scope). A file (no `*` or `?`; a `[` is literal) is matched by the globs; a mask only has to `common.overlap` them, so `src/**` matches every language. `exclude` applies when it matches the path or the mask text.
- Adapter: `practice.validate_adapter(section)` is called from `adapter.validate`: `practice.off: [{id, reason}]` (reason required, id a base entry) and `practice.require: [pattern|structural|command|measures]` (`measures`: a skipped measure is red, see Measures below). `practice.resolve(entries, adapter)` drops the off base entries. `adapter.DEFAULT_HOLD` (`.claude/lng.json`, `.claude/lng/practice/**`) is added to `lanes.hold` in `lane` and `planned_lane`; an adapter cannot remove it.
- `practice.check_project(project_dir, adapter)` → `(entries on, errors)`: both layers valid and every project entry verified (a skipped entry of a required engine is an error). `lng adapter check <path>` takes the layer from `<adapter dir>/lng/practice`; `lng plan` takes it from the integration worktree, before it writes anything.
- Run copy: `practice.copy_to_run(run_dir, entries, adapter)` writes `runs/<run>/practice/base/...`, `project/...` (read-only, off entries left out) and `off.json`, replacing an older copy. `practice.load_run(run_dir)` → `(entries, errors)` of that copy: the gate (`practice_gate.py`) and the contract (ticket 18) read the run's rules from it, never from the worktree.
- Engines (`practice_engines.py`): `register(engine, fn, version)` adds a scanner `fn(entry, root, files, applies)` → `{"status": "ok"|"skipped"|"error", "reason"?, "findings": [{file, line, text, msg?}]}`. `scan(entry, root, files, applies, classified=None)` dispatches; an engine without a scanner is `skipped`, never a pass. It first splits `files` with `classify(root, files)` → `(readable, skipped)`: symlinks, files over `MAX_BYTES` (1 MiB) and files with a NUL byte are skipped; a missing path or a directory (a submodule) is in neither list. The scanner gets only the readable files the entry `applies` to, and the result gets `skipped_files`, the count of skipped files the entry applies to. Lines are split on `\n` only (`split_lines`), as tools count them. `text` is always the source line at `file:line` (what a finding key and a suppression look at); `msg` is the tool's message.
  - `pattern` `{regex, flags?}`: a line regex in-process. `regex` is a string, or `{profile: regex}`: `pattern_regexes(rule, path)` gives a file the regexes of the profiles `languages_of(path)` names, and a file of no listed profile is not read. Version 3.
  - `structural` `{language, rule}`: `ast_grep()` finds `ast-grep`, or `sg` only when its `--version` names ast-grep (on Linux `sg` is usually shadow-utils). It runs `ast-grep scan --inline-rules <json> --json=stream <files>` in chunks of 200 files, cwd = root; the inline rule is `{"id", "language", "severity": "warning", "message", "rule"}` as JSON (valid YAML). `parse_structural(output, root, files, rule_id)` reads one JSON match per line; `range.start.line` is 0-based. No tool → `skipped` `ast-grep not installed`. Output that is not a JSON match, a nonzero exit without a match, or a timeout → `error`. The format comes from the ast-grep docs; it has not been run against a live ast-grep here.
  - `command` `{cmd, parse, timeout?}`: `runners.shell(cmd, root, timeout)` (default 600 s, stderr merged into stdout). `parse_command` applies `parse` (`search`) to every output line; a line without a match or with a non-numeric `line` is ignored. Paths are normalized (`./`, absolute under root) and only eligible files are kept. Exit 126/127 with nothing parsed (the shell could not start the tool) or an `OSError` → `skipped`; a timeout → `error`; a nonzero exit with nothing parsed → `error`, with or without output (a crashed linter is never a clean pass). A nonzero exit with parsed lines is `ok`, even when the filter drops them all.
- Whole-tree scan (`practice_scan.py`): `tracked_files(root)` is `git ls-files -z` when `root/.git` exists (a dir, or a worktree's file); otherwise a walk that skips `SKIP_DIRS` (`.git .hg .svn node_modules __pycache__ .venv venv .tox .mypy_cache .pytest_cache .ruff_cache`) and lists directory symlinks without following them. `scan_all(entries, root, adapter, files=None, known_ids=())` → `{id: result}` for every mechanical entry (review entries are left out): `classify` runs once for all entries, a `skipped` scan of an engine in `practice.require` becomes `error`, and suppressions are applied. Every result has `findings`, `suppressed` and `skipped_files`. The caller picks the entries (practice.off applied; the gate passes only verified ones).
- Suppressions (`practice_suppress.py`, spec 13.6): `collect(root, files, known)` reads every readable file for `lng-allow:`. A marker is valid when the next word is a known id and some reason follows (comment closers such as `*/` and `-->` are stripped first). Known ids are the scanned entries, the `practice.off` ids, `known_ids` (the gate passes every catalog id, so a marker for an entry it does not scan, an unverified one say, is not malformed) and `lng.suppression-without-reason`. Any text that holds the marker counts, prose and string literals included: the baseline keeps old ones from being red. `apply(results, allows)` moves a finding to `suppressed` when its line or the line before has a valid marker for its entry. A malformed marker suppresses nothing and is one finding per line of `lng.suppression-without-reason` (`msg` says what is wrong), added to that entry's result when it was scanned, or to a result with `"builtin": True`. Those findings are not themselves suppressible. When the entry is among the scanned ones, `scan_all` keeps only the malformed markers in files the entry applies to (its `exclude` drops `**/*.md`, lock files and the catalog); when `practice.off` names it, none; otherwise every file, as the builtin result. Foreign suppressions without a reason are the entry's own pattern findings, suppressible like any other.
- Verify: `practice.verify(entries, require=())` → `(results, ok)` with each result `{id, status: pass|fail|skipped|review, reason?}`. Each side runs in its own scratch dir with the examples at their `file=` paths: `Before` needs a finding, `After` none, and an example outside the entry's own `paths`, `exclude` or `languages` fails with that reason. `review` entries are not verified. Pass and fail are cached in `$LNG_HOME/practice/verify/<sha256>.json`, keyed by the engine, its `version`, the entry text and the profile table; `skipped` is never cached. `practice.verified(entry)` answers from that cache for the gate. A scanner `error` on either side is a verify `fail` that is not cached (it may be transient).
- CLI: `lng practice show <id>`, `lng practice for <paths...> [--json]` (practice.off applied; severity `error`, `warn`, `review`, then id), `lng practice verify` (both layers; exit 1 on a fail or a required skipped engine); with `--file`, one draft file, see the ledger below. Each takes `--root` (default `.`) for the project layer and the adapter at `<root>/.claude/lng.json`.

### Gate step — `practice_gate.py`

Ticket 17, spec 13.5. `gate.evaluate` calls `practice_gate.check(ctx)` right after the lane, before `services.bootstrap`, test integrity and the adapter's checks, for every agent type and on `gate.resume` (`lng recheck`). It returns a problem or `None` and writes `practice` into the verdict. `ctx["practice_memo"]` keeps the result for the head, so one stop computes it once.

- Entries: `practice.load_run(run_dir)` (an invalid copy is red: never a pass), `practice.off` applied (the run's `off.json` and the adapter snapshot), severity `error` and `warn` only, and not the ones test integrity owns (`integrity_static.owned`: `integrity.files` `code` or `harness`, or `tests` with `tests.static` in the adapter). No run copy, or no entries, is a no-op with no `practice` key. Each entry goes through `practice.verify` (cached by content hash, so only a new entry costs anything): `pass` is scanned; `fail` is not scanned and is listed in `unverified` (a catalog problem, not red); `skipped` is listed in `skipped`, and red when its engine is in `practice.require`. `known_ids` for suppressions is every run-copy id plus the off ids.
- Files: `git ls-tree -r -z --name-only` at the head and at the base, never a walk; a git failure is red, never an empty list. The head is scanned in the worker's worktree (the structure checks guarantee it is clean). The base is scanned in `integrity_run.scratch(root, base, with_git=True)`: a detached worktree, because `git archive` drops `export-ignore` paths and expands `export-subst`, and the base would then differ from a checkout.
- Base cache: `$LNG_HOME/practice/base/<base sha>-<digest>.json` (atomic `common.save`), with `digest(entries, off_ids)` over the run copy's `(id, hash)` pairs, the off ids, `practice_engines.VERSIONS`, the profile table and `MAX_BYTES`. It holds the raw base results (not keys: the rename map depends on the head). It is written only when every result is `ok`, and a hit needs every scanned id in it; otherwise the base is scanned again.
- Finding key: `(id, path, text, n)`: the path of a base finding mapped to the head through `git diff -M --name-status -z <base> <head>` renames, the line text with whitespace collapsed, and `n` the occurrence index of that text among the entry's unsuppressed findings in that file, by line. No line number, so moved and re-indented code is not new. Git's rename detection needs 50% similarity: a small file that is renamed and heavily edited reads as deleted and added, and its findings are new.
- Test stubs: in a `kind: tests` unit, new findings of `lng.stub-left` (`STUB_ID`) in the unit's `interface` files are dropped from `new` and counted in `stubs` (`test_stubs`).
- Red: a new key of a `severity: error` entry, or a malformed `lng-allow` marker (`lng.suppression-without-reason`, from a `"builtin": True` result when the catalog lacks the entry). Reason `practice: <id> at <file>:<line>: <text>` (text cut to 200 characters) for the first by file, line, id, plus `(+N more)`; evidence: up to 5 findings (`<id> <file>:<line>: <text>` and the tool's `msg`), then for each entry among them its `Problem` (for `lng.suppression-without-reason` also the marker form) and first `After` example, then the not-checked line. A scanner `error` at the head or the base is red with its reason. `warn` is only counted here; the ratchet is in `practice_measures.py`.
- Ratchet data: `ctx["practice_counts"]` = `{warn: {id: {base, head}}, suppressions: {base, head}}`, set before the red return and only for entries whose scan is `ok` at both the head and the base. `warn` counts unsuppressed findings per `warn` entry. `suppressions` counts findings under a valid `lng-allow` plus findings of `lng.suppression-without-reason`. No entries means no key.
- Verdict `practice`: `{new: {id: {severity, count}}, base: {id: count}, fixed: {id: count}, suppressed: {id: count}, skipped: [{id, reason}], unverified: [{id, reason}], base_cache: "hit"|"miss", seconds}`, plus `stubs: count` when a tests unit's stubs were dropped. `base` counts head findings whose key is at the base (inherited, not the worker's: the count `lng final` reports, spec 13.5 step 5); `fixed` counts base keys gone at the head; `suppressed` counts head findings under a valid marker. An invalid run copy gives `{errors: [...]}` instead.
- `lng collect` adds one line `<unit>: practice: Not checked (...)` after its usual output for any verdict whose `practice` has `unverified` or `skipped` entries, so the orchestrator sees catalog problems on a green unit too. The red block between the `---` lines is unchanged.
- Cost on this repository (73 tracked files, one base entry): about 0.08 s cold (verify, base worktree, both scans) and 0.03 s with the base cached. The full base catalog: see Cost below.

### Measures — `practice_measures.py`

Ticket 20, spec 13.8.

- Adapter `measures: {name: {cmd, parse, better, tolerance?, when?, timeout?, runner?}}`, validated by `adapter.validate_measures`. `name` is plain (`[A-Za-z0-9][A-Za-z0-9._-]*`) and not `suppressions`, so it cannot collide with a built-in. `parse` must compile and have a `value` group. `better` is `lower` or `higher` (required). `tolerance` is a number ≥ 0 (default 0) or `"N%"`. `when` is `gate` (default) or `final`. `timeout` is in seconds (default 600). `runner` is any check runner except `manual`. No other keys. `practice.require` also takes `measures`.
- A run is `runners.run_one` with `{cmd, timeout, runner}`. The value is `re.search(parse, output, re.M)`, its `value` group as a float. A non-zero exit (127 is reported as `command not found`), a timeout, `pending`, a busy heavy lock, no match, or a group that is not a number all give `skipped` with the reason. Even with a parsed value, a failing exit is skipped.
- Base: `$LNG_HOME/practice/measures/<base sha>-<digest>.json` holds `{base, measure, value}`. The digest is sha256 over `cmd`, `parse`, `runner` and `timeout`; `better`, `tolerance` and `when` do not change the value. Only a parsed value is written. All misses run in one `integrity_run.scratch(root, base, with_git=True)`. A measure skipped at the base does not run at the head.
- Compare: lower-better is worse when `head > base + allowance`, higher-better when `head < base - allowance`. A number is absolute; `"N%"` is N percent of `|base|`, so it is 0 at base 0.
- Gate: `check(ctx)` runs right after `practice_gate.check`, before `services.bootstrap`. It builds the built-in rows from `ctx["practice_counts"]` (`warn:<id>` per warn entry, and `suppressions`, both tolerance 0 and better lower). It then runs the `when: gate` measures at the unit's base and at the head in the worker's worktree. It writes the verdict's `measures`. Red: every `worse` row, and every `skipped` row when `practice.require` has `measures`. The reason is `measure <name>: <base> → <head> (better: lower, tolerance <t>)`, or `measure <name> could not be measured, and practice.require lists measures: <why>`, for the first by measure name (built-ins `suppressions` and `warn:<id>` sort among them), then `(+N more)`. The evidence is the whole table.
- Verdict `measures`: `{name: {base, head, status: pass|worse|skipped, reason?, base_cache?: hit|miss, builtin?: true}}`. A skipped row has `base` and `head` null where nothing was measured.
- Final: `final(root, base, head, adapter, run_dir, run)` runs the `when: final` measures, with the run's `start` as the base and the integration worktree as the head. It runs local runners only, like the integration checks (the rest are skipped), then `git reset --hard` and `clean -fdq` the worktree. `lng final` saves `measures` in `final.json`, makes the verdict red on a worse row (or a skipped one when required), and after the `final:` line prints the table (`name base head verdict`) and the red reason. Built-ins do not run in final.
- Setup: `propose()` adds `complexity` (`lizard -i -1 ...`; the value is the summary's warning count: functions over lizard's thresholds) and `duplication` (`jscpd --gitignore --reporters console .`; the value is the first percentage of the Total row, tolerance 0.1), each only when `shutil.which` finds the tool, both `when: final`. Neither tool has been run here: the commands and regexes follow their documented console output. `calibrate(root, measures, skip)` runs each local measure twice in a throwaway worktree at HEAD. A missing command is `requires`; different values or outcomes are `flaky`; no value is `fails`. Each of these moves the measure from `measures` to `excluded_measures`, and `lng setup calibrate` prints a `measure <name>: ...` line per measure.
- Known limits:
  - The head runs in the worker's worktree, with its ignored files (`node_modules`, `.venv`), and the base scratch tree lacks them. A command that reads ignored files therefore sees more at the head, so the proposed commands skip `.git`, `node_modules`, `.venv`, `target`, `dist`, `build`, `vendor` and the other `practice_scan.SKIP_DIRS` (lizard `-x`) or gitignored paths (jscpd `--gitignore`).
  - Gate measures run before `services.bootstrap`, so a tool that needs installed dependencies is skipped at the base.
  - With the suppressions measure at tolerance 0, a worker can no longer add a reasoned `lng-allow` without removing another. A new suppression goes through the person: a commit on the integration branch moves the base.

### Index and retrieval — `practice_index.py`

Ticket 18. The derived index of spec 13.9; the markdown files stay the only source of truth.

- Path: `$LNG_HOME/practice/<digest>.sqlite`. `practice_index.digest(entries)` is sha256 over `SCHEMA_VERSION` and the sorted `(source, hash)` pairs of both layers (before `practice.off`). A changed, added or removed entry gives a new digest and so a new file; old files are left in place (several projects share `$LNG_HOME`).
- Schema: `meta(schema_version, digest)`; `entries(id, title, severity, engine, layer, source, hash, fields, problem, checklist, before, after)`, with `fields` the frontmatter as JSON and `before`/`after` the example lists as JSON; `entries_fts` FTS5 over `title, problem, checklist, examples` (Before and After texts), `tokenize = 'unicode61 remove_diacritics 2'`, `id` unindexed.
- `open_index(entries, force=False)` → `(connection, None)` or `(None, reason)`. It opens the file read-only and checks the `meta` row; when the file is missing, stale, corrupt or `force` is set, `_build` writes a temp file in the same dir and renames it over the path. The reason is set when FTS5 is unusable (`LNG_NO_FTS=1`, no `sqlite3` module, `CREATE VIRTUAL TABLE ... fts5` fails) or the file cannot be written or opened; callers then scan the loaded entries and `notice` prints one line on stderr (stdout stays parseable with `--json`).
- `catalog(entries)` returns the entries as the index stores them (fields, layer, source, hash), or `entries` in the scan. `lng practice for` filters that list with `practice.entries_for`, so the index and the scan give the same result by construction.
- Search: `terms(query)` takes the unicode61-like tokens (`[^\W_]+`, lowercased, Latin diacritics removed; Cyrillic `ё`/`й` are kept, as unicode61 does). Each term is a prefix and an entry must hold all of them: FTS5 `"t1"* AND "t2"*`, ordered by `bm25`, then id. The scan (`search_scan`) matches the same set and ranks by the total count of matched tokens, descending, then id. No raw text reaches `MATCH`; an empty query finds nothing.
- CLI: `lng practice search <words...> [--json]` (practice.off applied, as in `for`), `lng practice index` (forced rebuild; prints the path and the count; exit 1 with the notice when there is no FTS5). Both take `--root`. `practice.register` calls `practice_index.register(ps)`; `practice_index` imports `practice` only inside its commands.
- Contract: `graph.contract` (used by `lng next` and `lng retry`, so a retry keeps the same key and its attempt count) adds `practice: {entries: [{id, title, severity, after}], more: [ids]}`: `practice.entries_for(practice.load_run(run_dir), unit.scope)`, the first `PRACTICE_CAP` (24; 12 until ticket 19, when the base catalog's error entries alone filled it and pushed every project entry into `more`) with the first `After` example cut to `AFTER_LINES` (40) lines plus a `... (N more lines)` line, the rest as ids in the same order. An invalid run copy stops the command. `agents/worker.md` step 4 tells the worker to read it; the dispatch prompt is unchanged.
- Final: `lng final` adds `checklists: [{id, severity, title, checklist}]` to `final.json` for every run entry that applies to a changed file still present at the head (`changed_files(start, head)`), one per id, sorted by id, and prints them after the `final:` line, green or red.

### Base catalog and static rules — `practice/*.md`, `integrity_static.py`

Ticket 19, spec 13.11 and 9.4. The base layer holds 17 entries (16 mechanical, all `pattern`, and `lng.fixed-loopback-port`, `review`). `tests/test_practice_base.py` scans each `Before` fence alone (one finding at least), the `After` fences (none), and a table of planted lines per entry, precision cases included.

- Static rules of test integrity: `integrity_static.catalog(run_dir, adapter)` → `(entries, errors)`: the base layer, overlaid by the run copy (`practice.load_run`) when `runs/<run>/practice` exists; an id is dropped only when the copy's `off.json` or the adapter's `practice.off` names it, so a copy planned before an entry existed still applies the base one. An invalid copy is an error (`static_catalog`, red), never an empty rule list. `rules_for(pack, files, entries)` → `[(integrity.name, regex)]` for the pack's `profile`: a per-profile regex by that key, a string regex when `languages` has the profile or is `["any"]`. `line_rules` (`tests`), `code_hits` (`code`, `harness`) and the harness pass over test sources in `hits` use it, with the same file selection, added lines and `code_part` as before. Without `entries` they read the base layer.
- `integrity_static.owned(entry, adapter)` is the one place that decides whether the whole-tree step leaves an entry to test integrity.

Cost: `practice_scan.scan_all` with every mechanical base entry, the pattern engine only, the file list from `git ls-files`, median of three warm runs on an Apple silicon laptop (Python 3, stdlib). `common.glob_re` is cached (`lru_cache`), which cut the client scan from 0.70 s to 0.57 s (on 8e17ca8; three runs on the merged tree gave 0.57–0.69 s): `applies` compiled every glob of every entry for every file.

| Repository | Files (readable) | Scan |
|---|---|---|
| `adam-ai-client` at `eaea11bc` | 435 (402; 33 binary) | 0.62 s |
| lng at `47af23f` (this branch) | 94 (94) | 0.15 s |

Findings per entry (whole tree, before any baseline; `owned` entries included, though the gate leaves them to test integrity):

| Entry | Severity | client | lng |
|---|---|---|---|
| `lng.code-imports-tests` | error | 0 | 0 |
| `lng.debug-output` | warn | 7 | 0 |
| `lng.empty-catch` | error | 3 | 0 |
| `lng.focused-test` | error | 0 | 0 |
| `lng.ignored-failure` | error | 0 | 0 |
| `lng.secret-literal` | error | 0 | 0 |
| `lng.skipped-test` | error | 1 | 9 |
| `lng.sleep-in-tests` | error | 10 | 5 |
| `lng.stub-left` | error | 0 | 0 |
| `lng.suppression-without-reason` | error | 5 | 48 |
| `lng.test-catch-all` | warn | 4 | 0 |
| `lng.test-framework-in-code` | error | 0 | 5 |
| `lng.test-outcome-hook` | error | 0 | 3 |
| `lng.test-trivial-assertion` | error | 0 | 0 |
| `lng.todo-without-ticket` | warn | 0 | 1 |
| `lng.wait-without-timeout` | error | 0 | 1 |

Tuning from the client: `lng.secret-literal` had 6 hits, all Cyrillic fake passwords in Rust test modules, so an assigned value must be ASCII (0 now); `lng.debug-output` dropped `eprintln!` (the client's logger writes with it). The rest are real instances of their class on legacy code; only new ones are red: an `error` entry in the practice step, a `warn` entry through the built-in ratchet (`warn:<id>`, tolerance 0, ticket 20). So `warn` marks an entry whose old findings may stay, not one whose new findings pass; the gate and measure fixtures that print or leave a TODO turn `lng.debug-output` and `lng.todo-without-ticket` off. `lng.suppression-without-reason` finds 48 bare `# noqa: E402` (and similar) in lng's own tests, which is the rule as specified (13.6), so new lng code gives the reason. `lng.test-framework-in-code` finds 5 lines in lng's own integrity code that name `unittest`: the reason the `code` class is never scanned over the whole tree. The one `lng.todo-without-ticket`, the one `lng.wait-without-timeout` and four of the five `lng.sleep-in-tests` are planted lines in the case table of `tests/test_practice_base.py`, inside string literals: the pattern engine reads lines, not syntax.

### Ledger and proposals — `practice_ledger.py`

Ticket 21, spec 13.10. `gate.finish` calls `practice_ledger.record(ctx, v)` once, right after `evaluate` and before the exhausted suffix is added, so every attempt of one red has the same signature. `record` never raises: any exception (no `sqlite3`, an unwritable or corrupt ledger, no git) is one `{"ledger": "error", unit, why}` line in `gate.log` (itself guarded), and the verdict is unchanged.

- File: `$LNG_HOME/ledger.sqlite`, shared by every project and every gate process. Each write opens a connection with `timeout` and `PRAGMA busy_timeout` of 3 s, `journal_mode = WAL`, autocommit, and inserts in one `BEGIN IMMEDIATE` transaction; the WAL switch, the DDL and the transaction are retried on "locked" (creating the file is the race the busy handler does not cover) until one deadline of 6 s per write, so a stuck writer delays the hook by seconds, not minutes.
- Table `observations(project, run, unit, attempt, kind, signature, hash, example, evidence, entry_id, count, at)`, unique on `(project, run, unit, attempt, kind, hash, entry_id)` with `INSERT OR IGNORE`, so a replayed stop adds nothing. `kind` is `red` (the verdict's reason; `example` is the reason cut to 500 characters, `evidence` its evidence cut to 1500; `entry_id` is the rule that gave it: the entry when the reason is the practice step's, `ctx["practice_memo"]`'s, or `measure:<name>` when the reason holds a `worse` or `skipped` row's reason of `v["measures"]`, ticket 20) or `finding` (one row per entry id in the verdict's `practice.new`, green verdicts included, with signature `practice: <id>`, `entry_id` and the new `count`). `hash` is the first 12 hex characters of sha256 over the signature alone.
- Project key: the integration repository's oldest root commit, the last line of `git rev-list --max-parents=0 <unit base>` run in the contract's `forbidden_roots[0]` (the integration worktree; `ctx["root"]` is missing on early structure reds). It is the same for every worktree, run and clone, and survives a moved checkout; `propose` and `draft` take it from `--root`'s `HEAD`.
- `signature(text)`: removes, in this order, quoted strings and identifiers (`` `..` ``, `'..'` not inside a word, so apostrophes stay, `".."`, `«..»`, `“..”`, `‘..’`), URLs, paths (a token with `/` or `\`, or `name.ext` with a 1–8 character extension, either with `:line[:col]`), UUIDs, hex runs of 7–64 characters holding a digit, then every digit run, inside words too (`python3` gives `python`); whitespace is collapsed. A dotted name whose last part looks like an extension (`obj.attr`, `project.todo`) goes as a file name; one whose last part has a hyphen (`lng.stub-left`) stays. Coverage never depends on that: it goes through `entry_id`. An empty signature is not recorded.
- `proposals(entries, rows, minimum)`: `red` rows of the project whose hash is not covered and not a process red, grouped by hash, kept when they span `minimum` distinct `run/unit` pairs; `{hash, signature, count (rows), units, examples (up to 3 distinct reasons with unit, attempt, evidence)}`, by unit count descending, then hash. Covered: a hash with any row whose `entry_id` is an existing entry or a `measure:` name (the measure already holds it), or a hash named as `ledger:<hash>` in an entry's `origin`. Process reds (the structure messages `not_git in_integration no_base dirty no_commits outside run_state tree_moved` in both languages, and `bootstrap failed`) are recorded but never proposed: no catalog entry can catch them.
- `similar(entries, text)`: `practice search` ANDs its terms, so each term of the signature (3+ characters, up to 16) is searched alone, through the FTS index or the scan; the entries are scored by terms matched, then summed rank, then id; the top 3.
- CLI (wired in `practice.register`, which adds `--root`): `lng practice propose [--min 2] [--json]`, each proposal plus `similar: [{id, title}]` (practice.off applied). `lng practice draft <hash> --out <file> [--force]` writes a skeleton for a proposal (any unit count): id `project.ledger-<hash>`, `origin: ["ledger:<hash>", "<run>/<unit>"...]`, `occurrences` the row count, engine `pattern` with a never-matching regex `(?!)FILL...`, `FILL` placeholders, and the examples quoted in `Problem`. It parses, so verify gives the reason: `Before: no finding`. `lng practice verify --file <file>` (`practice_ledger.verify_file`) parses the file as a project entry, refuses an id another file of the layers uses (the file itself, when it is in the layer, is not a clash), and runs `practice.verify` on it: exit 0 only on `pass` (or `review`), else `refused: ...` and exit 1. Both layers must load, as for every `lng practice` command.
- The graph skill's End step 2: after a green `lng final`, `propose`, `draft` to a file outside the run state, fill, `verify --file`, then a `tests: none` unit with scope `.claude/lng/practice/<name>.md` that comes back `hold` (lane hold by default), so the person approves the entry.

## Setup placement — `setup.py`

Spec 7. `finalize(adapter, results, files, final_secs, hook_secs)` drops what calibration excluded and calls `place(final, timed, files, final_secs, hook_secs)`; `timed` holds the seconds of the checks that ran here and passed twice (the slower of the two runs).
- `final`: checks are visited from the fastest. One slower than `final_secs` becomes final when every tracked file it watches (`when`, or every file for a check in `always`) matches the `when` of a strictly faster check that is not final, or such a check is in `always`. The files are `adapter.tracked_files(root)`, not mask algebra: masks that only overlap do not guard a path. A check that watches no tracked file stays.
- `defer`: while the timed checks that are neither final nor deferred sum over `hook_secs`, the longest gets `defer`.
- Untimed checks (manual and remote runners, `--keep`) guard nothing and count for nothing. `None` for a threshold switches its step off.
- `report` prints each passing check as `<name>: ok (<secs>s) <gate|deferred|final>[, heavy][, parallel]`, then `parallel: N (...)` or `parallel: off (...)`.
- `parallel`: `calibrate_checks` runs every check once alone, then `together_runs` makes the second run of the light ones that passed inside `heavy_secs`, all at once in the same worktree. One that fails there runs alone again: a pass puts it in `disturbed`, a failure makes it `flaky` like any check whose two runs differ. Their time is the run alone, since the time beside others is inflated. `finalize` sets `parallel` to the number of proven light checks left in the adapter, at most `os.cpu_count()`, when nothing was disturbed and that number is over 1; with a disturbed check it removes a `parallel` the proposal carried. With fewer than two light checks there is no together run and the key is left as it came.

## Tests

`plugins/lng/tests/fixture.py` builds a throwaway repo with an integration worktree, writes the adapter outside the repo, and drives the CLI as a subprocess with `LNG_HOME` in a temp dir. One test file per module: `test_<module>.py`. Run all: `cd plugins/lng && python3 -m unittest discover -s tests -t tests`.
