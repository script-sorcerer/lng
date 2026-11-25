---
{
  "id": "lng.sleep-in-tests",
  "title": "A test waits with a fixed sleep",
  "languages": [
    "any"
  ],
  "paths": [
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
    "regex": "\\b(?:time|asyncio)\\.sleep\\s*\\(\\s*(?!0\\s*\\))|(?<![\\w.:])sleep\\s*\\(\\s*[\\d.]|\\b(?:std::)?thread::sleep\\s*\\(|\\btokio::time::sleep\\s*\\(|\\bThread\\.sleep\\s*\\(|\\bsetTimeout\\s*\\(\\s*(?:resolve|res|r|done|next)\\s*,|\\bawait\\s+(?:sleep|delay|wait)\\s*\\(\\s*[\\d.]"
  },
  "origin": "spec 13.11: lng.sleep-in-tests over the test masks",
  "occurrences": 1,
  "justification": "a well-known cause of slow and flaky suites; a fixed sleep in a test is either too short on a loaded runner or wasted time on an idle one"
}
---

## Problem

A fixed sleep in a test is a guess about timing. On a loaded CI runner it is too short and the test flakes; on a fast machine it wastes the whole delay on every run. Wait for the condition itself (poll with a deadline, await the event, use the framework's fake timers), so the test is as fast as the code and fails with a reason.

## Before

```py file=tests/test_worker.py
import time


def test_worker_finishes():
    start()
    time.sleep(2)
    assert done()
```

```ts file=src/worker.test.ts
it('finishes', async () => {
  start()
  await new Promise((r) => setTimeout(r, 2000))
  expect(done()).toBe(true)
})
```

```rs file=tests/worker.rs
#[test]
fn finishes() {
    start();
    std::thread::sleep(std::time::Duration::from_secs(2));
    assert!(done());
}
```

## After

```py file=tests/test_worker.py
def test_worker_finishes():
    start()
    assert wait_until(done, timeout=5)
```

```ts file=src/worker.test.ts
it('finishes', async () => {
  start()
  await vi.waitFor(() => expect(done()).toBe(true))
})
```

```rs file=tests/worker.rs
#[test]
fn finishes() {
    let rx = start();
    rx.recv_timeout(std::time::Duration::from_secs(5)).unwrap();
    assert!(done());
}
```

## Checklist

- Does any test wait a fixed time instead of waiting for the condition?
