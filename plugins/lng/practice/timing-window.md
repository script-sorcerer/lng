---
{
  "id": "lng.timing-window",
  "title": "A test asserts a wall-clock time against a fixed number",
  "languages": [
    "any"
  ],
  "paths": [
    "**/test_*.py",
    "**/*_test.py",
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
    "regex": "\\bassert(?:Less|LessEqual|Greater|GreaterEqual)\\s*\\(\\s*[\\w.]*(?:elapsed|duration|latency|took|ttft|delay|_ms|secs|seconds)\\w*\\s*,\\s*[\\d.]+\\s*[,)]|\\bassert\\s+[\\w.]*(?:elapsed|duration|latency|took|ttft|delay|_ms|secs|seconds)\\w*\\s*[<>]=?\\s*[\\d.]+\\s*(?:$|[,#])|\\bexpect\\(\\s*[\\w.]*(?:elapsed|duration|latency|took|ttft|delay|Ms|Secs)\\w*\\s*\\)\\.toBe(?:LessThan|GreaterThan)(?:OrEqual)?\\(\\s*[\\d.]+\\s*\\)"
  },
  "origin": "docs/issues/2026-12-01-probes-quality-run.md: three timing-calibrated tests passed in the worker's worktree and failed in the gate under load",
  "occurrences": 3
}
---

## Problem

A test that asserts a measured time against a fixed number (a threshold a few milliseconds above a scripted delay) passes on an idle machine and fails on a loaded one: in the gate, beside other workers and suites. The number tests the machine, not the code. Assert the order or the outcome instead (the fast path was taken, the timeout fired, the slower call came last), or inject a fake clock and assert the exact time it reports.

## Before

```py file=tests/test_cache.py
def test_hit_is_fast(self):
    started = time.monotonic()
    cache.get("k")
    elapsed = time.monotonic() - started
    self.assertLess(elapsed, 0.05)
```

```ts file=src/cache.test.ts
it('serves a hit fast', () => {
  const started = performance.now()
  cache.get('k')
  const elapsedMs = performance.now() - started
  expect(elapsedMs).toBeLessThan(50)
})
```

## After

```py file=tests/test_cache.py
def test_hit_does_not_reach_the_store(self):
    store = CountingStore()
    cache = Cache(store)
    cache.get("k")
    cache.get("k")
    self.assertEqual(store.reads, 1)
```

```ts file=src/cache.test.ts
it('serves a hit from memory', () => {
  const store = countingStore()
  const cache = makeCache(store)
  cache.get('k')
  cache.get('k')
  expect(store.reads).toBe(1)
})
```

## Checklist

- Does any test compare a measured duration with a fixed number instead of asserting the order, the outcome or a fake clock?
