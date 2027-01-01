# claude-scope

Shows where a folder's Claude Code config comes from, and sets which skills, plugins and MCP servers load
there. Python 3.13+, standard library only. Linked as `~/coding/claude/bin/claude-scope`. The brief is
`KICKOFF.md`, from when the tool was called `claude-pick`.

```
claude-scope edit                      # a checklist; then start claude: claude-scope edit && claude
claude-scope list [--json] [DIR]       # what is on and off
claude-scope sources [--json] [DIR]    # every file that contributes, with its scope
claude-scope why [--json] NAME [DIR]   # one value: the file that decided it, and those that lost
claude-scope catalog [--json] [DIR]    # a description of everything there is to choose from
claude-scope apply [--yes] FILE [DIR]  # check recommended settings, show the difference, write them
claude-scope help [COMMAND]            # -h and --help do the same
```

`DIR` is the folder `claude` would be started in. Exit status: 0; 1 if you quit `edit` or don't confirm
`apply`; 2 for an error or a refusal.

## What it writes

Only `.claude/settings.local.json`, and only the entries that change. An entry that equals what the other files
already give is removed. In a subfolder or worktree it writes to the main checkout's root, which affects the
whole repository; the checklist says so.

## Recommended settings for a new project

`catalog --json` lists the choices. Write the chosen ones to a file and pass it to `apply`:

```json
{
  "skillOverrides": {"pinky": "off"},
  "enabledPlugins": {"claude-obsidian@agricidaniel-claude-obsidian": true},
  "deniedMcpServers": [{"serverName": "cua"}],
  "disableBundledSkills": true,
  "model": "opus",
  "outputStyle": "Concise"
}
```

`apply` refuses other keys, unknown names, and choices that another file would overrule. It also refuses a folder
that isn't the root of a repository: run `git init` first, or the settings would go to the repository around it.

## Which files count

Checked against Claude Code 2.1.358 by `tests/test_live.py`. `config_files()` is the only place that knows them.

| what | where it is read |
|---|---|
| local settings | the repository's root, in a worktree the main checkout's; then a file left in the start folder. Outside a repository, in a bare repository's worktree, or if the root is the home folder: the start folder |
| shared settings | the start folder only |
| skills, commands, agents, output styles | `~/.claude`, and every folder from the start folder up to the repository's root. Outside a repository: up to the home folder. A worktree that has none at its root uses the main checkout's |
| `.mcp.json` | the start folder and every folder above it, also outside the repository |
| `/mcp` switches, local MCP servers | `~/.claude.json`, under the main checkout's root |
| `CLAUDE.md`, `CLAUDE.local.md`, `.claude/rules/` | the start folder and every folder above it |
| `AGENTS.md` | the same, but by default only if no `CLAUDE.md` or `CLAUDE.local.md` counts |
| imports and linked rules from outside the start folder | only once approved for the project |
| auto memory | under the main checkout's root |

## Limits

- Synced skills and plugins need a signed-in session, so the live tests leave them out. Managed settings and
  workflows follow the docs, untested. `sources` marks these.
- `list` and `edit` leave out Claude Code's `@builtin` plugins, claude.ai connectors and plugin skills.
- Not taken into account: `allowedMcpServers`, the approval that an interactive session asks for before it uses
  a `.mcp.json` server, and keys that Claude Code ignores in project files.
- Text values are printed only for a few harmless keys (`PRINTABLE`). For the rest it says that they are set.

## Tests

    python3 -m unittest discover tests

`test_live.py` starts real sessions with a throwaway home and a stand-in for the API on this machine, so nothing is
sent out. All tests take about half a minute; each can also run by itself, in parallel.
