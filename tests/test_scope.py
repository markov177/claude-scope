"""Run with: python3 -m unittest discover tests   (from the project folder)
Nothing here starts Claude Code; test_live.py does."""
import fcntl
import json
import os
import pty
import select
import struct
import sys
import termios
import time
import unittest

from fixture import LOCAL, SHARED, SUGGESTED, TOOL, Tree, deny, servers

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
        self.assertEqual(one["others"], [{"value": "off", "file": str(t.cfg / "settings.json")}])
        self.assertEqual(t.json("why", "model")[0]["value"], "haiku")
        [flag] = t.json("why", "disableClaudeAiConnectors")
        self.assertEqual((flag["value"], flag["file"]), ("true", str(t.cfg / "settings.json")))
        self.assertEqual(t.json("why", "plug")[0]["name"], "plug@mk")
        self.assertIn("nothing: no settings key", self.refused("why", "nothing"))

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
        for args in (["list", "-a"], ["sources", "-a"], ["list", "-l"], ["why", "-s"], ["why", "-m"], *(["why", n] for n in names)):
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

    def test_list_json(self):
        t = self.t
        t.skill(t.cfg, "one", "skills")
        t.write(t.cfg / "skills/two/SKILL.md", "---\nname: two\ndescription: >-\n  Folded\n  text\ndisable-model-invocation: true\n---\n")
        t.write(t.cfg / "skills/three/SKILL.md", '---\ndescription: "Say \\"hi\\""\n---\n')
        t.plugin("plug")
        t.write(t.cfg / "output-styles/mine.md", "---\nname: My style\n---\nx")
        data = t.json("list")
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

    def test_copies_another_projects_state(self):
        t = self.t
        other = t.home / "other"
        other.mkdir()
        t.git("init", "-q", at=other)
        self.apply({"skillOverrides": {"one": "on", "two": "name-only"}, "enabledPlugins": {"plug@mk": True}, "model": "haiku"}, "--yes")
        self.ok("apply", "--yes", "-", other, stdin=self.ok("list", "--json"))
        self.assertEqual(t.local(other), t.local())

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


class Screens(ScopeTest):
    def screen(self, *args, keys="", at=None, **env):
        """Run a command in a real terminal and press the keys. Returns (exit status, screen output)."""
        pid, fd = pty.fork()
        if pid == 0:
            os.chdir(at or self.t.repo)
            os.execve(sys.executable, [sys.executable, str(TOOL), *map(str, args)], {**self.t.env, "TERM": "xterm-256color", **env})
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", 50, 160, 0, 0))
        out, end, keys = b"", time.time() + 15, list(keys)
        while time.time() < end:
            if select.select([fd], [], [], 0.1)[0]:
                try:
                    chunk = os.read(fd, 65536)
                except OSError:
                    break
                if not chunk:
                    break
                out += chunk
            elif keys and b"q quit" in out:  # one at a time, once the screen is still
                os.write(fd, keys.pop(0).encode())
        os.close(fd)
        return os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), out.decode(errors="replace")

    def user(self):
        return json.loads((self.t.cfg / "settings.json").read_text())

    def setUp(self):
        super().setUp()
        t = self.t
        for name in ("one", "two"):
            t.skill(t.cfg, name, "skills")
        t.write(t.cfg / ".claude.json", servers("two", "srv"))
        t.write(t.cfg / "settings.json", {"skillOverrides": {"two": "off"}, "verbose": False, "env": {"A": "b"}})

    def test_conf_keeps_other_keys_and_writes_changed_rows(self):
        self.t.write(self.t.repo / LOCAL, {"model": "haiku", "skillOverrides": {"gone": "off"}})
        self.assertEqual(self.screen("conf", keys="j \r")[0], 0)  # the second row, two: on
        self.assertEqual(self.t.local(), {"model": "haiku", "skillOverrides": {"gone": "off", "two": "on"}})
        self.assertEqual(self.screen("conf", keys="jg\r")[0], 0)
        self.assertEqual(self.t.local(), {"model": "haiku", "skillOverrides": {"gone": "off"}})

    def test_conf_keeps_what_a_session_wrote_meanwhile(self):
        pid, fd = pty.fork()
        if pid == 0:
            os.chdir(self.t.repo)
            os.execve(sys.executable, [sys.executable, str(TOOL), "conf"], {**self.t.env, "TERM": "xterm-256color"})
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", 50, 160, 0, 0))
        out = b""
        while b"q quit" not in out:
            out += os.read(fd, 65536)
        self.t.write(self.t.repo / LOCAL, {"skillOverrides": {"gone": "off"}, "model": "haiku"})
        os.write(fd, b" ")
        while b"(1)" not in out:
            out += os.read(fd, 65536)
        os.write(fd, b"\r")
        try:
            while os.read(fd, 65536):
                pass
        except OSError:
            pass
        os.close(fd)
        os.waitpid(pid, 0)
        self.assertEqual(self.t.local(), {"skillOverrides": {"gone": "off", "one": "off"}, "model": "haiku"})

    def test_conf_quit_changes_nothing(self):
        self.assertEqual((self.screen("conf", keys=" q")[0], self.t.local()), (1, None))

    def test_conf_in_subfolder_and_worktree_writes_to_the_root(self):
        for folder in (self.t.sub, self.t.wt):
            with self.subTest(folder=folder):
                status, out = self.screen("conf", keys="m\r", at=folder)
                self.assertEqual((status, self.t.local()), (0, {"skillOverrides": {"one": "user-invocable-only"}}))
                self.assertIn("applies to the whole repository", out)
                self.assertFalse((folder / ".claude").exists())
                (self.t.repo / LOCAL).unlink()

    def test_conf_of_another_file_shows_that_file(self):
        self.t.write(self.t.repo / LOCAL, {"skillOverrides": {"two": "name-only"}})
        status, out = self.screen("conf", "user", keys="j \r")
        self.assertEqual(status, 0)
        self.assertIn("but local says name only", out)
        self.assertEqual(self.user(), {"verbose": False, "env": {"A": "b"}})  # on is the default, so no entry
        self.assertEqual(self.t.local(), {"skillOverrides": {"two": "name-only"}})
        self.screen("conf", "shared", keys="n\r")
        self.assertEqual(json.loads((self.t.repo / SHARED).read_text()), {"skillOverrides": {"one": "name-only"}})

    def test_conf_cannot_undo_a_denial_elsewhere(self):
        self.t.write(self.t.cfg / "settings.json", deny("srv"))
        status, out = self.screen("conf", keys="jjj q")  # one, two, built-in skills, srv
        self.assertIn("Stays off: settings.json (user)", out)

    def test_edit_changes_the_chosen_file(self):
        t = self.t
        status, out = self.screen("edit", "-k", "two", keys=" \r")  # starts on the file that decides: user, off -> not set
        self.assertEqual((status, self.user(), t.local()), (0, {"verbose": False, "env": {"A": "b"}}, None))
        self.assertIn("< decides", out)
        self.screen("edit", "-m", "two", keys=" \r")  # no file decides: starts on local
        self.assertEqual(t.local(), deny("two"))
        self.screen("edit", "verbose", keys="kk \r")
        self.assertEqual(t.local(), {**deny("two"), "verbose": True})
        self.assertEqual(self.user()["verbose"], False)

    def test_edit_asks_which(self):
        status, out = self.screen("edit", "two")
        self.assertEqual(status, 2)
        self.assertRegex(out, r"(?s)add a flag.*-k  two.*-m  two")

    def test_open_in_editor(self):
        t = self.t
        editor = t.home / "editor"
        t.write(editor, '#!/bin/sh\necho "$1" >> "$HOME/opened"\n')
        editor.chmod(0o755)
        t.write(t.repo / "CLAUDE.md", "x")
        t.write(t.repo / ".mcp.json", servers("p"))
        self.assertEqual(self.screen("edit", "-i", "CLAUDE.md", EDITOR=str(editor))[0], 0)
        self.assertEqual(self.screen("conf", ".mcp.json", EDITOR=str(editor))[0], 0)
        self.assertEqual(self.screen("edit", "env", keys="eq", EDITOR=str(editor))[0], 1)
        self.assertEqual((t.home / "opened").read_text().split(), [str(t.repo / "CLAUDE.md"), str(t.repo / ".mcp.json"), str(t.cfg / "settings.json")])
        self.assertIn("running sessions rewrite", self.screen("conf", t.cfg / ".claude.json")[1])

    def suggest(self, settings, reasons=None, base=None):
        self.t.write((base or self.t.repo) / SUGGESTED, {"settings": settings, "reasons": reasons or {}})

    def test_check_accepts_suggestions_once(self):
        self.suggest({"skillOverrides": {"one": "off", "two": "on"}}, {"one": "not needed here"})
        status, out = self.screen("check", keys="\r")
        self.assertEqual((status, self.t.local()), (0, {"skillOverrides": {"one": "off", "two": "on"}}))
        self.assertIn("not needed here", out)
        status, out = self.screen("check")
        self.assertEqual(status, 0)
        self.assertIn("reviewed on", out)
        self.assertEqual(self.screen("check", "--again", keys="q")[0], 1)

    def test_check_lets_me_change_them(self):
        self.suggest({"skillOverrides": {"one": "off", "two": "on"}})
        self.assertEqual(self.screen("check", keys="ujn\r")[0], 0)  # one: as it was; two: name only
        self.assertEqual(self.t.local(), {"skillOverrides": {"two": "name-only"}})

    def test_check_quit_writes_nothing_and_asks_again(self):
        self.suggest({"skillOverrides": {"one": "off"}})
        for _ in range(2):
            self.assertEqual((self.screen("check", keys="q")[0], self.t.local()), (1, None))

    def test_check_shows_what_it_cannot_use(self):
        self.suggest({"skillOverrides": {"one": "off", "nope": "on"}})
        status, out = self.screen("check", keys="\r")
        self.assertIn("nope: no such skill", out)
        self.assertEqual((status, self.t.local()), (0, {"skillOverrides": {"one": "off"}}))

    def test_check_without_a_terminal(self):
        self.assertIn("No suggestions", self.ok("check"))
        self.suggest({"skillOverrides": {"one": "off"}}, {"one": "why not"})
        self.assertIn("why not", self.ok("check"))
        self.suggest({"skillOverrides": {"nope": "off"}})
        self.assertEqual(self.t.run("check").returncode, 2)
        self.assertIsNone(self.t.local())
        self.suggest({}, base=self.t.sub)
        self.assertIn("git init", self.refused("check", self.t.sub))

    def test_needs_a_terminal(self):
        self.assertIn("needs a terminal", self.refused("conf"))
        self.assertIn("needs a terminal", self.refused("edit", "two"))


class CommandLine(ScopeTest):
    def complete(self, *words):
        return self.ok("__complete", *words).split()

    def test_help(self):
        top = self.ok()
        self.assertEqual(top, self.ok("help"))
        self.assertEqual(top, self.ok("-h"))
        self.assertNotIn("[-h]", top)
        about = self.ok("help", "why")
        self.assertIn("usage: claude-scope why [-s] [-m] [-i] [-k] [-p] [--json] [NAME] [DIR]", about)
        for args in (["why", "-h"], ["--help", "why"], ["why", "x", "--help"], ["help", "why", "-h"]):
            self.assertEqual(self.ok(*args), about)

    def test_complete(self):
        t = self.t
        t.skill(t.cfg, "one", "skills")
        t.plugin("plug")
        t.write(t.cfg / ".claude.json", servers("srv"))
        t.write(t.cfg / "settings.json", {"theme": "dark"})
        t.write(t.repo / "CLAUDE.md", "x")
        self.assertEqual(self.complete(""), ["list", "sources", "why", "check", "edit", "conf", "apply", "help"])
        self.assertEqual(self.complete("help", "wh"), ["why"])
        for command in ("why", "edit"):
            self.assertEqual(self.complete(command, "-m", ""), ["srv"])
            self.assertEqual(self.complete(command, "-kp", ""), ["one", "plug@mk"])
            self.assertEqual(self.complete(command, "--settings", ""), ["model", "outputStyle", "theme"])
            self.assertEqual(self.complete(command, "-i", ""), ["~/w/repo/CLAUDE.md"])
            self.assertEqual(self.complete(command, "o"), ["one", "outputStyle"])
        self.assertEqual(self.complete("conf", ""), ["local", "shared", "user"])
        self.assertEqual(self.complete("apply", "-"), ["--yes"])
        self.assertEqual(self.complete("why", "one", ""), [])
        self.assertEqual(self.complete("nope", ""), [])


class Output(ScopeTest):
    def test_color_only_where_wanted(self):
        self.t.skill(self.t.cfg, "one", "skills")
        for args in (["list"], ["sources"], ["why", "one"]):
            self.assertNotIn("\033", self.ok(*args))
            self.t.env["FORCE_COLOR"] = "1"
            self.assertIn("\033[", self.ok(*args))
            self.t.env["NO_COLOR"] = "1"
            self.assertNotIn("\033", self.ok(*args))
            del self.t.env["FORCE_COLOR"], self.t.env["NO_COLOR"]

    def test_rules_are_one_line(self):
        for name in ("a", "b"):
            self.t.write(self.t.cfg / f"rules/{name}.md", "x")
        self.assertIn("~/cfg/rules/*.md  2 files", self.ok("sources"))
        self.assertNotIn("a.md", self.ok("sources"))
        self.assertIn("a.md, b.md", self.ok("sources", "-i"))

    def test_flags_choose_kinds(self):
        self.t.write(self.t.cfg / "settings.json", {"model": "opus"})
        self.t.write(self.t.cfg / "CLAUDE.md", "x")
        self.assertNotIn("CLAUDE.md", self.ok("sources", "-s"))
        self.assertIn("CLAUDE.md", self.ok("sources", "-si"))
        self.assertIn("no MCP server of that name", self.refused("why", "-m", "model"))


if __name__ == "__main__":
    unittest.main()
