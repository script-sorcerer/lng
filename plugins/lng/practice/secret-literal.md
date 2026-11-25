---
{
  "id": "lng.secret-literal",
  "title": "A secret is written into the repository",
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
    "plugins/lng/practice/**",
    "**/test_*.py",
    "**/*_test.py",
    "**/conftest.py",
    "**/tests/**",
    "**/test/**",
    "**/__tests__/**",
    "**/*.test.*",
    "**/*.spec.*",
    "**/fixtures/**",
    "**/testdata/**",
    "**/*.example",
    "**/*.example.*",
    "**/*.sample"
  ],
  "severity": "error",
  "engine": "pattern",
  "rule": {
    "regex": "-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----|\\bAKIA[0-9A-Z]{16}\\b|\\bgh[pousr]_[A-Za-z0-9]{36,}\\b|\\bgithub_pat_[A-Za-z0-9_]{40,}|\\bglpat-[A-Za-z0-9_\\-]{20,}|\\bxox[abposr]-[A-Za-z0-9-]{10,}|\\b[rs]k_live_[0-9A-Za-z]{20,}|\\bAIza[0-9A-Za-z_\\-]{35}\\b|\\bsk-(?:ant-|proj-)?[A-Za-z0-9_\\-]{32,}|(?i:\\b[a-z0-9_.-]*(?:password|passwd|secret|api[_-]?key|access[_-]?token|auth[_-]?token|private[_-]?key))[\\\"']?\\s*[:=]\\s*[\\\"'](?![a-z]+(?:[-_.][a-z]+)*[\\\"'])(?![^\\\"']*(?i:example|change[_-]?me|placeholder|dummy|redacted|your[_-]|xxx|\\*\\*\\*))[^\\\"'\\s$<>{}%\\u0080-￿]{8,}[\\\"']"
  },
  "origin": "spec 13.11: private key headers, well-known token prefixes, assigned password literals",
  "occurrences": 1,
  "justification": "one committed secret is already an incident: it stays in the history after the fix, so the entry does not wait for a second one"
}
---

## Problem

A private key, a cloud or forge token, or a password literal in a tracked file is readable by everyone with the repository and stays in its history after the line is deleted. Read secrets from the environment or a secret store, commit an example with a placeholder, and rotate any secret that was committed.

The entry looks for private key headers, well-known token prefixes (AWS `AKIA`, GitHub `ghp_` and `github_pat_`, GitLab `glpat-`, Slack `xox?-`, Stripe live keys, Google `AIza`, `sk-` API keys) and a quoted ASCII value of 8 or more characters assigned to a name ending in password, secret, api key, token or private key. Placeholders (`example`, `changeme`, `${VAR}`, `<...>`), a plain lowercase name such as `adam-dev-secrets` (the name of a secret in a store, not its value) and test files do not count.

## Before

```ts file=src/config.ts
export const config = {
  dbPassword: 'hunter2hunter2',
}
```

```py file=deploy/keys.py
AWS_KEY = 'AKIAIOSFODNN7EXAMPLE'
KEY = '''-----BEGIN RSA PRIVATE KEY-----'''
```

## After

```ts file=src/config.ts
export const config = {
  dbPassword: process.env.DB_PASSWORD,
  secretName: 'adam-dev-secrets',
}
```

```py file=deploy/keys.py
import os

AWS_KEY = os.environ['AWS_ACCESS_KEY_ID']
KEY = open(os.environ['KEY_FILE']).read()
```

## Checklist

- Is every secret read from the environment or a secret store?
- Was a secret committed earlier and does it need rotating?
