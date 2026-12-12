import argparse
from importlib.metadata import version
import os
from pathlib import Path
import sys

from gnf.core import dispatch, task, wf
from gnf.adapters.claude import hooks
from gnf.project.context import project_root


def run(argv):
    handlers = {"task": task.main, "dispatch": dispatch.main, "hook": hooks.main}
    if argv and argv[0] in handlers:
        return handlers[argv[0]](argv[1:])
    parser = argparse.ArgumentParser(prog="gnf", description="Gallnut Flow 多模型开发工作流")
    parser.add_argument("--version", action="version", version="gnf " + version("gallnut-flow"))
    sub = parser.add_subparsers(dest="command", required=True)
    for name in handlers:
        sub.add_parser(name)
    init = sub.add_parser("init", help="接入当前项目")
    init.add_argument("--dry-run", action="store_true", help="仅预览文件变更")
    sub.add_parser("doctor", help="检查配置与执行器")
    demo = sub.add_parser("illustrate", help="启动工作流示例服务")
    demo.add_argument("--host", "-H", default=os.getenv("HOST") or "127.0.0.1")
    demo.add_argument("--port", "-p", type=int, default=os.getenv("PORT") or "4173")
    args = parser.parse_args(argv)
    if args.command == "illustrate":
        if not 1 <= args.port <= 65535:
            demo.error("端口应在 1 到 65535 之间")
        package = Path(__file__).resolve().parent
        server = package / "workflow_example/server.mjs"
        if not server.exists():  # editable installation
            server = package.parent / "workflow_example/server.mjs"
        os.environ["GNF_ROOT"] = str(project_root(optional=True))
        os.environ["GNF_PYTHON"] = sys.executable
        os.execlp("node", "node", str(server), "--host", args.host, "--port", str(args.port))
    from gnf.adapters.claude.installer import install
    from gnf.project.doctor import check
    root = project_root()
    if args.command == "init":
        install(root, args.dry_run)
        if args.dry_run:
            return 0
    return check(root)


def main():
    try:
        return run(sys.argv[1:])
    except (ValueError, OSError, wf.WFError) as exc:
        print(f"gnf: {exc}", file=sys.stderr)
        return 1
