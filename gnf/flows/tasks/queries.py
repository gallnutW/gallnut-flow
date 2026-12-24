"""Read task details, handoffs, activity and the next available steps."""

from __future__ import annotations

from pathlib import Path

from .. import documents
from ..entrypoint import skill_path
from ..graph import as_list, build_plan
from ..skills import list_skills
from ..store import Conflict, checked, digest, ident, read_text, task_names, task_path
from .journal import Journal, public_event, read_events
from .repository import load_definition, load_task, task_revision


def read_artifact(base: Path, state: dict, aid: str) -> tuple[dict, str]:
    meta = state["artifacts"].get(ident(aid))
    if not meta:
        raise ValueError(f"找不到产物 {aid}")
    path = checked(base / meta["path"])
    if not (path.is_relative_to(base / "Logs/Handoffs") or path.is_relative_to(base / "States")):
        raise ValueError("无效产物路径")
    return meta, read_text(path)


def task_documents(root: Path, key: str, kind: str, node: str) -> list[dict]:
    base = task_path(root, key)
    flow, _ = load_definition(root, base, load_task(base), Journal(base).state)
    return documents.node_documents(base, flow, kind, node)


def workflow_position(base: Path, flow: dict, state: dict) -> dict:
    """Keep an input current until every outgoing activity has finished, including joins."""
    reached = state["reached"]
    terminal = flow["terminal"]
    if terminal in reached:
        current = {terminal}
    elif not reached:
        current = {flow["initial"]}
    else:
        current = {
            sid
            for edge in flow["events"].values()
            if edge["to"] not in reached
            for sid in as_list(edge["from"])
            if sid in reached
        }

    states = []
    for sid, fallback in flow["states"].items():
        if sid not in current:
            continue
        path = checked(base / documents.description(sid))
        content = read_text(path).strip() if path.is_file() else ""
        heading, _, body = content.partition("\n")
        title = heading[2:].strip() if heading.startswith("# ") else ""
        states.append({
            "id": sid,
            "name": title or fallback,
            "description": body.strip() if title else content,
            "file": f".gnf/Tasks/{base.name}/{documents.description(sid)}",
            "missing": not content,
            "reached": reached.get(sid),
        })

    # Compatibility for existing CLI clients only. Never used to drive transitions.
    if not reached:
        status = "draft"
    elif terminal in reached:
        status = "succeeded"
    elif any(step["status"] in ("ready", "in_progress") for step in state["steps"].values()):
        status = "running"
    else:
        status = "waiting"
    return {"current_states": states, "status": status, "started": bool(reached), "finished": terminal in reached}


def task_detail(root: Path, key: str, brief: bool = False) -> dict:
    base = task_path(root, key)
    if not base.is_dir():
        raise ValueError(f"找不到任务 {key}")
    data = load_task(base)
    state = Journal(base).state
    try:
        flow, roles = load_definition(root, base, data, state)
        position = workflow_position(base, flow, state)
    except (ValueError, OSError) as exc:
        flow, roles = None, {}
        state["error"] = str(exc)
        position = {"current_states": [], "status": "failed", "started": False, "finished": False}
    info = {
        "id": data["id"],
        "name": data["name"],
        "workflow": data["workflow"],
        **position,
        "seq": state["seq"],
        "revision": task_revision(data, state),
        "in_progress": [eid for eid, step in state["steps"].items() if step["status"] == "in_progress"],
    }
    info["position_revision"] = digest(position)
    if brief:
        for item in position["current_states"]:
            item.pop("description")
        return info
    if checked(base / "task.md").is_file():
        data["requirement"] = read_text(base / "task.md")
    if not state.get("documents"):
        state["error"] = "请运行 gnf flow sync 为旧任务生成 Markdown 说明"
    events = [public_event(e) for e, _ in read_events(base)]
    return {
        **info,
        "data": data,
        "state": state,
        "flow": flow,
        "roles": list(roles.values()),
        "events": events,
        "ready": _ready(root, base, flow, roles, state) if flow else [],
    }


def list_tasks(root: Path) -> list[dict]:
    items = []
    for key in task_names(root):
        try:
            items.append(task_detail(root, key, brief=True))
        except (ValueError, OSError, KeyError) as exc:
            items.append({"id": key, "name": key, "workflow": "", "status": "failed", "error": str(exc)})
    return items


def global_events(root: Path, limit: int = 100) -> list[dict]:
    collected = []
    for key in task_names(root):
        base = task_path(root, key)
        if not (base / "Logs/events.jsonl").is_file():
            continue
        try:
            for event, _ in read_events(base):
                collected.append(public_event(event))
        except (ValueError, OSError):
            continue
    collected.sort(key=lambda e: (e.get("time", ""), e.get("seq", 0)), reverse=True)
    return collected[:limit]


def _ready(root: Path, base: Path, flow: dict, roles: dict, state: dict) -> list[dict]:
    if (
        not state.get("documents")
        or flow["terminal"] in state["reached"]
        or not state["handoffs"]
    ):
        return []
    entries = []
    skills = None
    for eid, edge in build_plan(flow).items():
        step = state["steps"].get(eid, {})
        if step.get("status") not in ("ready", "waiting", "in_progress"):
            continue
        output = checked(base / documents.handoff(edge["to"]))
        role = roles.get(edge.get("role"))
        files, missing = [], []
        if role and role.get("skills"):
            if skills is None:
                skills = {item["id"]: item for item in list_skills(root)}
            for sid in role["skills"]:
                item = skills.get(sid)
                if not item:
                    missing.append(sid)
                elif item["kind"] == "dir":
                    files.append(item["path"] + "/" + item["main_file"])
                else:
                    files.append(item["path"])
        inputs = [str(base.relative_to(root) / state["handoffs"][sid]) for sid in as_list(edge["from"])]
        draft = [str(output.relative_to(root))] if documents.present(output) else []
        required = [str(base.relative_to(root) / path) for path in documents.reading_order(edge)]
        read_first = [*required, *files, *draft]
        entries.append(
            {
                "event": eid,
                "status": step["status"],
                "progress": step.get("progress", ""),
                "updated": step.get("updated", ""),
                "read_first": read_first,
                "event_file": required[0],
                "missing_files": [name for name in required if not documents.present(root / name)],
                "draft": bool(draft),
                "name": edge["name"],
                "type": edge["type"],
                "round": step["round"],
                "prompt": edge.get("prompt", ""),
                "feedback": step.get("feedback", ""),
                "role": role,
                "skill_files": files,
                "missing_skills": missing,
                "from": as_list(edge["from"]),
                "to": edge["to"],
                "inputs": inputs,
                "output": str(output.relative_to(root)),
            }
        )
    return sorted(entries, key=lambda entry: entry["status"] != "in_progress")


def next_steps(root: Path, key: str) -> dict:
    base = task_path(root, key)
    data = load_task(base)
    state = Journal(base).state
    flow, roles = load_definition(root, base, data, state)
    if not state.get("documents"):
        raise Conflict("请先运行 gnf flow sync 为旧任务生成 Markdown 说明")
    ready = _ready(root, base, flow, roles, state)
    skill = skill_path(root, data["workflow"])
    return {
        "id": key,
        "completed": [eid for eid, step in state["steps"].items() if step["status"] == "succeeded"],
        "workflow": data["workflow"],
        **workflow_position(base, flow, state),
        "workflow_skill": str(skill.relative_to(root)) if skill.is_file() else None,
        "task_file": f".gnf/Tasks/{key}/task.md",
        "ready": ready,
        "handoffs": {sid: f".gnf/Tasks/{key}/{path}" for sid, path in state["handoffs"].items()},
        "error": state["error"],
    }
