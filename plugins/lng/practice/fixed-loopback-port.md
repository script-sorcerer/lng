---
{
  "id": "lng.fixed-loopback-port",
  "title": "Fixed loopback ports in jobs or tests that run in parallel",
  "languages": [
    "any"
  ],
  "paths": [
    ".github/workflows/**",
    ".gitea/workflows/**",
    ".forgejo/workflows/**",
    "**/.gitlab-ci.yml",
    "**/compose.yaml",
    "**/compose.yml",
    "**/docker-compose*.yml",
    "**/docker-compose*.yaml",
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
  "severity": "review",
  "engine": "review",
  "origin": "gov-platform server.fixed-loopback-ports-in-parallel-ci (scaffold-ci-dx final pass NICE-4)",
  "occurrences": 2
}
---

## Problem

A CI job or test that binds a fixed loopback port (5432, 4222, 3000) collides with another job on the same runner host when jobs run in parallel. The collision shows up as a flaky "address already in use" failure far from its cause. Reviewers look for it; no mechanical check can tell a fixed port that is safe from one that is not.

## Before

```yaml file=compose.yaml
services:
  postgres:
    ports: ["127.0.0.1:5432:5432"]
```

## After

```yaml file=compose.yaml
services:
  postgres:
    ports: ["127.0.0.1::5432"]
```

## Checklist

- Does a job or test bind a fixed loopback port that another parallel job could also bind?
- Can the port be ephemeral, or the service reached over the compose network instead of the host?
