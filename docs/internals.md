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

## Packs — `packs.py`, `packs/<stack>/*.json`

`packs.load_pack(name)` merges every JSON file in `packs/<name>/` under its file stem: `packs/python/setup.json` → `pack["setup"]`, `packs/python/tests.json` → `pack["tests"]`. Setup owns `setup.json` (detectors, check templates, lanes); integrity owns `tests.json` (report parser, static rules, stub forms, mutation binding). The adapter's `tests.static` names the pack whose `tests.json` applies.

## Tests

`plugins/lng/tests/fixture.py` builds a throwaway repo with an integration worktree, writes the adapter outside the repo, and drives the CLI as a subprocess with `LNG_HOME` in a temp dir. One test file per module: `test_<module>.py`. Run all: `python3 -m unittest discover -s plugins/lng/tests`.
