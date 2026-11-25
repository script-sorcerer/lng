---
{
  "id": "lng.focused-test",
  "title": "A focused test (.only, fit, fdescribe) silences the rest of the suite",
  "languages": [
    "node"
  ],
  "paths": [
    "**/*.test.*",
    "**/*.spec.*",
    "**/__tests__/**",
    "**/tests/**",
    "**/test/**"
  ],
  "exclude": [
    ".claude/lng/practice/**",
    "plugins/lng/practice/**"
  ],
  "severity": "error",
  "engine": "pattern",
  "rule": {
    "regex": "(?<![\\w.])(?:it|test|describe)(?:\\.\\w+)*\\.only\\b|(?<![\\w.])f(?:it|describe)\\s*\\("
  },
  "integrity": {
    "files": "tests",
    "name": "only"
  },
  "origin": [
    "lng test integrity static rules, packs/*/tests.json before ticket 19 (commit 26e4a6c)",
    "spec 9.4: new skip, xfail or .only"
  ],
  "occurrences": 2
}
---

## Problem

`it.only`, `describe.only`, `fit` and `fdescribe` make the runner execute only the focused tests. Every other test in the file, and with some runners in the whole run, silently stops running, and the suite still reports green. Remove the focus before committing.

With `tests.static` in the adapter, test integrity applies this rule to the added lines of the unit's test files and reports it as `only`.

## Before

```ts file=src/add.test.ts
describe('add', () => {
  it.only('adds', () => {
    expect(add(1, 2)).toBe(3)
  })
})
```

## After

```ts file=src/add.test.ts
describe('add', () => {
  it('adds', () => {
    expect(add(1, 2)).toBe(3)
  })
})
```

## Checklist

- Is any `.only`, `fit` or `fdescribe` left in a test file?
