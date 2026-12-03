# lng for OpenCode — port spec

Status: draft, 2026-12-03. Target: OpenCode 1.19.6 (latest stable on npm on that date), plugin package `@opencode-ai/plugin` 1.19.6.

## 1. Problem

lng runs only inside Claude Code. The engine (`scripts/lng/`) is plain Python and git, but the parts that connect it to the host are Claude Code features: the `SubagentStop` hook with `decision: block`, `isolation: worktree` on the Agent tool, the JSONL transcript the hook names, `SendMessage` to resume a worker, the `advisor` tool, plugin agents and skills. The person wants the same loops and graphs in OpenCode, without changing how lng works in Claude Code.

## 2. Goals and non-goals

Goals:
- `/lng-graph` and `/lng-setup` in OpenCode run the same CLI, the same gate and the same verdicts as `/lng:graph` and `/lng:setup` in Claude Code.
- One engine. The OpenCode port adds a host layer and a plugin; it does not copy `scripts/lng/`.
- Claude Code is unchanged: with no host given, every output of `lng` is byte-identical to today, and the full suite passes without edits to existing tests.
- One adapter per project (`.claude/lng.json`) serves both hosts.

Non-goals:
- OpenCode's `v2` plugin API. In 1.19.6 it only registers agents, commands, skills and catalogs and has no session or tool hooks. The port uses the hooks API of `@opencode-ai/plugin` (`Hooks` in `dist/index.d.ts`). A move to `v2` is a later ticket, when `v2` has session and tool hooks.
- Running one lng run from both hosts at once.
- Publishing the plugin to npm. It is installed from this repository, like the Claude plugin.

## 3. What the spike established

Spike of 2026-12-03 on OpenCode 1.19.6 with `opencode/deepseek-v4.1-flash-free`, three experiments on a throwaway repository with git worktrees.

| Fact | Evidence |
|---|---|
| The built-in `task` tool waits for the subagent; background runs need `OPENCODE_EXPERIMENTAL_BACKGROUND_SUBAGENTS=true`. `task_id` resumes the same child session. | the tool's schema and description in the 1.19.6 binary |
| `tool.execute.after` fires after the child session is idle and can rewrite the tool's `output`. | experiment A: the orchestrator received `LNG VERDICT green` prepended by the hook |
| `client.session.prompt({path: {id}})` on an idle child session resumes it and resolves when it is idle again; the child's tool calls run the same hooks. | experiment A: red, prompt resolved after 6.2 s, the worker added the missing file, second gate green |
| A session created with `client.session.create({query: {directory: <worktree>}})` runs every tool in that worktree: `pwd`, `git rev-parse --show-toplevel`, relative paths and plain `git commit` all land there. OpenCode loads a separate instance (plugins, agents) for that directory. | experiment B |
| Such a session needs an explicit `model` in the prompt body when the config names no default model; without one it returned an empty answer and no error. | experiment B, first attempt |
| `shell.env` can prepend to `PATH` for the bash tool. | experiment B: `lng hello` ran a stub from the plugin's `bin/` |
| Two custom tool calls in one assistant message run concurrently; the orchestrator's turn continues only when both have returned. | experiment C: two 20 s sleeps overlapped, both returned at 44–46 s |
| `client.session.messages` returns `[{info, parts}]`; tool calls are parts with `type: "tool"`, `tool` (lower-case: `bash`, `read`, `edit`, `write`, ...) and `state.input` (`command`, `filePath`, `oldString`, `newString`, `content`); assistant `info` carries `modelID`, `providerID`, `tokens`, `cost`. | experiment A, dumped transcript |
| A global plugin that rewrites commands in `tool.execute.before` (here `rtk`) changes the stored `state.input`: the transcript shows `rtk git -C ... commit`, not the command the model wrote. | experiment A |

Not established, and checked by the tickets below: how long a tool call may run before OpenCode ends it; whether a `config` hook can add agents and commands that every directory instance sees.

## 4. Host model

`LNG_HOST` selects the host: `claude` (the default, and the value when the variable is unset) or `opencode`. Only the OpenCode plugin sets it, through `shell.env` and in the environment of every `lng` process it starts.

| Concern | Claude Code | OpenCode |
|---|---|---|
| Start a worker | Agent tool, `subagent_type`, `isolation: "worktree"`, `run_in_background` | the plugin tool `lng_spawn` (section 5.1) |
| Worker's worktree | made by Claude Code under `.claude/worktrees/` at the main clone's HEAD | made by `lng_spawn` under `.opencode/worktrees/lng-<run>-<unit>-<n>`, detached at the contract's base |
| Gate on stop | `SubagentStop` hook runs `lng gate` | `lng_spawn` runs `lng gate` when the session goes idle, with the same event on stdin |
| Return a red | `decision: block`, and `SendMessage` from the orchestrator for a background worker | `lng_spawn` prompts the same session with the block reason, inside the same tool call |
| Relay a text the orchestrator holds | `SendMessage` to the agent id | the plugin tool `lng_resume` with the session id |
| Advisor | the `advisor` tool in the worker's turn, plus the `lng:advisor` agent | the `lng-advisor` agent only; OpenCode has no `advisor` tool |
| Transcript | JSONL written by Claude Code | JSONL written by the plugin from `client.session.messages` (section 5.3) |
| Agents and entry points | plugin `agents/*.md`, skills `/lng:graph`, `/lng:setup` | agents `lng-worker`, `lng-test-author`, `lng-advisor`; commands `/lng-graph`, `/lng-setup` |
| `lng` on PATH | the plugin's `bin/` | `shell.env` prepends the plugin's `bin/` |
| Notify the person | `PushNotification` | none; the question goes in the final message |

The agent types the engine sees stay `lng:worker`, `lng:test-author` and `lng:advisor`. The plugin maps `lng-worker` to `lng:worker` (and so on) when it builds the event, so `WORKERS`, `ADVISOR` and every verdict file are the same on both hosts.

## 5. Design

### 5.1 `lng_spawn`

A plugin tool. Arguments: `run`, `unit`, `agent` (`lng-worker`, `lng-test-author` or `lng-advisor`), `prompt`, `model` (`provider/model`), and for workers `base`. The orchestrator copies them from the output of `lng next` or `lng advise`, as it copies the Agent tool's parameters today.

1. For a worker or test author: `git worktree add --detach <path> <base>` from the project root, path `.opencode/worktrees/lng-<run>-<unit>-<n>`, where `n` counts fresh agents of the unit. The advisor gets no worktree and runs in the project root.
2. `client.session.create` with `query.directory` set to the worktree and `parentID` set to the calling session.
3. `lng started --run R --unit U --agent <session id>` for a worker or test author. The orchestrator does not call `lng started` after `lng_spawn`; it still does after `lng_resume`.
4. `client.session.prompt` with the agent, the model and the prompt. It resolves when the session is idle.
5. The stop (section 5.2). For the advisor: write the transcript, then run `lng advised` with the advisor's event on stdin.
6. Return to the orchestrator: the session id, then the output of `lng collect --run R --unit U`.

Several `lng_spawn` calls in one message run in parallel (section 3). The orchestrator's next turn starts when all of them have returned. That replaces the Claude "every wake-up" with "every batch": `/lng-graph` dispatches what `lng next` prints, waits for the batch, collects each unit, and dispatches again. A unit that is ready while others of the batch still run waits for the batch. This is a known cost of the port (section 7).

### 5.2 The stop

When the worker's session is idle, the plugin:
1. writes the transcript (section 5.3);
2. runs `lng gate` with this event on stdin: `agent_type` (mapped, section 4), `agent_id` (the session id), `cwd` (the worktree), `agent_transcript_path`, `last_assistant_message` (the last non-empty text part of the last assistant message), `background_tasks: []`;
3. on `{"decision": "block", "reason": R}`: prompts the same session with `R`, and goes to 1 when it is idle again;
4. otherwise: returns (section 5.1, step 6).

The loop ends on its own: the gate stops blocking at `exhausted`, at a red that waits for the advisor, and at every verdict that is not red. The plugin sets `LNG_HOOK_WAIT` for the `lng gate` process to the gate's own limit when OpenCode does not end long tool calls (ticket 35 measures it). Otherwise a gate that detaches is handled as in Claude Code: `lng collect` says the gate is still checking and the orchestrator runs `lng wait`.

### 5.3 Transcript

`lng transcript opencode --out <path>` reads the JSON of `client.session.messages` on stdin and writes a Claude-shaped JSONL, one line per message:
- user text parts → `{"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": ...}]}}`; synthetic parts are kept, so the `LNG-UNIT` line and every return are found as today;
- assistant parts → `{"type": "assistant", "message": {"role": "assistant", "id": <message id>, "model": <modelID>, "content": [...], "usage": {...}}}`, with `text` blocks and one `tool_use` block per tool part;
- tool names and input keys map by a fixed table: `bash`→`Bash` (`command`), `read`→`Read` (`filePath`→`file_path`), `grep`→`Grep` (`pattern`, `path`, `include`→`glob`), `glob`→`Glob` (`pattern`, `path`), `list`→`LS` (`path`), `edit`→`Edit` (`filePath`, `oldString`, `newString`→`file_path`, `old_string`, `new_string`), `write`→`Write` (`filePath`, `content`), `todowrite`→`TodoWrite`. Any other tool keeps its name and input, so the blind audit treats it as a tool it cannot audit (red while paths are blind), as it does today;
- usage maps `tokens.input`, `tokens.output`, `tokens.cache.read`, `tokens.cache.write` to the keys `process_ledger.tokens` reads;
- a `bash` command that starts with `rtk ` is unwrapped before it is written: `rtk <program> ...` becomes `<program> ...` for programs the audit knows (`git`, `ls`, `grep`, `rg`, `find`, `cat`, `head`, `tail`), `rtk read X` becomes `cat X`, and any other `rtk` command stays as it is, so the audit reads it conservatively.

The plugin writes the file to `~/.cache/lng/transcripts/opencode/<session id>.jsonl` and rewrites it at every stop. `integrity_blind.TRANSCRIPTS` also matches `/.cache/lng/transcripts/` and OpenCode's own store (`/.local/share/opencode/`), so a worker that reads either is red, as one that reads `~/.claude/projects/` is today.

### 5.4 Host layer in the engine

All in `scripts/lng/`, behind `LNG_HOST`:
- `lng next` prints, for `opencode`, the `lng_spawn` arguments: `agent` (`lng-worker` or `lng-test-author`), `model` (section 5.5), `base`, `run`, `unit`, `prompt`. The prompt is the same.
- `lng advise` prints the `lng_spawn` arguments for `lng-advisor`. `advice.judge` accepts the advisor's model when it equals the OpenCode advisor model of the adapter, instead of requiring Fable.
- `lng advisor status` prints, for `opencode`, the advisor model the adapter names, or that the advisor is off, and whether the plugin ships `lng-advisor`.
- Every text that names `SendMessage`, the Agent tool, `run_in_background` or `isolation` names `lng_resume`, `lng_spawn` or nothing for `opencode` (`advice.py`, `gate.cmd_recheck`, `graph.py`). One function per text picks the wording, so the Claude texts stay where they are.
- `forbidden_roots` also holds the project root for `opencode`, since `lng_spawn` never runs a worker there.

### 5.5 Adapter

The adapter gains an optional `hosts.opencode` object:
```json
"hosts": {"opencode": {"models": {"worker": "provider/model", "worker_risky": "provider/model",
                                   "test_author": "provider/model", "advisor": "provider/model"}}}
```
`lng adapter check` rejects a model that is not `provider/model`. `lng next` and `lng advise` under `opencode` refuse to dispatch while the needed model is missing and name the key. With `"advisor": false` the advisor model is not needed. Claude Code ignores `hosts`.

### 5.6 Plugin package

```
plugins/lng-opencode/
  package.json          name "lng-opencode", main "index.ts", dependency "@opencode-ai/plugin"
  index.ts              lng_spawn, lng_resume, the stop loop, shell.env, the config hook
  agents/               lng-worker.md, lng-test-author.md, lng-advisor.md
  commands/             lng-graph.md, lng-setup.md
  README.md             install, enable, uninstall
```
- `index.ts` finds the engine at `../lng/bin/lng` relative to itself. There is one engine.
- The plugin is installed globally (an entry in `~/.config/opencode/opencode.json` `plugin`), because every worktree is a directory instance of its own and loads only global plugins and the worktree's own config. Its tools and hooks act only in a project whose root holds `.claude/lng.json`.
- Agents and commands reach every instance through the `config` hook. If ticket 35 finds that the hook cannot add them, `README.md` installs them as symlinks into `~/.config/opencode/agents` and `commands`.
- Worker agents allow `edit`, `bash` and the project's files, and deny `task`: a worker starts no subagents.
- `lng_prune --run R` removes the worktrees of merged units; `/lng-graph` runs it after a green `lng final`.

### 5.7 Agent and command texts

The OpenCode agent texts are the Claude ones without the `advisor` tool rule (item 11 of the worker), without `isolation` and `tools` frontmatter, and with step 3 ("bring the worktree to the base") kept: `lng_spawn` already starts at the base, and a return after red still needs `git merge <base>`. `commands/lng-graph.md` is `skills/graph/SKILL.md` with the host table of section 4 applied: no ToolSearch, no `PushNotification`, no `run_in_background`, `lng_spawn` and `lng_resume` instead of the Agent tool and `SendMessage`, and the batch loop of section 5.1. A test checks that both texts name the same `lng` subcommands and the same verdicts, so the two cannot drift silently.

## 6. Claude Code stays as it is

- No file under `plugins/lng/` changes behaviour when `LNG_HOST` is unset. The existing tests pass without edits.
- New tests run every changed output under both hosts; the `claude` expectation is the current text, copied from the existing tests.
- `hooks/hooks.json`, the Claude agents and the skills are not edited by this port.

## 7. Known costs and limits

- The orchestrator sees results per batch, not per unit (section 5.1). With `OPENCODE_EXPERIMENTAL_BACKGROUND_SUBAGENTS` a later ticket may wake it per unit.
- Worktree isolation is a directory, as in Claude Code: a worker that writes an absolute path outside its worktree is caught by the gate's scope and structure checks, not prevented.
- Plugins of the person that rewrite tool input (such as `rtk`) change the transcript. Only `rtk` is unwrapped; another such plugin can make the blind audit read a command wrongly. `lng-setup` names the global plugins it finds.
- No in-turn advisor: OpenCode workers get advice only from the `lng-advisor` agent before the last attempt and for `blocked`.

## 8. Open questions

- Models: OpenCode on this machine has no Anthropic provider (only OpenCode Zen, Hugging Face and LM Studio). Which models fill `hosts.opencode.models`, and is the advisor on for OpenCode at all? Until the person decides, the fixture adapter uses `opencode/deepseek-v4.1-flash-free` for every role and `"advisor": false`.
- `rtk`: unwrap it (section 5.3) or have `lng-setup` require it off for lng projects.

## 9. Tickets

Numbering continues `docs/spec.md` section 15.

| # | Ticket | Blocked by | Done when |
|---|---|---|---|
| 33 | Host layer in the engine (5.4) and `hosts.opencode` in the adapter (5.5): `LNG_HOST`, start parameters for `lng next` and `lng advise`, the advisor model check, `lng advisor status`, host texts, `forbidden_roots`, `adapter check` for models | — | with `LNG_HOST` unset the full suite passes with no edits to existing tests; under `opencode`, `lng next` prints `lng_spawn` arguments with the adapter's model and refuses without one, naming the key; an advisor transcript with the adapter's model gives `given` and one with another model `rejected`; no output under `opencode` names `SendMessage`, `run_in_background` or `isolation` |
| 34 | Transcript conversion (5.3): `lng transcript opencode`, the tool table, usage, the `rtk` unwrap, `TRANSCRIPTS` paths | — | on the spike's dumped transcript the gate finds the `LNG-UNIT` line, the last word `DONE`, the tool calls and the tokens; a blind read through `read`, `grep`, `bash cat` and `bash rtk read` is a hit; an unknown tool while paths are blind is a hit; a read of `~/.cache/lng/transcripts/` or `~/.local/share/opencode/` is a hit |
| 35 | Plugin `plugins/lng-opencode` (5.1, 5.2, 5.6): `lng_spawn`, the stop loop, `lng_resume`, `lng_prune`, `shell.env`, the config hook, global install, active only with `.claude/lng.json`; measure the longest tool call OpenCode allows | 33, 34 | a live worker in OpenCode 1.19.6 gets one red back in the same session and turns green in its own worktree, and `gate.log` shows both stops; two workers of one batch run in parallel; a worktree instance sees the lng agents; a project without `.claude/lng.json` sees no lng tool; the measured limit and the chosen `LNG_HOOK_WAIT` are recorded in this file |
| 36 | Agent and command texts for OpenCode (5.7) and the drift test | 35 | `/lng-graph` and `/lng-setup` load in OpenCode; the drift test fails when one text names an `lng` subcommand or a verdict the other lacks |
| 37 | Live run on `lng-probe` in OpenCode: a tests-first unit and its implementation unit, a red returned and fixed, the advisor (or `advisor: false`, per section 8), merge, `lng final`, `lng_prune` | 36 | the run ends green with the person's approval of the merge as the only step; `lng final` output matches a Claude run of the same plan in units, verdict kinds and merges; found defects go to `docs/issues/` |
