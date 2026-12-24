"""Shared REST-style service layer for both the web console and gnf flow CLI."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from .agents import discover_agents
from .entrypoint import skill_name, sync_skills
from .graph import validate_flow
from .skills import (
    delete_skill,
    ensure_new_skill,
    import_project_skill,
    inspect_project,
    list_skills,
    load_skill,
    read_project_file,
    save_skill,
    skills_dir,
)
from .store import (
    Conflict,
    delete_resource,
    digest,
    list_resources,
    load_resource,
    global_dir,
    resource_lock,
    resource_scope,
    resource_dir,
    resource_path,
    save_resource,
    task_path,
)
from .tasks import (
    Journal,
    global_events,
    list_tasks,
    next_steps,
    public_event,
    read_artifact,
    read_events,
    task_detail,
    task_documents,
)


def request(root: Path, method: str, url: str, body: dict | None = None):
    route = urlsplit(url)
    parts = route.path.removeprefix("/api/").split("/")
    if route.netloc or route.scheme or "" in parts:
        return None
    if parts[0] == "tasks" and len(parts) >= 2:
        parts[1] = unquote(parts[1], errors="strict")
    query = parse_qs(route.query)

    # Local agent discovery runs subprocesses; keep it outside the project file lock.
    if method == "GET" and parts == ["agents"]:
        refresh = query.get("refresh", ["0"])[0] in ("1", "true", "yes")
        return discover_agents(refresh=refresh)

    scope = query.get("scope", [None])[0]
    if scope is not None and (parts[0] not in ("roles", "flows") or scope not in ("project", "global")):
        raise ValueError("仅角色与工作流支持 project 或 global 范围")
    target = scope or "project"
    promote = query.get("promote") == ["1"]
    with resource_lock(root, target if method in ("PUT", "DELETE") else "project"):
        if (
            method in ("PUT", "DELETE")
            and len(parts) == 2
            and parts[0] in ("roles", "flows")
            and "revision" in query
        ):
            source = "project" if promote else target
            path = resource_path(root, *parts, source)
            current = digest(load_resource(root, *parts, source)) if path.exists() else "new"
            if current != query["revision"][0]:
                raise Conflict("文件已在其他地方改动。请保留草稿后刷新项目再试。")
        if query.get("create") == ["1"] and len(parts) == 2 and parts[0] == "skills":
            key = (body or {}).get("id") if method == "POST" else parts[1]
            ensure_new_skill(root, key)
        match method, parts:
            case "GET", ["overview"]:
                flows = list_resources(root, "flows")
                roles = list_resources(root, "roles")
                limit = int(query.get("limit", [100])[0])
                return {
                    "project": root.name,
                    "flow_dir": str(resource_dir(root, "flows").relative_to(root)),
                    "global_flow_dir": str(global_dir()),
                    "scopes": {
                        kind: {item["id"]: resource_scope(root, kind, item["id"]) for item in items}
                        for kind, items in (("flows", flows), ("roles", roles))
                    },
                    "skill_dir": str(skills_dir(root).relative_to(root)),
                    "entries": {f["id"]: skill_name(f["id"]) for f in flows if "error" not in f},
                    "flows": flows,
                    "roles": roles,
                    "revisions": {
                        kind: {item["id"]: digest(item) for item in items if "error" not in item}
                        for kind, items in (("flows", flows), ("roles", roles))
                    },
                    "skills": list_skills(root),
                    "tasks": list_tasks(root),
                    "events": global_events(root, limit) if limit else [],
                }
            case "GET", ["project"]:
                return inspect_project(root)
            case "GET", ["project", "file"]:
                rel = query.get("path", [""])[0]
                return read_project_file(root, rel)
            case "GET", ["skills"]:
                return list_skills(root)
            case "POST", ["skills", "import"]:
                payload = body or {}
                return import_project_skill(root, str(payload.get("source") or ""), str(payload.get("id") or ""))
            case "GET", ["skills", key]:
                rel = query.get("file", [""])[0]
                return load_skill(root, key, rel)
            case "PUT", ["skills", key]:
                return save_skill(root, key, body or {})
            case "DELETE", ["skills", key]:
                return delete_skill(root, key)
            case "POST", ["flows", "sync"]:
                return sync_skills(root, include_tasks=False)
            case "GET", ["flows"]:
                return list_resources(root, "flows", scope)
            case "GET", ["flows", key]:
                return load_resource(root, "flows", key, scope)
            case "PUT", ["flows", key]:
                return save_resource(root, "flows", key, body or {}, target, promote=promote)
            case "DELETE", ["flows", key]:
                return delete_resource(root, "flows", key, target)
            case "POST", ["flows", "validate"]:
                available = list_resources(root, "roles", "global" if scope == "global" else None)
                issues = validate_flow(body or {}, {r["id"] for r in available if "error" not in r})
                if scope == "global":
                    for issue in issues:
                        if issue["message"].startswith("找不到角色"):
                            issue["message"] += "，请先将该角色保存为全局角色"
                return {"valid": not issues, "errors": issues}
            case "GET", ["roles"]:
                return list_resources(root, "roles", scope)
            case "GET", ["roles", key]:
                return load_resource(root, "roles", key, scope)
            case "PUT", ["roles", key]:
                return save_resource(root, "roles", key, body or {}, target, promote=promote)
            case "DELETE", ["roles", key]:
                return delete_resource(root, "roles", key, target)
            case "GET", ["tasks"]:
                return list_tasks(root)
            case "GET", ["tasks", key]:
                return task_detail(root, key)
            case "GET", ["tasks", key, "next"]:
                return next_steps(root, key)
            case "GET", ["tasks", key, "events"]:
                after = int(query.get("after", [0])[0])
                return [public_event(e) for e, _ in read_events(task_path(root, key), after)]
            case "GET", ["tasks", key, "documents", kind, node]:
                return task_documents(root, key, kind, node)
            case "GET", ["tasks", key, "artifacts", aid]:
                base = task_path(root, key)
                state = Journal(base).state
                meta, content = read_artifact(base, state, aid)
                return {"meta": meta, "content": content}
            case "GET", ["events"]:
                return global_events(root, int(query.get("limit", [100])[0]))
    return None
