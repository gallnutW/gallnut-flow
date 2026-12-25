"""CLI commands for managing tasks, flows, roles, skills, agents, and events."""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from pathlib import Path
from urllib.parse import quote

from gnf.project.context import project_root

from .entrypoint import sync_skills
from .service import request
from .store import ident, lock, parse_json, task_name
from .tasks import next_steps, save_task, task_action


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="gnf flow", description="任务、状态、角色、技能与事件命令行")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("list", help="列出所有任务")
    for kind in ("flows", "roles"):
        listing = sub.add_parser(kind, help="列出工作流或角色")
        listing.add_argument("--scope", choices=("project", "global"), help="只查看指定范围")
    save = sub.add_parser("save", help="从 JSON 文件保存角色或工作流")
    save.add_argument("kind", choices=("roles", "flows"))
    save.add_argument("file", type=Path)
    save.add_argument("--global", dest="shared", action="store_true", help="保存为全局配置")
    sub.add_parser("skills", help="列出项目技能")
    sub.add_parser("agents", help="检索本机可用 Agent 与模型")
    sub.add_parser("show", help="查看任务详情").add_argument("id")
    sub.add_parser("events", help="查看任务事件流").add_argument("id")
    sub.add_parser("validate", help="校验流程 JSON 文件").add_argument("file", type=Path)

    sub.add_parser("sync", help="重新生成项目工作流 Skills")
    for cmd in ("next", "status", "resume"):
        sub.add_parser(cmd, help="读取任务进度和可执行事件").add_argument("id")
    create = sub.add_parser("record", help="登记新任务，不启动 Agent")
    create.add_argument("--name", "--id", help="任务名称，也是 .gnf/Tasks 下的目录名")
    create.add_argument("flow")
    req_group = create.add_mutually_exclusive_group(required=True)
    req_group.add_argument("--requirement")
    req_group.add_argument("--requirement-file", type=Path)

    sub.add_parser("start", help="记录已有任务的入口状态").add_argument("id")
    for cmd, desc in (
        ("progress", "记录当前工作和中断后如何继续"),
        ("complete", "提交角色事件的 Markdown 交接"),
        ("approve", "记录人工确认"),
        ("reject", "记录人工退回"),
    ):
        p = sub.add_parser(cmd, help=desc)
        p.add_argument("id")
        p.add_argument("--event", required=True)
        p.add_argument("--round", type=int, required=cmd == "progress", help="校验事件轮次")
        if cmd == "complete":
            p.add_argument("--file", type=Path, help="指定交接 Markdown，- 表示标准输入")
        if cmd == "progress":
            p.add_argument("--note", dest="comment", required=True, help="已做、正在做、下一步和相关文件")
        else:
            p.add_argument("--comment", default="")

    return parser


def task_key(value: str) -> str:
    return task_name(value.removeprefix("./").removeprefix(".gnf/Tasks/").removesuffix("/"))


def main(argv: list[str]) -> int:
    args = build_parser().parse_args(argv)
    root = project_root(optional=True)
    cmd = args.command
    if hasattr(args, "id"):
        key = task_key(args.id)
        url = "/api/tasks/" + quote(key, safe="")

    if cmd in ("next", "status", "resume"):
        result = request(root, "GET", url + "/next")
    elif cmd == "sync":
        with lock(root):
            result = sync_skills(root)
    elif cmd == "list":
        result = request(root, "GET", "/api/tasks")
    elif cmd in ("flows", "roles"):
        suffix = f"?scope={args.scope}" if args.scope else ""
        result = request(root, "GET", f"/api/{cmd}{suffix}")
    elif cmd == "save":
        data = parse_json(args.file.read_text(encoding="utf-8"))
        key = ident(data.get("id"))
        scope = "global" if args.shared else "project"
        result = request(root, "PUT", f"/api/{args.kind}/{key}?scope={scope}", data)
    elif cmd == "skills":
        result = request(root, "GET", "/api/skills")
    elif cmd == "agents":
        result = request(root, "GET", "/api/agents?refresh=1")
    elif cmd == "show":
        result = request(root, "GET", url)
    elif cmd == "events":
        result = request(root, "GET", url + "/events")
    elif cmd == "validate":
        data = parse_json(args.file.read_text(encoding="utf-8"))
        result = request(root, "POST", "/api/flows/validate", data)
    elif cmd == "record":
        key = args.name if args.name is not None else "task-" + uuid.uuid4().hex[:12]
        req = (
            args.requirement if args.requirement is not None else args.requirement_file.read_text(encoding="utf-8")
        )
        with lock(root):
            save_task(
                root,
                {
                    "name": key,
                    "workflow": args.flow,
                    "requirement": req,
                },
            )
            task_action(root, key, {"action": "start"})
            result = next_steps(root, key)
    else:
        payload = {
            "action": cmd,
            "event": getattr(args, "event", ""),
            "comment": getattr(args, "comment", ""),
            "round": getattr(args, "round", None),
        }
        if cmd == "complete" and args.file:
            if str(args.file) == "-":
                payload["markdown"] = sys.stdin.read()
            else:
                if args.file.suffix.lower() != ".md":
                    raise ValueError("请指定 Markdown（.md）交接文件")
                payload["markdown"] = args.file.read_text(encoding="utf-8")
        with lock(root):
            task_action(root, key, payload)
            result = next_steps(root, key)

    print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(cmd == "validate" and not result["valid"])
