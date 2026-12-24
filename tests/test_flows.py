"""Tests for the JSON-based Gallnut Flow engine, skills, project reader, and agent discovery."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.samples import ProjectTestCase, seed_project
from gnf.cli import init_project
from gnf.flows import agents as agents_mod
from gnf.flows.graph import normalize_flow, ordered_events, validate_flow
from gnf.flows.runner import normalize_role
from gnf.flows.skills import (
    delete_skill,
    import_project_skill,
    inspect_project,
    read_project_file,
    save_skill,
)
from gnf.flows.store import (
    Conflict,
    delete_resource,
    ident,
    load_resource,
    parse_json,
    save_resource,
)


def make_fake_cli(bin_dir: Path, name: str, mode: str) -> None:
    """Create a tiny fake CLI implementing codex/claude/agy output contracts."""
    script = bin_dir / name
    if mode == "codex":
        body = f"""#!{sys.executable}
import pathlib, sys
args = sys.argv[1:]
if args == ["--version"]:
    print("codex-cli 0.0.0-test")
    raise SystemExit(0)
raise SystemExit(1)
"""
    elif mode == "claude":
        body = f"""#!{sys.executable}
import json, pathlib, sys
if sys.argv[1:] == ["--version"]:
    print("2.0.0-test (Claude Code)")
    raise SystemExit(0)
if sys.argv[1:] == ["--help"]:
    print("  --effort <level>  Effort level\\n      (low, medium, high, max)\\n  --other  none")
    raise SystemExit(0)
raise SystemExit(1)
"""
    else:
        body = f"""#!{sys.executable}
import json, sys
if sys.argv[1:] == ["--version"]:
    print("agy 1.2.3-test")
elif sys.argv[1:] == ["--help"]:
    print("  --effort   Reasoning effort (none|low|medium|high|xhigh|max)")
elif sys.argv[1:] == ["models"]:
    print("Fetching available models...")
    print("test-model-high\\tTest Model (High)")
    print("test-model-fast\\tTest Model (Fast)")
else:
    print(json.dumps({{"status": "SUCCESS", "response": "agy:ok"}}))
"""
    script.write_text(body, encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)


class TestStoreAndGraph(ProjectTestCase):
    def test_ident_and_json_safety(self):
        self.assertEqual(ident("my_flow-1"), "my_flow-1")
        for bad in ("", "../x", "中文", "constructor", "a/b", "a" * 81):
            with self.assertRaises(ValueError):
                ident(bad)
        with self.assertRaises(ValueError):
            parse_json('{"a": 1, "a": 2}')
        with self.assertRaises(ValueError):
            parse_json('{"a": NaN}')
        with self.assertRaises(ValueError):
            parse_json('[1, 2, 3]')
        with self.assertRaises(ValueError):
            parse_json('{"__proto__": {}}')

    def test_graph_validation_and_layout(self):
        valid_join = {
            "schema_version": 1,
            "id": "join-flow",
            "name": "汇合流程",
            "initial": "s0",
            "terminal": "s3",
            "states": {"s0": "开始", "s1": "分支A", "s2": "分支B", "s3": "结束"},
            "events": {
                "a": {"name": "A", "from": "s0", "to": "s1", "type": "role", "role": "analyst"},
                "b": {"name": "B", "from": "s0", "to": "s2", "type": "human"},
                "join": {"name": "汇合", "from": ["s1", "s2"], "to": "s3", "type": "role", "role": "worker"},
            },
            "layout": {
                "states": {"s0": {"x": 40.4, "y": 100.6}, "ghost": {"x": 1, "y": 2}},
                "events": {"a": {"x": 250, "y": 50}, "bad": {"x": float("nan"), "y": 0}},
            },
        }
        norm = normalize_flow(valid_join)
        self.assertEqual(norm["layout"]["states"], {"s0": {"x": 40, "y": 101}})
        self.assertEqual(norm["layout"]["events"], {"a": {"x": 250, "y": 50}})
        self.assertEqual(validate_flow(norm, {"analyst", "worker"}), [])
        self.assertEqual(ordered_events(norm)[-1], "join")

        bad_type = json.loads(json.dumps(norm))
        bad_type["events"]["b"]["type"] = "command"
        self.assertTrue(validate_flow(bad_type, {"analyst", "worker"}))

        missing_role = json.loads(json.dumps(norm))
        missing_role["events"]["a"]["role"] = "ghost"
        self.assertTrue(validate_flow(missing_role, {"analyst", "worker"}))

    def test_symlink_and_reference_protection(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            init_project(root)
            seed_project(root)
            self.assertTrue((root / ".gnf/Flow/Skills").is_dir())
            with self.assertRaises(Conflict):
                delete_resource(root, "roles", "analyst")
            target = root / ".gnf/Flow/Roles/evil.json"
            target.symlink_to("/etc/hosts")
            with self.assertRaises(ValueError):
                load_resource(root, "roles", "evil")


class TestSkillsProjectAndAgents(ProjectTestCase):
    def test_skills_crud_import_and_project_security(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            init_project(root)
            seed_project(root)
            (root / ".env").write_text("SECRET_KEY=topsecret\n", encoding="utf-8")
            (root / "README.md").write_text("# Demo Repo\n", encoding="utf-8")
            ext_dir = root / ".claude/skills/lint-helper"
            ext_dir.mkdir(parents=True)
            (ext_dir / "SKILL.md").write_text("---\nname: Lint Helper\ndescription: Check style\n---\n\nAlways lint.\n", encoding="utf-8")
            (ext_dir / "notes.md").write_text("Extra detail\n", encoding="utf-8")

            # Single-file skill
            sk = save_skill(root, "review-guide", {"name": "审查指南", "description": "规范", "content": ""})
            self.assertEqual(sk["path"], ".gnf/Flow/Skills/review-guide.md")

            # Attach to role -> delete blocked with Conflict
            save_resource(
                root,
                "roles",
                "reviewer",
                {"id": "reviewer", "name": "审校", "runner": "codex", "model": "", "prompt": "检查", "skills": ["review-guide"]},
            )
            with self.assertRaises(Conflict):
                delete_skill(root, "review-guide")

            # Inspect project detects .claude/skills and hides .env
            proj = inspect_project(root)
            self.assertTrue(any(d["id"] == "lint-helper" for d in proj["detected_skills"]))
            self.assertFalse(any(c["name"] == ".env" for c in proj["configs"]))
            with self.assertRaises(ValueError):
                read_project_file(root, ".env")
            with self.assertRaises(ValueError):
                read_project_file(root, "../etc/passwd")
            self.assertIn("Demo Repo", read_project_file(root, "README.md")["content"])

            # Import detected skill folder into .gnf/Flow/Skills/
            imported = import_project_skill(root, ".claude/skills/lint-helper")
            self.assertEqual(imported["kind"], "dir")
            self.assertEqual(imported["path"], ".gnf/Flow/Skills/lint-helper")
            self.assertEqual({f["path"] for f in imported["files"]}, {"SKILL.md", "notes.md"})
            delete_skill(root, "lint-helper")

    def test_agent_discovery_hides_secrets(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp).resolve() / "home"
            fake_bin = Path(tmp).resolve() / "bin"
            fake_home.mkdir()
            fake_bin.mkdir()
            make_fake_cli(fake_bin, "claude", "claude")
            make_fake_cli(fake_bin, "codex", "codex")
            make_fake_cli(fake_bin, "agy", "agy")

            claude_dir = fake_home / ".claude"
            claude_dir.mkdir()
            (claude_dir / "settings.json").write_text(
                json.dumps({
                    "effortLevel": "medium",
                    "env": {
                        "ANTHROPIC_AUTH_TOKEN": "sk-SUPER-SECRET-TOKEN",
                        "ANTHROPIC_BASE_URL": "https://secret.example.com",
                        "ANTHROPIC_MODEL": "demo-claude-model",
                    }
                }),
                encoding="utf-8",
            )
            codex_dir = fake_home / ".codex"
            codex_dir.mkdir()
            (codex_dir / "config.toml").write_text(
                'model = "gpt-demo-sol"\nmodel_reasoning_effort = "high"\n', encoding="utf-8"
            )
            (codex_dir / "models_cache.json").write_text(
                json.dumps({
                    "models": [
                        {
                            "slug": "gpt-demo-sol", "display_name": "GPT Demo Sol", "visibility": "list",
                            "default_reasoning_level": "low",
                            "supported_reasoning_levels": [{"effort": "low"}, {"effort": "high"}],
                        },
                        {"slug": "hidden-model", "display_name": "Hidden", "visibility": "hide"},
                    ]
                }),
                encoding="utf-8",
            )

            env = {"PATH": str(fake_bin), "GNF_SKIP_AGY_MODELS": "", "CODEX_HOME": "", "CLAUDE_CONFIG_DIR": ""}
            with patch.object(Path, "home", return_value=fake_home), patch.dict(os.environ, env):
                agents_mod._CACHE.clear()
                result = agents_mod.discover_agents(refresh=True)

            raw = json.dumps(result)
            self.assertNotIn("SUPER-SECRET", raw)
            self.assertNotIn("secret.example.com", raw)
            by_id = {a["id"]: a for a in result["agents"]}
            self.assertTrue(by_id["claude"]["installed"])
            self.assertEqual(by_id["claude"]["efforts"], ["low", "medium", "high", "max"])
            self.assertEqual(by_id["claude"]["default_effort"], "medium")
            self.assertEqual(by_id["codex"]["default_effort"], "high")
            self.assertEqual(by_id["codex"]["models"][0]["efforts"], ["low", "high"])
            self.assertEqual(by_id["codex"]["models"][0]["default_effort"], "low")
            self.assertIn("xhigh", by_id["agy"]["efforts"])
            self.assertIn("demo-claude-model", [m["id"] for m in by_id["claude"]["models"]])
            self.assertEqual(by_id["codex"]["default_model"], "gpt-demo-sol")
            self.assertEqual([m["id"] for m in by_id["codex"]["models"]], ["gpt-demo-sol"])
            self.assertEqual([m["id"] for m in by_id["agy"]["models"]], ["test-model-high", "test-model-fast"])

    def test_role_preferences_are_optional(self):
        self.assertEqual(normalize_role({"id":"a"})["runner"], "current")
        with self.assertRaises(ValueError):
            normalize_role({"id":"a","effort":"--invalid"})


class TestLifecycle(ProjectTestCase):
    def test_cli_entry_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            init_project(root)
            seed_project(root)
            env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1]))
            proc = subprocess.run(
                [sys.executable, "-m", "gnf", "flow", "validate", str(root / ".gnf/Flow/standard.json")],
                cwd=root,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertTrue(json.loads(proc.stdout)["valid"])


if __name__ == "__main__":
    unittest.main()
