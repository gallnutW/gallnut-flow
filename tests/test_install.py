"""Exercise installed CLI in clean, unrelated Git checkouts."""
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import time
import unittest
from urllib.request import urlopen


class Installation(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="gnf test ")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.env = dict(os.environ)
        self.env.pop("CLAUDE_PROJECT_DIR", None)
        for key in ("WF_DISPATCH_CHILD", "GIT_DIR", "GIT_WORK_TREE"):
            self.env.pop(key, None)
        self.repo(self.root)

    def repo(self, root):
        subprocess.run(["git", "init", "-qb", "main", str(root)], check=True)
        subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@example.org",
                        "commit", "-qm", "initial", "--allow-empty"], cwd=root, check=True)

    def gnf(self, *args, cwd=None, ok=True):
        result = subprocess.run(["gnf", *args], cwd=cwd or self.root, env=self.env,
                                capture_output=True, text=True)
        self.assertEqual(result.returncode == 0, ok, result.stdout + result.stderr)
        return result.stdout

    def test_merge(self):
        settings = self.root / ".claude/settings.json"
        settings.parent.mkdir()
        hook = {"hooks": [{"type": "command", "command": "echo existing"}]}
        settings.write_text(json.dumps({"hooks": {"Stop": [hook]}, "custom": True}))
        rules = self.root / "CLAUDE.md"
        rules.write_bytes(b"project\r\n")
        self.gnf("init", "--dry-run")
        self.assertFalse((self.root / ".ai").exists())
        self.assertEqual(rules.read_bytes(), b"project\r\n")
        self.gnf("init")
        state = json.loads(settings.read_text())
        self.assertTrue(state["custom"])
        self.assertEqual(state["hooks"]["Stop"][0], hook)
        self.assertTrue(rules.read_bytes().startswith(b"project\r\n"))
        self.assertIn("无变更", self.gnf("init"))
        self.gnf("doctor")
        self.assertEqual(len(json.loads(settings.read_text())["hooks"]["Stop"]), 2)

    def test_conflict(self):
        dev = self.root / ".claude/commands/dev.md"
        dev.parent.mkdir(parents=True)
        dev.write_text("custom")
        self.gnf("init", ok=False)
        self.assertEqual(dev.read_text(), "custom")
        self.assertFalse((self.root / "CLAUDE.md").exists())

    def test_isolation(self):
        other = self.root / "second"
        self.repo(other)
        for root, slug in [(self.root, "first"), (other, "second")]:
            self.gnf("init", cwd=root)
            self.gnf("task", "new", "--slug", slug, "--title", slug, cwd=root)
        self.assertIn("-first", self.gnf("task", "current", cwd=self.root / ".ai"))
        self.assertIn("-second", self.gnf("task", "current", cwd=other))
        linked = self.root / ".worktrees/test"
        subprocess.run(["git", "worktree", "add", "--detach", str(linked)],
                       cwd=self.root, capture_output=True, check=True)
        self.assertIn("-first", self.gnf("task", "current", cwd=linked))

    def test_illustrate(self):
        self.gnf("init")
        (self.root / ".claude/workflow/config.local.json").write_text(
            '{"roles":{"scout":{"model":"example-model"}}}')
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        proc = subprocess.Popen(["gnf", "illustrate", "--host", "127.0.0.1", "-p", str(port)],
                                env=self.env, cwd=self.root / ".ai")
        url = f"http://127.0.0.1:{port}"
        try:
            for _ in range(60):
                try:
                    with urlopen(url, timeout=2) as response:
                        self.assertIn(b"gnf illustrate", response.read())
                    break
                except OSError:
                    time.sleep(.05)
            else:
                self.fail("illustrate failed to start")
            with urlopen(url + "/api/info", timeout=8) as response:
                workflow = json.load(response)["workflow"]
            self.assertEqual(workflow["roles"]["scout"]["model"], "example-model")
        finally:
            proc.terminate()
            proc.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
