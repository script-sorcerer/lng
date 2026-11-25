---
{
  "id": "lng.debug-output",
  "title": "Debug output left in library code",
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
    "plugins/lng/practice/**",
    "**/cli.py",
    "**/cli/**",
    "**/cli.*",
    "**/__main__.py",
    "**/manage.py",
    "**/bin/**",
    "**/scripts/**",
    "**/tools/**",
    "**/examples/**",
    "**/main.rs",
    "**/build.rs",
    "**/*.config.*"
  ],
  "severity": "warn",
  "engine": "pattern",
  "rule": {
    "regex": {
      "python": "^\\s*print\\s*\\(",
      "node": "\\bconsole\\.(?:log|debug|trace|dir)\\s*\\(",
      "rust": "\\bdbg!\\s*\\(|^\\s*println!\\s*\\("
    }
  },
  "origin": "spec 13.11: console.log, print(, dbg!, println! outside tests and CLI entry points",
  "occurrences": 1,
  "justification": "warn: counted and held by the ratchet; output in library code is usually a leftover, but logging conventions differ per project"
}
---

## Problem

`print`, `console.log`, `dbg!` and `println!` in library code are usually leftovers from debugging. They write to stdout, which a CLI or a protocol may own, they bypass log levels, and they can leak data. Use the project's logger, or move the output to the CLI entry point.

Tests and CLI entry points (`cli.py`, `__main__.py`, `bin/`, `scripts/`, `tools/`, `main.rs`, `build.rs`) are excluded.

## Before

```py file=src/sync.py
def sync(items):
    print('syncing', items)
    return push(items)
```

```ts file=src/sync.ts
export function sync(items: string[]) {
  console.log('syncing', items)
  return push(items)
}
```

```rs file=src/sync.rs
pub fn sync(items: &[String]) {
    dbg!(items);
    push(items);
}
```

## After

```py file=src/sync.py
def sync(items):
    log.debug('syncing %d items', len(items))
    return push(items)
```

```ts file=src/sync.ts
export function sync(items: string[]) {
  log.debug('syncing', items.length)
  return push(items)
}
```

```rs file=src/sync.rs
pub fn sync(items: &[String]) {
    log::debug!("syncing {}", items.len());
    push(items);
}
```

## Checklist

- Is any debug output left outside the CLI entry points?
