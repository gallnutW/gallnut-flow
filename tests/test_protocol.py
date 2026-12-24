"""Behaviour of the project skill, task journal and caller-driven CLI."""

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.samples import ProjectTestCase, seed_project
from gnf.cli import init_project, run
from gnf.flows.entrypoint import ROOT_GUIDE, _OLD_ROOT_GUIDE, install_root_guide, skill_path
from gnf.flows.skills import save_skill
from gnf.flows.store import Conflict, load_resource, save_resource
from gnf.flows.tasks import Journal, save_task


class TestProtocol(ProjectTestCase):
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        init_project(self.root)
        seed_project(self.root)

    def call(self, *args, cwd=None, ok=True, stdin=""):
        env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1]), PATH="")
        env.pop("CLAUDE_PROJECT_DIR", None)
        proc = subprocess.run(
            [sys.executable, "-m", "gnf", *args],
            input=stdin,
            capture_output=True,
            text=True,
            cwd=cwd or self.root,
            env=env,
            timeout=5,
            check=False,
        )
        if not ok:
            self.assertNotEqual(proc.returncode, 0, proc.stdout)
            return proc.stderr
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout)

    def test_bootstrap_console_and_existing_project(self):
        with (
            patch("gnf.cli.project_root", return_value=self.root),
            patch("gnf.console.serve", return_value=0) as serve,
        ):
            run(["init", "--no-console"])
            serve.assert_not_called()
            with patch("sys.stdin.isatty", return_value=True), patch("sys.stdout.isatty", return_value=True):
                run(["init", "--port", "0"])
            serve.assert_called_once_with(self.root, 0, open_browser=True)
        self.assertEqual((self.root / ".gitignore").read_bytes(), b"/.gnf/\n/AGENTS.md\n")

    def test_init_keeps_project_files_and_gitignore(self):
        self.assertEqual({item.name for item in self.root.iterdir()}, {".gnf", ".gitignore", "AGENTS.md"})
        self.assertFalse(list((self.root / ".gnf/Flow/Skills").iterdir()))
        ignore = self.root / ".gitignore"
        ignore.write_bytes(b"# local\r\n.env")
        for directory in ("Flow", "Tasks", ".agents"):
            (self.root / directory).mkdir()
        init_project(self.root)
        init_project(self.root)
        self.assertEqual(ignore.read_bytes(), b"# local\r\n.env\r\n/.gnf/\r\n")
        for directory in ("Flow", "Tasks", ".agents"):
            self.assertFalse(list((self.root / directory).iterdir()))

    def test_root_guides_preserve_existing_instructions(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            agents = root / "AGENTS.md"
            claude = root / "CLAUDE.md"
            claude.write_bytes(b"local")
            agents.write_bytes(b"# Local\r\nKeep this")
            init_project(root)
            first = agents.read_bytes()
            self.assertTrue(first.startswith(b"# Local\r\nKeep this\r\n\r\n"))
            self.assertIn(b".gnf/Tasks/", first)
            self.assertIn(b"gnf flow list", first)
            self.assertEqual((root / ".gitignore").read_bytes(), b"/.gnf/\n")
            agents.write_bytes(first + b"More notes")
            init_project(root)
            self.assertEqual(agents.read_bytes(), first + b"More notes")
            self.assertEqual(claude.read_bytes(), b"local")

    def test_new_request_guide_upgrades_only_the_unmodified_template(self):
        path = self.root / "AGENTS.md"
        original = "项目约定\n" + _OLD_ROOT_GUIDE + "其他内容\n"
        path.write_bytes(original.replace("\n", "\r\n").encode())
        self.assertTrue(install_root_guide(path))
        self.assertEqual(path.read_text(), original.replace(_OLD_ROOT_GUIDE, ROOT_GUIDE))
        self.assertIn("等待明确答复", path.read_text())
        self.assertIn("不使用工作流", path.read_text())
        self.assertIn("gnf start", path.read_text())
        self.assertFalse(install_root_guide(path))
        custom = original.replace("普通开发请求", "自定义要求")
        path.write_text(custom)
        self.assertFalse(install_root_guide(path))
        self.assertEqual(path.read_text(), custom)

    def test_position_uses_local_descriptions_and_ignores_legacy_status(self):
        for name in ("one", "two"):
            self.call("start", "standard", "--name", name, "--requirement", "搜索")
        before = {t["id"]: t for t in self.call("flow", "list")}
        base = self.root / ".gnf/Tasks/one"
        file = base / "States/submitted/状态说明.md"
        file.write_text("# 搜索需求已收集\n\n先梳理搜索范围")
        cache = base / "Runtime/state.json"
        saved = json.loads(cache.read_text())
        self.assertNotIn("status", saved)
        cache.write_text(json.dumps(dict(saved, status="succeeded")))
        after = {t["id"]: t for t in self.call("flow", "list")}
        self.assertEqual(before["two"], after["two"])
        self.assertNotEqual(before["one"]["position_revision"], after["one"]["position_revision"])
        self.assertEqual(after["one"]["current_states"][0]["name"], "搜索需求已收集")
        result = self.call("resume", "one")
        self.assertEqual(result["current_states"][0]["description"], "先梳理搜索范围")
        self.assertFalse(result["finished"])
        file.unlink()
        self.assertTrue(self.call("resume", "one")["current_states"][0]["missing"])
        file.write_text("# 搜索需求已收集")
        result = self.call("complete", "one", "--event", "analyze", "--file", "-", stdin="方案")
        self.assertEqual([s["id"] for s in result["current_states"]], ["planned"])
        result = self.call("reject", "one", "--event", "confirm", "--comment", "重做")
        self.assertEqual(result["current_states"][0]["name"], "搜索需求已收集")

    def test_init_skips_linked_guide(self):
        guide = self.root / "AGENTS.md"
        guide.unlink()
        target = self.root / "notes"
        target.write_bytes(b"local")
        guide.symlink_to(target)
        init_project(self.root)
        self.assertEqual(target.read_bytes(), b"local")

    def test_init_rejects_linked_gitignore(self):
        ignore = self.root / ".gitignore"
        ignore.unlink()
        target = self.root / "notes"
        target.write_bytes(b"local")
        ignore.symlink_to(target)
        with self.assertRaises(ValueError):
            init_project(self.root)
        self.assertEqual(target.read_bytes(), b"local")

    def test_skill_generation_preserves_user_files(self):
        standard = skill_path(self.root, "standard")
        other = standard.read_bytes()
        flow = load_resource(self.root, "flows", "minimal")
        key = "my_Custom-Flow"
        save_resource(self.root, "flows", key, flow)
        entry = skill_path(self.root, key)
        self.assertIn("gnf start " + key, entry.read_text())
        save_resource(self.root, "flows", key, dict(flow, name="定制"))
        self.assertIn("定制", entry.read_text())
        self.assertEqual(other, standard.read_bytes())
        entry.write_text("my own skill")
        with self.assertRaises(Conflict):
            save_resource(self.root, "flows", key, flow)
        self.assertEqual(entry.read_text(), "my own skill")
        self.assertEqual(load_resource(self.root, "flows", key)["name"], "定制")

    def test_handoffs_rework_and_resume_without_agent_or_server(self):
        save_skill(self.root, "guide", {"files": [{"path": "SKILL.md", "content": "# 指南"}]})
        role = load_resource(self.root, "roles", "analyst")
        save_resource(self.root, "roles", "analyst", dict(role, skills=["guide"], runner="codex", effort="high"))
        with (
            patch("subprocess.Popen", side_effect=AssertionError("unexpected background execution")),
            patch("gnf.flows.cli.project_root", return_value=self.root),
            contextlib.redirect_stdout(io.StringIO()) as out,
        ):
            run(["start", "standard", "--id", "one", "--requirement", "目标"])
        task = json.loads(out.getvalue())
        event = task["ready"][0]
        self.assertEqual(event["skill_files"], [".gnf/Flow/Skills/guide/SKILL.md"])
        self.assertEqual(event["role"]["effort"], "high")
        self.assertEqual(event["inputs"], [".gnf/Tasks/one/States/submitted/产物说明.md"])
        self.assertIn(".gnf/Tasks/one/task.md", (self.root / event["inputs"][0]).read_text())
        self.assertEqual(event["read_first"][0], ".gnf/Tasks/one/Events/analyze.md")
        self.assertEqual(event["output"], ".gnf/Tasks/one/States/planned/产物说明.md")
        self.assertIn(event["output"], (self.root / event["event_file"]).read_text())
        self.assertEqual(event["status"], "ready")
        self.call("complete", "one", "--event", "execute", "--file", "-", stdin="skip", ok=False)
        self.call("complete", "one", "--event", "analyze", ok=False)
        self.call("complete", "one", "--event", "analyze", "--file", "-", stdin=" ", ok=False)
        target = self.root / "report.csv"
        target.write_text("a,b")
        doc = self.root / event["output"]
        doc.write_text(f"读取 {target.relative_to(self.root)}")
        self.assertEqual(self.call("complete", "one", "--event", "analyze")["status"], "waiting")
        self.call("complete", "one", "--event", "analyze", ok=False)
        self.call("complete", "one", "--event", "confirm", ok=False)
        redo = self.call("reject", "one", "--event", "confirm", "--comment", "改进")["ready"][0]
        self.assertEqual(redo["feedback"], "改进")
        self.assertEqual(redo["round"], 2)
        self.call("complete", "one", "--event", "analyze", "--file", "-", "--round", "1", stdin="old", ok=False)
        (self.root / "revision.md").write_text("# 新方案")
        waiting = self.call("complete", "one", "--event", "analyze", "--file", "revision.md", "--round", "2")
        self.assertEqual(doc.read_text(), "# 新方案")
        history = list((self.root / ".gnf/Tasks/one/Logs/Handoffs").glob("*.md"))
        self.assertEqual(len(history), 1)
        self.assertIn("report.csv", history[0].read_text())
        self.assertEqual((self.root / waiting["ready"][0]["inputs"][0]).read_text(), "# 新方案")
        self.assertEqual(target.read_text(), "a,b")
        nxt = self.call("approve", "one", "--event", "confirm", "--comment", "同意")["ready"][0]
        review = (self.root / nxt["inputs"][0]).read_text()
        self.assertIn("同意", review)
        self.assertIn(redo["output"], review)
        status = self.call("complete", "one", "--event", "execute", "--file", "-", stdin="已完成")
        self.assertEqual(status["status"], "succeeded")
        self.assertEqual(status["ready"], [])
        logs = self.call("flow", "events", "one")
        self.assertEqual([e["seq"] for e in logs], list(range(1, len(logs) + 1)))
        self.assertIn("human-rejected", [e["type"] for e in logs])
        (self.root / ".gnf/Tasks/one/Runtime/state.json").unlink()
        self.assertEqual(self.call("status", "one", cwd=target.parent), status)

    def test_event_markdown_and_source_handoff_required(self):
        flow = load_resource(self.root, "flows", "standard")
        flow["state_descriptions"] = {"planned": "可供确认的设计"}
        save_resource(self.root, "flows", "standard", flow)
        task = self.call("start", "standard", "--name", "测试", "--requirement", "测试")
        base = self.root / ".gnf/Tasks/测试"
        self.assertFalse((base / "Artifacts").exists())
        for sid in flow["states"]:
            self.assertEqual({p.name for p in (base / "States" / sid).iterdir()}, {"状态说明.md", "产物说明.md"})
        self.assertIn("可供确认的设计", (base / "States/planned/状态说明.md").read_text())
        event = task["ready"][0]
        guide = self.root / event["event_file"]
        self.assertIn(flow["events"]["analyze"]["prompt"], guide.read_text())
        self.assertIn(event["inputs"][0], guide.read_text())
        self.assertFalse(event["draft"])
        for name in [event["event_file"], *event["inputs"]]:
            file = self.root / name
            original = file.read_text()
            file.write_text("  ")
            self.assertEqual(self.call("resume", "测试")["ready"][0]["missing_files"], [name])
            self.call("progress", "测试", "--event", "analyze", "--round", "1", "--note", "开始", ok=False)
            self.call("complete", "测试", "--event", "analyze", "--file", "-", stdin="结果", ok=False)
            file.write_text(original)
        self.assertEqual((self.root / event["output"]).read_text(), "")

    def test_task_folder_is_a_portable_entry_point(self):
        name = "整理文档 #1 ? 10% 'A'"
        folder = f".gnf/Tasks/{name}"
        save_task(self.root, {"name": name, "workflow": "standard", "requirement": "整理文档"})
        guide = self.root / folder / "AGENTS.md"
        self.assertIn("gnf resume", guide.read_text())
        self.assertEqual(self.call("resume", folder)["status"], "draft")
        started = self.call("flow", "start", folder)
        self.assertEqual(started["id"], name)
        self.assertEqual(started["task_file"], folder + "/task.md")
        self.call("progress", folder, "--event", "analyze", "--round", "1", "--note", "已阅读目录")
        self.assertEqual(self.call("resume", name)["ready"][0]["progress"], "已阅读目录")
        self.call("complete", "./" + folder + "/", "--event", "analyze", "--file", "-", stdin="方案")
        self.assertEqual(self.call("flow", "show", folder)["status"], "waiting")
        self.assertEqual(len(self.call("flow", "list")), 1)
        guide.unlink()
        self.call("flow", "sync")
        self.assertIn("gnf-standard", guide.read_text())
        guide.write_text("custom")
        self.call("flow", "sync")
        self.assertEqual(guide.read_text(), "custom")

    def test_resume_uses_durable_checkpoint_and_unsubmitted_work(self):
        item = self.call("start", "standard", "--id", "demo", "--requirement", "需求")
        event = item["ready"][0]
        base = self.root / ".gnf/Tasks/demo"
        cache = base / "Runtime/state.json"
        log = base / "Logs/events.jsonl"
        self.call("progress", "demo", "--event", "execute", "--round", "1", "--note", "跳步", ok=False)
        progress = ["progress", "demo", "--event", "analyze", "--round", "1", "--note"]
        self.call(*progress, "分析中")
        previous = cache.read_bytes()
        self.call(*progress, "已完成设计，下一步检查索引")
        draft = self.root / event["output"]
        draft.write_text("# 未提交")
        report = self.root / "design.md"
        report.write_text("设计")
        cache.write_bytes(previous)
        with log.open("ab") as fh:
            fh.write(b'{"seq":')
        before = log.read_bytes()
        resume = self.call("resume", "demo")
        self.assertEqual(cache.read_bytes(), previous)
        self.assertEqual(log.read_bytes(), before)
        current = resume["ready"][0]
        self.assertEqual(current["status"], "in_progress")
        self.assertEqual(resume["workflow_skill"], ".gnf/skills/gnf-standard/SKILL.md")
        self.assertEqual(current["progress"], "已完成设计，下一步检查索引")
        self.assertTrue(current["updated"])
        self.assertTrue(current["draft"])
        self.assertEqual(current["read_first"], [*event["read_first"], event["output"]])
        self.assertNotIn("existing_artifacts", current)
        self.assertEqual(report.read_text(), "设计")
        cache.write_text("{")
        self.assertEqual(self.call("resume", "demo"), resume)
        self.assertEqual(cache.read_text(), "{")
        self.call("complete", "demo", "--event", "analyze", "--round", "1")
        waiting = self.call("resume", "demo")
        self.assertEqual(waiting["status"], "waiting")
        self.assertIn(event["output"], waiting["ready"][0]["read_first"])
        self.assertEqual(waiting["ready"][0]["inputs"], [event["output"]])
        self.call("progress", "demo", "--event", "confirm", "--round", "1", "--note", "跳过", ok=False)
        self.call("reject", "demo", "--event", "confirm", "--round", "1", "--comment", "重做")
        self.call(*progress, "旧会话写入", ok=False)
        current = self.call("resume", "demo")["ready"][0]
        self.assertEqual(current["round"], 2)
        self.assertEqual(current["progress"], "")
        self.assertFalse(current["draft"])
        self.assertEqual(current["output"], event["output"])
        self.assertEqual(draft.read_text(), "")

    def test_resume_reports_missing_inputs_and_keeps_the_original_definition(self):
        event = self.call("start", "standard", "--id", "docs", "--requirement", "需求")["ready"][0]
        self.call("complete", "docs", "--event", "analyze", "--file", "-", stdin="分析")
        (self.root / event["output"]).unlink()
        resumed = self.call("resume", "docs")
        self.assertEqual(resumed["ready"][0]["missing_files"], [event["output"]])
        (self.root / ".gnf/Tasks/docs/Runtime/definition.json").unlink()
        self.assertIn("原工作流快照", self.call("resume", "docs", ok=False))

    def test_parallel_join_separate_tasks_and_flow_snapshot(self):
        flow = {
            "id": "parallel",
            "initial": "start",
            "terminal": "end",
            "states": {"start": "Start", "a": "A", "b": "B", "end": "End"},
            "events": {
                "a": {"type": "role", "role": "worker", "from": "start", "to": "a"},
                "b": {"type": "role", "role": "worker", "from": "start", "to": "b"},
                "join": {"type": "role", "role": "analyst", "from": ["a", "b"], "to": "end"},
            },
        }
        save_resource(self.root, "flows", "parallel", flow)
        first, second = [self.call("start", "parallel", "--requirement", "test") for _ in range(2)]
        self.assertNotEqual(first["id"], second["id"])
        tid = first["id"]
        save_resource(self.root, "flows", "parallel", load_resource(self.root, "flows", "minimal"))
        self.call("progress", tid, "--event", "b", "--round", "1", "--note", "正在处理 B")
        self.assertEqual(self.call("resume", tid)["ready"][0]["event"], "b")
        self.call("complete", tid, "--event", "a", "--file", "-", stdin="A")
        current = self.call("resume", tid)
        self.assertEqual(current["completed"], ["a"])
        self.assertEqual({s["id"] for s in current["current_states"]}, {"start", "a"})
        self.assertEqual(current["ready"][0]["progress"], "正在处理 B")
        self.call("complete", tid, "--event", "join", "--file", "-", stdin="skip", ok=False)
        joined = self.call("complete", tid, "--event", "b", "--file", "-", stdin="B")["ready"][0]
        position = self.call("resume", tid)["current_states"]
        self.assertEqual({s["id"] for s in position}, {"a", "b"})
        result = self.call("complete", tid, "--event", "join", "--file", "-", stdin="AB")
        self.assertTrue(result["finished"])
        self.assertEqual([s["id"] for s in result["current_states"]], ["end"])
        self.assertEqual([(self.root / p).read_text() for p in joined["inputs"]], ["A", "B"])
        guide = (self.root / joined["event_file"]).read_text()
        for path in [*joined["inputs"], joined["output"]]:
            self.assertIn(path, guide)
        self.assertEqual(self.call("next", second["id"]), second)
        self.assertEqual(self.call("start", "parallel", "--requirement", "new")["status"], "waiting")
