---
{
  "id": "lng.empty-catch",
  "title": "An error is caught and silently dropped",
  "languages": [
    "any"
  ],
  "paths": [
    "**/*.py",
    "**/*.js",
    "**/*.jsx",
    "**/*.ts",
    "**/*.tsx",
    "**/*.mjs",
    "**/*.cjs",
    "**/*.rs",
    "**/*.go",
    "**/*.java",
    "**/*.kt",
    "**/*.kts",
    "**/*.cs",
    "**/*.swift",
    "**/*.c",
    "**/*.cc",
    "**/*.cpp",
    "**/*.cxx",
    "**/*.h",
    "**/*.hh",
    "**/*.hpp",
    "**/*.m",
    "**/*.mm",
    "**/*.qml",
    "**/*.vue",
    "**/*.svelte",
    "**/*.php",
    "**/*.rb",
    "**/*.scala",
    "**/*.dart",
    "**/*.lua"
  ],
  "exclude": [
    ".claude/lng/practice/**",
    "plugins/lng/practice/**"
  ],
  "severity": "error",
  "engine": "pattern",
  "rule": {
    "regex": "(?:\\bcatch\\s*(?:\\([^()]*\\))?\\s*\\{\\s*\\}|\\.catch\\(\\s*(?:\\(\\s*\\w*\\s*\\)|\\w+)\\s*=>\\s*\\{\\s*\\}\\s*\\)|\\bErr\\(\\s*_\\w*\\s*\\)\\s*=>\\s*(?:\\{\\s*\\}|\\(\\s*\\))|\\bif\\s+err\\s*!=\\s*nil\\s*\\{\\s*\\})[\\s;,)]*$|^\\s*except\\b[^:#]*:\\s*(?:pass|\\.\\.\\.)\\s*$"
  },
  "origin": [
    "spec 13.11: lng.empty-catch, the pattern fallback for the common forms",
    "spec 9.4: a blanket catch of all exceptions (the test-file form, lng.test-catch-all)"
  ],
  "occurrences": 2
}
---

## Problem

An empty catch block turns a failure into silence: the program goes on with a half-done operation and the log says nothing. Handle the error, log it, rethrow it, or, when ignoring it is right, say why inside the block (`catch { /* the file may already be gone */ }`) or in a comment after it on the same line.

This is the pattern engine's form of the rule: one-line empty handlers (`catch (e) {}`, `.catch(() => {})`, `except X: pass`, `Err(_) => {}`, `if err != nil {}`). A handler whose empty body is on the next line is not seen; a structural (ast-grep) entry can cover it in a project that has the tool.

## Before

```ts file=src/save.ts
export async function save(x: string) {
  try {
    await write(x)
  } catch (e) {}
  fetch('/sync').catch(() => {})
}
```

```py file=src/save.py
def save(x):
    try:
        write(x)
    except OSError: pass
```

## After

```ts file=src/save.ts
export async function save(x: string) {
  try {
    await write(x)
  } catch (e) {
    log.warn('save failed', e)
    throw e
  }
  fetch('/sync').catch((e) => log.warn('sync failed', e))
}
```

```py file=src/save.py
def save(x):
    try:
        write(x)
    except OSError:
        log.warning('save failed', exc_info=True)
        raise
```

## Checklist

- Does every catch handle, log or rethrow the error, or say why it is safe to ignore?
