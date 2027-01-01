---
name: scope
description: Answer questions about what Claude Code loads in a folder and which settings file decides it (skills, plugins, MCP servers, model, output style, CLAUDE.md and rules), or suggest settings for a project as a JSON file for `claude-scope apply` or `check`. Use when the user types /scope, asks why something is on, off or missing in Claude Code, or asks which skills, plugins or servers a project should have.
argument-hint: '[question | suggest [what the project is for]]'
allowed-tools: Bash(claude-scope list *), Bash(claude-scope list), Bash(claude-scope sources *), Bash(claude-scope sources), Bash(claude-scope why *), Bash(claude-scope help *), Bash(claude-scope check *)
---

Request: $ARGUMENTS

Use the `claude-scope` command for facts, not memory: it knows which files count, and it never prints secrets.
This is the state of the current folder:

!`claude-scope list`

With no request, say in a few lines what stands out above, and that you can answer a question or suggest settings.

## Commands
Each takes a folder as its last argument (default: the current one), and `--json` for everything in full.

| to find out | run |
|---|---|
| why something has its value | `claude-scope why [-s -m -i -k -p] NAME`; the flag picks settings keys, MCP servers, instructions, skills or plugins |
| which files count, and what each sets | `claude-scope sources -a` |
| descriptions, and the known models and output styles | `claude-scope list --json` |

## Answering a question
Name the value, the file that decides it and what it overrides. If the user wants it changed, give the command for it:
`claude-scope edit NAME` (one name, any file) or `claude-scope conf [local|shared|user]` (one file). Both need the
user's terminal, so you can't run them. If `why` shows more than one thing with that name, add the flag for the right
kind (`claude-scope edit -k NAME`), or `edit` refuses. Say who a change affects: `user` is every folder, `local` is this project.

`list` shows what a new session would load. This session may differ if files have changed since it started, or if
it was started with options such as `--settings`.

## Suggesting settings
1. Learn what the project needs: the request, then `KICKOFF.md`, `README.md` and `CLAUDE.md` if they exist. Ask only
   if that leaves it unclear.
2. Choose from `claude-scope list --json`, by exact name. Suggest only changes that matter: turn on what the work
   needs, turn off what it clearly doesn't. MCP servers cost the most, because they start with every session. Leave
   out whatever is already right, and mention what you weren't sure about.
3. Write `.claude/settings.suggested.json` at the root of the project's git repository. Claude Code doesn't read this
   file. If there is one already, read it first, and ask before you replace suggestions that have no `reviewed` date.

   ```json
   {
     "settings": {
       "skillOverrides": {"SKILL": "on | name-only | user-invocable-only | off"},
       "enabledPlugins": {"PLUGIN@MARKETPLACE": true},
       "deniedMcpServers": [{"serverName": "SERVER"}],
       "disableBundledSkills": true,
       "model": "opus",
       "outputStyle": "Concise"
     },
     "reasons": {"SKILL": "a few words", "PLUGIN": "...", "SERVER": "..."}
   }
   ```

   Every key is optional, and no others are accepted. Give a reason for each name.
4. Run `claude-scope check DIR`. Without a terminal it only prints the suggestions and what can't be used. Fix those.
   If it says that the folder isn't the root of a repository, tell the user to run `git init` there first.
5. Show the suggestions as a short table with their reasons, then both ways to use the file:
   - `claude-scope check` to review them one by one
   - `claude-scope apply .claude/settings.suggested.json` to take them all, after seeing the difference

Never run `apply` unless the user asks you to, and don't edit `settings*.json` files yourself. Changes count from the
next session.
