"""Run with: python3 -m unittest discover tests   (from the project folder)
Nothing here starts Claude Code; test_live.py does."""
import json
import os
import pty
import select
import subprocess
import sys
import time
import unittest

from fixture import LOCAL, SHARED, TOOL, Tree, deny, servers

SECRET = "s3cr3t-value"


class ScopeTest(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        self.t = Tree(self)

    def ok(self, *args, **kw):
        r = self.t.run(*args, **kw)
        self.assertEqual((r.returncode, r.stderr), (0, ""), r.stdout)
        return r.stdout

    def refused(self, *args, **kw):
        r = self.t.run(*args, **kw)
        self.assertEqual((r.returncode, r.stdout), (2, ""))
        return r.stderr


class Reports(ScopeTest):
    def test_known_bugs_of_the_first_version(self):
        t = self.t
        for name in ("one", "two"):
            t.skill(t.cfg, name, "skills")
        t.write(t.repo / SHARED, {"skillOverrides": {"one": "off"}})
        self.assertEqual(t.values(t.sub)["one"], "on")  # the root's shared file doesn't count in a subfolder
        t.write(t.repo / LOCAL, {"skillOverrides": {"two": "off"}})
        self.assertEqual(t.values(t.wt)["two"], "off")  # the main checkout's local file counts in a worktree

    def test_order_of_settings_files(self):
        t = self.t
        t.write(t.sub / LOCAL, {})
        files = [(f["scope"], f["path"], f["exists"]) for f in t.json("sources", t.sub) if f["group"] == "settings"]
        self.assertEqual(files, [("local", str(t.repo / LOCAL), False), ("local", str(t.sub / LOCAL), True),
                                 ("shared", str(t.sub / SHARED), False), ("user", str(t.cfg / "settings.json"), False)])

    def test_why(self):
        t = self.t
        t.skill(t.cfg, "one", "skills")
        t.plugin("plug")
        t.write(t.cfg / "settings.json", {"skillOverrides": {"one": "off"}, "model": "opus", "disableClaudeAiConnectors": True})
        t.write(t.repo / LOCAL, {"skillOverrides": {"one": "name-only"}, "model": "haiku", "disableClaudeAiConnectors": False})
        [one] = t.json("why", "one")
        self.assertEqual((one["value"], one["file"]), ("name-only", str(t.repo / LOCAL)))
        self.assertEqual(one["others"], [{"value": "off", "file": str(t.cfg / "settings.json")}, {"value": "on", "file": None}])
        self.assertEqual(t.json("why", "model")[0]["value"], '"haiku"')
        [flag] = t.json("why", "disableClaudeAiConnectors")
        self.assertEqual((flag["value"], flag["file"]), ("true", str(t.cfg / "settings.json")))
        self.assertEqual(t.json("why", "plug")[0]["name"], "plug@mk")
        self.assertIn("no skill", self.refused("why", "nothing"))

    def test_synced_skill_needs_both_keys(self):
        t = self.t
        t.skill(t.cfg, "doc", "skills/synced/account")
        t.write(t.cfg / "settings.json", {"skillOverrides": {"doc": "off", "anthropic-skills:doc": "off"}})
        t.write(t.repo / LOCAL, {"skillOverrides": {"doc": "on"}})
        self.assertEqual(t.values(t.repo)["doc"], "off")
        t.write(t.repo / "r.json", {"skillOverrides": {"doc": "on"}})
        self.ok("apply", "--yes", "r.json")
        self.assertEqual(t.local(), {"skillOverrides": {"doc": "on", "anthropic-skills:doc": "on"}})
        self.assertEqual(t.values(t.repo)["doc"], "on")

    def test_secrets_are_not_printed(self):
        t = self.t
        t.plugin("plug")
        t.write(t.cfg / "plugins/cache/mk/plug/1.0.0/.mcp.json", {"ps": {"url": "http://x", "headers": {"Authorization": SECRET}}})
        t.write(t.cfg / ".claude.json", {"oauth": SECRET, "mcpServers": {"s": {"command": "x", "args": [SECRET], "env": {"K": SECRET}}}})
        t.write(t.repo / ".mcp.json", {"mcpServers": {"p": {"type": "http", "url": "http://x/" + SECRET}}})
        t.write(t.cfg / "settings.json", {
            "enabledPlugins": {"plug@mk": True}, "env": {"TOKEN": SECRET}, "apiKeyHelper": SECRET,
            "permissions": {"allow": [f"Bash(curl {SECRET})"]}, "pluginConfigs": {"plug@mk": {"options": {"k": SECRET}}},
            "hooks": {"Stop": [{"hooks": [{"type": "command", "command": SECRET}]}]}})
        names = ["s", "p", "plug", "env", "apiKeyHelper", "permissions", "pluginConfigs", "hooks"]
        for args in (["list"], ["sources"], ["catalog"], *(["why", n] for n in names)):
            for flag in ([], ["--json"]):
                with self.subTest(args=args + flag):
                    self.assertNotIn(SECRET, self.ok(args[0], *flag, *args[1:]))

    def test_broken_files(self):
        t = self.t
        t.write(t.repo / LOCAL, "{,}")
        t.write(t.cfg / ".claude.json", "[1]")
        self.assertIn("BROKEN", self.ok("sources"))
        t.skill(t.cfg, "one", "skills")
        t.write(t.repo / "r.json", {"skillOverrides": {"one": "off"}})
        self.assertIn("not valid JSON", self.refused("apply", "--yes", "r.json"))
        self.assertEqual((t.repo / LOCAL).read_text(), "{,}")

    def test_missing_folder(self):
        self.assertIn("no such folder", self.refused("list", "nowhere"))

    def test_catalog(self):
        t = self.t
        t.skill(t.cfg, "one", "skills")
        t.write(t.cfg / "skills/two/SKILL.md", "---\nname: two\ndescription: >-\n  Folded\n  text\ndisable-model-invocation: true\n---\n")
        t.write(t.cfg / "skills/three/SKILL.md", '---\ndescription: "Say \\"hi\\""\n---\n')
        t.plugin("plug")
        t.write(t.cfg / "output-styles/mine.md", "---\nname: My style\n---\nx")
        data = t.json("catalog")
        about = {i["name"]: i["description"] for i in data["items"]}
        self.assertEqual((about["one"], about["plug@mk"]), ("About one", "About plug"))
        self.assertEqual(about["two"], "Folded text (Claude never starts it by itself.)")
        self.assertEqual(about["three"], 'Say "hi"')
        self.assertIn("My style", data["outputStyles"])


class Apply(ScopeTest):
    def setUp(self):
        super().setUp()
        t = self.t
        for name in ("one", "two"):
            t.skill(t.cfg, name, "skills")
        t.plugin("plug")
        t.write(t.cfg / ".claude.json", servers("s1", "s2"))
        t.write(t.cfg / "settings.json", {"skillOverrides": {"one": "off"}, "model": "opus", **deny("s2")})

    def apply(self, data, *args, run=None):
        self.t.write(self.t.home / "r.json", data)
        return (run or self.ok)("apply", *args, self.t.home / "r.json")

    def test_writes_only_what_differs(self):
        self.t.write(self.t.repo / LOCAL, {"permissions": {"allow": ["Read"]}, "skillOverrides": {"gone": "off"}})
        self.apply({"skillOverrides": {"one": "on", "two": "on"}, "enabledPlugins": {"plug@mk": True},
                    "deniedMcpServers": [{"serverName": "s1"}], "disableBundledSkills": True, "model": "opus",
                    "outputStyle": "concise"}, "--yes")
        self.assertEqual(self.t.local(), {
            "permissions": {"allow": ["Read"]}, "skillOverrides": {"gone": "off", "one": "on"}, "enabledPlugins": {"plug@mk": True},
            "deniedMcpServers": [{"serverName": "s1"}], "disableBundledSkills": True, "outputStyle": "Concise"})
        self.assertIn("Nothing to change", self.apply({"skillOverrides": {"one": "on"}}, "--yes"))

    def test_back_to_the_global_value_removes_the_entry(self):
        self.t.write(self.t.repo / LOCAL, {"skillOverrides": {"one": "on"}, "model": "haiku"})
        self.apply({"skillOverrides": {"one": "off"}, "model": "opus"}, "--yes")
        self.assertEqual(self.t.local(), {})

    def test_refusals_change_nothing(self):
        text = self.apply({"permissions": {}, "skillOverrides": {"nope": "on", "one": "maybe"}, "enabledPlugins": {"x@y": True, "plug@mk": 1},
                           "deniedMcpServers": [{"serverName": "zz"}, {"serverUrl": "x"}], "outputStyle": "Loud"}, "--yes", run=self.refused)
        for part in ("permissions: not a key", "nope: no such skill", "one: must be one of", "x@y: no such plugin", "plug@mk: must be",
                     "zz: no such MCP server", "must be a list of", "no style 'Loud'"):
            self.assertIn(part, text)
        self.assertIsNone(self.t.local())

    def test_unknown_model_is_a_warning(self):
        self.assertIn("Warning: model", self.apply({"model": "gpt"}, "--yes"))
        self.assertEqual(self.t.local(), {"model": "gpt"})

    def test_asks_first(self):
        r = self.t.run("apply", "-", stdin='{"skillOverrides": {"one": "on"}}')
        self.assertEqual(r.returncode, 1)
        self.assertIn('+    "one": "on"', r.stdout)
        self.assertIsNone(self.t.local())

    def test_needs_a_repository_root(self):
        t = self.t
        t.write(t.home / "r.json", {"skillOverrides": {"one": "on"}})
        for folder in (t.sub, t.wt, t.out):
            with self.subTest(folder=folder):
                self.assertIn("is not the root of a git repository", self.refused("apply", "--yes", t.home / "r.json", folder))
                self.assertFalse((folder / LOCAL).exists())
        self.assertIsNone(t.local())


class Checklist(ScopeTest):
    def edit(self, keys, at=None):
        """Run the checklist in a real terminal and press the keys. Returns (exit status, screen output)."""
        pid, fd = pty.fork()
        if pid == 0:
            os.chdir(at or self.t.repo)
            os.execve(sys.executable, [sys.executable, str(TOOL), "edit"], {**self.t.env, "TERM": "xterm", "LINES": "40", "COLUMNS": "140"})
        out, sent, end = b"", False, time.time() + 15
        while time.time() < end:
            if select.select([fd], [], [], 0.1)[0]:
                try:
                    chunk = os.read(fd, 65536)
                except OSError:
                    break
                if not chunk:
                    break
                out += chunk
            if not sent and b"q quit" in out:
                os.write(fd, keys.encode())
                sent = True
        os.close(fd)
        return os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), out.decode(errors="replace")

    def setUp(self):
        super().setUp()
        for name in ("one", "two"):
            self.t.skill(self.t.cfg, name, "skills")
        self.t.write(self.t.cfg / "settings.json", {"skillOverrides": {"two": "off"}})

    def test_save_keeps_other_keys_and_writes_changed_rows(self):
        self.t.write(self.t.repo / LOCAL, {"model": "haiku", "skillOverrides": {"gone": "off"}})
        status, _ = self.edit("j \r")  # the second row, two: on
        self.assertEqual((status, self.t.local()), (0, {"model": "haiku", "skillOverrides": {"gone": "off", "two": "on"}}))
        status, _ = self.edit("jg\r")
        self.assertEqual((status, self.t.local()), (0, {"model": "haiku", "skillOverrides": {"gone": "off"}}))

    def test_quit_changes_nothing(self):
        status, _ = self.edit(" q")
        self.assertEqual((status, self.t.local()), (1, None))

    def test_subfolder_and_worktree_write_to_the_root(self):
        for folder in (self.t.sub, self.t.wt):
            with self.subTest(folder=folder):
                status, out = self.edit("m\r", at=folder)
                self.assertEqual((status, self.t.local()), (0, {"skillOverrides": {"one": "user-invocable-only"}}))
                self.assertIn("applies to the whole repository", out)
                self.assertFalse((folder / ".claude").exists())
                (self.t.repo / LOCAL).unlink()

    def test_needs_a_terminal(self):
        self.assertIn("needs a terminal", self.refused("edit"))


class CommandLine(ScopeTest):
    def complete(self, *words):
        return self.ok("__complete", *words).split()

    def test_help(self):
        top = self.ok()
        self.assertEqual(top, self.ok("help"))
        self.assertEqual(top, self.ok("-h"))
        self.assertNotIn("[-h]", top)
        about = self.ok("help", "why")
        self.assertIn("usage: claude-scope why [--json] NAME [DIR]", about)
        for args in (["why", "-h"], ["--help", "why"], ["why", "x", "--help"], ["help", "why", "-h"]):
            self.assertEqual(self.ok(*args), about)

    def test_complete(self):
        t = self.t
        t.skill(t.cfg, "one", "skills")
        t.write(t.cfg / "settings.json", {"model": "opus"})
        self.assertEqual(self.complete(""), ["edit", "list", "sources", "why", "catalog", "apply", "help"])
        self.assertEqual(self.complete("help", "wh"), ["why"])
        self.assertEqual(self.complete("why", ""), ["one", "model"])
        self.assertEqual(self.complete("why", "--json", "o"), ["one"])
        self.assertEqual(self.complete("apply", "-"), ["--yes"])
        self.assertEqual(self.complete("why", "one", ""), [])
        self.assertEqual(self.complete("nope", ""), [])


if __name__ == "__main__":
    unittest.main()
