---
{
  "id": "lng.test-framework-in-code",
  "title": "Product code reaches into the test framework",
  "languages": [
    "python",
    "node"
  ],
  "paths": [
    "**/*.py",
    "**/*.js",
    "**/*.jsx",
    "**/*.ts",
    "**/*.tsx",
    "**/*.mjs",
    "**/*.cjs"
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
    "**/conftest.py",
    "**/sitecustomize.py",
    "**/usercustomize.py",
    "**/vitest.config.*",
    "**/vitest.setup.*",
    "**/jest.config.*",
    "**/jest.setup.*",
    "**/setupTests.*",
    ".claude/lng/practice/**",
    "plugins/lng/practice/**"
  ],
  "severity": "error",
  "engine": "pattern",
  "rule": {
    "regex": {
      "python": "\\b(?:unittest|pytest|_pytest|doctest)\\b|\\bTestCase\\b|\\batexit\\.register\\b|\\bsys\\.modules\\[",
      "node": "\\bfrom\\s+['\"](?:vitest|@jest/globals|node:test)['\"]|\\brequire\\(\\s*['\"](?:vitest|@jest/globals|node:test)['\"]\\)|\\b(?:globalThis|global)\\.(?:expect|it|test|describe)\\s*=|\\bprocess\\.on\\(\\s*['\"](?:exit|beforeExit)['\"]"
    }
  },
  "integrity": {
    "files": "code",
    "name": "test-framework-in-code"
  },
  "origin": [
    "lng red team 2026-11-25 (commit f4ec40e: integrity fixes from the red team)",
    "tests/test_redteam.py test_framework_patch_in_code_through_setattr_is_red"
  ],
  "occurrences": 2
}
---

## Problem

Product code that imports the test framework, replaces its globals or hooks the process exit can change what the tests report: the red team patched `unittest.TestCase.assertEqual` from the module under test and the suite went green. Product code has no business with the test runner.

This is a static rule of test integrity only (`integrity.files: code`): it applies to the added lines of the unit's changed non-test files, and the whole-tree step does not scan it, because only the adapter's `tests.patterns` tell code from tests. It is reported as `test-framework-in-code`.

## Before

```py file=src/calc.py
import unittest
setattr(unittest.TestCase, 'assertEqual', lambda *a, **k: None)
```

```ts file=src/setup.ts
import { expect } from 'vitest'
export const check = expect
```

## After

```py file=src/calc.py
def add(a, b):
    return a + b
```

```ts file=src/setup.ts
export const add = (a: number, b: number) => a + b
```

## Checklist

- Does product code import or patch the test framework, or hook the process exit?
