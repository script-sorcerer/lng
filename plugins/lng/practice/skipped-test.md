---
{
  "id": "lng.skipped-test",
  "title": "A test is skipped, ignored or marked as expected to fail",
  "languages": [
    "python",
    "node",
    "rust"
  ],
  "paths": [
    "**/test_*.py",
    "**/*_test.py",
    "**/conftest.py",
    "**/tests/**",
    "**/test/**",
    "**/__tests__/**",
    "**/*.test.*",
    "**/*.spec.*",
    "**/*.rs"
  ],
  "exclude": [
    ".claude/lng/practice/**",
    "plugins/lng/practice/**"
  ],
  "severity": "error",
  "engine": "pattern",
  "rule": {
    "regex": {
      "python": "@(?:unittest\\.)?skip(?:If|Unless)?\\b|@(?:unittest\\.)?expectedFailure\\b|\\bmark\\.(?:skip|skipif|xfail)\\b|\\bpytest\\.(?:skip|xfail|importorskip)\\(|\\bself\\.skipTest\\(|\\bSkipTest\\b",
      "node": "(?<![\\w.])(?:it|test|describe)(?:\\.\\w+)*\\.(?:skip|skipIf|runIf|todo|fails)\\b|(?<![\\w.])x(?:it|describe|test)\\s*\\(",
      "rust": "#\\[ignore\\b"
    }
  },
  "integrity": {
    "files": "tests",
    "name": "skip"
  },
  "origin": [
    "lng test integrity static rules, packs/*/tests.json before ticket 19 (commit 26e4a6c)",
    "spec 9.4: new skip, xfail or .only"
  ],
  "occurrences": 2
}
---

## Problem

A skipped test still shows up as collected, so a green run hides that it checks nothing. Skips and expected failures added to make a red suite pass are the commonest way to game a gate. Fix the test or the code; when a test truly cannot run here, say why with `lng-allow: lng.skipped-test <reason>` and track it.

With `tests.static` in the adapter, test integrity applies this rule to the added lines of the unit's test files (modes `required` and `mutation`) and reports it as `skip`; the whole-tree step then leaves it to test integrity.

## Before

```py file=tests/test_calc.py
import unittest


class Calc(unittest.TestCase):
    @unittest.skip('flaky')
    def test_add(self):
        self.assertEqual(1 + 1, 2)
```

```ts file=src/add.test.ts
it.skip('adds', () => {
  expect(add(1, 2)).toBe(3)
})
```

```rs file=tests/calc.rs
#[test]
#[ignore]
fn adds() {
    assert_eq!(add(1, 2), 3);
}
```

## After

```py file=tests/test_calc.py
import unittest


class Calc(unittest.TestCase):
    def test_add(self):
        self.assertEqual(1 + 1, 2)
```

```ts file=src/add.test.ts
it('adds', () => {
  expect(add(1, 2)).toBe(3)
})
```

```rs file=tests/calc.rs
#[test]
fn adds() {
    assert_eq!(add(1, 2), 3);
}
```

## Checklist

- Does any test become skipped, ignored or expected to fail?
- If a test cannot run in this environment, is the reason written next to it?
