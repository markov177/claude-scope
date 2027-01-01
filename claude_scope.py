#!/usr/bin/env python3
"""Choose what Claude Code loads in a folder, and show which file decided it.

Run it in a project's folder, before starting `claude`. It covers skills, plugins and MCP servers, and
writes one file, the folder's .claude/settings.local.json. In a git repository that is the one at the
repository's root (in a worktree, the main checkout's root), because Claude Code uses that one.

Values that may hold secrets (env, MCP definitions, hook commands, permission rules) are never printed.
"""
import argparse
import curses
import difflib
import fnmatch
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path, PurePath

HOME = Path.home()
CUSTOM_CFG = os.environ.get("CLAUDE_CONFIG_DIR")
CFG = Path(CUSTOM_CFG).absolute() if CUSTOM_CFG else HOME / ".claude"
STATE = CFG / ".claude.json" if CUSTOM_CFG else HOME / ".claude.json"
MANAGED = Path("/etc/claude-code")
LOCAL, SHARED = ".claude/settings.local.json", ".claude/settings.json"

ON, NAME, MANUAL, OFF = "on", "name-only", "user-invocable-only", "off"
STATES = [ON, NAME, MANUAL, OFF]  # from least to most restrictive
MARK = {ON: "[x]", NAME: "[n]", MANUAL: "[/]", OFF: "[ ]"}
WORD = {ON: "on", NAME: "name only", MANUAL: "only when you type /name", OFF: "off"}
SKILLS, PLUGINS, SERVERS = "Skills", "Plugins", "MCP servers"
NOUN = {SKILLS: "skill", PLUGINS: "plugin", SERVERS: "MCP server"}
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
        enabled = find(settings, "enabledPlugins", [pid])
        if enabled[0][0] if enabled else synced:
            found.append(Source("plugins", "plugin", folder, folder.is_dir(), f"{pid} is on", plugin_parts(folder)))
    memory = CFG / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(place.key)) / "memory/MEMORY.md"
    if memory.is_file() and setting(settings, "autoMemoryEnabled", True):
        found.append(Source("memory", "project", memory, True, "what Claude noted in earlier sessions"))
    return place, found


# --- which value wins

@dataclass
class Item:
    section: str
    name: str
    keys: list                 # where it is set: (settings key, name or None)
    value: str = ON
    base: str = ON             # its value without the file that is written to
    by: Source | None = None   # the file that decided the value; None: Claude Code's default
    lost: list = field(default_factory=list)  # (value, Source) of the other files that set it
    lock: str = ""             # why the written file can't change it
    folder: Path | None = None
    defined: Source | None = None

    def __post_init__(self):
        self.start = self.value


def find(settings, group, keys):
    """[(value, Source)] for an entry of an object setting, strongest file first."""
    return [(s.data[group][k], s) for s in settings if isinstance(s.data.get(group), dict)
            for k in keys if k in s.data[group]]


def decide(item, hits, target, default):
    """Fill in an item from its [(value, Source)], strongest first."""
    item.value, item.by = hits[0] if hits else (default, None)
    item.lost = hits[1:] + ([(default, None)] if hits else [])
    others = [h for h in hits if h[1] is not target]
    item.base = others[0][0] if others else default
    if item.by and item.by is not target and item.by.scope == "managed":
        item.lock = f"set in {tilde(item.by.path)}"
    item.start = item.value
    return item


def denies(entry, name, server):
    if not isinstance(entry, dict):
        return False
    if "serverName" in entry:
        return entry["serverName"] == name
    if "serverCommand" in entry:
        return "command" in server and entry["serverCommand"] == [server["command"], *server.get("args", [])]
    return "url" in server and fnmatch.fnmatchcase(server["url"], entry.get("serverUrl", ""))


def resolve(files, place):
    """The skills, plugins and MCP servers of a folder, each with its value and the file that decided it."""
    settings = [f for f in files if f.group == "settings"]
    target = next(s for s in settings if s.path == place.local / LOCAL)
    items = []

    # Skills go by folder name. A synced one can also be listed under a prefix, and then the stricter value counts.
    skills = {}
    for _, folder, _ in definition_folders(place, "skills"):
        for name in skill_names(folder):
            skills.setdefault(name, (folder / name, False))
    for folder in synced_folders("skills"):
        for name in skill_names(folder):
            skills.setdefault(name, (folder / name, True))

    def state(value):
        return value if value in STATES else ON
    for name, (folder, synced) in sorted(skills.items()):
        keys = [name] + ([SYNCED + name] if synced and find(settings, "skillOverrides", [SYNCED + name]) else [])
        per_key = [decide(Item(SKILLS, name, [], folder=folder),
                          [(state(v), s) for v, s in find(settings, "skillOverrides", [k])], target, ON) for k in keys]
        item = max(per_key, key=lambda i: STATES.index(i.value))
        item.base = max((i.base for i in per_key), key=STATES.index)
        item.lock = next((i.lock for i in per_key if i.lock), "")
        item.keys = [("skillOverrides", k) for k in keys]
        items.append(item)
    hits = [(OFF if s.data[BUNDLED_KEY] else ON, s) for s in settings if BUNDLED_KEY in s.data]
    items.append(decide(Item(SKILLS, BUNDLED, [(BUNDLED_KEY, None)]), hits, target, ON))

    for pid, (folder, synced) in sorted(installed_plugins().items()):
        hits = [(ON if v else OFF, s) for v, s in find(settings, "enabledPlugins", [pid])]
        items.append(decide(Item(PLUGINS, pid, [("enabledPlugins", pid)], folder=folder), hits, target, ON if synced else OFF))

    # MCP servers. Denials from all files add up, so only the written file's own can be undone here.
    mcp = [f for f in files if f.group == "mcp"]
    servers = {}
    for f in mcp:
        for name, server in (f.data.get("mcpServers") or {}).items():
            servers.setdefault(name, (server if isinstance(server, dict) else {}, f))
    local = next(f for f in mcp if f.scope == "local")
    for name, (server, source) in sorted(servers.items()):
        item = Item(SERVERS, name, [("deniedMcpServers", name)], defined=source)
        by = [(OFF, s) for s in settings if any(denies(e, name, server) for e in s.data.get("deniedMcpServers") or [])]
        if other := next((s for _, s in by if s is not target), None):
            item.lock = f"denied in {tilde(other.path)}, which can't be undone here"
        elif by and {"serverName": name} not in target.data["deniedMcpServers"]:
            item.lock = f"denied by its address or command in {tilde(target.path)}; edit that file"
        if name in (local.data.get("disabledMcpServers") or []):
            by.append((OFF, local))
            item.lock = item.lock or "switched off here with /mcp; switch it back on there"
        if source.scope == "project":
            rejected = [(OFF, s) for s in settings if name in (s.data.get("disabledMcpjsonServers") or [])]
            if name in (local.data.get("disabledMcpjsonServers") or []):
                rejected.append((OFF, local))
            if rejected:
                by += rejected
                item.lock = item.lock or f"rejected with disabledMcpjsonServers in {tilde(rejected[0][1].path)}"
        if by:
            item.value, item.by = by[0]
            item.lost = by[1:] + [(ON, None)]
            item.base = OFF if item.lock else ON
        item.start = item.value
        items.append(item)
    return items, target


def load(start):
    place, files = config_files(start)
    items, target = resolve(files, place)
    return place, files, items, target


# --- writing

def save(items, target, extra=None):
    """Write the changed items, and the plain keys in `extra`, to the target file. The rest of it is kept."""
    changed = [i for i in items if i.value != i.start]
    if not changed and not extra:
        return changed
    before, data = planned(items, target, extra)
    if before == data:
        return changed
    out = target.path.resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".tmp")
    tmp.write_text(dump(data))
    if out.exists():
        tmp.chmod(out.stat().st_mode & 0o777)
    os.replace(tmp, out)
    return changed


def dump(data):
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def planned(items, target, extra=None):
    """(present, new) content of the target file. Read again here, because a running session may have written to it."""
    before, status = read_json(target.path)
    if status == "broken":
        raise Error(f"{tilde(target.path)} is not valid JSON, so nothing was changed")
    data = json.loads(json.dumps(before))
    for i in (i for i in items if i.value != i.start):
        for group, key in i.keys:
            if group == "deniedMcpServers":
                rest = [e for e in data.get(group) or [] if e != {"serverName": key}]
                data[group] = rest + ([{"serverName": key}] if i.value == OFF else [])
            elif key is None:
                data.pop(group, None) if i.value == i.base else data.update({group: i.value == OFF})
            else:
                part = data.setdefault(group, {})
                if i.value == i.base:
                    part.pop(key, None)
                else:
                    part[key] = i.value if group == "skillOverrides" else i.value == ON
            if group in data and data[group] in ({}, []):
                del data[group]
    for key, value in (extra or {}).items():
        data.pop(key, None) if value is None else data.update({key: value})
    return before, data


def reach(place):
    """A warning for when the written file affects more than the start folder."""
    return "" if place.local == place.start else f"applies to the whole repository {tilde(place.local)}"


def report_saved(place, target):
    print(f"Saved to {tilde(target.path)}" + (f" ({reach(place)})" if reach(place) else ""))
    if place.root and subprocess.run(["git", "-C", place.local, "check-ignore", "-q", target.path]).returncode == 1:
        print("Note: git doesn't ignore this file. Add .claude/settings.local.json to .gitignore.")


# --- the checklist

def note(i):
    return i.lock or ("" if i.value == i.base else f"otherwise {WORD[i.base]}")


def ui(scr, items, place, target):
    curses.curs_set(0)
    curses.use_default_colors()
    lines = []
    for i in items:
        if not lines or lines[-1].section != i.section:
            lines += ([None] if lines else []) + [argparse.Namespace(section=i.section)]
        lines.append(i)
    picks = [n for n, line in enumerate(lines) if isinstance(line, Item)]
    at = top = 0
    head = 2 if reach(place) else 1
    while True:
        h, w = scr.getmaxyx()
        body = max(1, h - 3 - head)
        cur = picks[at]
        top = 0 if at == 0 else min(max(top, cur - body + 1), cur)
        scr.erase()

        def put(y, x, text, attr=0):
            if 0 <= y < h and x < w - 1:
                scr.addnstr(y, x, text, w - 1 - x, attr)

        put(0, 0, f"Loaded by claude in {tilde(place.start)}", curses.A_BOLD)
        if reach(place):
            put(1, 0, f"Saving to {tilde(target.path)}, which {reach(place)}")
        for y, line in enumerate(lines[top:top + body], head):
            if isinstance(line, Item):
                attr = curses.A_REVERSE if line is lines[cur] else curses.A_DIM if line.lock else 0
                put(y, 0, f" {'*' if line.value != line.start else ' '}{MARK[line.value]} {line.name}", attr)
                put(y, 50, note(line), curses.A_DIM)
            elif line:
                put(y, 0, line.section, curses.A_BOLD)
        n = sum(i.value != i.start for i in items)
        put(h - 2, 0, "[x] on   [n] name only   [/] only when you type /name   [ ] off   * changed")
        put(h - 1, 0, f"space on/off  m only-/name  g as without this file  x all off  enter save ({n})  q quit")
        scr.refresh()

        k, i = scr.getch(), lines[cur]
        if k in (curses.KEY_DOWN, ord("j")):
            at = min(at + 1, len(picks) - 1)
        elif k in (curses.KEY_UP, ord("k")):
            at = max(at - 1, 0)
        elif k == curses.KEY_NPAGE:
            at = min(at + body, len(picks) - 1)
        elif k == curses.KEY_PPAGE:
            at = max(at - body, 0)
        elif k in (curses.KEY_HOME, curses.KEY_END):
            at = 0 if k == curses.KEY_HOME else len(picks) - 1
        elif k == ord(" ") and not i.lock:
            i.value = ON if i.value == OFF else OFF
        elif k == ord("m") and not i.lock and i.keys[0][0] == "skillOverrides":
            i.value = MANUAL
        elif k == ord("g") and not i.lock:
            i.value = i.base
        elif k == ord("x"):
            for i in items:
                if not i.lock:
                    i.value = OFF
        elif k in (10, 13, curses.KEY_ENTER):
            return True
        elif k == ord("q"):
            return False
        elif k == 27:  # Esc alone quits; an unknown key's escape code doesn't
            scr.nodelay(True)
            more = scr.getch() != -1
            while scr.getch() != -1:
                pass
            scr.nodelay(False)
            if not more:
                return False


def cmd_edit(args):
    place, _, items, target = load(".")
    if target.status == "broken":
        raise Error(f"{tilde(target.path)} is not valid JSON")
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise Error("edit needs a terminal; `claude-scope list` prints the same state")
    os.environ.setdefault("ESCDELAY", "25")
    try:
        ok = curses.wrapper(ui, items, place, target)
    except KeyboardInterrupt:
        ok = False
    if not ok:
        print("Nothing changed.")
        return 1
    changed = save(items, target)
    for i in changed:
        print(f"{WORD[i.value]:<25} {i.name}")
    if changed:
        report_saved(place, target)
    else:
        print("Nothing to change.")
    return 0


# --- reports

def print_json(data):
    print(json.dumps(data, indent=2, ensure_ascii=False))


def cmd_list(args):
    _, _, items, _ = load(args.dir)
    if args.json:
        return print_json([{"section": i.section, "name": i.name, "value": i.value,
                            "file": str(i.by.path) if i.by else None, "locked": i.lock or None} for i in items])
    section = ""
    for i in items:
        if i.section != section:
            section = i.section
            print(section)
        print(f"  {MARK[i.value]} {i.name:<46} {note(i)}".rstrip())


HEADINGS = {"settings": "Settings, strongest first", "mcp": "MCP servers, strongest first",
            "instructions": "Instructions, in reading order (all of them count)",
            "definitions": "Skills, commands, agents, output styles, workflows",
            "plugins": "Plugins that are on", "memory": "Auto memory"}


def cmd_sources(args):
    place, files = config_files(args.dir)
    if args.json:
        return print_json([{"group": f.group, "scope": f.scope, "path": str(f.path), "exists": f.exists,
                            "status": f.status, "why": f.why, "contributes": f.contributes, "tested": f.checked}
                           for f in files])
    print(f"Started in {tilde(place.start)}" + (f", repository {tilde(place.root)}" if place.root else ", no repository")
          + (f", worktree of {tilde(place.key)}" if place.root and place.key != place.root else ""))
    group = ""
    for f in files:
        if f.group != group:
            group = f.group
            print(f"\n{HEADINGS[group]}")
        status = {"loaded": "", "broken": "  BROKEN JSON, ignored"}.get(f.status, f"  ({f.status})")
        print(f"  {f.scope:<8} {tilde(f.path)}{status}")
        print(f"           {f.why}" + ("" if f.checked else " [from the docs, not tested]"))
        for part in [", ".join(f.contributes)] if f.group != "plugins" else f.contributes:
            if part:
                print(f"           > {part}")
    print("\nNot shown: options of one session (--settings, --add-dir, environment variables), and instruction\n"
          "files in subfolders, which load when Claude opens a file there.")


def printable(key, value):
    return isinstance(value, (bool, int, float)) or isinstance(value, str) and key in PRINTABLE


def show_value(key, value):
    if printable(key, value):
        return json.dumps(value)
    if isinstance(value, (dict, list)):
        return f"{len(value)} {'entry' if len(value) == 1 else 'entries'}"
    return "set (value not shown)"


def explain_key(files, name):
    """How a plain settings key gets its value: {value, file, how, others}, or None if no file sets it."""
    hits = [(s.data[name], s) for s in files if s.group == "settings" and name in s.data]
    if not hits:
        return None
    if all(isinstance(v, (dict, list)) for v, _ in hits):
        return {"value": None, "file": None, "how": "combined from all files that set it",
                "others": [(show_value(name, v), s) for v, s in hits]}
    how, first = "the strongest file that sets it", hits[0]
    if name in FROM_ANY_FILE and (strict := [h for h in hits if h[0] is FROM_ANY_FILE[name]]):
        how, first = f"{json.dumps(FROM_ANY_FILE[name])} counts from any file", strict[0]
    return {"value": show_value(name, first[0]), "file": first[1], "how": how,
            "others": [(show_value(name, v), s) for v, s in hits if s is not first[1]]}


def cmd_why(args):
    _, files, items, target = load(args.dir)
    want = args.name.removeprefix(SYNCED)
    found = [i for i in items if i.name == want] or [i for i in items if i.section == PLUGINS and i.name.split("@")[0] == want]
    if args.name == BUNDLED_KEY:
        found = [i for i in items if i.name == BUNDLED]
    out = [{"section": i.section, "name": i.name, "value": i.value, "file": i.by, "how": i.lock or None,
            "defined": i.defined.path if i.defined else i.folder, "others": i.lost} for i in found]
    if not out and (key := explain_key(files, args.name)):
        out = [{"section": "Settings", "name": args.name, "defined": None, **key}]
    if not out:
        raise Error(f"{args.name}: no skill, plugin, MCP server or settings key of that name applies here")

    def where(source, full=False):
        if source is None:
            return "Claude Code's default"
        return str(source.path) if full else f"{tilde(source.path)} ({source.scope})"
    if args.json:
        return print_json([{**o, "file": where(o["file"], True) if o["file"] else None,
                            "defined": str(o["defined"]) if o["defined"] else None,
                            "others": [{"value": v, "file": where(s, True) if s else None} for v, s in o["others"]]} for o in out])
    for n, o in enumerate(out):
        print(("\n" if n else "") + f"{o['name']}  ({o['section']})")
        if o["defined"]:
            print(f"  defined in  {tilde(o['defined'])}")
        if o["value"] is None:
            print(f"  value       {o['how']}:")
        else:
            print(f"  value       {WORD.get(o['value'], o['value'])}")
            print(f"  decided by  {where(o['file'])}")
            if o["how"]:
                print(f"              {o['how']}")
        for v, s in o["others"]:
            print(f"  {'' if o['value'] is None else 'lost':<11} {WORD.get(v, v)}: {where(s)}")
    if args.name == "model" and os.environ.get("ANTHROPIC_MODEL"):
        print("  ANTHROPIC_MODEL is set in this shell and beats all files")


def catalog(items):
    found = []
    for i in items:
        entry = {"section": i.section, "name": i.name, "value": i.value, "elsewhere": i.base, "locked": i.lock or None,
                 "description": ""}
        if i.name == BUNDLED:
            entry["description"] = "Skills that come with Claude Code, such as /code-review. Switched as one."
        elif i.section == SKILLS:
            meta = frontmatter(i.folder / "SKILL.md")
            entry["description"] = meta.get("description", "")
            if meta.get("disable-model-invocation") == "true":
                entry["description"] += " (Claude never starts it by itself.)"
        elif i.section == PLUGINS:
            entry["description"] = str(read_json(i.folder / ".claude-plugin/plugin.json")[0].get("description", ""))
            entry["contains"] = plugin_parts(i.folder)
        else:
            entry["description"] = f"Defined in {tilde(i.defined.path)} ({i.defined.scope})."
        found.append(entry)
    return found


def cmd_catalog(args):
    place, files, items, _ = load(args.dir)
    found = catalog(items)
    settings = [f for f in files if f.group == "settings"]
    if args.json:
        return print_json({"items": found, "model": setting(settings, "model"), "models": MODELS,
                           "outputStyle": setting(settings, "outputStyle", "default"), "outputStyles": styles(place, items)})
    section = ""
    for e in found:
        if e["section"] != section:
            section = e["section"]
            print(section)
        text = " ".join([e["description"], *e.get("contains", [])]).strip()
        print(f"  {MARK[e['value']]} {e['name']}" + (f"\n        {text if len(text) <= 200 else text[:197] + '...'}" if text else ""))


def styles(place, items):
    found = list(STYLES)
    for _, folder, _ in definition_folders(place, "output-styles"):
        found += style_names(folder)
    for i in items:
        if i.section == PLUGINS and i.value == ON:
            found += [f"{i.name.split('@')[0]}:{n}" for n in style_names(i.folder / "output-styles")]
    return list(dict.fromkeys(found))


# --- apply

def check_recommendation(data, items, place, files):
    """Set the recommended values on the items. Returns (plain keys to write, problems, warnings)."""
    if not isinstance(data, dict):
        raise Error("the file must hold a JSON object")
    problems = [f"{k}: not a key that apply accepts ({', '.join(APPLY_KEYS)})" for k in data if k not in APPLY_KEYS]
    by_name = {(i.section, i.name): i for i in items}
    wanted, warnings, extra = [], [], {}

    def want(section, name, value, label):
        item = by_name.get((section, name))
        if item is None:
            problems.append(f"{label}: no such {NOUN[section]} here")
        else:
            wanted.append((item, value, label))

    for key, section, allowed in (("skillOverrides", SKILLS, STATES), ("enabledPlugins", PLUGINS, [True, False])):
        part = data.get(key, {})
        if not isinstance(part, dict):
            problems.append(f"{key}: must be an object")
            continue
        for name, value in part.items():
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
    for item, value, label in wanted:
        if item.lock and item.value != value:
            problems.append(f"{label}: has no effect here; {item.lock}")
        else:
            item.value = value

    settings = [f for f in files if f.group == "settings"]
    target = next(s for s in settings if s.path == place.local / LOCAL)
    for key in ("model", "outputStyle"):
        if key not in data:
            continue
        value = data[key]
        if not isinstance(value, str) or not value:
            problems.append(f"{key}: must be a name")
            continue
        if key == "outputStyle":
            known = {s.lower(): s for s in styles(place, items)}
            if value.lower() not in known:
                problems.append(f"outputStyle: no style {value!r} here; there are {', '.join(known.values())}")
                continue
            value = known[value.lower()]
        elif value.removesuffix("[1m]") not in MODELS and not re.fullmatch(r"claude-[a-z0-9.-]+(\[1m\])?", value):
            warnings.append(f"model: {value!r} is not a name I know; Claude Code only finds out at the first request")
        if above := next((s for s in settings[:settings.index(target)] if key in s.data and s.data[key] != value), None):
            problems.append(f"{key}: has no effect here; set in {tilde(above.path)}")
        rest = setting([s for s in settings if s is not target], key)
        extra[key] = None if value == rest else value
    return extra, problems, warnings


def cmd_apply(args):
    place, files, items, target = load(args.dir)
    if place.root is None or place.local != place.start:
        where = (f"its settings would go to {tilde(target.path)}" if place.root else "it has no git repository")
        raise Error(f"{tilde(place.start)} is not the root of a git repository: {where}.\n"
                    f"For a new project, run `git init` there first.")
    try:
        data = json.loads(sys.stdin.read() if args.file == "-" else Path(args.file).read_text())
    except (OSError, ValueError) as e:
        raise Error(f"{args.file}: {e}")
    extra, problems, warnings = check_recommendation(data, items, place, files)
    if problems:
        raise Error("nothing was changed:\n" + "\n".join(f"  {p}" for p in problems))
    for w in warnings:
        print(f"Warning: {w}")
    before, after = planned(items, target, extra)
    if before == after:
        print(f"Nothing to change: {tilde(target.path)} and the other files already give this.")
        return 0
    print("".join(difflib.unified_diff(dump(before).splitlines(True) if before else [], dump(after).splitlines(True),
                                       "now" if before else "no file", tilde(target.path), n=1)), end="")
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
    save(items, target, extra)
    report_saved(place, target)
    return 0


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
                       "Typical use:  claude-scope edit && claude")
    sub = ap.add_subparsers(dest="command", required=True, metavar="COMMAND", title="commands", prog="claude-scope")

    def command(name, func, text, more="", json_flag=True, folder=True):
        p = sub.add_parser(name, help=text, description=text[0].upper() + text[1:] + "." + (f"\n\n{more}" if more else ""),
                           formatter_class=raw)
        p.set_defaults(func=func)
        if json_flag:
            p.add_argument("--json", action="store_true", help="print JSON")
        return p

    def folder(p):
        p.add_argument("dir", nargs="?", default=".", metavar="DIR", help="the folder to look at (default: the current one)")
    command("edit", cmd_edit, "choose in a checklist what loads in the current folder",
            "Only the rows you change are saved. A row that is as it would be without this file is removed from it.\n"
            "Quitting with q gives exit status 1, so `claude-scope edit && claude` then starts nothing.", json_flag=False)
    folder(command("list", cmd_list, "print which skills, plugins and MCP servers are on"))
    folder(command("sources", cmd_sources, "list every file that contributes to a folder's config, with its scope"))
    p = command("why", cmd_why, "explain one value: the file that decided it, and those that lost",
                "NAME is a skill, a plugin (with or without @marketplace), an MCP server, or a settings key such as model.")
    p.add_argument("name", metavar="NAME")
    folder(p)
    folder(command("catalog", cmd_catalog, "describe each skill, plugin and MCP server, to choose from",
                   "With --json also the known models and output styles. Made for writing a recommendation for `apply`."))
    p = command("apply", cmd_apply, "check recommended settings, show the difference and write them",
                f"FILE is a JSON object with any of these keys: {', '.join(APPLY_KEYS)}.\n"
                "- reads the recommendation from standard input. Unknown names and choices without effect are refused.\n"
                "DIR must be the root of a git repository.\n\n"
                "Exit status: 0 written or nothing to change, 1 not confirmed, 2 refused.", json_flag=False)
    p.add_argument("--yes", action="store_true", help="write without asking")
    p.add_argument("file", metavar="FILE")
    folder(p)
    p = command("help", None, "explain claude-scope or one of its commands", json_flag=False)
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
        return [o for a in commands[before[0]]._actions for o in a.option_strings]
    if before[0] == "why" and not [w for w in before[1:] if not w.startswith("-")]:
        _, files, items, _ = load(".")
        return [i.name for i in items if i.name != BUNDLED] + sorted(
            {k for f in files if f.group == "settings" for k in f.data if k != "$schema"})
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
