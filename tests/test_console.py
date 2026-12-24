"""HTTP server security and CRUD API tests for the rebuilt Gallnut Flow console."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote

from gnf.cli import init_project
from gnf.console import Handler
from gnf.flows.tasks import save_task, task_action


class TestConsoleServer(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        init_project(self.root)
        (self.root / ".env").write_text("API_KEY=nope\n", encoding="utf-8")
        (self.root / "README.md").write_text("# Test\n", encoding="utf-8")
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.root = self.root
        self.port = self.server.server_port
        self.origin = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.tmp.cleanup()

    def _req(self, path: str, method: str = "GET", body=None, headers: dict | None = None):
        hdrs = {"X-GNF-Console": "1", "Origin": self.origin}
        if headers is not None:
            hdrs.update(headers)
        data = None
        if body is not None:
            hdrs["Content-Type"] = "application/json"
            data = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(self.origin + path, data=data, headers=hdrs, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, exc.read()

    def test_static_and_security_headers(self):
        for route, marker in (
            ("/", "flow-canvas.js"),
            ("/flow-canvas.js", "window.FlowCanvas"),
            ("/app.js", "FlowCanvas.mount"),
            ("/ui.js", "export function modal"),
            ("/roles.js", "思考强度"),
            ("/tasks.js", "运行事件"),
            ("/workflows.js", "添加事件"),
            ("/style.css", ".fc-node"),
        ):
            with urllib.request.urlopen(self.origin + route, timeout=5) as resp:
                text = resp.read().decode("utf-8")
                self.assertEqual(resp.status, 200)
                self.assertIn(marker, text)
                if route == "/":
                    self.assertEqual(text.count("data-tab="), 3)
                    for tab in ("tasks", "flows", "roles"):
                        self.assertIn(f'data-tab="{tab}"', text)
                self.assertIn("Content-Security-Policy", resp.headers)

        code, _ = self._req("/api/overview", headers={"X-GNF-Console": "0"})
        self.assertEqual(code, 403)
        code, _ = self._req("/api/overview", headers={"Origin": "http://evil.example"})
        self.assertEqual(code, 403)
        code, _ = self._req(
            "/api/roles/x", method="PUT", body={"id": "x"}, headers={"Origin": "http://evil.example"}
        )
        self.assertEqual(code, 403)

    def test_file_edits_and_save_conflicts(self):
        path = self.root / ".gnf/Flow/Roles/analyst.json"
        role = json.loads(path.read_text(encoding="utf-8"))
        role.update(effort="high", extension={"keep": True})
        path.write_text(json.dumps(role), encoding="utf-8")
        data = json.loads(self._req("/api/overview?limit=0")[1])
        loaded = next(r for r in data["roles"] if r["id"] == "analyst")
        self.assertEqual(loaded["effort"], "high")
        revision = data["revisions"]["roles"]["analyst"]
        target = "/api/roles/analyst?revision=" + revision
        status, raw = self._req(target, "PUT", dict(loaded, name="新名称"))
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)["extension"], role["extension"])
        self.assertEqual(self._req(target, "PUT", loaded)[0], 409)
        self.assertEqual(self._req(target, "DELETE")[0], 409)
        self.assertEqual(self._req("/api/roles/analyst?revision=new", "PUT", loaded)[0], 409)
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["name"], "新名称")

    def test_skill_create_does_not_replace_files(self):
        target = "/api/skills/example?create=1"
        self.assertEqual(self._req(target, "PUT", {"content": "first"})[0], 200)
        self.assertEqual(self._req(target, "PUT", {"content": "second"})[0], 409)
        self.assertEqual(json.loads(self._req("/api/skills/example")[1])["content"], "first")

    def test_overview_skills_project_agents_and_crud(self):
        code, raw = self._req("/api/overview")
        self.assertEqual(code, 200)
        data = json.loads(raw)
        self.assertEqual({r["id"] for r in data["roles"]}, {"analyst", "worker"})
        self.assertEqual({f["id"] for f in data["flows"]}, {"standard", "minimal"})
        self.assertEqual(data["skills"], [])

        # Local agents endpoint (skip remote agy fetch inside unit test)
        old = os.environ.get("GNF_SKIP_AGY_MODELS")
        os.environ["GNF_SKIP_AGY_MODELS"] = "1"
        try:
            code, raw = self._req("/api/agents?refresh=1")
            self.assertEqual(code, 200)
            ag = json.loads(raw)
            self.assertEqual({a["id"] for a in ag["agents"]}, {"claude", "codex", "agy"})
        finally:
            if old is None:
                os.environ.pop("GNF_SKIP_AGY_MODELS", None)
            else:
                os.environ["GNF_SKIP_AGY_MODELS"] = old

        # Upload skill, attach to role, verify conflict guards
        code, raw = self._req(
            "/api/skills/style-check",
            method="PUT",
            body={"filename": "style-check.md", "content": "# Style\nKeep it concise.\n"},
        )
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(raw)["path"], ".gnf/Flow/Skills/style-check.md")

        code, _ = self._req(
            "/api/roles/helper",
            method="PUT",
            body={
                "id": "helper",
                "name": "助手",
                "runner": "claude",
                "model": "",
                "prompt": "协助检查",
                "skills": ["style-check"],
            },
        )
        self.assertEqual(code, 200)
        self.assertEqual(self._req("/api/skills/style-check", method="DELETE")[0], 409)

        # Save flow with flowchart layout coordinates
        code, raw = self._req(
            "/api/flows/custom",
            method="PUT",
            body={
                "schema_version": 1,
                "id": "custom",
                "name": "自定义",
                "initial": "a",
                "terminal": "b",
                "states": {"a": "开始", "b": "结束"},
                "events": {"run": {"name": "执行", "from": "a", "to": "b", "type": "role", "role": "helper"}},
                "layout": {
                    "states": {"a": {"x": 50, "y": 100}, "b": {"x": 450, "y": 100}},
                    "events": {"run": {"x": 240, "y": 96}},
                },
            },
        )
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(raw)["layout"]["states"]["b"]["x"], 450)
        skill = self.root / ".gnf/skills/gnf-custom/SKILL.md"
        self.assertIn("gnf start custom", skill.read_text(encoding="utf-8"))
        self.assertTrue((self.root / ".gnf/Flow/custom.json").is_file())
        self.assertEqual(self._req("/api/roles/helper", method="DELETE")[0], 409)

        # Project reader allows README.md and blocks .env
        code, raw = self._req("/api/project")
        self.assertEqual(code, 200)
        self.assertTrue(any(c["name"] == "README.md" for c in json.loads(raw)["configs"]))
        self.assertEqual(self._req("/api/project/file?path=README.md")[0], 200)
        self.assertEqual(self._req("/api/project/file?path=.env")[0], 400)

        # Reject invalid command event type
        code, _ = self._req(
            "/api/flows/bad",
            method="PUT",
            body={
                "schema_version": 1,
                "id": "bad",
                "name": "非法",
                "initial": "a",
                "terminal": "b",
                "states": {"a": "起", "b": "终"},
                "events": {"e": {"name": "命令", "from": "a", "to": "b", "type": "command"}},
            },
        )
        self.assertEqual(code, 400)

        # Clean up flow -> role -> skill
        self.assertEqual(self._req("/api/flows/custom", method="DELETE")[0], 200)
        self.assertFalse(skill.exists())
        self.assertEqual(self._req("/api/roles/helper", method="DELETE")[0], 200)
        self.assertEqual(self._req("/api/skills/style-check", method="DELETE")[0], 200)

    def test_named_tasks_share_a_flow_and_delete_only_the_selected_task(self):
        name = "文章 搜索 #1? 50% + A"
        route = "/api/tasks/" + quote(name, safe="")
        payload = {"name": name, "workflow": "standard", "requirement": "添加搜索"}
        code, raw = self._req("/api/tasks", "POST", payload)
        self.assertEqual(code, 200, raw)
        task = json.loads(raw)
        self.assertEqual(task["id"], name)
        self.assertEqual(task["status"], "draft")
        self.assertEqual(task["ready"], [])
        self.assertEqual(task["state"]["steps"], {})
        base = self.root / ".gnf/Tasks" / name
        self.assertTrue((base / "Runtime/definition.json").exists())
        self.assertIn("gnf-standard/SKILL.md", (base / "AGENTS.md").read_text())
        self.assertEqual((base / "task.md").read_text().strip(), "添加搜索")
        self.assertEqual(json.loads(self._req(route)[1])["id"], name)
        self.assertEqual(self._req("/api/tasks", "POST", dict(payload, name=name.lower()))[0], 409)
        self.assertEqual(self._req("/api/tasks", "POST", dict(payload, workflow="minimal"))[0], 409)
        second = "另一任务"
        self.assertEqual(self._req("/api/tasks", "POST", dict(payload, name=second))[0], 200)
        self.assertEqual({t["name"] for t in json.loads(self._req("/api/tasks")[1])}, {name, second})
        self.assertEqual(self._req("/api/flows/standard", "DELETE")[0], 409)
        task_action(self.root, name, {"action": "start"})
        item = json.loads(self._req(route + "/next")[1])["ready"][0]
        self.assertNotIn("artifacts_dir", item)
        self.assertFalse((base / "Artifacts").exists())
        (self.root / item["output"]).write_text("查看项目中的文件")
        self.assertEqual(self._req(route + "?revision=" + task["revision"], "DELETE")[0], 409)
        self.assertTrue(base.exists())
        newer = json.loads(self._req(route)[1])
        self.assertEqual(self._req(route + "?revision=" + newer["revision"], "DELETE")[0], 200)
        self.assertFalse(base.exists())
        self.assertTrue((self.root / ".gnf/Tasks" / second / "task.md").is_file())
        self.assertTrue((self.root / ".gnf/Flow/standard.json").is_file())

    def test_task_name_boundaries_and_unrelated_files(self):
        payload = {"workflow": "minimal", "requirement": "内容"}
        for name in (".", "..", "a/b", "a\\b", "../Flow", "", " ", ".git", "a\nb", "字" * 86):
            self.assertEqual(self._req("/api/tasks", "POST", dict(payload, name=name))[0], 400)
        (self.root / ".gnf/Tasks/link").symlink_to(self.root / ".gnf/Flow", target_is_directory=True)
        (self.root / ".gnf/Tasks/notes").mkdir()
        for name in ("link", "notes", "..%2FFlow", "%2E%2E"):
            self.assertEqual(self._req("/api/tasks/" + name, "DELETE")[0], 400)
        self.assertTrue((self.root / ".gnf/Tasks/notes").is_dir())
        self.assertTrue((self.root / ".gnf/Flow/standard.json").is_file())

    def test_task_execution_is_read_only_and_documents_are_scoped_to_node(self):
        data = {"name": "demo", "workflow": "standard", "requirement": "测试"}
        save_task(self.root, data)
        task_action(self.root, "demo", {"action": "start"})
        base = self.root / ".gnf/Tasks/demo"
        task_action(self.root, "demo", {"action": "complete", "event": "analyze", "markdown": "交接"})

        def snapshot():
            return {p: p.read_bytes() for p in base.rglob("*") if p.is_file()}

        before = snapshot()
        for method, route, body in [
            ("PUT", "/api/tasks/demo", data),
            ("PATCH", "/api/tasks/demo", data),
            *(
                ("POST", "/api/tasks/demo/actions?x=1", {"action": op, "event": "confirm"})
                for op in ["start", "approve", "reject", "pause", "retry", "cancel", "progress", "complete"]
            ),
        ]:
            self.assertEqual(self._req(route, method, body)[0], 405)
        self.assertFalse((self.root / ".gnf/Tasks/new").exists())
        task = json.loads(self._req("/api/tasks/demo")[1])
        self.assertEqual(task["status"], "waiting")
        aid = task["state"]["steps"]["analyze"]["output"]
        self.assertEqual(json.loads(self._req("/api/tasks/demo/artifacts/" + aid)[1])["content"], "交接")
        route = "/api/tasks/demo/documents/"
        docs = json.loads(self._req(route + "event/analyze")[1])
        self.assertEqual(
            [d["path"] for d in docs],
            [
                ".gnf/Tasks/demo/Events/analyze.md",
                ".gnf/Tasks/demo/States/submitted/产物说明.md",
                ".gnf/Tasks/demo/States/planned/产物说明.md",
            ],
        )
        self.assertEqual(docs[-1]["content"], "交接")
        docs = json.loads(self._req(route + "state/planned")[1])
        self.assertEqual(len(docs), 2)
        self.assertIn("方案就绪", docs[0]["content"])
        self.assertEqual(docs[1]["content"], "交接")
        self.assertEqual(self._req(route + "event/unknown")[0], 400)
        self.assertEqual(self._req("/api/tasks/demo/files/analyze/1")[0], 404)
        self.assertEqual(snapshot(), before)
        desc = base / "States/planned/状态说明.md"
        desc.unlink()
        desc.symlink_to(self.root / "README.md")
        self.assertEqual(self._req(route + "state/planned")[0], 400)


if __name__ == "__main__":
    unittest.main()
