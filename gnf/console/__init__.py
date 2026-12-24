"""Loopback-only HTTP server for the simplified Gallnut Flow console."""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from gnf.flows.service import request
from gnf.flows.store import LIMIT, Conflict

from .author import author, available_agents, create_with_roles

HERE = Path(__file__).resolve().parent
STATIC_FILES = {
    "/": ("index.html", "text/html"),
    "/style.css": ("style.css", "text/css"),
    "/flow-canvas.js": ("flow-canvas.js", "text/javascript"),
    **{f"/{name}.js": (f"{name}.js", "text/javascript") for name in ("app", "ui", "workflows", "author", "roles", "tasks")},
    "/sc.woff2": ("sc.woff2", "font/woff2"),
}


# A tool reinstall can replace files while this process still runs the old API.
STATIC = {route: ((HERE / name).read_bytes(), mime) for route, (name, mime) in STATIC_FILES.items()}


class Handler(BaseHTTPRequestHandler):
    def reply(self, status: int, obj, mime: str = "application/json") -> None:
        raw = obj if isinstance(obj, bytes) else json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", f"{mime}; charset=utf-8")
        if status == 405:
            self.send_header("Allow", ", ".join(self.task_methods()))
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
        )
        self.end_headers()
        self.wfile.write(raw)

    def task_methods(self) -> tuple[str, ...]:
        path = urlsplit(self.path).path
        if path == "/api/tasks":
            return ("GET", "POST")
        if path.count("/") == 3 and not path.endswith("/"):
            return ("GET", "DELETE")
        return ("GET",)

    def handle_request(self) -> None:
        host = f"127.0.0.1:{self.server.server_port}"
        origin = f"http://{host}"
        if self.headers.get("Host") != host:
            return self.reply(403, {"error": "仅允许本机同源访问"})
        req_path = urlsplit(self.path).path
        if self.command == "GET" and req_path in STATIC:
            content, mime = STATIC[req_path]
            return self.reply(200, content, mime)
        if (
            self.headers.get("Origin", origin) != origin
            or self.headers.get("Sec-Fetch-Site", "none") not in ("none", "same-origin")
            or self.headers.get("X-GNF-Console") != "1"
        ):
            return self.reply(403, {"error": "需要控制台同源请求头"})
        if (
            req_path == "/api/tasks" or req_path.startswith("/api/tasks/")
        ) and self.command not in self.task_methods():
            return self.reply(405, {"error": "控制台仅允许创建、删除和查看任务，进度由 Agent 会话记录"})
        try:
            body = None
            if self.command in ("POST", "PUT"):
                if self.headers.get("Origin") != origin or self.headers.get_content_type() != "application/json":
                    return self.reply(403, {"error": "需要同源 JSON 请求"})
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= LIMIT:
                    return self.reply(413, {"error": "无效的请求长度"})
                body = json.loads(self.rfile.read(size))
                if not isinstance(body, dict):
                    raise ValueError("请求体必须是 JSON 对象")
            elif self.command == "DELETE" and self.headers.get("Origin", origin) != origin:
                return self.reply(403, {"error": "拒绝跨源删除"})
            if req_path == "/api/workflow-agents" and self.command == "GET":
                return self.reply(200, available_agents())
            if req_path == "/api/workflow-create" and self.command == "POST":
                return self.reply(200, create_with_roles(self.server.root, body))
            if req_path == "/api/workflow-chat" and self.command == "POST":
                return self.reply(200, author(self.server.root, body))
            if self.path.startswith("/api/"):
                result = request(self.server.root, self.command, self.path, body)
                if result is not None:
                    return self.reply(200, result)
            return self.reply(404, {"error": "未知接口"})
        except Conflict as exc:
            return self.reply(409, {"error": str(exc)})
        except (ValueError, OSError, RecursionError) as exc:
            return self.reply(400, {"error": str(exc)})
        except (TypeError, AttributeError, KeyError) as exc:
            return self.reply(400, {"error": f"数据格式错误：{exc}"})

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = handle_request

    def log_message(self, *args) -> None:
        pass


def serve(root: Path, port: int = 4174, *, open_browser: bool = False) -> int:
    if not 0 <= port <= 65535:
        raise ValueError("端口应在 0 到 65535 之间")
    with ThreadingHTTPServer(("127.0.0.1", port), Handler) as server:
        server.root = root.resolve()
        print(
            f"Gallnut Flow 控制台 · {server.root}\nhttp://127.0.0.1:{server.server_port}/  仅本机访问，Ctrl+C 停止",
            flush=True,
        )
        if open_browser:
            import threading
            import webbrowser

            url = f"http://127.0.0.1:{server.server_port}/#flows"
            threading.Thread(target=webbrowser.open, args=(url,), daemon=True).start()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0
