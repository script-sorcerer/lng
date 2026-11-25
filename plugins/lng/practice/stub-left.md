---
{
  "id": "lng.stub-left",
  "title": "A not-implemented stub is left in product code",
  "languages": [
    "python",
    "node",
    "rust"
  ],
  "paths": [
    "**/*.py",
    "**/*.js",
    "**/*.jsx",
    "**/*.ts",
    "**/*.tsx",
    "**/*.mjs",
    "**/*.cjs",
    "**/*.rs"
  ],
  "exclude": [
    "**/test_*.py",
    "**/*_test.py",
    "**/conftest.py",
    "**/tests/**",
    "**/test/**",
    "**/__tests__/**",
    "**/*.test.*",
    "**/*.spec.*",
    ".claude/lng/practice/**",
    "plugins/lng/practice/**"
  ],
  "severity": "error",
  "engine": "pattern",
  "rule": {
    "regex": {
      "python": "\\braise\\s+NotImplementedError\\b",
      "node": "\\bthrow\\s+new\\s+\\w*Error\\s*\\(\\s*[\\\"'`](?i:not\\s+implemented)",
      "rust": "\\b(?:todo|unimplemented)!\\s*\\("
    }
  },
  "origin": [
    "lng test-first split (spec 9.2): the stub forms of packs/*/tests.json",
    "spec 13.11: NotImplementedError, todo!(), unimplemented!() outside test stubs"
  ],
  "occurrences": 2
}
---

## Problem

A `raise NotImplementedError`, `todo!()`, `unimplemented!()` or `throw new Error('not implemented')` that reaches the integration branch fails at runtime on the first call, often far from the change that left it. The test-first split writes such stubs on purpose; the implementation unit must replace every one.

The gate does not count this entry in the interface files of a `kind: tests` unit, where stubs are the point. An abstract method that must raise says so with `lng-allow: lng.stub-left <reason>` (or `@abstractmethod`).

## Before

```py file=src/calc.py
def add(a, b):
    raise NotImplementedError
```

```ts file=src/calc.ts
export function add(a: number, b: number): number {
  throw new Error('not implemented')
}
```

```rs file=src/calc.rs
pub fn add(a: i32, b: i32) -> i32 {
    todo!()
}
```

## After

```py file=src/calc.py
def add(a, b):
    return a + b
```

```ts file=src/calc.ts
export function add(a: number, b: number): number {
  return a + b
}
```

```rs file=src/calc.rs
pub fn add(a: i32, b: i32) -> i32 {
    a + b
}
```

## Checklist

- Is every stub of the interface replaced by an implementation?
- Is a method that must raise marked as abstract, with the reason?
