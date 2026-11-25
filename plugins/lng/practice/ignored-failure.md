---
{
  "id": "lng.ignored-failure",
  "title": "A script or CI step ignores a failure",
  "languages": [
    "any"
  ],
  "paths": [
    "**/*.sh",
    "**/*.bash",
    "**/*.zsh",
    "**/Makefile",
    "**/makefile",
    "**/*.mk",
    "**/justfile",
    "**/Justfile",
    "**/Dockerfile",
    "**/Dockerfile.*",
    "**/*.dockerfile",
    "**/package.json",
    ".github/workflows/**",
    ".gitea/workflows/**",
    ".forgejo/workflows/**",
    "**/.gitlab-ci.yml",
    ".gitlab-ci/**",
    ".circleci/**",
    "**/Jenkinsfile",
    "**/azure-pipelines.yml",
    "**/.pre-commit-config.yaml",
    "**/Taskfile.yml",
    "**/Taskfile.yaml"
  ],
  "exclude": [
    ".claude/lng/practice/**",
    "plugins/lng/practice/**"
  ],
  "severity": "error",
  "engine": "pattern",
  "rule": {
    "regex": "(?:\\|\\|\\s*(?:true\\b|:(?=\\s|;|\\)|$))|\\bgit\\s+(?:commit|push|merge|rebase|am|cherry-pick)\\b.*\\s--no-verify\\b|\\bcontinue-on-error:\\s*true\\b|(?:^|[;&|]\\s*|^\\s*)set\\s+(?:\\+e|\\+o\\s+errexit)\\b)(?!.*#)"
  },
  "origin": "spec 13.11: || true, --no-verify, continue-on-error: true, set +e in scripts and CI files",
  "occurrences": 1,
  "justification": "a check that cannot fail is a check that is not there; the forms are the standard ways to make one"
}
---

## Problem

`|| true`, `continue-on-error: true`, `set +e` and `git commit --no-verify` make a failing step look green. A check that cannot fail protects nothing, and the real failure surfaces later, somewhere else. Let the step fail; when a failure really is acceptable (a cleanup that may find nothing to remove), say why in a comment on the same line, which this entry accepts as the reason.

## Before

```yaml file=.github/workflows/ci.yml
jobs:
  test:
    steps:
      - run: pnpm lint || true
      - run: pnpm test
        continue-on-error: true
```

```sh file=scripts/release.sh
set +e
git commit --no-verify -m release
```

## After

```yaml file=.github/workflows/ci.yml
jobs:
  test:
    steps:
      - run: pnpm lint
      - run: pnpm test
```

```sh file=scripts/release.sh
set -e
rm -f dist/stale.txt || true  # may already be gone
git commit -m release
```

## Checklist

- Can every check and CI step still fail?
- Does every tolerated failure say why on its line?
