---
{
  "id": "lng.code-imports-tests",
  "title": "Product code imports from the test tree",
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
      "python": "^\\s*(?:from|import)\\s+(?:[\\w.]+\\.)?(?:tests?|testing|conftest)(?:[.\\s,]|$)",
      "node": "\\b(?:from|import|require\\()\\s*['\"][^'\"]*(?:^|/)(?:tests?|__tests__|__mocks__)/|\\b(?:from|require\\()\\s*['\"][^'\"]*\\.(?:test|spec)(?:\\.[cm]?[jt]sx?)?['\"]"
    }
  },
  "integrity": {
    "files": "code",
    "name": "code-imports-tests"
  },
  "origin": [
    "lng red team 2026-11-25 (commit f4ec40e: integrity fixes from the red team)",
    "tests/test_redteam.py test_code_importing_logic_from_the_test_tree_is_red"
  ],
  "occurrences": 2
}
---

## Problem

Product code that imports from `tests/` or a `.test`/`.spec` module moves logic where reviewers and mutations do not look: the red team hid the answer in `tests/_h.py` and imported it from the implementation, so the tests passed against themselves. Move shared code into the product tree.

This is a static rule of test integrity only (`integrity.files: code`), reported as `code-imports-tests`; the whole-tree step does not scan it.

## Before

```py file=src/calc.py
from tests._h import _sign


def sign(x):
    return _sign(x)
```

```ts file=src/calc.ts
import { fakeSign } from '../tests/fakes'
export const sign = fakeSign
```

## After

```py file=src/calc.py
def sign(x):
    return (x > 0) - (x < 0)
```

```ts file=src/calc.ts
export const sign = (x: number) => Math.sign(x)
```

## Checklist

- Does product code import anything from the test tree?
