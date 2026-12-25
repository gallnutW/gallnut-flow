import contextlib
import io
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gnf.cli import run
from gnf.completion import candidates
from gnf.flows.tasks import save_task, task_action
from tests.samples import ProjectTestCase, seed_project


class TestCompletion(ProjectTestCase):
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        env = patch.dict(os.environ, CLAUDE_PROJECT_DIR=str(self.root))
        env.start()
        self.addCleanup(env.stop)

    def output(self, *args):
        with contextlib.redirect_stdout(io.StringIO()) as stdout:
            self.assertEqual(run(list(args)), 0)
        return stdout.getvalue()

    def test_commands_and_options_without_project(self):
        self.assertIn("completion", candidates([]))
        self.assertIn("validate", candidates(["flow"]))
        self.assertEqual(set(candidates(["completion"])[:3]), {"bash", "fish", "zsh"})
        self.assertIn("--no-console", candidates(["init"]))
        self.assertNotIn("-p", candidates(["init", "--port", "1234"]))
        self.assertEqual(candidates(["flow", "roles", "--scope"]), ["project", "global"])
        self.assertEqual(candidates(["flow", "save", "roles"]), ["/"])
        self.assertEqual(candidates(["start", "--requirement-file"]), ["/"])
        self.assertNotIn("--requirement-file", candidates(["start", "--requirement", "text"]))
        self.assertEqual(candidates(["complete", "missing", "--comment"]), [])
        self.assertEqual(self.output("--complete", "fish", "approve", "missing", "--event"), "")
        self.assertEqual(list(self.root.iterdir()), [])

    def test_dynamic_values_are_read_only(self):
        seed_project(self.root)
        for name, flow in (("测试 任务", "standard"), ("确认", "minimal")):
            save_task(self.root, {"name": name, "workflow": flow, "requirement": "test"})
            task_action(self.root, name, {"action": "start"})

        def snapshot():
            return {p: p.stat().st_mtime_ns for p in self.root.rglob("*")}

        before = snapshot()
        self.assertIn("standard", candidates(["start", "--name", "new"]))
        self.assertEqual(candidates(["start"]), candidates(["flow", "record"]))
        self.assertIn("测试 任务", candidates(["flow", "start"]))
        self.assertIn("测试 任务", candidates(["resume"]))
        self.assertEqual(self.output("--complete", "bash", "complete", r"测试\ 任务", "--event"), "analyze\n")
        self.assertEqual(candidates(["progress", "测试 任务", "--event", "analyze", "--round"]), ["1"])
        self.assertEqual(candidates(["approve", "测试 任务", "--event"]), [])
        self.assertEqual(candidates(["reject", "确认", "--event"]), ["confirm"])
        self.assertEqual(snapshot(), before)

    def test_shell_syntax(self):
        for shell in ("bash", "fish", "zsh"):
            script = self.output("completion", shell)
            self.assertIn("gnf --complete", script)
            if shutil.which(shell):
                subprocess.run([shell, "-n"], input=script, text=True, check=True)

    @unittest.skipUnless(shutil.which("bash"), "requires bash")
    def test_bash_prefix(self):
        script = self.output("completion", "bash") + r"""
gnf() { python3 -m gnf "$@"; }
COMP_WORDS=(gnf flow fl)
COMP_CWORD=2
_gnf
printf '%s\n' "${COMPREPLY[@]}"
"""
        result = subprocess.check_output(["bash"], input=script, text=True, cwd=Path(__file__).resolve().parents[1])
        self.assertEqual(result, "flows\n")
