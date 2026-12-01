---
name: setup
description: "Set up lng for this project: detect the stack and its checks, calibrate them on a clean HEAD, show the result once, and after the person's yes write .claude/lng.json. Manual start only."
argument-hint: "[project root]"
disable-model-invocation: true
---

# lng setup: $ARGUMENTS

Goal: a calibrated `.claude/lng.json` for this project. The root is `$ARGUMENTS`, or the git root of the current directory. `lng` is on the Bash PATH while the plugin is enabled; if it is not found, stop: the plugin is not enabled for this project.

You propose, the program measures and places. The person answers at most two questions: whether commands that start services or reach the network may run, and whether to write the result. Do not ask how to verify the project, which checks are slow, or where a check belongs: calibration measures that. Do not edit `.claude/lng.json` by hand before the person says yes.

## 1. Detect

```
lng setup detect --root <root> > <scratch>/proposal.json
```

The proposal lists every check with its `cmd`, `when`, `timeout` and `source`. Sources by trust: `ci:` (CI configuration), `docs:` (the checks section of `AGENTS.md` or `README`), `marker:` (markers of the language profiles: `Cargo.toml`, `package.json` scripts, `pyproject.toml`). Frameworks and engines have no profile: for an Unreal project (`*.uproject`), start the proposal from the example adapter `docs/examples/unreal.lng.json` in the lng repository; its `env` placeholders are the one thing to get from the person.

## 2. Refine without asking

Read the project (its CI files, `AGENTS.md`, `README`, the scripts the commands call) and improve the proposal file yourself:
- fix a `when` mask that is wider or narrower than what the command reads;
- add a check the detectors cannot know (a structure script, a project test script);
- if detect fails with "no stack", write the checks from what the project's own docs and scripts run. Ask the person which commands check the project only when the repository names none;
- a check that can split its own work does so inside its command (shards, worker processes, the runner's parallel flag), when the project already has what that needs. lng never splits a check;
- when the project has both a fast and a full form of the same suite, keep both, with `covers` on the full one. Calibration decides which of them runs only at the end.

Keep the file valid: `lng adapter check <file>`. Do not show the proposal yet.

## 3. Ask only about services and the network

Calibration runs every check twice, in a throwaway worktree at HEAD (never in the checkout). Read the commands and ask the person, in one question, only about checks that:
- start services (`docker compose up`, databases);
- reach the network (installs, downloads, deploys, remote calls).

The proposal's `bootstrap` commands (`npm ci`, `uv sync`) fetch dependencies from the network: they belong in the same question, and `--bootstrap` is passed when the person agrees. Without it, checks run on a bare worktree and may fail only for missing dependencies.

A slow check is not a question: calibration measures it and places it. Pass what the person declines with `--skip <name>`. With nothing to ask, go on. Uncommitted work is not in HEAD: if the checkout is dirty, say so, since checks run on what is committed.

## 4. Calibrate

```
lng setup calibrate --root <root> --adapter <scratch>/proposal.json --out <scratch>/final.json [--skip NAME]... [--bootstrap]
```

Run it with `run_in_background: true` when the checks are long. It measures every check and places it:
- `gate`: runs at every worker stop;
- `heavy` (slower than `--heavy-secs`, 60): one at a time per machine;
- `deferred` (the gate checks together are over `--hook-secs`, 300; the longest go first): too long for the stop hook, `lng recheck` runs it;
- `final` (slower than `--final-secs`, 300, and a faster check watches every file it watches): runs once, in `lng final`;
- `parallel`: the second run of the local checks that are not heavy and need no service is made with all of them at once. All pass → the adapter gets `parallel: N` and these checks run at the same time from then on. `parallel: off (...)` names the checks that pass alone and fail beside the others: they share something (a port, a file, a cache directory).

Excluded, and not gates: `excluded (fails)` on a clean HEAD with the reason, `excluded (flaky)` when the two runs differ, `excluded (requires)` when the command is not installed here (with a proposed other runner), `excluded (env)` when an `env` placeholder is not filled.

## 5. Show the result once

Run `lng advisor status --root <root>` and put its line in the same message.

One message, a short table: each check with its command, its time and its place; the excluded ones with their reasons and what would fix them; the lanes; the bootstrap commands. Say what a `final` check means for the person: it runs once before the merge question, not per unit. When `parallel` is off, name the checks that disturb each other and what they share if the commands show it: fixing that is what turns it on at the next setup. Then one question: write it?

## 6. Write

Only after the person's yes: `lng setup calibrate ... --write` with the same arguments, or copy the final file to `<root>/.claude/lng.json`. Run `lng adapter check <root>/.claude/lng.json`; a `warning:` names a path that only a final check watches. Suggest a commit of `.claude/lng.json` (do not commit it yourself unless asked). Remind the person that `lng plan` warns about drift when a mask matches no file; run setup again after a stack migration.
