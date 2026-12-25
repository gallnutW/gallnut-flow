from __future__ import annotations

import argparse
import sys
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from gnf.flows.entrypoint import install_root_guide, sync_skills
from gnf.flows.skills import skills_dir
from gnf.flows.store import checked, lock, resource_dir
from gnf.project.context import project_root


def ignore_workspace(root: Path, names: list[str]) -> None:
    path = checked(root / ".gitignore")
    data = path.read_bytes() if path.exists() else b""
    existing = data.splitlines()
    rules = [f"/{name}".encode() for name in names]
    missing = [rule for rule in rules if rule not in existing]
    if not missing:
        return
    newline = b"\r\n" if b"\r\n" in data else b"\n"
    with path.open("ab") as file:
        if data and not data.endswith(b"\n"):
            file.write(newline)
        file.write(newline.join(missing) + newline)


def init_entrypoint(root: Path) -> None:
    path = root / "AGENTS.md"
    new = not path.exists() and not path.is_symlink()
    ignore_workspace(root, [".gnf/", path.name] if new else [".gnf/"])
    if path.is_symlink():
        print(f"跳过符号链接 {path.name}", file=sys.stderr)
    elif install_root_guide(path):
        print("CREATE" if new else "APPEND", path.name)


def init_project(root: Path) -> int:
    created = []
    with lock(root):
        checked(root / ".gnf")
        init_entrypoint(root)
        for directory in (resource_dir(root, "roles"), skills_dir(root), checked(root / ".gnf/Tasks")):
            if not directory.exists():
                directory.mkdir(parents=True)
                created.append(directory.relative_to(root))
        entries = sync_skills(root)
    if created:
        for item in created:
            print("CREATE", item)
    else:
        print("项目配置已就绪")
    for path in entries.values():
        print("SKILL", path)
    return 0


FLOW_ALIASES = {
    "start": "登记需求与工作流快照",
    "resume": "只读查看断点、阅读顺序和已有产物",
    "progress": "记录当前事件的进度与下一步",
    "next": "读取可执行事件和交接路径",
    "status": "查看任务进度",
    "complete": "提交事件交接文档",
    "approve": "记录人工通过",
    "reject": "记录人工退回",
}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="gnf", description="Gallnut Flow · 极简任务/状态/角色/事件工作流")
    try:
        release = version("gallnut-flow")
    except PackageNotFoundError:
        release = "dev"
    parser.add_argument("--version", action="version", version="gnf " + release)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("flow", help="任务、状态、角色与事件 CLI")
    for name, help_text in FLOW_ALIASES.items():
        sub.add_parser(name, help=help_text)
    completion = sub.add_parser("completion", help="输出 Shell 自动补全脚本")
    completion.add_argument("shell", choices=("bash", "zsh", "fish"))
    init = sub.add_parser("init", help="初始化项目并在交互终端打开控制台")
    init.add_argument("--console", action=argparse.BooleanOptionalAction, help="强制打开或跳过控制台")
    init.add_argument("--port", "-p", type=int, default=4174, help="控制台端口")
    console = sub.add_parser("console", help="启动本机控制台")
    console.add_argument("--port", "-p", type=int, default=4174, help="监听端口（默认 4174）")
    return parser


def flow_args(argv: list[str]) -> list[str] | None:
    if argv and argv[0] == "flow":
        return argv[1:]
    if argv and argv[0] in FLOW_ALIASES:
        return ["record", *argv[1:]] if argv[0] == "start" else argv
    return None


def run(argv: list[str]) -> int:
    if argv and argv[0] == "--complete":
        from gnf.completion import complete

        complete(argv[1:])
        return 0
    forwarded = flow_args(argv)
    if forwarded is not None:
        from gnf.flows.cli import main as flow_main

        return flow_main(forwarded)
    args = build_parser().parse_args(argv)
    if args.command == "completion":
        from gnf.completion import SCRIPTS

        print(SCRIPTS[args.shell])
        return 0
    root = project_root(optional=True)
    if args.command == "init":
        init_project(root)
        if args.console is False or (args.console is None and not (sys.stdin.isatty() and sys.stdout.isatty())):
            print("运行 gnf console 打开工作流编辑器")
            return 0
        from gnf.console import serve

        return serve(root, args.port, open_browser=True)
    if args.command == "console":
        from gnf.console import serve

        return serve(root, args.port)
    return 1


def main() -> int:
    try:
        return run(sys.argv[1:])
    except (ValueError, OSError) as exc:
        print(f"gnf: {exc}", file=sys.stderr)
        return 1
