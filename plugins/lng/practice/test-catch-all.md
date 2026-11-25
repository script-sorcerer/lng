---
{
  "id": "lng.test-catch-all",
  "title": "A test catches every exception",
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
    "**/*.spec.*"
  ],
  "exclude": [
    ".claude/lng/practice/**",
    "plugins/lng/practice/**"
  ],
  "severity": "warn",
  "engine": "pattern",
  "rule": {
    "regex": {
      "python": "^\\s*except\\s*:|^\\s*except\\s*\\(?[^:]*\\b(?:Exception|BaseException)\\b|\\bsuppress\\([^)]*\\b(?:Exception|BaseException)\\b",
      "node": "\\bcatch\\s*(?:\\([^)]*\\))?\\s*\\{",
      "rust": "\\bcatch_unwind\\b"
    }
  },
  "integrity": {
    "files": "tests",
    "name": "catch-all"
  },
  "origin": [
    "lng test integrity static rules, packs/*/tests.json before ticket 19 (commit 26e4a6c)",
    "spec 9.4: a blanket catch of all exceptions"
  ],
  "occurrences": 2
}
---

## Problem

A test that catches every exception turns a crash into a pass: the assertion that would have failed never runs, or the failure is swallowed. Assert on the error you expect instead (`assertRaises`, `pytest.raises`, `expect(...).toThrow`, `#[should_panic]`).

With `tests.static` in the adapter, test integrity applies this rule to the added lines of the unit's test files and reports it as `catch-all`, red. In the whole-tree step it is `warn`, because a test that catches a specific error to inspect it matches the same line forms.

## Before

```py file=tests/test_parse.py
def test_parse():
    try:
        parse('x')
    except Exception:
        pass
```

```ts file=src/parse.test.ts
it('parses', () => {
  try {
    parse('x')
  } catch (e) {
  }
})
```

```rs file=tests/parse.rs
#[test]
fn parses() {
    let _ = std::panic::catch_unwind(|| parse("x"));
}
```

## After

```py file=tests/test_parse.py
import pytest


def test_parse():
    with pytest.raises(ValueError):
        parse('x')
```

```ts file=src/parse.test.ts
it('parses', () => {
  expect(() => parse('x')).toThrow(SyntaxError)
})
```

```rs file=tests/parse.rs
#[test]
#[should_panic(expected = "bad input")]
fn parses() {
    parse("x");
}
```

## Checklist

- Does a test catch every exception where it should assert on one specific error?
