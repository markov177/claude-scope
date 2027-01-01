# claude-scope

Shows where a folder's Claude Code config comes from, and sets which skills, plugins and MCP servers load
there. Python 3.13+, standard library only. The brief is
`KICKOFF.md`, from when the tool was called `claude-pick`.

```
claude-scope list [-l] [KIND] [--json] [DIR]    # what is on and off; -l adds descriptions
claude-scope sources [KIND] [--json] [DIR]      # which files count; a KIND adds what each contributes
claude-scope why [KIND] [--json] [NAME] [DIR]   # the file that decided NAME, and those it overrides
claude-scope check [--again] [DIR]              # review suggested settings, before starting claude
claude-scope edit [KIND] NAME [DIR]             # change one name, in any of the files that can set it
claude-scope conf [SOURCE] [DIR]                # change one file, all its names: local, shared, user or a path
claude-scope apply [--yes] FILE [DIR]           # set many values from JSON, after checking them
claude-scope help [COMMAND]                     # -h and --help do the same
```

`KIND` is `-s` settings, `-m` MCP servers, `-i` instructions, `-k` skills, `-p` plugins; `list` and `sources` also
take `-a` for all. It narrows Tab as well: `claude-scope why -m <TAB>` offers the MCP servers.
`DIR` is the folder `claude` would be started in. Typical use: `claude-scope check && claude`.

Exit status: 0; 1 if you quit `check`, `edit` or `conf` or don't confirm `apply`; 2 for an error or a refusal.
Colors are left out when the output isn't a terminal or `NO_COLOR` is set; `FORCE_COLOR` keeps them.

## What it writes

The settings files you change in `edit` or `conf`, and only the entries that change; the file is read again just
before. `conf` removes an entry that equals what the weaker files give, `edit` writes exactly what you choose. The
project's local file is at the main checkout's root, also from a subfolder or worktree; the screen says so.
In both, `e` opens the file in `$EDITOR`. `~/.claude.json` is never written, because running sessions rewrite it.

## check

Whoever prepares a project, usually Claude, picks names from `list --json` and writes suggestions to the project's
`.claude/settings.suggested.json`. Claude Code doesn't read that file.

```json
{
  "settings": {"skillOverrides": {"pinky": "off"}, "deniedMcpServers": [{"serverName": "cua"}]},
  "reasons": {"pinky": "no phone work", "cua": "no sandboxes needed"}
}
```

`claude-scope check` shows each with its reason. You accept or change them, and Enter writes `settings.local.json` and
marks the suggestions as reviewed. After that, and in a project without suggestions, `check` ends at once with status
0, so `claude-scope check && claude` always works. Without a terminal it prints the suggestions and any problems, so
Claude can verify what it wrote.

## apply

For scripts. It is the counterpart of `list --json`:

    claude-scope list --json OLD | claude-scope apply --yes - NEW     # copy a project's choices

It shows the difference and asks, unless `--yes` is given. These keys are accepted, in `check` too:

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

It refuses other keys, unknown names, and choices that another file would overrule. It also refuses a folder
that isn't the root of a repository: run `git init` first, or the settings would go to the repository around it.

## The /scope skill

`skill/SKILL.md` lets Claude use the tool. It is linked as `~/.claude/skills/scope`.

    claude "/scope why does /pinky not show up here?"     # answers from `why`, `sources` and `list`
    claude "/scope suggest a static site, no servers"     # writes .claude/settings.suggested.json, with reasons

Use that file with `claude-scope check`, or take all of it with `claude-scope apply .claude/settings.suggested.json`.

## Install

    git clone https://github.com/markov177/claude-scope && cd claude-scope
    ln -s "$PWD/claude_scope.py" ~/.local/bin/claude-scope     # any folder on PATH
    ln -s "$PWD/skill" ~/.claude/skills/scope                  # optional
    source completion/claude-scope.bash                        # optional, in ~/.bashrc; needs bash-completion 2.12

Made and tested on Linux.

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
- `list` and `conf` leave out Claude Code's `@builtin` plugins, claude.ai connectors and plugin skills.
- Not taken into account: `allowedMcpServers`, the approval that an interactive session asks for before it uses
  a `.mcp.json` server, and keys that Claude Code ignores in project files.
- Text values are printed only for a few harmless keys (`PRINTABLE`). For the rest it says that they are set.

## Tests

    python3 -m unittest discover tests

`test_live.py` starts real sessions with a throwaway home and a stand-in for the API on this machine, so nothing is
sent out. All tests take about half a minute; each can also run by itself, in parallel.
