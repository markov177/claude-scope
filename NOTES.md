# Notes

## Useful binaries
| command | what it does | rebuild |
|---|---|---|
| `claude-scope` | shows and changes what Claude Code loads in a folder | none, it is a script |

Linked from `~/coding/claude/bin`; the file is `claude_scope.py`. Its Bash completion is linked from
`~/coding/claude/share/bash-completion/completions`.

## Documented in
- `README.md`: commands, which files count, limits, tests
- `KICKOFF.md`: the original brief, with the facts known then

## Decisions after the brief (2027-01-01)
- Renamed from `claude-pick`. Run alone, it shows its help; the checklist is `conf`.
- `edit` takes one name and shows its files; `conf` takes one file and shows its names. `catalog` became `list -l`.
- In a subfolder or worktree it writes to the main checkout's root.
- Recommendations cover skills, plugins, MCP servers, model and output style, not permissions.
- A project may have its repo and `settings.local.json` before its kickoff.
