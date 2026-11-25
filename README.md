# lng — loops and graphs for Claude Code

A local Claude Code plugin. A deterministic gate checks each worker once, when it stops: commits, scope, the project's checks and test integrity. A validated graph of units decides what runs in parallel and what waits. The person approves only the final merge, and the tests of risky units.

- Spec: [docs/spec.md](docs/spec.md). Module seams: [docs/internals.md](docs/internals.md).
- Install once: `claude plugin marketplace add ~/Projects/lng`, then `claude plugin install lng@lng`. Enable per project in `.claude/settings.json` (`"enabledPlugins": {"lng@lng": true}`).
- Per project: `/lng:setup` writes `.claude/lng.json`. Then `/lng:graph <task>`.
- Engine tests: `python3 -m unittest discover -s plugins/lng/tests`.
