# Shell acceptance scripts do not count as tests

Found on 2026-12-09 in run `env-qa` (qa-tools, branch `feat/probes-quality`), unit `env-template`.

## What happened

- The unit was planned with `tests: required`. Its scope was an integration template and the acceptance script `tests/qa-environment-template.sh`.
- The worker wrote the script. It copies the template into a temporary product and runs the product's facade against a local host. It passed in 3 seconds.
- The gate answered `tests required: no new test; write at least one that fails before the change`, and the verdict showed `"tests": {"files": [], "new": []}`.
- The cause is in the adapter. `tests.patterns` lists only pytest files (`modules/*/tests/**/test_*.py`, `conftest.py`). `tests.run` is one pytest command with `{files}` and `{report}`. A shell script can match neither. The adapter ran the script only as the check `env-acceptance` (`"heavy": true`), and that check does not count toward the tests mode.
- The owner switched the unit to `tests: none` by rewriting the plan and running `lng retry`.

## Cost

- One red attempt.
- One advisor call.
- A second red attempt from `lng recheck`. The recheck used the old contract, because `lng plan` changes a running unit's contract only on `lng retry`.
- Three of the unit's attempts were used for a unit whose test existed and passed.

## What lng could do

1. **Several test kinds.** Let the adapter declare test kinds, each with its own `patterns` and `run`. For example, `{"patterns": ["tests/*.sh"], "run": "{file}", "report": "exit"}`: one command per file, and the exit code is the result.
   - Count new files of every kind toward `tests: required`.
   - Red-first for a script: run it at the base and expect a non-zero exit. A script whose files do not exist at the base fails there trivially, so a script kind needs its own rule for "fails for the right reason". One option is that the script's own exit code at the base must be non-zero and the script must exist at the head only.
2. **Acceptance tests by name.** Mark a check `"acceptance": true` and count its new matching files as the unit's tests. This is cheaper than test kinds, but it gives no per-test results.
3. **A check at planning time.** `lng plan` could warn when a unit with `tests: required` has a scope in which no path matches `tests.patterns`. Here it would have caught the problem before the worker started.
4. **Recheck and the contract.** `lng recheck` should say when the plan changed a unit's contract since its last verdict, and point to `lng retry` instead of burning an attempt.

The third and fourth items are small and would have saved this run's three attempts. The first item is the full fix.
