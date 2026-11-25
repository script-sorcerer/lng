---
{
  "id": "lng.suppression-without-reason",
  "title": "A suppression without a reason, or a malformed lng-allow marker",
  "languages": [
    "any"
  ],
  "paths": [
    "**"
  ],
  "exclude": [
    "**/*.md",
    "**/*.mdx",
    "**/*.rst",
    "**/*.txt",
    "**/*.adoc",
    "**/*.lock",
    "**/pnpm-lock.yaml",
    "**/package-lock.json",
    "**/yarn.lock",
    "**/go.sum",
    ".claude/lng/practice/**",
    "plugins/lng/practice/**"
  ],
  "severity": "error",
  "engine": "pattern",
  "rule": {
    "regex": "#\\s*noqa(?:\\s*:\\s*[A-Z]+[0-9]+(?:\\s*[, ]\\s*[A-Z]+[0-9]+)*)?\\s*$|#\\s*type:\\s*ignore(?:\\[[^\\]]*\\])?\\s*$|(?://|/\\*)\\s*eslint-disable(?:-next-line|-line)?\\b(?!.*\\s--\\s*\\S)|(?://|/\\*)\\s*@ts-(?:ignore|expect-error)\\b[\\s:\\-]*(?:\\*/\\s*)?$|#!?\\[allow\\((?![^\\]]*\\breason\\s*=)[^\\]]*\\)\\]\\s*$|(?://|/\\*)\\s*(?:NOLINT(?:NEXTLINE|BEGIN)?(?:\\([^)]*\\))?|nolint(?::[\\w,\\-]+)?)\\s*(?:\\*/\\s*)?$|@SuppressWarnings\\s*\\([^)]*\\)\\s*$|#pragma\\s+warning\\s+disable\\b[\\w\\s,]*$|#pragma\\s+warning\\s*\\(\\s*disable\\s*:[^)]*\\)\\s*$"
  },
  "origin": [
    "lng spec 13.6: a suppression names a known entry and a reason",
    "gov-platform ADR 0026: every suppression names the entry id and a reason",
    "lng ticket 17 (commit ed90634): malformed lng-allow markers as findings"
  ],
  "occurrences": 2
}
---

## Problem

A suppression without a reason turns a finding off for good, and the next reader cannot tell a deliberate exception from a shortcut. This entry covers two cases:
- an `lng-allow:` marker that names no entry, an unknown entry, or no reason (lng reports these itself, in the files this entry's `paths` and `exclude` cover);
- a foreign suppression with nothing after it on its line: `# noqa`, `# type: ignore`, `eslint-disable` without `-- <reason>`, `@ts-ignore` and `@ts-expect-error` without a description, `#[allow(...)]` without `reason = "..."`, `NOLINT`, `//nolint`, `@SuppressWarnings(...)`, `#pragma warning disable`.

Write the reason on the same line: `# noqa: F401  re-exported for plugins`, `// eslint-disable-next-line no-console -- CLI output`, `// @ts-expect-error: the d.ts lags the runtime`, `#[allow(dead_code, reason = "read over FFI")]`. Better still, fix the code and drop the suppression.

## Before

```py file=src/app.py
import os  # noqa: F401
value = compute()  # type: ignore
```

```ts file=src/view.ts
// @ts-ignore
const x: number = load()
// eslint-disable-next-line no-console
console.log(x)
```

```rs file=src/lib.rs
#[allow(dead_code)]
fn helper() {}
```

## After

```py file=src/app.py
import os  # noqa: F401  re-exported for plugins
value = compute()  # type: ignore[no-any-return]  untyped C extension
```

```ts file=src/view.ts
// @ts-expect-error: the d.ts lags the runtime API
const x: number = load()
// eslint-disable-next-line no-console -- CLI output
console.log(x)
```

```rs file=src/lib.rs
#[allow(dead_code, reason = "read over FFI")]
fn helper() {}
```

## Checklist

- Does every new suppression say on its own line why the rule does not apply here?
- Could the code be fixed instead, so the suppression is not needed?
- Does every `lng-allow:` name a known entry id and a reason?
