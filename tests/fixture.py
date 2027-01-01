"""A throwaway home folder with a repository, worktrees and a folder outside them, for both test files."""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

TOOL = Path(__file__).resolve().parent.parent / "claude_scope.py"
LOCAL, SHARED = ".claude/settings.local.json", ".claude/settings.json"
SUGGESTED = ".claude/settings.suggested.json"


def servers(*names):
    return {"mcpServers": {n: {"command": "true"} for n in names}}


def deny(*names):
    return {"deniedMcpServers": [{"serverName": n} for n in names]}


class Tree:
    """home/w/repo (with a/b), home/w/wt (its worktree), home/w/out/x (no repository); settings in home/cfg."""

    def __init__(self, test):
        tmp = tempfile.TemporaryDirectory(prefix="claude-scope-test.")
        test.addCleanup(tmp.cleanup)
        self.top = Path(tmp.name).resolve()
        self.home = self.top / "home"
        self.cfg = self.home / "cfg"
        self.repo, self.wt, self.out = self.home / "w/repo", self.home / "w/wt", self.home / "w/out/x"
        self.sub, self.wtsub = self.repo / "a/b", self.wt / "a/b"
        for d in (self.cfg, self.sub, self.out):
            d.mkdir(parents=True)
        self.env = {
            "PATH": os.environ["PATH"], "HOME": str(self.home), "CLAUDE_CONFIG_DIR": str(self.cfg),
            "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null",
            "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
            "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com",
        }
        self.git("init", "-q", "-b", "main")
        self.git("commit", "-q", "--allow-empty", "-m", "x")
        self.worktree(self.wt)

    def git(self, *args, at=None):
        subprocess.run(["git", "-C", str(at or self.repo), *args], env=self.env, check=True, capture_output=True)

    def worktree(self, path, repo=None):
        self.git("worktree", "add", "-q", "--detach", str(path), at=repo)
        (path / "a/b").mkdir(parents=True, exist_ok=True)

    def write(self, path, data):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data if isinstance(data, str) else json.dumps(data))

    def skill(self, base, name, kind=".claude/skills"):
        self.write(Path(base) / kind / name / "SKILL.md", f"---\nname: {name}\ndescription: About {name}\n---\nx\n")

    def plugin(self, name, **parts):
        """Register an installed plugin directly in Claude Code's files."""
        folder = self.cfg / "plugins/cache/mk" / name / "1.0.0"
        self.write(folder / ".claude-plugin/plugin.json", {"name": name, "description": f"About {name}"})
        self.skill(folder, name + "-skill", "skills")
        record = self.cfg / "plugins/installed_plugins.json"
        data = json.loads(record.read_text()) if record.exists() else {"version": 2, "plugins": {}}
        data["plugins"][f"{name}@mk"] = [{"scope": "user", "installPath": str(folder), "version": "1.0.0"}]
        self.write(record, data)
        return folder

    def run(self, *args, at=None, stdin=None):
        kw = {"input": stdin} if stdin is not None else {"stdin": subprocess.DEVNULL}
        return subprocess.run([sys.executable, str(TOOL), *map(str, args)], cwd=at or self.repo, env=self.env,
                              capture_output=True, text=True, **kw)

    def json(self, command, *args):
        r = self.run(command, "--json", *args)
        if r.returncode:
            raise AssertionError(r.stderr)
        return json.loads(r.stdout)

    def values(self, folder):
        return {i["name"]: i["value"] for i in self.json("list", folder)["items"]}

    def local(self, base=None):
        path = (base or self.repo) / LOCAL
        return json.loads(path.read_text()) if path.exists() else None
