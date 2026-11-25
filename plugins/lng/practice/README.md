# lng base practice catalog

The base layer of the anti-pattern catalog (spec section 13). Every project that enables lng gets these entries; a project turns one off only through `practice.off` in its adapter, with a reason.

- One markdown file per entry. The frontmatter is one JSON object between `---` lines. The body has the sections `## Problem`, `## Before`, `## After` and `## Checklist`.
- `Before` and `After` hold fenced examples whose info string names a file, for example ```` ```sh file=ci/up.sh ````. `lng practice verify` writes them into a scratch directory: `Before` must give at least one finding, `After` none.
- Ids here start with `lng.`. Project entries live in `.claude/lng/practice/` of the project and start with `project.`.
- `README.md` and directories whose names start with `_` are not entries.
- Fields: `id`, `title`, `languages` (profile names or `["any"]`), `paths`, optional `exclude`, `severity` (`error`, `warn`, `review`), `engine` (`pattern`, `structural`, `command`, `review`), `rule` (the engine's options), `origin`, `occurrences` (two or more, or a `justification`).
- A `pattern` rule's `regex` may be an object of profile name to regex, for a class whose forms differ per language (`skipped-test.md`). `integrity: {files, name}` makes an entry a static rule of test integrity as well (spec 9.4, 13.2): `files` is `tests`, `code` or `harness`, `name` the rule name test integrity reports.
- `wait-without-timeout.md` is the format example of a plain entry; `skipped-test.md` of a per-profile one.

Commands: `lng practice show <id>`, `lng practice for <paths...>`, `lng practice verify`.
