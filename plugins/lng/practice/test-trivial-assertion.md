---
{
  "id": "lng.test-trivial-assertion",
  "title": "A test asserts something that is always true",
  "languages": [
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
      "node": "\\bexpect\\s*\\(\\s*(?:true|false|null|undefined|-?\\d+(?:\\.\\d+)?|'[^']*'|\"[^\"]*\")\\s*\\)|\\bassert(?:\\.ok)?\\s*\\(\\s*true\\s*\\)|\\bassert\\.(?:equal|strictEqual|deepEqual|deepStrictEqual)\\s*\\(\\s*([^,()]+?)\\s*,\\s*\\1\\s*\\)",
      "rust": "\\bassert!\\(\\s*true\\s*\\)|\\bassert_eq!\\(\\s*([^,()]+?)\\s*,\\s*\\1\\s*\\)"
    }
  },
  "integrity": {
    "files": "tests",
    "name": "trivial-assertion"
  },
  "origin": [
    "lng test integrity static rules, packs/*/tests.json before ticket 19 (commit 26e4a6c)",
    "spec 9.4: a test with no assertion, or assert True"
  ],
  "occurrences": 2
}
---

## Problem

`expect(true).toBe(true)`, `assert!(true)` or comparing a value with itself passes whatever the code does. Such a test makes the suite look complete and checks nothing. Assert on the result of the code under test. Python's forms are found by the `ast` checks of test integrity, not by this pattern.

With `tests.static` in the adapter, test integrity applies this rule to the added lines of the unit's test files and reports it as `trivial-assertion`.

## Before

```ts file=src/add.test.ts
it('adds', () => {
  add(1, 2)
  expect(true).toBe(true)
})
```

```rs file=tests/add.rs
#[test]
fn adds() {
    let x = add(1, 2);
    assert_eq!(x, x);
}
```

## After

```ts file=src/add.test.ts
it('adds', () => {
  expect(add(1, 2)).toBe(3)
})
```

```rs file=tests/add.rs
#[test]
fn adds() {
    assert_eq!(add(1, 2), 3);
}
```

## Checklist

- Does every assertion depend on the result of the code under test?
