---
{
  "id": "lng.todo-without-ticket",
  "title": "A TODO, FIXME, XXX or HACK comment without an issue reference",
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
  "severity": "warn",
  "engine": "pattern",
  "rule": {
    "regex": "(?:^|[\\s(])(?://+|#+|/\\*+|\\*|--|<!--|;+)\\s*(?:TODO|FIXME|XXX|HACK)\\b(?!.*(?:#\\d+|\\b[A-Z][A-Z0-9]+-\\d+\\b|https?://|\\b(?:issues?|tickets?|bugs?)\\W{0,3}\\d+))"
  },
  "origin": "spec 13.11: TODO, FIXME, XXX, HACK without an issue reference or URL",
  "occurrences": 1,
  "justification": "a well-known class across code bases; warn, counted and held by the ratchet, never red on its own"
}
---

## Problem

A TODO with no issue behind it is a promise nobody tracks: it outlives its author and the context that made it make sense. Link the work: `TODO(#123)`, `FIXME: PROJ-42`, or a URL. If there is no work to track, delete the comment.

## Before

```py file=src/sync.py
def sync():
    # TODO: retry on timeout
    return fetch()
```

```ts file=src/sync.ts
// FIXME handle offline mode
export const sync = () => fetch('/x')
```

## After

```py file=src/sync.py
def sync():
    # TODO(#123): retry on timeout
    return fetch()
```

```ts file=src/sync.ts
// FIXME: APP-42 handle offline mode
export const sync = () => fetch('/x')
```

## Checklist

- Does every new TODO, FIXME, XXX or HACK name an issue or a URL?
