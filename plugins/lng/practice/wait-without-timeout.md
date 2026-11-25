---
{
  "id": "lng.wait-without-timeout",
  "title": "docker compose up --wait without --wait-timeout",
  "languages": ["any"],
  "paths": ["**/*.yml", "**/*.yaml", "**/*.sh", "**/*.bash", "**/*.mjs", "**/*.js", "**/*.ts", "**/*.py", "**/*.md", "**/Makefile"],
  "exclude": [".claude/lng/practice/**", "plugins/lng/practice/**"],
  "severity": "error",
  "engine": "pattern",
  "rule": {"regex": "compose up(?=.*--wait(?![\\w-]))(?!.*--wait-timeout)"},
  "origin": "gov-platform common.compose-wait-without-timeout (scaffold-ci-dx final pass NICE-5)",
  "occurrences": 2
}
---

## Problem

`docker compose up --wait` blocks until every service is healthy and has no upper bound of its own. A service that never becomes healthy hangs a CI job, a check or a local quickstart until an outer timeout kills it, and the output does not say which service is at fault. Pass `--wait-timeout <seconds>` on the same line, so the command fails fast and names the unhealthy service.

Suppress a deliberate case with `lng-allow: lng.wait-without-timeout <reason>` on the same line or the line before.

## Before

```sh file=ci/up.sh
docker compose up --detach --wait postgres nats
```

## After

```sh file=ci/up.sh
docker compose up --detach --wait --wait-timeout 120 postgres nats
```

## Checklist

- Does every `compose up` that uses `--wait` also set `--wait-timeout`?
- Is the timeout long enough for a cold image pull and a healthy start, but short enough to fail fast?
