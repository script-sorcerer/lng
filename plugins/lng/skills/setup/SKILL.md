---
name: setup
description: "Set up lng for this project: detect the stack and its checks, calibrate them on a clean HEAD, show the result once, and after the person's yes write .claude/lng.json. Manual start only."
argument-hint: "[project root]"
disable-model-invocation: true
---

# lng setup: $ARGUMENTS

Goal: a calibrated `.claude/lng.json` for this project. The root is `$ARGUMENTS`, or the git root of the current directory. `lng` is on the Bash PATH while the plugin is enabled; if it is not found, stop: the plugin is not enabled for this project.

You propose, the program checks. Do not edit `.claude/lng.json` by hand before the person says yes.

## 1. Detect

```
lng setup detect --root <root> > <scratch>/proposal.json
```

The proposal lists every check with its `cmd`, `when`, `timeout` and `source`. Sources by trust: `ci:` (CI configuration), `docs:` (the checks section of `AGENTS.md` or `README`), `marker:` (markers of the language profiles: `Cargo.toml`, `package.json` scripts, `pyproject.toml`). If detect fails with "no stack", ask the person which commands check this project and write them into the proposal as checks with `cmd` and `when`. Frameworks and engines have no profile: for an Unreal project (`*.uproject`), start the proposal from the example adapter `docs/examples/unreal.lng.json` in the lng repository and fill its `env` placeholders with the person.

You may refine the proposal file: fix a `when` mask, add a project check the detectors cannot know (a structure script, a service), add lanes. Keep it valid JSON; `lng adapter check <file>` validates it.

## 2. Show

Show the person the checks in a short table: name, command, source, `when`. Say what the detectors could not know. Do not paste the whole JSON.

## 3. Ask before running anything unsafe

Calibration runs every check twice, in a throwaway worktree at HEAD (never in the checkout). Before it, read the commands and ask the person about each check that:
- is heavy (full builds, cooks, whole suites over many minutes);
- starts services (`docker compose up`, databases);
- touches the network (installs, downloads, deploys, remote calls).

The proposal's `bootstrap` commands (`npm ci`, `uv sync`) fetch dependencies from the network. Without `--bootstrap` checks run on a bare worktree and may fail only for missing dependencies; ask the person, and pass `--bootstrap` when they agree.

Pass the ones the person declines with `--skip <name>`. Uncommitted work is not in HEAD: if the checkout is dirty, say so, since checks run on what is committed.

## 4. Calibrate

```
lng setup calibrate --root <root> --adapter <scratch>/proposal.json --out <scratch>/final.json [--heavy-secs 60] [--skip NAME]... [--bootstrap]
```

The report says per check: `ok` (with `heavy` when slower than the threshold), `excluded (fails)` on a clean HEAD with the reason, `excluded (flaky)` when the two runs differ, `excluded (requires)` when the command is not installed here (with a proposed other runner), `excluded (env)` when an `env` placeholder is not filled. Excluded checks are listed under `excluded` in the final adapter and are not gates.

## 5. Show the result once

One message: the checks that remain (heavy marked), the excluded ones with their reasons and what would fix them, the lanes, the bootstrap commands. Then ask one question: write it?

## 6. Write

Only after the person's yes: `lng setup calibrate ... --write` with the same arguments, or copy the final file to `<root>/.claude/lng.json`. Run `lng adapter check <root>/.claude/lng.json`. Suggest a commit of `.claude/lng.json` (do not commit it yourself unless asked). Remind the person that `lng plan` warns about drift when a mask matches no file; run setup again after a stack migration.
