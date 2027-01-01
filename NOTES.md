# Notes

## Useful binaries
| command | what it does | rebuild |
|---|---|---|
| `claude-scope` | shows and changes what Claude Code loads in a folder | none, it is a script |

Linked from `~/coding/claude/bin`; the file is `claude_scope.py`. Its Bash completion is linked from
`~/coding/claude/share/bash-completion/completions`.

The `/scope` skill is in `skill/`, linked from `~/.claude/skills/scope`.

## Documented in
- `README.md`: commands, which files count, limits, tests
- `KICKOFF.md`: the original brief, with the facts known then

## Decisions after the brief (2027-01-01)
- Renamed from `claude-pick`. Run alone, it shows its help; the checklist is `conf`.
- `edit` takes one name and shows its files; `conf` takes one file and shows its names. `catalog` became `list -l`.
- In a subfolder or worktree it writes to the main checkout's root.
- Recommendations cover skills, plugins, MCP servers, model and output style, not permissions.
- A project may have its repo and `settings.local.json` before its kickoff.
- `check` reviews settings suggested in `.claude/settings.suggested.json`, each with a reason, before the first session.
  `apply` is for scripts.

## Wrapup (2027-01-01)
- Started: 2027-01-01 02:25 EST, context 32,846; wrapup: 2027-01-01 05:02 EST, context 393,815
- Model: claude-opus-5-6, 148 replies
- Done: the bugs of the first version are fixed, `sources` and `why` explain a folder's config, and recommended settings
  can be prepared and reviewed. `tests/test_live.py` compares the answers with real sessions; all 43 tests pass.
- `handoff` was prepared with a brief and recommended settings, and has been started since. That was with `apply`.
  `check` came later and hasn't been used for a real project yet.
- Nothing to build. Not covered by tests: synced skills and plugins in a live session, managed settings, workflows.
