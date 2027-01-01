#!/usr/bin/env python3
"""claude-pick: choose which skills, plugins and MCP servers Claude Code loads in this folder.

  claude-pick            pick, save, exit
  claude-pick && claude  pick, then start claude (quitting with q doesn't start it)
  claude-pick --list     print the current state, change nothing

Writes one file, ./.claude/settings.local.json, and only the rows you change:
  skillOverrides, enabledPlugins, deniedMcpServers, disableBundledSkills
Everything else in that file is left as it is. A row that matches your global
setting is removed from the file, so it follows the global setting again.
"""
import curses, json, os, subprocess, sys
from pathlib import Path

CFG = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
STATE = CFG / ".claude.json" if os.environ.get("CLAUDE_CONFIG_DIR") else Path.home() / ".claude.json"
HERE = Path.cwd()
TARGET = HERE / ".claude/settings.local.json"
ON, MANUAL, OFF = "on", "user-invocable-only", "off"
MARK = {ON: "[x]", "name-only": "[n]", MANUAL: "[/]", OFF: "[ ]"}
WORD = {ON: "on", "name-only": "name only", MANUAL: "only when you type /name", OFF: "off"}


def read(path):
    try:
        data = json.loads(path.read_text() or "{}")
    except FileNotFoundError:
        return {}
    except ValueError as e:
        sys.exit(f"claude-pick: {path} is not valid JSON ({e}). Nothing was changed.")
    return data if isinstance(data, dict) else {}


def tilde(path):
    return str(path).replace(str(Path.home()), "~", 1)


def git_root():
    r = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    return Path(r.stdout.strip()) if r.returncode == 0 else HERE


class Row:
    """key: where it lives in the settings; base: value without this folder's file."""
    def __init__(self, section, name, keys, base, value, lock=""):
        self.section, self.name, self.keys = section, name, keys
        self.base, self.value, self.start, self.lock = base, value, value, lock


def denied(settings):
    return {e.get("serverName") for e in settings.get("deniedMcpServers") or [] if isinstance(e, dict)}


def load():
    root = git_root()
    user, local = read(CFG / "settings.json"), read(TARGET)
    below = [read(HERE / ".claude/settings.json"), user]        # first match wins
    above = {}                                                  # beats this folder's file
    if root != HERE:
        below.insert(1, read(root / ".claude/settings.json"))
        above = read(root / ".claude/settings.local.json")
    above_lock = f"set in {tilde(root)}/.claude/settings.local.json"
    rows = []

    def add(section, name, group, keys, default, conv=lambda v: v):
        def find(layers):
            return next((conv(l[group][k]) for l in layers for k in keys if k in (l.get(group) or {})), None)
        base = find(below)
        base = default if base is None else base
        top, mine = find([above]), find([local])
        value = top if top is not None else base if mine is None else mine
        rows.append(Row(section, name, [(group, k) for k in keys], base, value, above_lock if top is not None else ""))

    # Skills. Overrides go by folder name; synced ones can also be listed under a prefix.
    overrides = [l.get("skillOverrides") or {} for l in below + [local, above]]
    seen = set()
    places = [HERE / ".claude/skills", root / ".claude/skills", CFG / "skills"]
    found = [(d.name, False) for p in places if p.is_dir() for d in p.iterdir() if (d / "SKILL.md").exists()]
    found += [(f.parent.name, True) for f in (CFG / "skills/synced").glob("*/*/SKILL.md")]
    for name, synced in sorted(found):
        if name in seen or name.startswith("."):
            continue
        seen.add(name)
        prefixed = f"anthropic-skills:{name}"
        keys = [name] + ([prefixed] if synced and any(prefixed in o for o in overrides) else [])
        add("Skills", name, "skillOverrides", keys, ON)
    flag = "disableBundledSkills"
    base = next((l[flag] for l in below if flag in l), False)
    rows.append(Row("Skills", "(all of Claude Code's built-in skills)", [(flag, None)], OFF if base else ON,
                    OFF if above.get(flag, local.get(flag, base)) else ON, above_lock if flag in above else ""))

    # Plugins. Claude Code's own "@builtin" ones and --plugin-dir ones are left out.
    r = subprocess.run(["claude", "plugin", "list", "--json"], capture_output=True, text=True)
    try:
        plugins = {p["id"]: p["scope"] for p in json.loads(r.stdout)}
    except ValueError:
        sys.exit(f"claude-pick: 'claude plugin list --json' failed: {(r.stderr or r.stdout).strip()[:300]}")
    for pid, scope in sorted(plugins.items()):
        if not pid.endswith(("@builtin", "@inline")):
            add("Plugins", pid, "enabledPlugins", [pid], ON if scope == "synced" else OFF,
                lambda v: ON if v else OFF)

    # MCP servers from your global config, this folder's config and .mcp.json.
    state = read(STATE)
    projects = [p for d in {HERE, root} if isinstance(p := (state.get("projects") or {}).get(str(d)), dict)]
    names = set(state.get("mcpServers") or {}) | set(read(root / ".mcp.json").get("mcpServers") or {})
    names |= set(read(HERE / ".mcp.json").get("mcpServers") or {})
    for p in projects:
        names |= set(p.get("mcpServers") or {})
    for name in sorted(names):
        lock = ""
        if name in denied(above):
            lock = above_lock
        elif any(name in denied(l) for l in below):
            lock = "denied in a settings.json, which a folder can't undo"
        elif any(name in (p.get("disabledMcpServers") or []) for p in projects):
            lock = "switched off here with /mcp; switch it back on there"
        value = OFF if lock or name in denied(local) else ON
        rows.append(Row("MCP servers", name, [("deniedMcpServers", name)], ON, value, lock))
    return rows


def save(rows):
    changed = [r for r in rows if r.value != r.start]
    if not changed:
        return []
    data = read(TARGET)                                         # re-read: claude may have written to it
    for r in changed:
        for group, key in r.keys:
            if group == "deniedMcpServers":
                rest = [e for e in data.get(group) or [] if e != {"serverName": key}]
                data[group] = rest + ([{"serverName": key}] if r.value == OFF else [])
            elif key is None:
                data.pop(group, None) if r.value == r.base else data.update({group: r.value == OFF})
            else:
                part = data.setdefault(group, {})
                if r.value == r.base:
                    part.pop(key, None)
                else:
                    part[key] = r.value if group == "skillOverrides" else r.value == ON
            if group in data and data[group] in ({}, []):
                del data[group]
    out = TARGET.resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    os.replace(tmp, out)
    return changed


def note(r):
    if r.lock:
        return r.lock
    return "" if r.value == r.base else f"globally {WORD[r.base]}"


def ui(scr, rows):
    curses.curs_set(0)
    curses.use_default_colors()
    lines = []
    for r in rows:
        if not lines or lines[-1].section != r.section:
            lines += ([None] if lines else []) + [type("Head", (), {"section": r.section, "head": True})]
        lines.append(r)
    picks = [i for i, l in enumerate(lines) if isinstance(l, Row)]
    at = top = 0
    while True:
        h, w = scr.getmaxyx()
        body = max(1, h - 4)
        cur = picks[at]
        top = 0 if at == 0 else min(max(top, cur - body + 1), cur)
        scr.erase()

        def put(y, x, text, attr=0):
            if 0 <= y < h and x < w - 1:
                scr.addnstr(y, x, text, w - 1 - x, attr)

        put(0, 0, f"Loaded by claude in {tilde(HERE)}", curses.A_BOLD)
        for y, l in enumerate(lines[top:top + body], 1):
            if isinstance(l, Row):
                attr = curses.A_REVERSE if l is lines[cur] else curses.A_DIM if l.lock else 0
                star = "*" if l.value != l.start else " "
                put(y, 0, f" {star}{MARK.get(l.value, '[?]')} {l.name}", attr)
                put(y, 50, note(l), curses.A_DIM)
            elif l:
                put(y, 0, l.section, curses.A_BOLD)
        n = sum(r.value != r.start for r in rows)
        put(h - 2, 0, "[x] on   [/] only when you type /name   [ ] off   * changed")
        put(h - 1, 0, f"space on/off  m only-/name  g global value  x all off  enter save ({n})  q quit")
        scr.refresh()

        k, r = scr.getch(), lines[cur]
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
        elif k == ord(" ") and not r.lock:
            r.value = ON if r.value == OFF else OFF
        elif k == ord("m") and not r.lock and r.keys[0][0] == "skillOverrides":
            r.value = MANUAL
        elif k == ord("g") and not r.lock:
            r.value = r.base
        elif k == ord("x"):
            for r in rows:
                if not r.lock:
                    r.value = OFF
        elif k in (10, 13, curses.KEY_ENTER):
            return True
        elif k == ord("q"):
            return False
        elif k == 27:                       # Esc alone quits; an unknown key's escape code doesn't
            scr.nodelay(True)
            more = scr.getch() != -1
            while scr.getch() != -1:
                pass
            scr.nodelay(False)
            if not more:
                return False


def main():
    args = sys.argv[1:]
    if args and args != ["--list"]:
        print(__doc__.strip())
        return 0 if args[0] in ("-h", "--help") else 2
    rows = load()
    if args:
        section = ""
        for r in rows:
            if r.section != section:
                section = r.section
                print(section)
            print(f"  {MARK.get(r.value, '[?]')} {r.name:<46} {note(r)}".rstrip())
        return 0
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        sys.exit("claude-pick: needs a terminal (or use --list)")
    os.environ.setdefault("ESCDELAY", "25")
    try:
        ok = curses.wrapper(ui, rows)
    except KeyboardInterrupt:
        ok = False
    if not ok:
        print("Nothing changed.")
        return 1
    changed = save(rows)
    for r in changed:
        print(f"{WORD.get(r.value, r.value):<25} {r.name}")
    print(f"Saved to {tilde(TARGET)}" if changed else "Nothing to change.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
