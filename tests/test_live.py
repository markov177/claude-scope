"""Compares what claude-scope reports with what Claude Code really loads, so that an update that changes the rules
makes a test fail. Skipped without `claude`. Each session gets a throwaway home and talks only to a stand-in for
the API on this machine, which keeps the request and answers with an error.

Synced skills and plugins need a signed-in account, so they aren't covered.
"""
import http.server
import json
import re
import shutil
import subprocess
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fixture import LOCAL, SHARED, Tree, deny, servers


class Api(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        self.server.bodies.append(self.rfile.read(int(self.headers.get("content-length", 0))).decode())
        self.send_response(400)
        self.end_headers()
        self.wfile.write(b'{"type":"error","error":{"type":"invalid_request_error","message":"test"}}')

    def log_message(self, *args):
        pass


def session(tree, folder):
    """What a session in `folder` loads: the init line, and the marked instruction files in its request."""
    api = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Api)
    api.bodies = []
    threading.Thread(target=api.serve_forever, args=(0.05,), daemon=True).start()
    url = f"http://127.0.0.1:{api.server_port}"
    try:
        r = subprocess.run(
            ["claude", "-p", "hi", "--no-session-persistence", "--output-format", "stream-json", "--verbose", "--max-turns", "1",
             "--settings", json.dumps({"disableAllHooks": True, "env": {"ANTHROPIC_BASE_URL": url}})],
            cwd=folder, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=90,
            env={**tree.env, "ANTHROPIC_API_KEY": "sk-ant-fake", "ANTHROPIC_BASE_URL": url, "CLAUDE_CODE_MAX_RETRIES": "0"})
    finally:
        api.shutdown()
        api.server_close()
    init = next((json.loads(line) for line in r.stdout.splitlines() if '"subtype":"init"' in line), None)
    if init is None or not api.bodies:
        raise AssertionError(f"no session in {folder}: {(r.stdout + r.stderr)[-500:]}")
    return init, set(re.findall(r"<<MARK ([\w./-]+)>>", "\n".join(api.bodies)))


def loaded(tree, folder):
    init, marks = session(tree, folder)
    return {
        "skills": {s for s in init["skills"] if s.startswith("s-")},
        "bundled skills": "code-review" in init["skills"],
        "commands": {c for c in init["slash_commands"] if c.startswith("c-")},
        "agents": {a for a in init["agents"] if a.startswith("g-")},
        "plugins": {p["source"] for p in init["plugins"] if not p["source"].endswith("@builtin")},
        "servers": {m["name"] for m in init["mcp_servers"] if m["status"] != "disabled" and not m["name"].startswith("plugin:")},
        "style": init["output_style"],
        "instructions": marks,
    }


def reported(tree, folder):
    items = tree.json("list", folder)
    files = tree.json("sources", folder)
    on = {section: {i["name"] for i in items if i["section"] == section and i["value"] != "off"}
          for section in ("Skills", "Plugins", "MCP servers")}
    bundled = {n for n in on["Skills"] if n.startswith("(")}

    def names(kind):
        return {n for f in files if f["group"] == "definitions" and Path(f["path"]).name == kind for n in f["contributes"]}
    texts = set()
    for f in files:
        if f["group"] in ("instructions", "memory") and f["status"] == "loaded":
            texts.add(f["path"])
            texts |= {c[1:].replace("~", str(tree.home), 1) for c in f["contributes"] if "needs approval" not in c}
    style = json.loads(tree.run("why", "--json", "outputStyle", folder).stdout or '[{"value": "\\"default\\""}]')
    return {"skills": on["Skills"] - bundled, "bundled skills": bool(bundled), "commands": names("commands"), "agents": names("agents"),
            "plugins": on["Plugins"], "servers": on["MCP servers"], "style": json.loads(style[0]["value"]),
            "instructions": {str(Path(t).relative_to(tree.top)) for t in texts}}


@unittest.skipUnless(shutil.which("claude"), "claude is not installed")
class LiveTest(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        self.t = Tree(self)

    def compare(self, *folders):
        with ThreadPoolExecutor(4) as pool:
            both = [(f, pool.submit(reported, self.t, f), pool.submit(loaded, self.t, f)) for f in folders]
            for folder, ours, real in both:
                with self.subTest(folder=str(folder.relative_to(self.t.top))):
                    self.assertEqual(ours.result(), real.result())

    def mark(self, path, text=""):
        """A Markdown file whose text names it, so that it can be recognized in the request."""
        self.t.write(path, f"{text}<<MARK {Path(path).relative_to(self.t.top)}>>\n")

    def definitions(self, base, name):
        self.t.skill(base, f"s-{name}")
        for kind, letter in (("commands", "c"), ("agents", "g")):
            self.t.write(base / f".claude/{kind}/{letter}-{name}.md", f"---\nname: {letter}-{name}\ndescription: d\n---\nx\n")

    def test_definitions_and_servers(self):
        t = self.t
        for base, name in ((t.home.parent, "top"), (t.home, "home"), (t.home / "w", "above"), (t.repo, "root"), (t.repo / "a", "mid"),
                           (t.sub, "sub"), (t.out, "out")):
            self.definitions(base, name)
            t.write(base / ".mcp.json", servers(f"m-{name}"))
        t.skill(t.cfg, "s-user", "skills")
        t.write(t.cfg / ".claude.json", {**servers("m-user", "m-off"), "projects": {
            str(t.repo): {**servers("m-local"), "disabledMcpServers": ["m-off"]}, str(t.sub): servers("m-wrongkey")}})
        nested = t.repo / ".claude/worktrees/n"
        t.worktree(nested)
        self.definitions(nested, "nested")
        self.compare(t.repo, t.sub, t.out, t.wt, t.wtsub, nested)

    def test_worktree_with_own_skills(self):
        t = self.t
        self.definitions(t.repo, "main")
        t.skill(t.wt, "s-own")
        self.compare(t.wt, t.wtsub)

    def install_plugins(self, *names):
        """Installed by Claude Code itself, from a marketplace in a local folder."""
        market = self.t.home / "market"
        self.t.write(market / ".claude-plugin/marketplace.json", {"name": "mk", "owner": {"name": "t"}, "plugins": [
            {"name": n, "source": f"./{n}", "description": "d"} for n in names]})
        for n in names:
            self.t.write(market / n / ".claude-plugin/plugin.json", {"name": n, "version": "1.0.0", "description": "d"})
        for args in (["marketplace", "add", str(market)], *(["install", f"{n}@mk"] for n in names)):
            subprocess.run(["claude", "plugin", *args], cwd=self.t.home, env=self.t.env, check=True, capture_output=True)

    def styles(self):
        for name in "ABCDE":
            self.t.write(self.t.cfg / f"output-styles/{name}.md", f"---\nname: {name}\ndescription: d\n---\nx\n")

    def settings(self, base, file, style, n):
        """Settings that set the style, switch skill n off and the others on, and deny server n."""
        self.t.write(base / file, {"outputStyle": style, "skillOverrides": {f"s-{i}": "off" if i == n else "on" for i in (1, 2, 3, 4) if i <= n},
                                   "enabledPlugins": {f"p{i}@mk": i != n for i in (1, 2, 3, 4) if i <= n}, **deny(f"m-{n}")})

    def test_settings_files(self):
        t = self.t
        self.styles()
        for n in (1, 2, 3, 4):
            t.skill(t.cfg, f"s-{n}", "skills")
        self.install_plugins("p1", "p2", "p3", "p4")
        t.write(t.cfg / ".claude.json", servers(*(f"m-{n}" for n in range(1, 6))))
        user = json.loads((t.cfg / "settings.json").read_text())
        t.write(t.cfg / "settings.json", {**user, "enabledPlugins": {"p4@mk": True}, "outputStyle": "A",
                                          "disableBundledSkills": True, **deny("m-5")})
        self.settings(t.repo, SHARED, "B", 1)
        self.compare(t.repo, t.sub, t.wt, t.out)
        self.settings(t.sub, LOCAL, "C", 2)
        self.settings(t.wt, LOCAL, "D", 4)
        self.compare(t.sub, t.wt, t.wtsub)
        self.settings(t.repo, LOCAL, "E", 3)
        self.compare(t.repo, t.sub, t.wt, t.wtsub, t.out)
        t.write(t.repo / LOCAL, {"disableBundledSkills": False})
        t.write(t.sub / SHARED, '{"outputStyle": "B",}')  # broken
        self.compare(t.repo, t.sub)

    def test_denied_by_address_and_rejected(self):
        t = self.t
        t.write(t.repo / ".mcp.json", {"mcpServers": {
            "h1": {"type": "http", "url": "http://127.0.0.1:9/x"}, "h2": {"type": "http", "url": "http://127.0.0.2:9/x"},
            "c1": {"command": "true", "args": ["a"]}, "c2": {"command": "true"}, "r1": {"command": "false"}, "r2": {"command": "false"}}})
        t.write(t.repo / LOCAL, {"deniedMcpServers": [{"serverUrl": "http://127.0.0.1:9/*"}, {"serverCommand": ["true", "a"]}],
                                 "disabledMcpjsonServers": ["r1"]})
        self.compare(t.repo)

    def test_unusual_repositories(self):
        t = self.t
        self.styles()
        other, bare, bare_wt = t.home / "other", t.home / "bare.git", t.home / "bare-wt"
        other.mkdir()
        t.git("init", "-q", at=other)
        t.git("commit", "-q", "--allow-empty", "-m", "x", at=other)
        t.git("-c", "protocol.file.allow=always", "submodule", "add", "-q", str(other), "sm")
        t.git("clone", "-q", "--bare", str(t.repo), str(bare), at=t.home)
        t.worktree(bare_wt, bare)
        (t.repo / "sm/d").mkdir()
        t.write(t.repo / LOCAL, {"outputStyle": "A"})
        t.write(t.cfg / ".claude.json", {"projects": {str(bare): servers("m-bare"), str(bare_wt): servers("m-wt")}})
        t.write(bare_wt / LOCAL, {"outputStyle": "B"})
        self.compare(t.repo / "sm/d", bare_wt, bare_wt / "a/b")
        t.write(t.repo / "sm" / LOCAL, {"outputStyle": "C"})
        t.git("init", "-q", at=t.home)
        t.write(t.home / LOCAL, {"outputStyle": "D"})
        self.compare(t.repo / "sm/d", t.out)

    def test_instructions(self):
        t = self.t
        nested = t.repo / ".claude/worktrees/n"
        t.worktree(nested)
        for base in (t.top, t.home, t.home / "w", t.repo, t.repo / "a", t.sub, t.wt, nested):
            for name in ("CLAUDE.md", ".claude/CLAUDE.md", "CLAUDE.local.md", "AGENTS.md", ".claude/rules/r.md", ".claude/rules/deep/r.md"):
                self.mark(base / name)
            self.mark(base / ".claude/rules/paths.md", "---\npaths: ['**/*.py']\n---\n")
        self.mark(t.cfg / "CLAUDE.md")
        self.mark(t.cfg / "AGENTS.md")
        self.mark(t.cfg / "rules/u.md")
        self.compare(t.repo, t.sub, t.out, t.wt, nested)
        t.write(t.repo / LOCAL, {"claudeMdExcludes": ["**/a/CLAUDE.md", str(t.home / "w/.claude/rules/**")]})
        t.write(t.cfg / "settings.json", {"pluginConfigs": {"cc-plugin-agents-md@builtin": {"options": {"instructionFiles": "claude-md-and-agents-md"}}}})
        self.compare(t.sub)

    def test_agents_md_alone(self):
        t = self.t
        for path in (t.home / "w/AGENTS.md", t.repo / "AGENTS.md", t.repo / ".claude/AGENTS.md", t.sub / "AGENTS.md", t.cfg / "CLAUDE.md"):
            self.mark(path)
        self.compare(t.sub, t.out)
        self.mark(t.home / "w/CLAUDE.local.md")
        self.compare(t.sub)

    def test_imports_and_memory(self):
        t = self.t
        self.mark(t.repo / "CLAUDE.md", "@inc/one.md\n`@code.md` and\n```\n@code.md\n```\n")
        self.mark(t.repo / "code.md")
        self.mark(t.repo / "inc/one.md", "See @two.md\n")
        self.mark(t.repo / "inc/two.md")
        self.mark(t.sub / "CLAUDE.md", "@near.md @~/far.md\n")
        self.mark(t.sub / "near.md")
        self.mark(t.home / "far.md")
        self.mark(t.home / "linked.md")
        self.mark(t.cfg / "CLAUDE.md", "@~/user.md\n")
        self.mark(t.home / "user.md")
        (t.sub / ".claude/rules").mkdir(parents=True)
        (t.sub / ".claude/rules/link.md").symlink_to(t.home / "linked.md")
        for folder in (t.repo, t.sub, t.out):
            self.mark(t.cfg / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(folder)) / "memory/MEMORY.md")
        self.compare(t.repo, t.wt, t.out)
        # A linked rule is reported by its link, and Claude Code shows the text of the file it points to.
        self.assertEqual(reported(t, t.sub)["instructions"], loaded(t, t.sub)["instructions"])
        t.write(t.cfg / ".claude.json", {"projects": {str(t.repo): {"hasClaudeMdExternalIncludesApproved": True}}})
        ours, real = reported(t, t.sub)["instructions"], loaded(t, t.sub)["instructions"]
        self.assertEqual({p.replace("w/repo/a/b/.claude/rules/link.md", "linked.md") for p in ours}, real)


if __name__ == "__main__":
    unittest.main()
