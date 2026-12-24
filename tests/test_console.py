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
from unittest.mock import patch
from urllib.parse import quote

from tests.samples import ProjectTestCase, seed_project
from gnf.cli import init_project
from gnf.console import Handler
from gnf.flows.store import Conflict
from gnf.flows.tasks import save_task, task_action


class TestConsoleServer(ProjectTestCase):
    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        init_project(self.root)
        seed_project(self.root)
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
            ("/inspector.js", "调整侧栏宽度"),
            ("/roles.js", "思考强度"),
            ("/author.js", "工作流生成 Skill"),
            ("/tasks.js", "执行日志"),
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

        code, font = self._req("/inter.woff2")
        self.assertEqual(code, 200)
        self.assertTrue(font.startswith(b"wOF2"))

        code, _ = self._req("/api/overview", headers={"X-GNF-Console": "0"})
        self.assertEqual(code, 403)
        code, _ = self._req("/api/overview", headers={"Origin": "http://evil.example"})
        self.assertEqual(code, 403)
        code, _ = self._req(
            "/api/roles/x", method="PUT", body={"id": "x"}, headers={"Origin": "http://evil.example"}
        )
        self.assertEqual(code, 403)

    def test_workflow_chat_with_local_adapter(self):
        agent = self.root / "draft-agent"
        agent.write_text("""#!/usr/bin/env python3
import json, sys
from pathlib import Path
assert Path.cwd() != Path(__file__).parent
assert sys.argv[1:] == ["--model", "provider/model"]
prompt = sys.stdin.read()
data = json.loads(prompt.splitlines()[-1])
assert "analyst" in data["roles"]
assert "gnf-workflow-author" in prompt
if data["draft"]:
    assert data["history"]
    flow = data["draft"]
    flow["name"] = data["request"]
else:
    flow = {"id": "example", "name": "初稿", "initial": "a", "terminal": "b",
            "states": {"a": "输入", "b": "完成"},
            "events": {"check": {"type": "human", "from": "a", "to": "b"}}}
print(json.dumps({"message": "ok", "flow": flow}))
""", encoding="utf-8")
        agent.chmod(0o755)
        data = {"agent": agent.name, "model": "provider/model", "message": "生成"}
        with patch.dict(os.environ, {"PATH": f"{self.root}:{os.environ['PATH']}",
                                     "GNF_WORKFLOW_AGENTS": agent.name}):
            with patch("gnf.console.author.discover_agents", return_value={"agents": []}):
                code, raw = self._req("/api/workflow-agents")
                self.assertIn(agent.name, [a["id"] for a in json.loads(raw)])
            code, raw = self._req("/api/workflow-chat", "POST", data)
            self.assertEqual(code, 200, raw)
            draft = json.loads(raw)["flow"]
            self.assertEqual(draft["schema_version"], 1)
            self.assertFalse((self.root / ".gnf/Flow/example.json").exists())
            data.update(draft=draft, message="验收", history=[{"role": "user", "message": "生成"}])
            code, raw = self._req("/api/workflow-chat", "POST", data)
            self.assertEqual(code, 200, raw)
            flow = json.loads(raw)["flow"]
            self.assertEqual(flow["name"], "验收")
            url = "/api/flows/example?revision=new"
            self.assertEqual(self._req(url, "PUT", flow)[0], 200)
            self.assertTrue((self.root / ".gnf/skills/gnf-example/SKILL.md").is_file())
            self.assertEqual(self._req(url, "PUT", flow)[0], 409)
            self.assertEqual(self._req("/api/workflow-chat", "POST", data)[0], 400)

    def test_console_keeps_matching_assets_and_skill_after_reinstall(self):
        data = {"agent": "codex", "message": "规划并对齐"}
        read_text = Path.read_text

        def updated_files(path, *args, **kwargs):
            if path.name == "SKILL.md":
                return "incompatible replacement"
            return read_text(path, *args, **kwargs)

        with patch("gnf.console.HERE", self.root), patch(
            "gnf.console.author.invoke", return_value='{"message":"ok","flow":null}'
        ) as run, patch.object(Path, "read_text", updated_files):
            code, raw = self._req("/author.js")
            self.assertEqual(code, 200)
            self.assertIn(b"workflow-create", raw)
            self.assertEqual(self._req("/api/workflow-chat", "POST", data)[0], 200)
            self.assertIn("gnf-workflow-author", run.call_args.args[-1])

    def test_nested_authoring_and_role_publication(self):
        role = {"id": "writer", "name": "撰稿人", "prompt": "写稿", "skills": ["forbidden"]}
        writing = {"name": "写作", "type": "composite", "from": "a", "to": "c", "events": {
            "write": {"type": "role", "role": "writer", "from": "a", "to": "b"},
            "check": {"type": "human", "from": "b", "to": "c"},
        }}
        flow = {"id": "article", "initial": "a", "terminal": "d",
                "states": {s: s for s in "abcd"}, "events": {
                    "publish": {"type": "composite", "name": "交付", "from": "a", "to": "d",
                                "events": {"plan_and_align": writing, "send": {
                                    "type": "role", "role": "worker", "from": "c", "to": "d"}}}}}
        data = {"agent": "codex", "message": "写稿交付"}
        with patch("gnf.console.author.invoke") as run:
            run.return_value = json.dumps({"flow": flow, "new_roles": [role]})
            code, raw = self._req("/api/workflow-chat", "POST", data)
            self.assertEqual(code, 200, raw)
            result = json.loads(raw)
            self.assertNotIn("skills", result["new_roles"][0])
            events = result["flow"]["events"]
            self.assertEqual(set(events), {"write", "check", "send"})
            self.assertEqual(events["write"]["parent_path"], ["交付", "写作"])
            run.return_value = json.dumps({"flow": result["flow"]})
            data.update(draft=result["flow"], new_roles=result["new_roles"])
            code, raw = self._req("/api/workflow-chat", "POST", data)
            self.assertEqual(json.loads(raw)["new_roles"], result["new_roles"])
            result["flow"] = json.loads(json.dumps(flow))
            writing["to"] = "d"
            run.return_value = json.dumps({"flow": flow})
            self.assertEqual(self._req("/api/workflow-chat", "POST", data)[0], 400)

        role_path = self.root / ".gnf/Flow/Roles/writer.json"
        self.assertFalse(role_path.exists())
        result["new_roles"] = [role]
        url = "/api/workflow-create"
        with patch("gnf.flows.entrypoint.publish", side_effect=ValueError("conflict")):
            self.assertEqual(self._req(url, "POST", result)[0], 400)
        self.assertFalse(role_path.exists())
        self.assertFalse((self.root / ".gnf/Flow/article.json").exists())
        self.assertEqual(self._req(url, "POST", result)[0], 200)
        self.assertEqual(self._req(url, "POST", result)[0], 409)
        self.assertNotIn("skills", json.loads(role_path.read_text()))
        self.assertEqual(list((self.root / ".gnf/Flow/Skills").iterdir()), [])
        save_task(self.root, {"name": "demo", "workflow": "article", "requirement": "测试"})
        task_action(self.root, "demo", {"action": "start"})
        self.assertIn("交付 / 写作 / write", (self.root / ".gnf/Tasks/demo/Events/write.md").read_text())
        task_action(self.root, "demo", {"action": "complete", "event": "write", "markdown": "初稿"})
        ready = json.loads(self._req("/api/tasks/demo")[1])["ready"]
        self.assertEqual([e["event"] for e in ready], ["check"])

    def test_workflow_chat_skill_and_target(self):
        url = "/api/workflow-chat"
        data = {"agent": "codex", "message": "简化", "skill": False}
        with patch("gnf.console.author.invoke", return_value='{"message":"需要验收吗？","flow":null}') as run:
            self.assertEqual(self._req(url, "POST", data)[0], 200)
            self.assertNotIn("gnf-workflow-author", run.call_args.args[-1])
            data["target"] = "standard"
            self.assertEqual(self._req(url, "POST", data)[0], 200)
            prompt = run.call_args.args[-1]
            self.assertIn("gnf-workflow-author", prompt)
            flow = json.loads(prompt.splitlines()[-1])["draft"]
            self.assertEqual(flow["id"], "standard")
            run.return_value = json.dumps(dict(flow, name="简化"))
            code, raw = self._req(url, "POST", data)
            self.assertEqual(code, 200, raw)
            self.assertEqual(json.loads(raw)["flow"]["name"], "简化")
            self.assertEqual(json.loads(self._req("/api/flows/standard")[1])["name"], flow["name"])
            for invalid in (dict(flow, id="other"), dict(flow, events={}), '{"flow":'):
                run.return_value = invalid if isinstance(invalid, str) else json.dumps(invalid)
                self.assertEqual(self._req(url, "POST", data)[0], 400)

    def test_workflow_chat_rejects_untrusted_commands(self):
        url = "/api/workflow-chat"
        data = {"message": "生成", "agent": "sh"}
        with patch("gnf.console.author.subprocess.run") as run:
            self.assertEqual(self._req(url, "POST", data)[0], 400)
            data.update(agent="codex", model="--help")
            self.assertEqual(self._req(url, "POST", data)[0], 400)
            self.assertEqual(self._req(url, "POST", data, {"Origin": "https://other.example"})[0], 403)
            run.assert_not_called()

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

    def test_console_can_only_read_named_tasks_sharing_a_flow(self):
        name = "文章 搜索 #1? 50% + A"
        route = "/api/tasks/" + quote(name, safe="")
        payload = {"name": name, "workflow": "standard", "requirement": "添加搜索"}
        self.assertEqual(self._req("/api/tasks", "POST", payload)[0], 405)
        self.assertFalse((self.root / ".gnf/Tasks" / name).exists())
        save_task(self.root, payload)
        code, raw = self._req(route)
        self.assertEqual(code, 200, raw)
        task = json.loads(raw)
        self.assertEqual(task["id"], name)
        self.assertEqual(task["status"], "draft")
        self.assertFalse(task["started"])
        self.assertEqual(task["current_states"][0]["id"], "submitted")
        self.assertIsNone(task["current_states"][0]["reached"])
        self.assertEqual(task["ready"], [])
        self.assertEqual(task["state"]["steps"], {})
        base = self.root / ".gnf/Tasks" / name
        self.assertTrue((base / "Runtime/definition.json").exists())
        self.assertIn("gnf-standard/SKILL.md", (base / "AGENTS.md").read_text())
        self.assertEqual((base / "task.md").read_text().strip(), "添加搜索")
        self.assertEqual(json.loads(self._req(route)[1])["id"], name)
        with self.assertRaises(Conflict):
            save_task(self.root, dict(payload, name=name.lower()))
        with self.assertRaises(Conflict):
            save_task(self.root, dict(payload, workflow="minimal"))
        second = "另一任务"
        save_task(self.root, dict(payload, name=second))
        self.assertEqual({t["name"] for t in json.loads(self._req("/api/tasks")[1])}, {name, second})
        self.assertEqual(self._req("/api/flows/standard", "DELETE")[0], 409)
        task_action(self.root, name, {"action": "start"})
        item = json.loads(self._req(route + "/next")[1])["ready"][0]
        self.assertNotIn("artifacts_dir", item)
        self.assertFalse((base / "Artifacts").exists())
        (self.root / item["output"]).write_text("查看项目中的文件")
        self.assertEqual(self._req(route + "?revision=" + task["revision"], "DELETE")[0], 405)
        self.assertTrue(base.exists())
        newer = json.loads(self._req(route)[1])
        self.assertEqual(self._req(route + "?revision=" + newer["revision"], "DELETE")[0], 405)
        self.assertTrue(base.exists())
        self.assertTrue((self.root / ".gnf/Tasks" / second / "task.md").is_file())
        self.assertTrue((self.root / ".gnf/Flow/standard.json").is_file())

    def test_task_name_boundaries_and_unrelated_files(self):
        payload = {"workflow": "minimal", "requirement": "内容"}
        for name in (".", "..", "a/b", "a\\b", "../Flow", "", " ", ".git", "a\nb", "字" * 86):
            with self.assertRaises(ValueError):
                save_task(self.root, dict(payload, name=name))
        (self.root / ".gnf/Tasks/link").symlink_to(self.root / ".gnf/Flow", target_is_directory=True)
        (self.root / ".gnf/Tasks/notes").mkdir()
        for name in ("link", "notes", "..%2FFlow", "%2E%2E"):
            self.assertEqual(self._req("/api/tasks/" + name, "DELETE")[0], 405)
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

        (base / "AGENTS.md").unlink()
        before = snapshot()
        self.assertEqual(self._req("/api/flows/sync", "POST", {})[0], 200)
        for method, route, body in [
            ("POST", "/api/tasks", dict(data, name="new")),
            ("DELETE", "/api/tasks/demo", None),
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
