Turn `claude-pick` into a proper project: show where a folder's Claude Code config comes
from, and recommend one when a project is planned.

Working folder: `~/coding/claude/projects/claude-pick` (new project). Written 2027-01-01 by
the claude.ai chat that made the first version. To begin:

    cd ~/coding/claude/projects/claude-pick && git init && claude /kickoff

The `git init` has to come first here. "The bootstrap problem" below says why.

## What I asked for
1. Decide per project which skills, plugins and MCP servers load, by running a tool in the
   folder before starting `claude`. The first version does this.
2. Show **all configuration files, and at what scope**, that contribute to the current
   config of a given directory.
3. **Generate a recommended `settings.local.json` as part of planning a project**, along
   with things like its `KICKOFF.md`.

## Why
Nearly everything Claude Code can load is on by default, and its own tools (`/skills`,
`/plugin`, `/mcp`, `claude plugin list`) each show one part, without saying which file
decided it. `claude plugin list` even shows four identical rows for a plugin installed in
four places.

## What exists
`~/coding/claude/bin/claude-pick`: one Python file, standard library only, 260 lines,
not versioned anywhere. It is the source; move it into this project and link it back.
- `claude-pick` opens a curses checklist; `claude-pick --list` prints the same state.
- It writes only the rows that were changed, to `./.claude/settings.local.json`, and keeps
  the other keys in that file. A row set back to the global value is removed from the file.
- `q` exits with status 1, so `claude-pick && claude` starts nothing after a cancel.
- It leaves out Claude Code's `@builtin` plugins, claude.ai connectors and plugin skills.

## Decided
- It is run from a folder, before `claude`, and its choices are stored in local settings.
- Off by default stays as it is: `~/.claude/settings.json` turns things off, and a project
  turns on what it needs.

## Facts, checked on 2027-01-01 with Claude Code 2.1.358
Tested with throwaway configs, comparing what a session really loaded:

| what | key in `settings.local.json` | notes |
|---|---|---|
| skills | `skillOverrides`: `on`, `name-only`, `user-invocable-only`, `off` | The key is the skill's **folder** name, not `name:` in its frontmatter. No effect on plugin skills. |
| synced skills | the same, by bare name (`docx`) | `anthropic-skills:deep-research` is also set globally, so both keys have to change. |
| bundled skills | `disableBundledSkills` | A local `false` undoes the global `true`. |
| plugins | `enabledPlugins`: `true` / `false` | Works in any folder, even if the plugin was installed with local scope for another. |
| MCP servers | `deniedMcpServers`: `[{"serverName": "cua"}]` | Lists from all files are combined, so a folder can't undo a denial made elsewhere. |

Which files count:
- **Local settings belong to the git root**, not the folder `claude` starts in. A
  `settings.local.json` in a subfolder is still read, but the root's value wins for the same
  key. Outside a repo, the starting folder's file counts.
- **In a worktree**, the main checkout's local file is read as well, and wins.
- **Shared `.claude/settings.json`** is read only from the starting folder, never from the
  git root above it.
- `.mcp.json` and `.claude/skills/` at the git root do reach a session started in a subfolder.
- `--settings FILE` beats all of these files for one session.
- `/mcp` keeps its switches elsewhere: `disabledMcpServers` under `projects.<path>` in
  `~/.claude.json`. Running sessions rewrite that file, so the first version only reads it.

From the docs, not tested:
- `disableClaudeAiConnectors: true` counts from any scope. It is set globally here, so no
  project can turn connectors back on. Per-project connectors would mean removing it and
  denying them by name.
- The order, strongest first: managed, `--settings`, local, shared, user. Most lists combine;
  some keys have their own rules ("Exceptions to managed settings precedence").
- Docs: https://code.claude.com/docs/en/settings, `/claude-directory` (every file and its
  scope), `/debug-your-config`, `/settings-reference`. They don't mention a command that prints the
  merged config with its sources.

To see what a folder really loads, without an API call or a saved session:

    ANTHROPIC_API_KEY=sk-ant-fake ANTHROPIC_BASE_URL=http://127.0.0.1:9 \
    CLAUDE_CODE_MAX_RETRIES=0 timeout 25 claude -p hi --no-session-persistence \
      --settings '{"disableAllHooks":true}' --output-format stream-json --verbose \
      --max-turns 1 </dev/null | grep -m1 '"subtype":"init"' | jq .

It lists skills, plugins, agents, MCP servers, output style and memory path. It starts the
MCP servers; add `--strict-mcp-config` to leave them out. For tests, set `CLAUDE_CONFIG_DIR`
to a temporary folder so that my real config isn't touched.

## Known bugs in the first version
- In a subfolder of a repo, it counts the root's shared `settings.json`, which Claude Code
  doesn't read there. It then shows the wrong state.
- In a worktree, it doesn't look at the main checkout's local file.
- In a subfolder of a repo, it writes to the subfolder. It marks the rows that the root
  decides, but the documented place for that file is the root.

## The bootstrap problem
`~/coding/claude` is a git repo, and its `settings.local.json` turns `kickoff`, `wrapup` and
`blog-wrapup` off and `claude-obsidian` on. A new `projects/<name>` has no repo until its
kickoff creates one, so until then it gets those settings. Checked in `projects/handoff`:
`/kickoff` doesn't exist there, and `claude-obsidian` is loaded. In a folder with its own repo,
both are as they should be.

Recommended settings for a new project run into the same thing. They have to exist before
`claude` starts, in a folder that is already a repo, so `/kickoff` is too late to write them.
This conflicts with `~/.claude/rules/projects.md` ("its folder may hold only its brief") and
with step 3 of the kickoff in `PROJECT-TEMPLATE.md`, which creates the repo.

## Suggestions from Claude (not my decisions)
**Sources (request 2).** `claude-pick sources [DIR]` lists every file that applies, strongest
first, with its scope, whether it exists, and what it contributes. `claude-pick why NAME`
shows one item: its value, the file that decided it, and the values that lost.
- Cover more than settings: `CLAUDE.md`, `CLAUDE.local.md`, `AGENTS.md`, `rules/`, skills,
  commands, agents, output styles, hooks, `.mcp.json`, `~/.claude.json`, plugins, managed
  settings (none on this PC).
- Keep the rules for which files count in one function with no output, used by the checklist
  too. Test it against the command above, so that a Claude Code update that changes them
  makes a test fail.

**Recommendation (request 3).** Let Claude choose and the tool check:
- `claude-pick catalog --json` gives each skill, plugin and server with its description and
  current state.
- The session that writes the brief picks from it, with a short reason for each. The reasons
  go in the brief, since JSON has no comments.
- `claude-pick apply FILE [DIR]` refuses unknown names, shows the difference, and writes it
  after my yes. I can still change it in the checklist.
- It fits "To prepare a project before its kickoff" in `PROJECT-TEMPLATE.md`: create the folder
  and repo, write `KICKOFF.md`, write the settings, `proj add`.
- `projects/handoff` (pending) will also write briefs, so it should use the same step.

**Order.** Fix the bugs and add tests, then `sources` and `why`, then the recommendation.

## Limits
- `~/.claude/rules/cli-tools.md` applies. Once there are subcommands, that means a `help` command and
  Bash completion; `proj` is the example.
- Keep it to the standard library unless there is a good reason.
- Show me changes to `PROJECT-TEMPLATE.md`, `~/.claude/rules/` and the `kickoff` skill before
  making them. They belong to other repos and affect every project.
- Don't change the settings of my existing projects.

## Settle with me at kickoff
1. May a prepared project folder hold its repo and `settings.local.json` before the kickoff?
   That changes the rule above. The alternative is to remove the overrides from
   `~/coding/claude/.claude/settings.local.json`.
2. In a subfolder of a repo: write to the root's file, which affects the whole repo, or refuse
   and say so?
3. Does the recommendation cover only skills, plugins and MCP servers, or also permissions,
   model and output style?
4. Should plain `claude-pick` still open the checklist? The rules say a tool with subcommands
   shows its help when run alone.
5. Is the name still right once it also explains the config?

## Done when
- For a folder in a repo, one outside, a repo's subfolder and a worktree, what the tool
  reports matches what Claude Code loads. Tests check this.
- `sources` names every file that contributes to a folder and its scope.
- One new project has been prepared with a brief and recommended settings. `/kickoff` works in
  it on the first start, and only the chosen things are loaded.
- `README.md` and completion are written, `bin/claude-pick` links to the project, and the work is
  committed.
