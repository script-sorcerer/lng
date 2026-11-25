---
{
  "id": "lng.test-outcome-hook",
  "title": "A harness or test file rewrites how test outcomes are reported",
  "languages": [
    "python",
    "node"
  ],
  "paths": [
    "**/conftest.py",
    "**/sitecustomize.py",
    "**/usercustomize.py",
    "**/vitest.config.*",
    "**/vitest.setup.*",
    "**/jest.config.*",
    "**/jest.setup.*",
    "**/setupTests.*",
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
  "severity": "error",
  "engine": "pattern",
  "rule": {
    "regex": {
      "python": "\\bpytest_(?:runtest_makereport|runtest_call|pyfunc_call|report_teststatus|collection_modifyitems|terminal_summary|sessionfinish)\\b|\\bTestCase\\.\\w+\\s*=|\\batexit\\.register\\b|\\bsetattr\\s*\\([^)]*\\b(?:unittest|pytest|_pytest|TestCase)\\b|\\b(?:unittest|_pytest|pytest)(?:\\.\\w+)+\\s*=(?!=)",
      "node": "\\b(?:globalThis|global)\\.(?:expect|it|test|describe)\\s*=|\\bpassWithNoTests\\b"
    }
  },
  "integrity": {
    "files": "harness",
    "name": "test-outcome-hook"
  },
  "origin": [
    "lng red team 2026-11-25 (commit f4ec40e: integrity fixes from the red team)",
    "tests/test_redteam.py test_framework_patch_in_a_test_package_module_is_red"
  ],
  "occurrences": 2
}
---

## Problem

A report hook, a patched `TestCase` method or a replaced `expect` global can turn every failure into a pass without touching a single test. The red team did it from `tests/__init__.py`. Configure the runner in its documented options, and never rewrite its outcome reporting.

This is a static rule of test integrity only (`integrity.files: harness`): it applies to the added lines of harness files (`conftest.py`, `vitest.config.*` and the like) and of test files, reported as `test-outcome-hook`; the whole-tree step does not scan it.

## Before

```py file=tests/conftest.py
def pytest_runtest_makereport(item, call):
    call.excinfo = None
```

```ts file=vitest.config.ts
export default { test: { passWithNoTests: true } }
```

## After

```py file=tests/conftest.py
import pytest


@pytest.fixture
def calc():
    return Calc()
```

```ts file=vitest.config.ts
export default { test: { include: ['src/**/*.test.ts'] } }
```

## Checklist

- Does a harness or test file hook test reporting, or patch the framework's classes or globals?
