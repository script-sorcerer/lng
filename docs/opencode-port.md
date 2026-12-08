# lng for OpenCode — port spec

Status: draft, 2026-12-03; retargeted 2026-12-08. Target: OpenCode 2.4.6 (`@opencode/cli`, the `latest` release on npm on 2026-12-08) and its plugin API `@opencode/plugin` 2.4.6. The spike of section 3 ran on 2.4.4; its facts are not measured again on 2.4.6, and tickets 34 and 35 confirm them there. The older line `opencode-ai` 1.x and its hooks API are out of scope.

## 1. Problem

lng runs only inside Claude Code. The engine (`scripts/lng/`) is plain Python and git, but the parts that connect it to the host are Claude Code features: the `SubagentStop` hook with `decision: block`, `isolation: worktree` on the Agent tool, the JSONL transcript the hook names, `SendMessage` to resume a worker, the `advisor` tool, plugin agents and skills. The person wants the same loops and graphs in OpenCode, set up the same way on every machine they use, without changing how lng works in Claude Code.

## 2. Goals and non-goals

Goals:
- `/lng-graph` and `/lng-setup` in OpenCode run the same CLI, the same gate and the same verdicts as `/lng:graph` and `/lng:setup` in Claude Code.
- One engine. The port adds a host layer and a plugin; it does not copy `scripts/lng/`.
- Claude Code is unchanged: in a run planned under Claude Code every output of `lng` is byte-identical to today, and the full suite passes without edits to existing tests.
- One adapter per project (`.claude/lng.json`) serves both hosts.
- One script sets up OpenCode and the plugin on a new machine, and one command checks the setup.

Non-goals:
- OpenCode 1.x.
- Running one lng run from both hosts at once.
- Publishing the plugin to npm. It is installed from this repository, like the Claude plugin.

## 3. What the spike established

Spike of 2026-12-03 on OpenCode 2.4.4, `opencode run --standalone` without `--auto`, worker model `opencode/deepseek-v4.1-flash-free`, a throwaway repository. The plugin was a project plugin in `.opencode/plugins/`, written against the promise API (`export default {id, setup(ctx)}`).

| Fact | Evidence |
|---|---|
| `ctx.session.hook("experimental.idle", ...)` runs in the worker's session when it has finished and has no pending input. `ctx.session.synthetic({sessionID, text})` inside the hook makes the same session go on in the same execution, with the text as a `synthetic` message. This is `SubagentStop` with `decision: block`. | run 4: idle → red → synthetic → the worker added the missing file and committed → idle → green |
| `ctx.session.prompt` followed by `ctx.session.wait` returns only after the last idle, when the hook has let the session go. | run 4: `spawn-done` logged after the second gate |
| `ctx.session.create` ignores `location` without an error: the session runs in the project root, even when the location is a worktree made by `ctx.worktree.create`. `ctx.session.move({sessionID, directory})` after `create` moves it: shell cwd, `git rev-parse --show-toplevel`, relative edits and plain `git commit` are then the worktree's, and the transcript opens with `location-switched`. The move works for a plain `git worktree add --detach` directory too. | run 1 (create only: the worker committed on `main`); probe `create-only` (API worktree, no move: `pwd` is the project root); runs 2–4 and probe `move-plain` (move: everything in the worktree) |
| OpenCode starts a plugin instance per directory. The idle hook of a worker runs in the instance of its worktree, which shares no memory with the orchestrator's instance. | run 2: the hook's in-memory map was empty; runs 3–4: the hook found the unit by its `LNG-UNIT` line |
| Two `lng_spawn` calls in one message run concurrently in two worktrees without touching each other or `main`. The orchestrator's turn continues when both have returned. | run 3 |
| `ctx.session.context({sessionID})` returns the transcript: messages with `type` (`location-switched`, `user`, `synthetic`, `assistant`, ...); assistant messages carry `agent`, `model {id, providerID}`, `tokens {input, output, reasoning, cache {read, write}}`, `cost`, and `content` blocks `text`, `reasoning` and `tool` (`name`, `state.input`). The first message is `location-switched`, not the task. | run 4, dumped transcript |
| Tool names and inputs differ from Claude Code: `shell` (`command`), `read`, `edit` (`path`, `oldString`, `newString`), `write` (`path`, `content`), `grep`, `glob`, `patch`, `subagent`, and the built-ins `opencode_worktree_create`, `opencode_session_move`. | `ctx.tool.list()`, run 4 |
| `ctx.shell.hook("create.before")` can prepend to `PATH`; a change to `env` reaches the command. | both probes: `lng hello` ran the plugin's stub |
| A worker agent whose `permissions` allow everything but `subagent` ran without any permission ask, without `--auto`. | runs 1–4 |
| Global plugins written for 1.x (`rtk`, `caveman`, `claude-mem`) are not loaded by 2.4.4. | `opencode plugin list`: no plugins; no `rtk` rewrite in any 2.4.4 run, while under 1.19.6 it rewrote every shell command in the transcript |
| The orchestrator model called `lng_spawn` through the code tool `execute`, which calls other tools from a script; the hooks saw both calls. | runs 1–4: `execute` then `lng_spawn` in the tool log |
| A plugin tool call of 700 seconds completes and returns its result; nothing ends it at ten minutes, unlike a Claude Code stop hook. Longer calls and the idle hook's own limit are not measured. | `lng_sleep` with 700 s: returned after 700.0 s, the run ended normally after 706 s |

## 4. Host model

The host is a property of the run. `lng plan` records it in `plan.json` as `host`: `opencode` when `LNG_HOST=opencode` is set (only the OpenCode plugin sets it), otherwise `claude`. Every later command reads the run's host, not the environment, so `lng recheck` typed in a terminal prints the texts of the host that runs the plan. `lng plan` refuses to change the host of an existing run.

| Concern | Claude Code | OpenCode |
|---|---|---|
| Start a worker | Agent tool, `subagent_type`, `isolation: "worktree"`, `run_in_background` | plugin tool `lng_spawn` (5.1) |
| Worker's worktree | made by Claude Code under `.claude/worktrees/`, at the main clone's HEAD | made by `lng_spawn` through `ctx.worktree.create` under `.opencode/worktrees/`, reset to the contract's base |
| Gate on stop | `SubagentStop` hook runs `lng gate` | `experimental.idle` hook runs `lng gate` with the same event (5.2) |
| Return a red | `decision: block` | the same `reason` as a `synthetic` message in the hook |
| Relay a text the orchestrator holds | `SendMessage` to the agent id | plugin tool `lng_resume` with the session id (5.1) |
| Advisor | the `advisor` tool in the worker's turn, and the `lng:advisor` agent | the `lng-advisor` agent through `lng_spawn`; OpenCode has no `advisor` tool |
| Transcript | JSONL written by Claude Code | JSONL written by the plugin from `ctx.session.context` (5.3) |
| Agents, entry points | plugin agents, skills `/lng:graph`, `/lng:setup` | agents `lng-worker`, `lng-test-author`, `lng-advisor`; commands `/lng-graph`, `/lng-setup` |
| `lng` on PATH | the plugin's `bin/` | `create.before` prepends `plugins/lng/bin` |
| Notify the person | `PushNotification` | `ctx.experimental.push`, when configured; otherwise only the final message |

The engine keeps the agent types `lng:worker`, `lng:test-author` and `lng:advisor`. The plugin maps `lng-worker` to `lng:worker` (and so on) when it builds an event, so `WORKERS`, `ADVISOR` and every verdict file are the same on both hosts.

## 5. Design

### 5.1 `lng_spawn` and `lng_resume`

`lng_spawn` arguments: `run`, `unit`, `agent` (`lng-worker`, `lng-test-author` or `lng-advisor`), `prompt`, `model` (`provider/model`), and for a worker or test author `base`. The orchestrator copies them from the output of `lng next` or `lng advise`, as it copies the Agent tool's parameters today.

1. Worker or test author: `git worktree add --detach .opencode/worktrees/lng-<run>-<unit>-<n> <base>` from the project root (`n` counts fresh agents of the unit). The advisor runs in the project root and gets no worktree.
2. `ctx.session.create` with `parentID` (the calling session), `agent` and `model`; then `ctx.session.move` to the worktree, and `ctx.session.get` must report the worktree as the location before anything is prompted (section 3: `create` alone leaves the session in the project root).
3. `lng started --run R --unit U --agent <session id>`. The orchestrator does not call `lng started` after `lng_spawn`.
4. `ctx.session.prompt`, then `ctx.session.wait`. The gate loop runs meanwhile in the worker's own instance (5.2).
5. A session that ended with no assistant text and no tool call, or with a session error, is not a stop: `lng_spawn` records the verdict `error` through `lng gate-error --run R --unit U --reason <the error>` (no attempt spent) and returns it.
6. Return the session id, then the output of `lng collect --run R --unit U`.

`lng_resume` arguments: `run`, `unit`, `session`, `text`. It prompts the existing session with the text, waits, applies step 5, runs `lng started`, and returns like step 6. The stop of a resumed worker goes through the same hook, so it is gated like any other stop.

Interruption: both tools read the tool call's `signal`. When the person stops the orchestrator, they call `ctx.session.interrupt` on the worker's session and return what `lng collect` prints at that moment.

Several `lng_spawn` calls in one message run in parallel. The orchestrator's next turn starts when all of them have returned, so `/lng-graph` works in batches: dispatch what `lng next` prints, collect each unit when the batch returns, dispatch again. Ticket 36 tries a per-unit wake-up instead: `lng_spawn` returns at once, and the plugin posts the collect line to the orchestrator's session with `ctx.session.synthetic` when the unit's gate lets it go. It replaces the batch only if a run shows each notice arriving once and the orchestrator acting on it.

### 5.2 The stop

The plugin registers `experimental.idle` in every instance. On each call:
1. Read `ctx.session.context`. The session is an lng agent when its agent is `lng-worker`, `lng-test-author` or `lng-advisor` and a `user` message holds an `LNG-UNIT:` or `LNG-ADVISE:` line; otherwise return.
2. `background` lists work of the session itself that still runs → return: the session wakes again when it ends.
3. Write the transcript (5.3).
4. Worker or test author: run `lng gate` with this event on stdin: `agent_type` (mapped), `agent_id` (session id), `cwd` (the instance's directory, which is the worktree), `agent_transcript_path`, `last_assistant_message` (the last non-empty `text` block of the last assistant message), `background_tasks: []`. On `{"decision": "block", "reason": R}`: `ctx.session.synthetic({sessionID, text: R})`. Otherwise return, and the session goes idle.
5. Advisor: run `lng advised` with the same kind of event. It never blocks.

The hook starts `lng gate` and `lng advised` as asynchronous child processes, so a long gate in one worktree never holds another instance. `LNG_HOOK_WAIT` is set from the measured limits of the idle hook and of a tool call (ticket 35); a gate past it detaches as in Claude Code, `lng collect` says the gate is still checking, and the orchestrator runs `lng wait`.

The test in step 1 is the agent and the marker line only, not the presence of `.claude/lng.json`: a worktree at a base without the adapter is still gated.

### 5.3 Transcript

`lng transcript opencode --out <path>` reads the JSON of `ctx.session.context` on stdin and writes a Claude-shaped JSONL, one line per message:
- `user` and `synthetic` messages → `{"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": ...}]}}`, so the `LNG-UNIT` line and every return are found as today; `location-switched` and other control messages are dropped;
- `assistant` messages → `{"type": "assistant", "message": {"role": "assistant", "id": <message id>, "model": "<model.providerID>/<model.id>", "content": [...], "usage": {...}}}`; the model is written in the adapter's `provider/model` form, so the advisor check compares like with like, with `text` blocks and one `tool_use` block per `tool` block; `reasoning` blocks are dropped;
- tool names and input keys map by a fixed table: `shell`→`Bash` (`command`), `read`→`Read` (`path`→`file_path`), `grep`→`Grep`, `glob`→`Glob`, `list`→`LS`, `edit`→`Edit` (`path`, `oldString`, `newString`→`file_path`, `old_string`, `new_string`), `write`→`Write` (`path`, `content`→`file_path`, `content`). The key tables of `read`, `grep`, `glob` and `list` are taken from 2.4.6 in ticket 34. The code tool `execute` is denied to lng agents (5.6), so every call they make is a plain tool call in the transcript. Any other tool (`patch`, `subagent`, `webfetch`, ...) keeps its name and input, so the blind audit treats it as a tool it cannot audit (red while paths are blind), as today;
- `tokens.input`, `tokens.output`, `tokens.cache.read` and `tokens.cache.write` map to the usage keys `process_ledger.tokens` reads.

The plugin writes the file to `~/.cache/lng/transcripts/opencode/<session id>.jsonl` and rewrites it at every stop. For runs with host `opencode`, `integrity_blind.TRANSCRIPTS` also matches `/.cache/lng/transcripts/` and OpenCode's data directory, so a worker that reads either is red; for `claude` runs the audit is unchanged.

### 5.4 Host layer in the engine

All in `scripts/lng/`, by the run's host:
- `lng next` prints, for `opencode`, the `lng_spawn` arguments: `agent`, `model` (5.5), `base`, `run`, `unit`, `prompt`. The prompt is the same.
- `lng advise` prints the `lng_spawn` arguments for `lng-advisor`. `advice.judge` accepts the advisor's model when it equals the adapter's OpenCode advisor model, instead of requiring Fable.
- `lng advisor status` prints, for `opencode`, the advisor model the adapter names or that the advisor is off, and whether the plugin ships `lng-advisor`.
- Every text that names `SendMessage`, the Agent tool, `run_in_background` or `isolation` has an OpenCode wording that names `lng_resume`, `lng_spawn` or nothing (`advice.py`, `gate.cmd_recheck`, `graph.py`). One function per text picks the wording; the Claude texts stay byte-identical.
- `forbidden_roots` also holds the project root for `opencode`.
- `lng gate-error` writes the verdict `error` for a unit whose session failed (5.1, step 5).

### 5.5 Adapter and models

The adapter gains an optional `hosts.opencode` object; Claude Code ignores it:
```json
"hosts": {"opencode": {"models": {"worker": "litellm/<deepseek v4.1 flash id>",
                                   "test_author": "litellm/<deepseek v4.1 flash id>",
                                   "advisor": "litellm/<kimi id>"}}}
```
- The person's choice (2026-12-03): DeepSeek v4.1 Flash, served from the person's own servers behind a LiteLLM proxy, executes (workers and test authors); Kimi, behind the same LiteLLM proxy, checks and conducts (the advisor, and the orchestrator session the person starts `/lng-graph` in). Kimi is the default checker; GLM, if the proxy serves it, stays a choice per adapter. Every model of the port goes through the one `litellm` provider.
- `lng adapter check` rejects a model that is not `provider/model`. Under `opencode`, `lng next` and `lng advise` refuse to dispatch while the needed model is missing and name the key. With `"advisor": false` the advisor model is not needed.
- The orchestrator's model is the model of the OpenCode session, not an adapter key; `/lng-setup` names the recommended one.

### 5.6 Plugin package and setup on a machine

```
plugins/lng-opencode/
  package.json          name "lng-opencode", peer dependency "@opencode/plugin" 2.4.x and "effect" 4.x
  src/index.ts          lng_spawn, lng_resume, lng_prune, the idle hook, the shell hook, agents and commands
  agents/               lng-worker.md, lng-test-author.md, lng-advisor.md
  commands/             lng-graph.md, lng-setup.md
  setup.sh              sets up a machine (below)
  README.md
```
- The plugin finds the engine at `../lng/bin/lng` relative to itself.
- It is installed globally (`plugins` in the global OpenCode config), because every worktree has an instance of its own. Its tools act only in a project whose root holds `.claude/lng.json`; the idle hook acts on any lng agent (5.2).
- Agents and commands are added through `ctx.agent.transform` and `ctx.command.transform`, so every instance sees them. lng agents get only `allow` and `deny` rules, never `ask`: an ask nobody sees would hang `ctx.session.wait`. Workers and test authors allow every action but `subagent` and `execute`; the advisor allows reads and `shell` and denies edits, `subagent` and `execute`.
- `lng_prune --run R` removes the worktrees of merged units with `git worktree remove`; `/lng-graph` runs it after a green `lng final`.

`setup.sh`, idempotent, for macOS and Linux, the only systems the person's machines run as of 2026-12-03; Windows is out of scope until a Windows machine joins:
1. installs `@opencode/cli` at the version this spec targets, from npm, checking the package integrity;
2. adds the plugin to the global OpenCode config by absolute path, keeping the rest of the config;
3. writes a `litellm` provider entry, OpenAI-compatible, for the executor and checker models when it is missing: its base URL from `LITELLM_BASE_URL` and its key read from `LITELLM_API_KEY` at run time, never written into the config; it lists the proxy's `/v1/models` and stops with that list when the configured DeepSeek v4.1 Flash id or Kimi id is not among them;
4. runs `lng opencode doctor`, which checks: the OpenCode version, that the plugin loads, the three agents and two commands, each model of a given adapter answers one prompt, and a worktree round trip on a scratch repository (create, a session there whose shell reports the worktree, remove).

## 6. Claude Code stays as it is

- Runs planned under Claude Code have `host: "claude"` and behave as today. The existing tests pass without edits.
- New tests run every changed output under both hosts; the `claude` expectation is the current text, copied from the existing tests.
- `plugins/lng/hooks/hooks.json`, the Claude agents and the skills are not edited by this port.

## 7. Known costs and limits

- `experimental.idle` and `session.synthetic` were experimental in 2.4.4, the version of the spike. `lng opencode doctor` checks the gate loop on every machine, and a change in OpenCode shows there first.
- The orchestrator sees results per batch until the per-unit wake-up of 5.1 is proven.
- Worktree isolation is a directory, as in Claude Code: a write to an absolute path outside the worktree is caught by the gate's scope and structure checks, not prevented.
- A plugin of the person that rewrites tool input changes the transcript the audit reads. None is active under 2.4.6 on the person's machine (`opencode plugin list` on 2026-12-08: no plugins); `/lng-setup` names the global plugins it finds.
- No in-turn advisor: OpenCode workers get advice only from `lng-advisor`, before the last attempt and for `blocked`.

## 8. Open questions

- The executor model: DeepSeek v4.1 Flash behind the person's LiteLLM proxy. Its exact model id, the Kimi model id and the proxy's base URL are not recorded yet; ticket 37 takes them from the proxy's `/v1/models`.

## 9. Tickets

Numbering continues `docs/spec.md` section 15.

| # | Ticket | Blocked by | Done when |
|---|---|---|---|
| 33 | Host layer in the engine (5.4) and `hosts.opencode` in the adapter (5.5): `host` in `plan.json`, start parameters for `lng next` and `lng advise`, the advisor model check, `lng advisor status`, host texts, `forbidden_roots`, `lng gate-error`, `adapter check` for models | — | without `LNG_HOST` the full suite passes with no edits to existing tests; a run planned with `LNG_HOST=opencode` prints OpenCode texts in `lng recheck` started without the variable; under `opencode`, `lng next` prints `lng_spawn` arguments with the adapter's model and refuses without one, naming the key; an advisor transcript with the adapter's model gives `given`, one with another model `rejected`; no output of an `opencode` run names `SendMessage`, `run_in_background` or `isolation`; `lng gate-error` writes `error` and spends no attempt |
| 34 | Transcript conversion (5.3): `lng transcript opencode`, the tool and key tables (taken from 2.4.6), the model as `provider/model`, usage, `TRANSCRIPTS` for `opencode` runs | — | an `execute` call in a transcript is a hit while paths are blind; on the spike's transcript the gate finds the `LNG-UNIT` line, the last word `DONE`, the tool calls and the tokens; a blind read through `read`, `grep`, `glob` and `shell cat` is a hit; `patch` while paths are blind is a hit; a read of `~/.cache/lng/transcripts/` is a hit in an `opencode` run and not checked in a `claude` run |
| 35 | Plugin `plugins/lng-opencode` (5.1, 5.2, 5.6 without `setup.sh`): `lng_spawn`, `lng_resume`, `lng_prune`, the idle hook, the shell hook, agents and commands through transforms, active only with `.claude/lng.json`, interruption | 33, 34 | on OpenCode 2.4.6 without `--auto`: a worker gets a red back in the same session and turns green in its own worktree, and `gate.log` shows both stops; two gates of several minutes in two worktrees run at once and neither stalls the other session; a worker whose model is missing gives `error` with no attempt spent; two workers of one batch run in parallel; stopping the orchestrator interrupts the workers; a project without `.claude/lng.json` has no lng tool; `LNG_HOOK_WAIT` follows the measured limit |
| 36 | Agent and command texts (the paragraph below this table), the drift test, and the per-unit wake-up trial (5.1) | 35 | `/lng-graph` and `/lng-setup` load in OpenCode; the drift test fails when one text names an `lng` subcommand or verdict the other lacks; the wake-up trial is recorded here with its outcome, and the skill uses it only if it held |
| 37 | Machine setup (5.6): `setup.sh` and `lng opencode doctor` | 35 | on this Mac and on one other machine, from a clean OpenCode config, `setup.sh` then `lng opencode doctor` passes; a second `setup.sh` changes nothing |
| 38 | Live run on `lng-probe` in OpenCode with the chosen models: a tests-first unit and its implementation unit, a red returned and fixed, the advisor, merge, `lng final`, `lng_prune` | 36, 37 | the run ends green with the person's approval of the merge as the only step; the units, verdict kinds and merges match a Claude run of the same plan; found defects go to `docs/issues/` |

The agent texts of ticket 36: the Claude agent files without the `advisor` tool rule (item 11 of the worker) and without `isolation` and `tools`; step 3 (bring the worktree to the base) stays, since a return after red still needs `git merge <base>`. `commands/lng-graph.md` is `skills/graph/SKILL.md` with section 4 applied: no ToolSearch, no `run_in_background`, `lng_spawn` and `lng_resume` instead of the Agent tool and `SendMessage`, and the batch loop of 5.1.
