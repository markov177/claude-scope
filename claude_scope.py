#!/usr/bin/env python3
"""Show and change what Claude Code loads in a folder, and which file decides it.

  look    list (what is on), sources (which files count), why (what decided one name)
  change  check (review what was suggested), edit (one name, in any file), conf (one file, all its names),
          apply (many, from JSON)

Run it in a project's folder, before starting `claude`. The project's own settings are kept at the root of its
git repository (in a worktree, of the main checkout), because that is the file Claude Code uses.

Values that may hold secrets (env, MCP definitions, hook commands, permission rules) are never printed.
"""
import argparse
import copy
import curses
import difflib
import fnmatch
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import textwrap
import time
from dataclasses import dataclass, field
from pathlib import Path, PurePath

HOME = Path.home()
CUSTOM_CFG = os.environ.get("CLAUDE_CONFIG_DIR")
CFG = Path(CUSTOM_CFG).absolute() if CUSTOM_CFG else HOME / ".claude"
STATE = CFG / ".claude.json" if CUSTOM_CFG else HOME / ".claude.json"
MANAGED = Path("/etc/claude-code")
LOCAL, SHARED = ".claude/settings.local.json", ".claude/settings.json"
SUGGESTED = ".claude/settings.suggested.json"  # ours, not Claude Code's: what `check` asks about

ON, NAME, MANUAL, OFF = "on", "name-only", "user-invocable-only", "off"
STATES = [ON, NAME, MANUAL, OFF]  # from least to most restrictive
MARK = {ON: "[x]", NAME: "[n]", MANUAL: "[/]", OFF: "[ ]"}
WORD = {ON: "on", NAME: "name only", MANUAL: "only when you type /name", OFF: "off"}
SKILLS, PLUGINS, SERVERS, SETTINGS = "Skills", "Plugins", "MCP servers", "Settings"
GROUPS = {"s": "settings", "m": "mcp", "i": "instructions", "k": "skills", "p": "plugins"}  # by their flag
KIND_HELP = {"settings": "settings files and their keys", "mcp": "MCP servers", "instructions": "CLAUDE.md, AGENTS.md, rules, auto memory",
             "skills": "skills; for sources also commands, agents, output styles", "plugins": "plugins"}
NOUN = {"settings": "settings key", "mcp": "MCP server", "instructions": "instruction file", "skills": "skill", "plugins": "plugin"}
SECTION_GROUP = {SKILLS: "skills", PLUGINS: "plugins", SERVERS: "mcp", SETTINGS: "settings"}
SOURCE_GROUP = {"settings": "settings", "mcp": "mcp", "instructions": "instructions", "memory": "instructions",
                "definitions": "skills", "plugins": "plugins"}
BUNDLED, BUNDLED_KEY = "(all of Claude Code's built-in skills)", "disableBundledSkills"
SYNCED = "anthropic-skills:"  # the prefix that skills synced from claude.ai can also be listed under

STYLES = ["default", "Proactive", "Concise", "Explanatory", "Learning"]
MODELS = ["default", "best", "fable", "sonnet", "opus", "haiku", "opusplan"]
APPLY_KEYS = ["skillOverrides", "enabledPlugins", "deniedMcpServers", BUNDLED_KEY, "model", "outputStyle"]
# Keys for which this value counts from any file, whatever the stronger files say.
FROM_ANY_FILE = {"disableClaudeAiConnectors": True, "disableRemoteControl": True, "disableArtifact": True,
                 "isolatePeerMachines": True, "enableArtifact": False}
# Text values that are safe to print. Any other text is reported as set, without its value.
PRINTABLE = {"model", "outputStyle", "effortLevel", "language", "theme", "editorMode", "timeFormat"}


class Error(Exception):
    pass


def tilde(path):
    path = str(path)
    return "~" + path[len(str(HOME)):] if path == str(HOME) or path.startswith(f"{HOME}/") else path


# --- which files count

@dataclass
class Place:
    """Where a session started in `start` belongs. All paths are resolved."""
    start: Path
    root: Path | None = None  # of the repository or worktree around it
    main: Path | None = None  # the main checkout's root; the same as root outside a worktree
    key: Path = None          # its entry under "projects" in ~/.claude.json
    local: Path = None        # the folder whose settings.local.json Claude Code writes to


@dataclass
class Source:
    group: str  # settings, mcp, instructions, definitions, plugins, memory
    scope: str  # managed, local, shared, user, project, plugin
    path: Path
    exists: bool
    why: str
    contributes: list = field(default_factory=list)
    status: str = "loaded"  # or: no file, broken, ignored, on demand, needs approval
    checked: bool = True    # False: the rule is from the docs, and no test compares it with Claude Code
    data: dict = field(default_factory=dict, repr=False)


def find_place(start):
    try:
        start = Path(start).resolve(strict=True)
    except OSError:
        raise Error(f"{start}: no such folder")
    if not start.is_dir():
        raise Error(f"{start}: not a folder")
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    try:
        r = subprocess.run(["git", "-C", start, "rev-parse", "--path-format=absolute", "--show-toplevel", "--git-dir",
                            "--git-common-dir"], capture_output=True, text=True, env=env)
    except OSError:
        raise Error("git is not installed")
    if r.returncode:
        return Place(start, key=start, local=start)
    root, git_dir, common = (Path(p).resolve() for p in r.stdout.splitlines())
    if git_dir == common:
        main = key = root
    elif common.name == ".git":
        main = key = common.parent
    else:  # a worktree of a bare repository: there is no main checkout
        main, key = None, common
    usable = main and main != HOME and all(p.stat().st_uid == os.getuid() for p in
                                           (main, main / ".git", main / ".claude") if p.exists())
    return Place(start, root, main, key, main if usable else start)


def upward(place):
    """The folders whose .claude/skills, agents, commands, output-styles and workflows count, nearest first:
    up to the repository's root, or else up to the home folder, whose own .claude is the user scope."""
    found = []
    for d in [place.start, *place.start.parents]:
        if d == HOME or d == Path(d.anchor):
            break
        found.append(d)
        if d == place.root:
            break
    return found


def read_json(path):
    """(data, status) of a file that may be missing or broken. Claude Code ignores a broken one."""
    try:
        data = json.loads(path.read_text() or "{}")
    except (FileNotFoundError, NotADirectoryError):
        return {}, "no file"
    except (OSError, ValueError):
        return {}, "broken"
    return (data, "loaded") if isinstance(data, dict) else ({}, "broken")


def json_source(group, scope, path, why, checked=True):
    data, status = read_json(path)
    return Source(group, scope, path, path.exists(), why, status=status, checked=checked, data=data)


def settings_files(place):
    """The settings files, strongest first."""
    found = [json_source("settings", "managed", p, "set by an administrator", False)
             for p in [*sorted((MANAGED / "managed-settings.d").glob("*.json"), reverse=True),
                       MANAGED / "managed-settings.json"] if p.exists()]
    if place.local == place.start:
        why = "the start folder's"
    else:
        why = "the repository root's" if place.main == place.root else "the main checkout's, also in a worktree"
    found.append(json_source("settings", "local", place.local / LOCAL, why))
    if place.local != place.start and (place.start / LOCAL).exists():
        found.append(json_source("settings", "local", place.start / LOCAL,
                                 "left in the start folder; still read, but the one above wins"))
    if place.start != HOME:
        found.append(json_source("settings", "shared", place.start / SHARED, "read from the start folder only"))
    found.append(json_source("settings", "user", CFG / "settings.json", "applies in every folder"))
    return found


def mcp_files(place):
    """The files that define MCP servers, strongest first. The state file is there twice: for its entry for
    this project, and for the servers of every folder."""
    state, status = read_json(STATE)
    project = (state.get("projects") or {}).get(str(place.key))
    exists = STATE.exists()
    found = [json_source("mcp", "managed", p, "set by an administrator", False)
             for p in [MANAGED / "managed-mcp.json"] if p.exists()]
    found.append(Source("mcp", "local", STATE, exists, f"its entry for {tilde(place.key)}", status=status,
                        data=project if isinstance(project, dict) else {}))
    for d in [place.start, *place.start.parents]:
        if (d / ".mcp.json").exists():
            found.append(json_source("mcp", "project", d / ".mcp.json",
                                     "the start folder's" if d == place.start else "a parent folder's"))
    found.append(Source("mcp", "user", STATE, exists, "applies in every folder", status=status,
                        data={"mcpServers": state.get("mcpServers") or {}}))
    return found


def setting(settings, key, default=None):
    return next((s.data[key] for s in settings if key in s.data), default)


FENCE = re.compile(r"^ {0,3}(```+|~~~+).*?^ {0,3}\1[`~]*\s*$|`[^`\n]+`|<!--.*?-->", re.M | re.S)
IMPORT = re.compile(r"(?:^|(?<=\s))@((?:\\ |[^\s\\])+)")


def imports(path, depth=4):
    """The files that an instruction file brings in with @path, in order."""
    found = []
    try:
        text = FENCE.sub("", path.read_text(errors="replace"))
    except OSError:
        return found
    for name in IMPORT.findall(text) if depth else []:
        name = name.replace("\\ ", " ")
        for name in (name, name.rstrip(".,;:!?)")):
            target = Path(os.path.normpath(path.parent / Path(name).expanduser())) if name else path
            try:
                if name and target.is_file():
                    found += [target, *imports(target, depth - 1)]
                    break
            except (OSError, RuntimeError, ValueError):
                pass
    return found


def unquote(value):
    if value[:1] == '"':
        try:
            return str(json.loads(value))
        except ValueError:
            pass
    return value.strip("\"'")


def frontmatter(path):
    """The simple `key: value` fields at the top of a Markdown file, including folded and block text."""
    fields, key = {}, None
    try:
        lines = path.read_text(errors="replace").splitlines()
    except OSError:
        return fields
    if not lines or lines[0].strip() != "---":
        return fields
    for line in lines[1:]:
        if line.strip() == "---":
            return {k: unquote(v.strip()) for k, v in fields.items()}
        if m := re.match(r"([\w-]+):(.*)", line):
            key, value = m[1], m[2].strip()
            fields[key] = "" if re.fullmatch(r"[>|][+-]?", value) else value
        elif key and line.strip():
            fields[key] += " " + line.strip()
    return {}


def instruction_files(place, settings, approved):
    """CLAUDE.md, AGENTS.md and rules, in the order they are read."""
    agents = {}
    for s in settings:
        if s.scope in ("managed", "user") and not agents:  # ignored in project files
            agents = ((s.data.get("pluginConfigs") or {}).get("cc-plugin-agents-md@builtin") or {}).get("options") or {}
    mode = agents.get("instructionFiles", "claude-md-or-agents-md")
    excludes = [e for s in settings for e in s.data.get("claudeMdExcludes") or [] if isinstance(e, str)]
    found = []

    def add(scope, path, why, checked=True, rule=False):
        if not path.is_file():
            return
        status = "loaded"
        outside = scope == "project" and not path.resolve().is_relative_to(place.start)
        if scope != "managed" and any(PurePath(p).full_match(os.path.expanduser(e)) for e in excludes
                                      for p in {path, path.resolve()}):
            status = "ignored"
            why = "excluded by claudeMdExcludes"
        elif mode == "managed-only" and scope != "managed":
            status, why = "ignored", 'the "Project instructions" setting is managed-only'
        elif rule and path.is_symlink() and outside and not approved:
            status = "needs approval"
        elif rule and "paths" in frontmatter(path):
            status = "on demand"
        source = Source("instructions", scope, path, True, why, status=status, checked=checked)
        found.append(source)
        for target in imports(path) if status == "loaded" else []:
            external = scope == "project" and not target.resolve().is_relative_to(place.start)
            source.contributes.append("@" + tilde(target) + (" (needs approval)" if external and not approved else ""))

    def rules(scope, folder, why):
        for dirpath, dirs, files in os.walk(folder, followlinks=True):
            dirs.sort()
            for f in sorted(files):
                if f.endswith(".md"):
                    add(scope, Path(dirpath, f), why, rule=True)

    add("managed", MANAGED / "CLAUDE.md", "set by an administrator", False)
    add("user", CFG / "CLAUDE.md", "applies in every folder")
    rules("user", CFG / "rules", "applies in every folder")
    folders = [d for d in reversed([place.start, *place.start.parents]) if d != Path(d.anchor)]
    # A worktree inside its main checkout has its own copy of the tracked files, so of the folders between
    # them only the untracked CLAUDE.local.md counts.
    between = {d for d in folders if place.main and place.main != place.root
               and d.is_relative_to(place.main) and not d.is_relative_to(place.root)}
    names = ["CLAUDE.md", ".claude/CLAUDE.md", "CLAUDE.local.md"]

    def own(d, names):  # the home folder's .claude is the user scope
        return [d / n for n in names if not (d == HOME and n.startswith(".claude/"))
                and (d not in between or n == "CLAUDE.local.md")]
    any_claude = any(p.is_file() for d in folders for p in own(d, names))
    for d in folders:
        why = "the start folder's" if d == place.start else "a parent folder's"
        for p in own(d, names[:2]):
            add("project", p, why)
        if d != HOME and d not in between:
            rules("project", d / ".claude/rules", why)
        for p in own(d, names[2:]):
            add("project", p, why)
        for p in own(d, ["AGENTS.md", ".claude/AGENTS.md"]):
            before = len(found)
            add("project", p, why)
            if len(found) > before and found[-1].status == "loaded" and (
                    mode == "claude-md" or mode == "claude-md-or-agents-md" and any_claude):
                found[-1].status, found[-1].contributes = "ignored", []
                found[-1].why = "not read where a CLAUDE.md counts" if any_claude else "turned off in settings"
    return found


def skill_names(folder):
    try:
        return sorted(d.name for d in folder.iterdir() if d.name not in ("synced", ".trash") and (d / "SKILL.md").is_file())
    except OSError:
        return []


def file_names(folder, pattern="*.md"):
    return sorted(p.stem for p in folder.glob(pattern) if p.is_file())


def style_names(folder):
    return [frontmatter(folder / f"{n}.md").get("name") or n for n in file_names(folder)]


KINDS = {"skills": skill_names, "commands": file_names, "agents": file_names, "output-styles": style_names,
         "workflows": lambda folder: file_names(folder, "*.js")}


def definition_folders(place, kind):
    """(scope, folder, why) for each place where this kind is looked up."""
    found = [("user", CFG / kind, "applies in every folder")]
    for d in upward(place):
        found.append(("project", d / ".claude" / kind, "the start folder's" if d == place.start else "a parent folder's"))
    if place.main and place.root != place.main and not (place.root / ".claude" / kind).is_dir():
        found.append(("project", place.main / ".claude" / kind, "the main checkout's, since the worktree has none"))
    return found


def definition_files(place):
    found = []
    for kind, names in KINDS.items():
        for scope, folder, why in definition_folders(place, kind):
            if have := names(folder):
                found.append(Source("definitions", scope, folder, True, why, have, checked=kind != "workflows"))
    for folder in synced_folders("skills"):
        found.append(Source("definitions", "user", folder, True, "synced from claude.ai", skill_names(folder), checked=False))
    return found


def synced_folders(kind):
    return sorted(d for d in (CFG / kind / "synced").glob("*") if d.is_dir() and not d.name.startswith("."))


def installed_plugins():
    """{id: (folder, synced)} for installed plugins. Claude Code's own (@builtin) and --plugin-dir ones aren't there.
    Read from its files, because `claude plugin list --json` is slow and prints secrets from MCP definitions."""
    data, _ = read_json(CFG / "plugins/installed_plugins.json")
    found = {}
    for pid, copies in (data.get("plugins") or {}).items():
        copies = [c for c in copies if isinstance(c, dict)] if isinstance(copies, list) else []
        found[pid] = (Path(copies[0].get("installPath") or "/nonexistent") if copies else Path("/nonexistent"), False)
    for folder in synced_folders("plugins"):
        for d in sorted(folder.iterdir()):
            if d.is_dir() and not d.name.startswith("."):
                found[f"{d.name}@synced"] = (d, True)
    return found


def plugin_parts(folder):
    parts = [f"{kind}: {', '.join(names)}" for kind, get in KINDS.items() if (names := get(folder / kind))]
    if (folder / "hooks/hooks.json").exists():
        parts.append("hooks")
    if servers := read_json(folder / ".mcp.json")[0]:
        servers = servers.get("mcpServers", servers)
        parts.append(f"MCP servers: {', '.join(servers)}")
    return parts


def describe(source):
    """What a JSON file contributes: names of keys and entries, never values that could be secret."""
    parts = []
    for key, value in source.data.items():
        if key == "permissions" and isinstance(value, dict):
            inner = [f"{k} {len(v)}" if isinstance(v, list) else k for k, v in value.items()]
            parts.append(f"permissions ({', '.join(inner)})")
        elif key in ("mcpServers", "disabledMcpServers", "disabledMcpjsonServers", "enabledMcpjsonServers"):
            if value:
                parts.append(f"{key}: {', '.join(map(str, value))}")
        elif source.group == "settings" and isinstance(value, (dict, list)):
            parts.append(f"{key} ({len(value)})")
        elif source.group == "settings" and key != "$schema":
            parts.append(f"{key} = {json.dumps(value)}" if printable(key, value) else key)
    return parts


def config_files(start):
    """Every file and folder that contributes to a session started in `start`. Settings and MCP files come
    strongest first, and are listed even when they don't exist; instructions come in reading order.
    This is the only place that knows which files count."""
    place = find_place(start)
    settings, mcp = settings_files(place), mcp_files(place)
    for s in settings + mcp:
        s.contributes = describe(s)
    state = next(s for s in mcp if s.scope == "local").data
    found = settings + mcp
    found += instruction_files(place, settings, state.get("hasClaudeMdExternalIncludesApproved") is True)
    found += definition_files(place)
    for pid, (folder, synced) in sorted(installed_plugins().items()):
        enabled = next((v[pid] for s in settings if pid in (v := part(s.data, "enabledPlugins", dict))), synced)
        if enabled:
            found.append(Source("plugins", "plugin", folder, folder.is_dir(), f"{pid} is on", plugin_parts(folder)))
    memory = CFG / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(place.key)) / "memory/MEMORY.md"
    if memory.is_file() and setting(settings, "autoMemoryEnabled", True):
        found.append(Source("memory", "project", memory, True, "what Claude noted in earlier sessions"))
    return place, found


# --- which value wins

@dataclass
class Item:
    """Something with a value: a skill, plugin, MCP server or plain settings key. evaluate() fills in the last four."""
    section: str
    name: str
    keys: list = field(default_factory=list)    # its keys inside skillOverrides, when it is a skill
    folder: Path | None = None                  # of a skill or plugin
    server: dict = field(default_factory=dict, repr=False)
    defined: Source | None = None               # the file that defines an MCP server
    default: object = ON
    value: object = ON
    by: Source | None = None                    # the file that decided the value; None: Claude Code's default
    lost: list = field(default_factory=list)    # (value, Source) of the other files that set it
    how: str = ""                               # what decided it, where the file alone doesn't tell


def state(value):
    return value if value in STATES else ON


def part(data, key, kind):
    """An object or list setting, or an empty one if the file has something else there."""
    return data[key] if isinstance(data.get(key), kind) else kind()


def own(item, data):
    """The value that one settings file gives an item, or None."""
    if item.section == SETTINGS:
        return data.get(item.name)
    if item.name == BUNDLED:
        return None if BUNDLED_KEY not in data else OFF if data[BUNDLED_KEY] else ON
    if item.section == SKILLS:
        values = [state(v) for k, v in part(data, "skillOverrides", dict).items() if k in item.keys]
        return max(values, key=STATES.index) if values else None
    if item.section == PLUGINS:
        value = part(data, "enabledPlugins", dict).get(item.name)
        return None if value is None else ON if value else OFF
    return OFF if any(denies(e, item.name, item.server) for e in part(data, "deniedMcpServers", list)) else None


def entry(item, data):
    """What a file holds for an item, to see if it changed. A synced skill can have two entries, and own() sees one value."""
    return [part(data, "skillOverrides", dict).get(k) for k in item.keys] if item.keys else own(item, data)


def put(item, data, value):
    """Give an item a value in the data of one settings file; None removes it from there."""
    if item.section == SETTINGS or item.name == BUNDLED:
        key = BUNDLED_KEY if item.name == BUNDLED else item.name
        data.pop(key, None)
        if value is not None:
            data[key] = value == OFF if item.name == BUNDLED else value
    elif item.section == SERVERS:
        rest = [e for e in part(data, "deniedMcpServers", list) if e != {"serverName": item.name}]
        data["deniedMcpServers"] = rest + ([{"serverName": item.name}] if value == OFF else [])
        if not data["deniedMcpServers"]:
            del data["deniedMcpServers"]
    else:
        group = "skillOverrides" if item.section == SKILLS else "enabledPlugins"
        entries = dict(part(data, group, dict))
        for key in item.keys or [item.name]:
            entries.pop(key, None)
            if value is not None:
                entries[key] = value if item.section == SKILLS else value == ON
        data[group] = entries
        if not entries:
            del data[group]


def denies(entry, name, server):
    if not isinstance(entry, dict):
        return False
    if "serverName" in entry:
        return entry["serverName"] == name
    if "serverCommand" in entry:
        return "command" in server and entry["serverCommand"] == [server["command"], *server.get("args", [])]
    return "url" in server and fnmatch.fnmatchcase(server["url"], entry.get("serverUrl", ""))


def evaluate(item, settings, local=None):
    """Set an item's value and where it comes from, given the settings files that count (strongest first) and,
    for MCP servers, this project's entry in ~/.claude.json."""
    hits = [(v, s) for s in settings if (v := own(item, s.data)) is not None]
    item.how = ""
    if item.section == SERVERS:  # denials add up, and two other lists can switch a server off
        reasons = {id(s): "deniedMcpServers; a denial in any file counts" for _, s in hits}
        if item.defined.scope == "project":
            for s in [*settings, *([local] if local else [])]:
                if item.name in part(s.data, "disabledMcpjsonServers", list):
                    hits.append((OFF, s))
                    reasons.setdefault(id(s), "rejected with disabledMcpjsonServers")
        if local and item.name in part(local.data, "disabledMcpServers", list):
            hits.append((OFF, local))
            reasons[id(local)] = "switched off with /mcp; switch it on there"
        item.how = reasons[id(hits[0][1])] if hits else ""
    elif len(item.keys) > 1 and hits:  # both names of a synced skill have a value, and the stricter one counts
        each = [next((h for s in settings if k in part(s.data, "skillOverrides", dict)
                      for h in [(state(s.data["skillOverrides"][k]), s)]), (ON, None)) for k in item.keys]
        first = max(each, key=lambda h: STATES.index(h[0]))
        hits = [first] + [h for h in hits if h[1] is not first[1]]
    elif item.section == SETTINGS and hits:
        if all(isinstance(v, (dict, list)) for v, _ in hits):
            item.how = "combined from every file that sets it"
        strict = [h for h in hits if item.name in FROM_ANY_FILE and h[0] is FROM_ANY_FILE[item.name]]
        if strict:
            item.how = f"{json.dumps(strict[0][0])} counts from any file"
            hits = [strict[0]] + [h for h in hits if h is not strict[0]]
    item.value, item.by = hits[0] if hits else (item.default, None)
    item.lost = [h for h in hits[1:] if h[1] is not None]
    return item.value


def find_items(place, files):
    """Everything that can have a value here, not evaluated yet."""
    settings = [f for f in files if f.group == "settings"]
    skills = {}
    for _, folder, _ in definition_folders(place, "skills"):
        for name in skill_names(folder):
            skills.setdefault(name, (folder / name, False))
    for folder in synced_folders("skills"):
        for name in skill_names(folder):
            skills.setdefault(name, (folder / name, True))
    items = []
    for name, (folder, synced) in sorted(skills.items()):  # skills go by folder name, not by the name in the file
        prefixed = synced and any(SYNCED + name in part(s.data, "skillOverrides", dict) for s in settings)
        items.append(Item(SKILLS, name, [name] + ([SYNCED + name] if prefixed else []), folder))
    items.append(Item(SKILLS, BUNDLED))
    for pid, (folder, synced) in sorted(installed_plugins().items()):
        items.append(Item(PLUGINS, pid, folder=folder, default=ON if synced else OFF))
    servers = {}
    for f in files:
        for name, server in part(f.data, "mcpServers", dict).items() if f.group == "mcp" else []:
            servers.setdefault(name, Item(SERVERS, name, server=server if isinstance(server, dict) else {}, defined=f))
    items += [servers[n] for n in sorted(servers)]
    keys = {k for s in settings for k in s.data if k != "$schema"} | {"model", "outputStyle"}
    return items + [Item(SETTINGS, k, default=None) for k in sorted(keys)]


class Scope:
    """A folder's files and items."""

    def __init__(self, start):
        self.place, self.files = config_files(start)
        self.settings = [f for f in self.files if f.group == "settings"]
        self.local = next(f for f in self.files if f.group == "mcp" and f.scope == "local")
        self.target = next(s for s in self.settings if s.path == self.place.local / LOCAL)
        self.items = find_items(self.place, self.files)
        self.saved = {id(s): copy.deepcopy(s.data) for s in self.settings}
        self.evaluate()

    def evaluate(self):
        for i in self.items:
            evaluate(i, self.settings, self.local)

    def view(self, item, source):
        """An item's value as far as `source` and the files it overrides go."""
        other = copy.copy(item)
        evaluate(other, self.settings[self.settings.index(source):], self.local)
        return other

    def want(self, item, source, value, whole=False):
        """Change `source` so that the item gets this value, with no entry if the weaker files already give it.
        False if that can't work. whole: judge by all files, not only `source` and weaker ones."""
        before = copy.deepcopy(source.data)
        for attempt in (None, value):
            put(item, source.data, attempt)
            other = copy.copy(item)
            if (evaluate(other, self.settings, self.local) if whole else self.view(item, source).value) == value:
                return True
        source.data = before
        return False

    def changes(self, source):
        """[(item, its new value in this file)]"""
        old = self.saved[id(source)]
        return [(i, own(i, source.data)) for i in self.items if (i.section != SETTINGS or simple(i))  # not the objects around them
                and entry(i, source.data) != entry(i, old)]


def simple(item):
    return item.name not in ("skillOverrides", "enabledPlugins", "deniedMcpServers", BUNDLED_KEY)


# --- writing

def dump(data):
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def planned(scope, source):
    """(present, new) content of a settings file. Read again here, because a running session may have written to it."""
    before, status = read_json(source.path)
    if status == "broken":
        raise Error(f"{tilde(source.path)} is not valid JSON, so nothing was changed")
    data = copy.deepcopy(before)
    for item, value in scope.changes(source):
        put(item, data, value)
    return before, data


def write(path, data):
    out = path.resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".tmp")
    tmp.write_text(dump(data))
    if out.exists():
        tmp.chmod(out.stat().st_mode & 0o777)
    os.replace(tmp, out)


def reach(scope, source):
    """Who else a settings file affects, if it isn't just the start folder."""
    if source.scope == "user":
        return "applies in every folder"
    if source is scope.target and scope.place.local != scope.place.start:
        return f"applies to the whole repository {tilde(scope.place.local)}"
    return ""


def save(scope):
    """Write every settings file that has changes."""
    plans = [(s, *planned(scope, s)) for s in scope.settings if scope.changes(s)]  # all are checked before any is written
    for source, before, after in plans:
        if before == after:
            continue
        write(source.path, after)
        print(f"{paint('Saved', 'green')} {tilde(source.path)}" + (f"  ({r})" if (r := reach(scope, source)) else ""))
        for item, value in scope.changes(source):
            print(f"  {item.name}: {'removed from this file' if value is None else show(item, value)}")
        place = scope.place
        if source.scope == "local" and place.root and subprocess.run(
                ["git", "-C", place.local, "check-ignore", "-q", source.path]).returncode == 1:
            print("  Note: git doesn't ignore this file. Add .claude/settings.local.json to .gitignore.")
    if not plans:
        print("Nothing to change.")


# --- output

CODES = {"bold": "1", "dim": "2", "red": "31", "green": "32", "yellow": "33", "blue": "34", "magenta": "35", "cyan": "36"}
LOOK = {ON: "green", NAME: "cyan", MANUAL: "yellow", OFF: "dim"}
SCOPE_LOOK = {"managed": "red", "local": "magenta", "shared": "blue", "project": "blue", "user": "cyan", "plugin": "green"}


def use_color():
    if os.environ.get("NO_COLOR"):
        return False
    return bool(os.environ.get("FORCE_COLOR")) or sys.stdout.isatty()


def paint(text, *looks):
    codes = ";".join(CODES[x] for x in looks if x in CODES)
    return f"\033[{codes}m{text}\033[0m" if codes and use_color() else str(text)


def scope_tag(source, width=8):
    name = source.scope if source else "default"
    return paint(f"{name:<{width}}", SCOPE_LOOK.get(name, "dim"))


def wrapped(text, indent, *looks):
    width = max(40, min(shutil.get_terminal_size((100, 24)).columns, 120) - indent)
    for line in textwrap.wrap(text, width, break_long_words=False, break_on_hyphens=False):
        print(" " * indent + paint(line.replace("\xa0", " "), *looks))


def heading(text, more=""):
    print("\n" + paint(text, "bold") + (f"  {paint(more, 'dim')}" if more else ""))


def print_json(data):
    print(json.dumps(data, indent=2, ensure_ascii=False))


def printable(key, value):
    return isinstance(value, (bool, int, float)) or isinstance(value, str) and key in PRINTABLE


def show_value(key, value):
    if value is None:
        return "not set"
    if printable(key, value):
        return value if isinstance(value, str) else json.dumps(value)
    if isinstance(value, (dict, list)):
        return f"{len(value)} {'entry' if len(value) == 1 else 'entries'}"
    return "set (value not shown)"


def show(item, value):
    return show_value(item.name, value) if item.section == SETTINGS else WORD[value]


def look(item, value):
    return LOOK[value] if item.section != SETTINGS else "dim" if value is None else ""


def mark(item, value):
    return MARK[value] if item.section != SETTINGS else "·" if value is None else "="


def chosen(args, default):
    """The groups picked with -s -m -i -k -p or -a."""
    picked = {g for g in GROUPS.values() if getattr(args, g, False)}
    return set(GROUPS.values()) if getattr(args, "all", False) else picked or set(default)


# --- list

def describe_item(i):
    if i.name == BUNDLED:
        return "Skills that come with Claude Code, such as /code-review. Switched as one."
    if i.section == SKILLS:
        meta = frontmatter(i.folder / "SKILL.md")
        return meta.get("description", "") + (" (Claude never starts it by itself.)" if meta.get("disable-model-invocation") == "true" else "")
    if i.section == PLUGINS:
        return str(read_json(i.folder / ".claude-plugin/plugin.json")[0].get("description", ""))
    return f"Defined in {tilde(i.defined.path)} ({i.defined.scope})." if i.section == SERVERS else ""


def styles(scope):
    found = list(STYLES)
    for _, folder, _ in definition_folders(scope.place, "output-styles"):
        found += style_names(folder)
    for i in scope.items:
        if i.section == PLUGINS and i.value == ON:
            found += [f"{i.name.split('@')[0]}:{n}" for n in style_names(i.folder / "output-styles")]
    return list(dict.fromkeys(found))


def as_settings(items):
    """The state of a folder in the form that apply takes."""
    data = {"skillOverrides": {i.name: i.value for i in items if i.section == SKILLS and i.name != BUNDLED},
            "enabledPlugins": {i.name: i.value == ON for i in items if i.section == PLUGINS},
            "deniedMcpServers": [{"serverName": i.name} for i in items if i.section == SERVERS and i.value == OFF],
            BUNDLED_KEY: any(i.name == BUNDLED and i.value == OFF for i in items)}
    return data | {i.name: i.value for i in items if i.section == SETTINGS and i.name in ("model", "outputStyle") and i.value}


def cmd_list(args):
    scope = Scope(args.dir)
    groups = chosen(args, ["skills", "plugins", "mcp"])
    items = [i for i in scope.items if SECTION_GROUP[i.section] in groups and (i.section != SETTINGS or simple(i))]
    if args.json:
        return print_json({
            "items": [{"section": i.section, "name": i.name, "value": show(i, i.value) if i.section == SETTINGS else i.value,
                       "file": str(i.by.path) if i.by else None, "scope": i.by.scope if i.by else None,
                       "description": describe_item(i), **({"contains": plugin_parts(i.folder)} if i.section == PLUGINS else {})}
                      for i in items],
            "settings": as_settings(scope.items), "models": MODELS, "outputStyles": styles(scope)})
    print(f"What claude loads in {paint(tilde(scope.place.start), 'bold')}")
    width = min(46, max((len(i.name) for i in items if args.long or i.value != OFF), default=0))
    for section in dict.fromkeys(i.section for i in items):
        mine = [i for i in items if i.section == section]
        if section == SETTINGS:
            heading(section)
        else:
            heading(section, " · ".join(f"{n} {WORD[s]}" for s in STATES if (n := sum(i.value == s for i in mine))))
        rows = [i for i in mine if args.long or i.value != OFF]
        for i in sorted(rows, key=lambda i: 0 if section == SETTINGS else STATES.index(i.value)):
            text = show(i, i.value)
            print(f"  {paint(mark(i, i.value), look(i, i.value))} {paint(f'{i.name:<{width}}', 'dim' if i.value == OFF else '')}  "
                  f"{paint(f'{text:<24}', look(i, i.value))} {scope_tag(i.by, 0)}")
            if args.long and (text := describe_item(i)):
                wrapped(text if len(text) <= 240 else text[:237] + "...", 6, "dim")
                for p in plugin_parts(i.folder) if section == PLUGINS else []:
                    wrapped(p, 6, "dim")
        if not args.long:  # what is off needs less room: one paragraph for each scope that turned it off
            for by in dict.fromkeys(i.by.scope if i.by else "default" for i in mine if i.value == OFF):
                off = [i for i in mine if i.value == OFF and (i.by.scope if i.by else "default") == by]
                print(f"  {paint(MARK[OFF], 'dim')} off, {scope_tag(off[0].by, 0)}")
                wrapped(", ".join(i.name for i in off), 6, "dim")
    if not args.long:
        print(paint("\n-l adds descriptions; `claude-scope why NAME` explains one value", "dim"))


# --- sources

HEADINGS = {"settings": ("Settings", "-s, strongest first"), "mcp": ("MCP servers", "-m, strongest first"),
            "instructions": ("Instructions", "-i, in reading order; all of them count"),
            "skills": ("Skills, commands, agents, output styles", "-k"), "plugins": ("Plugins that are on", "-p")}


def collapse(files):
    """[(source, path to show, files)]: the Markdown files of one rules folder become one line."""
    rows = {}
    for f in files:
        rules = next((p for p in f.path.parents if p.name == "rules"), None) if f.group == "instructions" else None
        key = (rules, f.status, f.why) if rules else (f.path, f.scope)
        rows.setdefault(key, []).append(f)
    found = []
    for key, same in rows.items():
        path = tilde(same[0].path)
        if len(same) > 1:
            path = tilde(key[0]) + ("/*.md" if all(f.path.parent == key[0] for f in same) else "/**/*.md")
        found.append((same[0], path, same))
    return found


def cmd_sources(args):
    place, files = config_files(args.dir)
    detailed = args.all or any(getattr(args, g) for g in GROUPS.values())
    groups = chosen(args, GROUPS.values())
    files = [f for f in files if SOURCE_GROUP[f.group] in groups]
    if args.json:
        return print_json([{"group": SOURCE_GROUP[f.group], "scope": f.scope, "path": str(f.path), "exists": f.exists,
                            "status": f.status, "why": f.why, "contributes": f.contributes, "tested": f.checked}
                           for f in files])
    print(f"Files that configure claude in {paint(tilde(place.start), 'bold')}")
    about = f"repository {tilde(place.root)}" if place.root and place.root != place.start else "" if place.root else "not in a git repository"
    if place.root and place.key != place.root:
        about += f"{', ' if about else ''}worktree of {tilde(place.key)}"
    if about:
        print(paint(about, "dim"))
    for group in GROUPS.values():
        mine = [f for f in files if SOURCE_GROUP[f.group] == group and (
            detailed or f.status != "no file" and (f.group != "mcp" or f.contributes))]
        if group not in groups or not mine:
            continue
        heading(*HEADINGS[group])
        for f, path, same in collapse(mine):
            gone = f.status in ("no file", "ignored")
            status = {"loaded": "", "broken": "BROKEN JSON, ignored"}.get(f.status, f.status)
            line = f"  {scope_tag(f)} {paint(path, 'dim' if gone else '')}"
            if len(same) > 1:
                line += paint(f"  {len(same)} files", "dim")
            print(line + (f"  {paint(status, 'red' if f.status == 'broken' else 'yellow')}" if status else ""))
            if not detailed:
                continue
            wrapped(f.why + ("" if f.checked else " (from the docs, not tested)"), 11, "dim")
            parts = [c for x in same for c in x.contributes]
            if len(same) > 1:
                parts = [str(x.path.relative_to(next(p for p in x.path.parents if p.name == "rules"))) for x in same] + parts
            if group == "settings":  # the plain values apart from the lists, and no line break inside an entry
                plain = [c for c in parts if " = " in c]
                texts = [" · ".join(c.replace(" ", "\xa0") for c in some) for some in ([c for c in parts if c not in plain], plain)]
            else:
                texts = parts if group == "plugins" else [", ".join(parts)]
            for text in texts:
                wrapped(text, 11)
    print(paint("\nAdd -s -m -i -k -p for what each file contributes, or -a for all of them" if not detailed else
                "\nNot shown: options of one session, and instruction files in subfolders, which load on demand", "dim"))


# --- why

def find_named(scope, name, groups):
    """Items and instruction files with this name, in the chosen groups."""
    bare = name.removeprefix(SYNCED)
    items = [i for i in scope.items if SECTION_GROUP[i.section] in groups]
    found = [i for i in items if i.name == bare or i.name == BUNDLED and name == BUNDLED_KEY]
    found = [i for i in found if not (i.section == SETTINGS and name == BUNDLED_KEY and "skills" in groups)]
    found += [i for i in items if i.section == PLUGINS and i.name.split("@")[0] == bare and i not in found]
    if "instructions" in groups:
        path = Path(os.path.abspath(os.path.expanduser(name)))
        found += [f for f in scope.files if SOURCE_GROUP[f.group] == "instructions" and
                  (f.path == path or "/" not in name and f.path.name == name)]
    if not found:
        kinds = " or ".join(NOUN[g] for g in GROUPS.values() if g in groups)
        raise Error(f"{name}: no {kinds} of that name applies here")
    return found


def where(source):
    return f"{scope_tag(source)} {tilde(source.path)}" if source else f"{scope_tag(None)} Claude Code's own"


def cmd_why(args):
    scope = Scope(args.dir)
    if args.name is None:
        if not any(getattr(args, g) for g in GROUPS.values()):
            raise Error("name something, or choose a kind (-s -m -i -k -p) to see all of it")
        return why_all(scope, chosen(args, []))
    found = find_named(scope, args.name, chosen(args, GROUPS.values()))
    if args.json:
        out = []
        for i in found:
            if isinstance(i, Source):
                out.append({"section": "Instructions", "name": str(i.path), "value": i.status, "file": str(i.path), "how": i.why, "others": []})
                continue
            safe = (lambda v, i=i: show(i, v)) if i.section == SETTINGS else (lambda v: v)
            out.append({"section": i.section, "name": i.name, "value": safe(i.value), "file": str(i.by.path) if i.by else None,
                        "how": i.how or None, "others": [{"value": safe(v), "file": str(s.path)} for v, s in i.lost]})
        return print_json(out)
    for n, i in enumerate(found):
        if n:
            print()
        if isinstance(i, Source):
            print(f"{paint(tilde(i.path), 'bold')}  {paint('instructions', 'dim')}")
            print(f"  value       {paint(i.status, 'green' if i.status == 'loaded' else 'yellow')}")
            print(f"  because     {i.why}")
            for c in i.contributes:
                print(f"  imports     {c[1:]}")
            continue
        print(f"{paint(i.name, 'bold')}  {paint(NOUN[SECTION_GROUP[i.section]], 'dim')}")
        combined = i.how.startswith("combined")
        print(f"  value       {paint('combined', 'bold') if combined else paint(show(i, i.value), look(i, i.value) or 'green', 'bold')}")
        if combined:
            for v, s in [(i.value, i.by), *i.lost]:
                print(f"  {'from':<11} {where(s)}  {paint(show(i, v), 'dim')}")
        else:
            print(f"  decided by  {where(i.by)}")
            if i.how:
                print(f"              {paint(i.how, 'dim')}")
            for v, s in i.lost:
                print(f"  {'also set' if v == i.value else 'overrides':<11} {where(s)}  {paint(show(i, v), 'dim')}")
        if i.defined or i.folder:
            print(f"  defined in  {tilde(i.defined.path if i.defined else i.folder)}")
        if i.name == "model" and os.environ.get("ANTHROPIC_MODEL"):
            print(paint("  ANTHROPIC_MODEL is set in this shell and beats all files", "yellow"))


def why_all(scope, groups):
    """Every name of the chosen kinds with its value and the file that decided it."""
    for section in dict.fromkeys(i.section for i in scope.items if SECTION_GROUP[i.section] in groups):
        mine = [i for i in scope.items if i.section == section]
        heading(section)
        width = min(46, max(len(i.name) for i in mine))
        for i in mine:
            print(f"  {paint(mark(i, i.value), look(i, i.value))} {i.name:<{width}}  {where(i.by)}")
    if "instructions" in groups:
        heading("Instructions")
        for f in scope.files:
            if SOURCE_GROUP[f.group] == "instructions":
                print(f"  {where(f)}" + (f"  {paint(f.status, 'yellow')}" if f.status != "loaded" else ""))


# --- the two interactive screens: conf has one file and its names, edit has one name and its files

def choices(scope, item):
    if item.section in (PLUGINS, SETTINGS) or item.name == BUNDLED:
        if item.section != SETTINGS:
            return [ON, OFF]
        known = {"model": MODELS, "outputStyle": styles(scope)}.get(item.name)
        if known:
            return list(dict.fromkeys([*known, *(s.data[item.name] for s in scope.settings if isinstance(s.data.get(item.name), str))]))
        return [True, False] if isinstance(item.value, bool) else []
    return [OFF] if item.section == SERVERS else STATES


class Screen:
    """Draws rows and handles the keys they share. run() returns "save", "quit" or a file to open in the editor."""
    keys = ""

    def __init__(self, scope):
        self.scope, self.message, self.at = scope, "", 0

    def dirty(self):
        return sum(len(self.scope.changes(s)) for s in self.scope.settings)

    def run(self, scr):
        curses.curs_set(0)
        curses.use_default_colors()
        self.attr = {"": 0, "bold": curses.A_BOLD, "dim": curses.A_DIM}
        for n, name in enumerate(["red", "green", "yellow", "blue", "magenta", "cyan"], 1):
            if curses.has_colors():
                curses.init_pair(n, getattr(curses, "COLOR_" + name.upper()), -1)
            self.attr[name] = curses.color_pair(n) if curses.has_colors() else 0
        top = 0
        while True:
            h, w = scr.getmaxyx()
            title, lines = self.title(), self.lines()
            picks = [n for n, line in enumerate(lines) if line[0] is not None]
            self.at = min(self.at, len(picks) - 1)
            cur = picks[self.at]
            body = max(1, h - len(title) - 4)
            top = 0 if self.at == 0 else min(max(top, cur - body + 1), cur)
            scr.erase()

            def draw(y, parts, extra=0):
                x = 0
                for text, name in parts:
                    if y < h and x < w - 1:
                        scr.addnstr(y, x, text, w - 1 - x, self.attr[name] | extra)
                    x += len(text)
            for y, parts in enumerate(title):
                draw(y, parts)
            for y, (row, parts) in enumerate(lines[top:top + body], len(title) + 1):
                if row is not None and y - len(title) - 1 + top == cur:  # one bar, without colors
                    draw(y, [("".join(text for text, _ in parts).ljust(w), "")], curses.A_REVERSE)
                else:
                    draw(y, parts)
            if self.message:
                draw(h - 2, [(self.message, "yellow")])
            n = self.dirty()
            draw(h - 1, [(f"{self.keys}  e open file  ", "dim"), (f"enter save ({n})", "green" if n else "dim"), ("  q quit", "dim")])
            scr.refresh()
            k = scr.getch()
            self.message = ""
            if k in (curses.KEY_DOWN, ord("j")):
                self.at = min(self.at + 1, len(picks) - 1)
            elif k in (curses.KEY_UP, ord("k")):
                self.at = max(self.at - 1, 0)
            elif k == curses.KEY_NPAGE:
                self.at = min(self.at + body, len(picks) - 1)
            elif k == curses.KEY_PPAGE:
                self.at = max(self.at - body, 0)
            elif k in (curses.KEY_HOME, curses.KEY_END):
                self.at = 0 if k == curses.KEY_HOME else len(picks) - 1
            elif k in (10, 13, curses.KEY_ENTER):
                return "save"
            elif k == ord("q"):
                return "quit"
            elif k == 27:  # Esc alone quits; an unknown key's escape code doesn't
                scr.nodelay(True)
                more = scr.getch() != -1
                while scr.getch() != -1:
                    pass
                scr.nodelay(False)
                if not more:
                    return "quit"
            elif k == ord("e"):
                if n:
                    self.message = "Save or quit first: there are unsaved changes."
                elif self.file(lines[cur][0]).scope == "managed":
                    self.message = "An administrator's file can't be edited here."
                else:
                    return self.file(lines[cur][0]).path
            elif 0 < k < 256:
                self.press(chr(k), lines[cur][0])
                self.scope.evaluate()


class ConfScreen(Screen):
    keys = "space change  n name only  m only /name  g remove from file  x all off"

    def __init__(self, scope, source):
        super().__init__(scope)
        self.source = source
        self.items = [i for i in scope.items if i.section != SETTINGS or simple(i) and (
            i.name in source.data or i.name in ("model", "outputStyle"))]

    def file(self, row):
        return self.source

    def title(self):
        s = self.source
        return [[("Editing ", ""), (s.scope, SCOPE_LOOK[s.scope]), (f"  {tilde(s.path)}", "bold")],
                [(reach(self.scope, s) or f"applies to {tilde(self.scope.place.start)}", "dim")]]

    def lines(self):
        found, section = [], None
        width = min(46, max(len(i.name) for i in self.items))
        old = self.scope.saved[id(self.source)]
        for i in self.items:
            if i.section != section:
                found += ([(None, [])] if section else []) + [(None, [(i.section, "bold")])]
                section = i.section
            here, set_here = self.scope.view(i, self.source), own(i, self.source.data) is not None
            star = "*" if own(i, self.source.data) != own(i, old) else " "
            parts = [(f" {star}", "yellow"), (f"{mark(i, here.value)} ", look(i, here.value)),
                     (f"{i.name:<{width}}  ", "" if set_here else "dim"), (f"{show(i, here.value):<24} ", look(i, here.value))]
            if set_here:
                parts.append(("set here", ""))
            elif here.by:
                parts += [("from ", "dim"), (here.by.scope, SCOPE_LOOK[here.by.scope])]
            if i.value != here.value and i.by:
                parts.append((f"   but {i.by.scope} says {show(i, i.value)}", "yellow"))
            found.append((i, parts))
        return found

    def press(self, key, item):
        now = self.scope.view(item, self.source).value
        if key == "g":
            put(item, self.source.data, None)
        elif key == "x":
            for i in self.items:
                if i.section != SETTINGS:
                    self.scope.want(i, self.source, OFF)
        elif key in "nm" and item.keys:
            self.scope.want(item, self.source, NAME if key == "n" else MANUAL)
        elif key == " " and item.section == SETTINGS:
            if options := choices(self.scope, item):
                put(item, self.source.data, options[(options.index(now) + 1) % len(options)] if now in options else options[0])
            else:
                self.message = f"{item.name} isn't a simple choice; press e to edit it in the file."
        elif key == " " and not self.scope.want(item, self.source, ON if now == OFF else OFF):
            other = self.scope.view(item, self.source)
            self.message = f"Stays off: {other.by.path.name} ({other.by.scope}), {other.how}"


class EditScreen(Screen):
    keys = "space change  g remove from file"

    def __init__(self, scope, item):
        super().__init__(scope)
        self.item = item
        self.options = choices(scope, item)
        if item.keys:
            self.keys = "space change  n name only  m only /name  g remove from file"
        self.at = next((n for n, s in enumerate(scope.settings) if s is item.by), scope.settings.index(scope.target))

    def file(self, row):
        return row

    def title(self):
        i = self.item
        now = "combined from all files" if i.how.startswith("combined") else show(i, i.value)
        return [[(i.name, "bold"), (f"  {NOUN[SECTION_GROUP[i.section]]}", "dim")],
                [(f"in {tilde(self.scope.place.start)} it is now ", ""), (now, look(i, i.value) or "green")]]

    def lines(self):
        found = []
        width = max(len(tilde(s.path)) for s in self.scope.settings)
        for s in self.scope.settings:
            value = own(self.item, s.data)
            star = "*" if value != own(self.item, self.scope.saved[id(s)]) else " "
            text = "-" if value is None else show(self.item, value)
            found.append((s, [(f" {star}", "yellow"), (f"{s.scope:<8} ", SCOPE_LOOK[s.scope]), (f"{tilde(s.path):<{width}}  ", ""),
                              (f"{text:<24}", "dim" if value is None else look(self.item, value) or "green"),
                              (" < decides" if s is self.item.by and not self.item.how.startswith("combined") else "", "bold")]))
        if self.item.by is self.scope.local:
            found.append((None, [(f"  {'local':<8} ", "magenta"), (f"{tilde(STATE)}  {self.item.how}", "dim")]))
        if not self.item.by:
            found.append((None, [(f"  {'default':<8} Claude Code's own: {show(self.item, self.item.default)}", "dim")]))
        return found

    def press(self, key, source):
        if key not in " gnm":
            return
        if source.scope == "managed":
            self.message = "An administrator's file can't be edited here."
        elif key == "g":
            put(self.item, source.data, None)
        elif key in "nm":
            if self.item.keys:
                put(self.item, source.data, NAME if key == "n" else MANUAL)
        elif not self.options:
            self.message = f"{self.item.name} isn't a simple choice; press e to edit it in the file."
        else:  # through the choices, then "not set"
            cycle = [None, *self.options]
            now = own(self.item, source.data)
            put(self.item, source.data, cycle[(cycle.index(now) + 1) % len(cycle)] if now in cycle else None)
            if self.item.section == SERVERS and now and own(self.item, source.data):
                self.message = "Denied here by its address or command; press e to edit that."


def need_terminal(command):
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise Error(f"{command} needs a terminal; `list` and `why` print the same state")


def open_editor(path):
    command = shlex.split(os.environ.get("VISUAL") or os.environ.get("EDITOR") or "vi")
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        code = subprocess.run([*command, path]).returncode
    except OSError as e:
        raise Error(f"can't start the editor: {e}")
    if path.suffix == ".json" and read_json(path)[1] == "broken":
        print(f"claude-scope: {tilde(path)} is not valid JSON now, so Claude Code ignores it", file=sys.stderr)
        return 1
    return 1 if code else 0


def interact(make):
    """Show the screen that make() returns until it is saved or left. Opening a file starts it again with fresh data."""
    os.environ.setdefault("ESCDELAY", "25")
    at, opened = None, False
    while True:
        screen = make()
        screen.at = screen.at if at is None else at
        try:
            action = curses.wrapper(screen.run)
        except KeyboardInterrupt:
            action = "quit"
        if action == "save":
            save(screen.scope)
            return 0
        if action == "quit":
            print("Nothing more changed." if opened else "Nothing changed.")
            return 1
        at, opened = screen.at, True
        if open_editor(action):
            return 1


def broken(scope, source):
    if source.status == "broken":
        raise Error(f"{tilde(source.path)} is not valid JSON; fix it in an editor first")


def cmd_edit(args):
    need_terminal("edit")
    groups = chosen(args, GROUPS.values())
    found = find_named(Scope(args.dir), args.name, groups)
    if len(found) > 1:
        flags = {SOURCE_GROUP[f.group] if isinstance(f, Source) else SECTION_GROUP[f.section] for f in found}
        names = "\n".join(f"  -{k}  {tilde(f.path) if isinstance(f, Source) else f.name}" for f in found for k, g in GROUPS.items()
                          if g == (SOURCE_GROUP[f.group] if isinstance(f, Source) else SECTION_GROUP[f.section]))
        raise Error(f"{args.name} fits more than one; {'add a flag' if len(flags) == len(found) else 'give the full name'}:\n{names}")
    if isinstance(found[0], Source):
        return open_editor(found[0].path)
    section, name = found[0].section, found[0].name

    def make():
        scope = Scope(args.dir)
        for s in scope.settings:
            broken(scope, s)
        item = next((i for i in scope.items if (i.section, i.name) == (section, name)), None)
        if item is None:  # a settings key that was just removed from every file
            item = evaluate_new(scope, section, name)
        return EditScreen(scope, item)
    return interact(make)


def evaluate_new(scope, section, name):
    item = Item(section, name, default=None if section == SETTINGS else ON)
    evaluate(item, scope.settings, scope.local)
    scope.items.append(item)
    return item


def find_source(scope, name):
    if name in ("local", "shared", "user"):
        found = [scope.target] if name == "local" else [s for s in scope.settings if s.scope == name]
    else:
        path = Path(os.path.abspath(os.path.expanduser(name)))
        found = [f for f in scope.files if f.path in (path, path.resolve()) and f.group in ("settings", "mcp", "instructions", "memory")]
    if not found:
        raise Error(f"{name}: not a file that counts here; `claude-scope sources` lists them")
    return found[0]


def cmd_conf(args):
    need_terminal("conf")
    source = find_source(Scope(args.dir), args.source)
    if source.scope == "managed":
        raise Error(f"{tilde(source.path)} is an administrator's file")
    if source.path == STATE:
        raise Error(f"running sessions rewrite {tilde(STATE)}, so it isn't edited here.\n"
                    "Use /mcp or `claude mcp` for its servers, or `claude-scope edit -m NAME` to deny one in a settings file.")
    if source.group != "settings":  # an .mcp.json or instruction file has no values to choose, only text
        return open_editor(source.path)

    def make():
        scope = Scope(args.dir)
        source = find_source(scope, args.source)
        broken(scope, source)
        return ConfScreen(scope, source)
    return interact(make)


# --- apply

def check_recommendation(scope, data):
    """Put the recommended values into the target's data. Returns (problems, warnings)."""
    if isinstance(data, dict) and isinstance(data.get("settings"), dict):  # the output of `list --json`
        data = data["settings"]
    if not isinstance(data, dict):
        raise Error("the file must hold a JSON object")
    problems = [f"{k}: not a key that apply accepts ({', '.join(APPLY_KEYS)})" for k in data if k not in APPLY_KEYS]
    by_name = {(i.section, i.name): i for i in scope.items}
    wanted, warnings = [], []

    def want(section, name, value, label):
        if item := by_name.get((section, name)):
            wanted.append((item, value, label))
        else:
            problems.append(f"{label}: no such {NOUN[SECTION_GROUP[section]]} here")

    for key, section, allowed in (("skillOverrides", SKILLS, STATES), ("enabledPlugins", PLUGINS, [True, False])):
        entries = data.get(key, {})
        if not isinstance(entries, dict):
            problems.append(f"{key}: must be an object")
            continue
        for name, value in entries.items():
            if not any(value is a or isinstance(a, str) and value == a for a in allowed):
                problems.append(f"{key}.{name}: must be one of {', '.join(json.dumps(a) for a in allowed)}")
            else:
                want(section, name.removeprefix(SYNCED) if section == SKILLS else name,
                     value if section == SKILLS else ON if value else OFF, f"{key}.{name}")
    denied = data.get("deniedMcpServers", [])
    for entry in denied if isinstance(denied, list) else [None]:
        if not isinstance(entry, dict) or list(entry) != ["serverName"] or not isinstance(entry["serverName"], str):
            problems.append('deniedMcpServers: must be a list of {"serverName": "NAME"}')
        else:
            want(SERVERS, entry["serverName"], OFF, f"deniedMcpServers {entry['serverName']}")
    if BUNDLED_KEY in data:
        if isinstance(data[BUNDLED_KEY], bool):
            want(SKILLS, BUNDLED, OFF if data[BUNDLED_KEY] else ON, BUNDLED_KEY)
        else:
            problems.append(f"{BUNDLED_KEY}: must be true or false")
    for key in ("model", "outputStyle"):
        if key not in data:
            continue
        value = data[key]
        if not isinstance(value, str) or not value:
            problems.append(f"{key}: must be a name")
            continue
        if key == "outputStyle":
            known = {s.lower(): s for s in styles(scope)}
            if value.lower() not in known:
                problems.append(f"outputStyle: no style {value!r} here; there are {', '.join(known.values())}")
                continue
            value = known[value.lower()]
        elif value.removesuffix("[1m]") not in MODELS and not re.fullmatch(r"claude-[a-z0-9.-]+(\[1m\])?", value):
            warnings.append(f"model: {value!r} is not a name I know; Claude Code only finds out at the first request")
        want(SETTINGS, key, value, key)
    scope.suggested = [(item, item.value, value) for item, value, _ in wanted]  # with the value before
    for item, value, label in wanted:
        if item.value != value and not scope.want(item, scope.target, value, whole=True):
            problems.append(f"{label}: has no effect here; decided by {tilde(item.by.path)}")
    return problems, warnings


def cmd_apply(args):
    scope = Scope(args.dir)
    place, target = scope.place, scope.target
    if place.root is None or place.local != place.start:
        why = f"its settings would go to {tilde(target.path)}" if place.root else "it has no git repository"
        raise Error(f"{tilde(place.start)} is not the root of a git repository: {why}.\n"
                    f"For a new project, run `git init` there first.")
    try:
        data = json.loads(sys.stdin.read() if args.file == "-" else Path(args.file).read_text())
    except (OSError, ValueError) as e:
        raise Error(f"{args.file}: {e}")
    problems, warnings = check_recommendation(scope, data)
    if problems:
        raise Error("nothing was changed:\n" + "\n".join(f"  {p}" for p in problems))
    for w in warnings:
        print(paint(f"Warning: {w}", "yellow"))
    before, after = planned(scope, target)
    if before == after:
        print(f"Nothing to change: {tilde(target.path)} and the other files already give this.")
        return 0
    for line in difflib.unified_diff(dump(before).splitlines() if before else [], dump(after).splitlines(),
                                     "now" if before else "no file", tilde(target.path), n=1, lineterm=""):
        print(paint(line, "bold" if line[:3] in ("---", "+++") else {"+": "green", "-": "red", "@": "cyan"}.get(line[0], "")))
    if not args.yes:
        if args.file == "-" or not sys.stdin.isatty():
            print("Nothing written: no terminal to ask on. Use --yes once this is approved.")
            return 1
        try:
            answer = input(f"Write this to {tilde(target.path)}? [y/N] ")
        except (EOFError, KeyboardInterrupt):
            answer = ""
        if answer.strip().lower() not in ("y", "yes"):
            print("Nothing written.")
            return 1
    save(scope)
    return 0


# --- check

class CheckScreen(ConfScreen):
    keys = "space change  n name only  m only /name  u leave as it is now"

    def __init__(self, scope, reasons, problems):
        super().__init__(scope, scope.target)
        self.reasons, self.problems = reasons, problems
        self.before = {id(i): (old, new) for i, old, new in scope.suggested}
        scope.evaluate()

    def title(self):
        left = sum(i.value != new for i, _, new in self.scope.suggested)
        found = [[("Suggested settings for ", ""), (tilde(self.scope.place.start), "bold")],
                 [(f"Enter writes them to {tilde(self.source.path)}" + (f"; {left} changed by you" if left else ""), "dim")]]
        return found + [[(f"Can't be used: {p}", "red")] for p in self.problems[:5]]

    def lines(self):
        width = min(46, max((len(i.name) for i in self.items), default=0))
        found = []
        for section in dict.fromkeys(i.section for i in self.items if id(i) in self.before):
            found += ([(None, [])] if found else []) + [(None, [(section, "bold")])]
            for i in self.items:
                if i.section != section or id(i) not in self.before:
                    continue
                old, new = self.before[id(i)]
                mine = i.value != new
                was = "already so" if i.value == old else f"now {show(i, old)}"
                found.append((i, [(" * " if mine else "   ", "yellow"), (f"{mark(i, i.value)} ", look(i, i.value)), (f"{i.name:<{width}}  ", ""),
                                  (f"{show(i, i.value):<24} ", look(i, i.value)), (was, "dim")]))
                found.append((None, [(f"       {reason_for(i, self.reasons)}", "dim")]))
        others = [line for line in super().lines() if line[0] is None or id(line[0]) not in self.before]
        return found + [(None, []), (None, [("Not suggested, left as they are", "bold")]), (None, [])] + others

    def press(self, key, item):
        if key == "u":
            if id(item) in self.before and not self.scope.want(item, self.source, self.before[id(item)][0], whole=True):
                self.message = "That can't be restored here."
            elif id(item) not in self.before:
                put(item, self.source.data, own(item, self.scope.saved[id(self.source)]))
        elif key in " nm":
            super().press(key, item)


def reason_for(item, reasons):
    names = [item.name, BUNDLED_KEY if item.name == BUNDLED else item.name.split("@")[0]]
    return " ".join(next((reasons[n] for n in names if isinstance(reasons.get(n), str)), "no reason given").split())


def cmd_check(args):
    place = find_place(args.dir)
    path = place.local / SUGGESTED
    if (place.start / SUGGESTED).exists() and (place.root is None or place.local != place.start):
        raise Error(f"{tilde(place.start)} has suggestions, but it is not the root of a git repository.\n"
                    f"Run `git init` there first; otherwise Claude Code uses the settings of the folder around it.")
    data, status = read_json(path)
    if status == "broken":
        raise Error(f"{tilde(path)} is not valid JSON")
    if status == "no file":
        print(f"No suggestions for {tilde(place.local)}. `claude-scope conf` changes its settings.")
        return 0
    if data.get("reviewed") and not args.again:
        print(f"Suggestions reviewed on {data['reviewed']}; --again shows them once more.")
        return 0
    if not isinstance(data.get("settings"), dict):
        raise Error(f'{tilde(path)} must have the form {{"settings": {{...}}, "reasons": {{"NAME": "..."}}}}')
    reasons = part(data, "reasons", dict)
    target = None

    def make():
        nonlocal target
        scope = Scope(args.dir)
        target = scope.target
        broken(scope, target)
        problems, warnings = check_recommendation(scope, data)
        scope.evaluate()
        return CheckScreen(scope, reasons, problems + warnings)
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        return print_suggestions(make())
    if code := interact(make):
        return code
    write(path, {**read_json(path)[0], "reviewed": time.strftime("%Y-%m-%d")})
    return 0


def print_suggestions(screen):
    """Without a terminal: for Claude, to see that its suggestions are usable. Writes nothing."""
    print(f"Suggested for {paint(tilde(screen.scope.place.start), 'bold')}, not written yet")
    for i, old, new in screen.scope.suggested:
        print(f"  {paint(mark(i, new), look(i, new))} {i.name}: {show(i, new)}" + paint("  already so" if old == new else f"  now {show(i, old)}", "dim"))
        wrapped(reason_for(i, screen.reasons), 6, "dim")
    for p in screen.problems:
        print(paint(f"Can't be used: {p}", "red"))
    return 2 if screen.problems else 0


# --- command line

class Parser(argparse.ArgumentParser):
    """No -h in the usage lines: help is a command, `claude-scope help COMMAND` (see main)."""

    def __init__(self, **kw):
        super().__init__(add_help=False, allow_abbrev=False, **kw)


def build_parser():
    """Return the parser and its commands as {name: parser}."""
    raw = argparse.RawDescriptionHelpFormatter
    ap = Parser(prog="claude-scope", usage="claude-scope COMMAND [ARGUMENTS]\n       claude-scope help [COMMAND]",
                formatter_class=raw, description=__doc__,
                epilog="DIR is the folder claude would be started in (default: the current one).\n"
                       "`claude-scope help COMMAND` explains one command. -h and --help do the same as `help`.\n\n"
                       "Typical use:  claude-scope check && claude")
    sub = ap.add_subparsers(dest="command", required=True, metavar="COMMAND", title="commands", prog="claude-scope")

    def command(name, func, text, more="", usage=None):
        p = sub.add_parser(name, help=text, description=text[0].upper() + text[1:] + "." + (f"\n\n{more}" if more else ""),
                           formatter_class=raw, usage=f"claude-scope {name} {usage}" if usage else None)
        p.set_defaults(func=func)
        return p

    def kinds(p, skip="", everything=True):
        for letter, group in GROUPS.items():
            if letter not in skip:
                p.add_argument(f"-{letter}", f"--{group}", action="store_true", help=KIND_HELP[group])
        if everything:
            p.add_argument("-a", "--all", action="store_true", help="all of these")

    def end(p, json_flag=True):
        if json_flag:
            p.add_argument("--json", action="store_true", help="print JSON")
        p.add_argument("dir", nargs="?", default=".", metavar="DIR", help="the folder to look at (default: the current one)")
    p = command("list", cmd_list, "show what is on and off", "Without a flag: skills, plugins and MCP servers.\n"
                "--json has the descriptions too, and under \"settings\" the state in the form that `apply` takes.",
                usage="[-l] [-s] [-m] [-k] [-p] [-a] [--json] [DIR]")
    p.add_argument("-l", "--long", action="store_true", help="add descriptions, and give what is off a line each")
    kinds(p, skip="i")
    end(p)
    p = command("sources", cmd_sources, "show which files configure a folder, and their scope",
                "Without a flag: only the paths. A flag shows one kind, with what each file contributes.",
                usage="[-s] [-m] [-i] [-k] [-p] [-a] [--json] [DIR]")
    kinds(p)
    end(p)
    p = command("why", cmd_why, "explain one value: the file that decided it, and the ones it overrides",
                "NAME can be a skill, a plugin (@marketplace may be left out), an MCP server, a settings key, or an\n"
                "instruction file. A flag narrows it to one kind, also for Tab. A flag without NAME shows all of that kind.",
                usage="[-s] [-m] [-i] [-k] [-p] [--json] [NAME] [DIR]")
    kinds(p, everything=False)
    p.add_argument("name", nargs="?", metavar="NAME")
    end(p)
    p = command("check", cmd_check, "review the settings suggested for a project, before starting claude there",
                f"Whoever prepares a project, usually Claude, puts suggestions in its {SUGGESTED}:\n"
                '  {"settings": {"skillOverrides": {"pinky": "off"}}, "reasons": {"pinky": "no phone work"}}\n'
                "\"settings\" takes what `apply` takes. check shows each with its reason; you accept or change them, and\n"
                "Enter writes .claude/settings.local.json. Nothing is in effect before that.\n\n"
                "It asks once: with nothing left to review it ends with status 0, so `claude-scope check && claude`\n"
                "can be used every time. Without a terminal it only prints the suggestions and any problems.\n\n"
                "Exit status: 0 saved or nothing to review, 1 quit, 2 error or unusable suggestions.", usage="[--again] [DIR]")
    p.add_argument("--again", action="store_true", help="also show suggestions that were reviewed before")
    end(p, json_flag=False)
    p = command("edit", cmd_edit, "change one NAME, in any of the files that can set it",
                "Shows each settings file with the value it gives NAME, and the result as you change them.\n"
                "An instruction file opens in $EDITOR. NAME and the flags are as for `why`.\n\n"
                "Exit status: 0 saved, 1 quit, 2 error.", usage="[-s] [-m] [-i] [-k] [-p] NAME [DIR]")
    kinds(p, everything=False)
    p.add_argument("name", metavar="NAME")
    end(p, json_flag=False)
    p = command("conf", cmd_conf, "change one SOURCE: all the names it can set, as a checklist",
                "SOURCE is local, shared, user, or the path of a file that `sources` shows (default: local).\n"
                "  local   .claude/settings.local.json, for you in this project\n"
                "  shared  .claude/settings.json, for everyone in this project\n"
                "  user    ~/.claude/settings.json, for you in every folder\n"
                "An .mcp.json or instruction file opens in $EDITOR.\n\n"
                "An entry that equals what the weaker files give is removed. Quitting with q gives exit status 1, so\n"
                "`claude-scope conf && claude` then starts nothing.", usage="[SOURCE] [DIR]")
    p.add_argument("source", nargs="?", default="local", metavar="SOURCE")
    end(p, json_flag=False)
    p = command("apply", cmd_apply, "set many values at once from a JSON file, after checking them",
                "The counterpart of `list --json`, for scripts. For example, to copy one project's choices to another:\n"
                "  claude-scope list --json OLD | claude-scope apply --yes - NEW\n"
                "To be asked about suggestions one by one, use `check`.\n\n"
                f"FILE has the form of a settings file, with any of: {', '.join(APPLY_KEYS)}.\n"
                "It can also be the whole output of `list --json`; - reads standard input. Unknown names and choices\n"
                "without effect are refused. DIR must be the root of a git repository.\n\n"
                "Exit status: 0 written or nothing to change, 1 not confirmed, 2 refused.", usage="[--yes] FILE [DIR]")
    p.add_argument("--yes", action="store_true", help="write without asking")
    p.add_argument("file", metavar="FILE")
    end(p, json_flag=False)
    p = command("help", None, "explain claude-scope or one of its commands")
    p.add_argument("topic", nargs="?", metavar="COMMAND")
    return ap, sub.choices


def complete(words):
    """Candidates for the last of the words typed after `claude-scope`. Called by completion/claude-scope.bash,
    which offers folder or file names itself when there are none."""
    *before, cur = words or [""]
    _, commands = build_parser()
    if not before:
        return list(commands) + (["-h", "--help"] if cur.startswith("-") else [])
    if before[0] == "help":
        return list(commands) if len(before) == 1 else []
    if before[0] not in commands:
        return []
    if cur.startswith("-"):
        options = [o for a in commands[before[0]]._actions for o in a.option_strings]
        return [o for o in options if o.startswith("--")] if cur.startswith("--") else options
    given = [w for w in before[1:] if not w.startswith("-")]
    if before[0] == "conf" and not given:
        return ["local", "shared", "user"]
    if before[0] in ("why", "edit") and not given:
        groups = {g for k, g in GROUPS.items() for w in before[1:]
                  if w == f"--{g}" or re.fullmatch(r"-[a-z]+", w) and k in w} or set(GROUPS.values())
        scope = Scope(".")
        return [i.name for i in scope.items if SECTION_GROUP[i.section] in groups and i.name != BUNDLED] + [
            tilde(f.path) for f in scope.files if SOURCE_GROUP[f.group] == "instructions" and "instructions" in groups]
    return []


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["__complete"]:
        try:
            print("\n".join(c for c in complete(argv[1:]) if c.startswith((argv[1:] or [""])[-1])))
        except Exception:
            pass
        return 0
    ap, commands = build_parser()
    if not argv:
        argv = ["help"]
    elif "-h" in argv or "--help" in argv:  # anywhere: `claude-scope -h list` and `claude-scope list -h` are `help list`
        rest = [a for a in argv if a not in ("-h", "--help")]
        argv = rest[:2] if rest[:1] == ["help"] else ["help"] + rest[:1]
    args = ap.parse_args(argv)
    if args.command == "help":
        if args.topic and args.topic not in commands:
            ap.error(f"no such command: {args.topic}")
        (commands[args.topic] if args.topic else ap).print_help()
        return 0
    try:
        code = args.func(args) or 0
        sys.stdout.flush()
        return code
    except Error as e:
        print(f"claude-scope: {e}", file=sys.stderr)
        return 2
    except BrokenPipeError:
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 0


if __name__ == "__main__":
    sys.exit(main())
