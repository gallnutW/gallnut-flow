"""Manage task directories, metadata, revisions and workflow definitions."""

from __future__ import annotations

import unicodedata
import uuid
from pathlib import Path

from .. import documents
from ..entrypoint import render_task_guide
from ..graph import validate_flow
from ..store import (
    Conflict,
    checked,
    digest,
    dump_json,
    ident,
    list_resources,
    load_resource,
    parse_json,
    read_text,
    remove_dir,
    task_name,
    task_path,
    write_text,
)
from .journal import Journal


def load_task(base: Path) -> dict:
    data = parse_json(read_text(base / "task.json"))
    if data.get("id") != base.name:
        raise ValueError("任务 ID 与目录名不匹配")
    return {
        "id": data["id"],
        "name": str(data.get("name") or data["id"]),
        "workflow": ident(data["workflow"]),
        "instance": data.get("instance", ""),
        "requirement": str(data.get("requirement") or ""),
    }


def _validate_task_flow(root: Path, flow_id: str) -> tuple[dict, dict[str, dict]]:
    flow = load_resource(root, "flows", flow_id)
    roles = {r["id"]: r for r in list_resources(root, "roles") if "error" not in r}
    errors = validate_flow(flow, set(roles))
    if errors:
        raise ValueError("；".join(e["message"] for e in errors))
    return flow, {e["role"]: roles[e["role"]] for e in flow["events"].values() if e["type"] == "role"}


def load_definition(root: Path, base: Path, data: dict, state: dict) -> tuple[dict, dict]:
    """A running task keeps the workflow and roles it started with."""
    path = checked(base / "Runtime/definition.json")
    if state.get("documents") or (state["status"] != "draft" and state["handoffs"]):
        if not path.is_file():
            raise ValueError(f"缺少原工作流快照 .gnf/Tasks/{base.name}/Runtime/definition.json，请从项目历史恢复")
        saved = parse_json(read_text(path))
        if not isinstance(saved.get("roles"), dict) or not isinstance(saved.get("flow"), dict):
            raise ValueError("原工作流快照格式错误，请从项目历史恢复 Runtime/definition.json")
        return saved["flow"], saved["roles"]
    return _validate_task_flow(root, data["workflow"])


def save_task(root: Path, data: dict) -> str:
    tid = task_name(data.get("name", data.get("id")))
    if "id" in data and data["id"] != tid:
        raise ValueError("请直接使用任务名称作为目录名，无需另设 ID")
    flow_id = ident(data.get("workflow"))
    requirement = data.get("requirement")
    if not isinstance(requirement, str) or not requirement.strip():
        raise ValueError("请填写任务说明")
    requirement = requirement.strip()
    flow, roles = _validate_task_flow(root, flow_id)
    base = task_path(root, tid)
    base.parent.mkdir(parents=True, exist_ok=True)

    def normalized(name: str) -> str:
        return unicodedata.normalize("NFC", name.casefold())

    for entry in base.parent.iterdir():
        if normalized(entry.name) == normalized(tid):
            raise Conflict(f"任务或目录「{entry.name}」已存在，请换一个名称")
        # Older versions allowed a display name distinct from the directory ID.
        if entry.is_symlink() or not (entry / "task.json").is_file():
            continue
        try:
            existing = load_task(entry)
        except (OSError, ValueError, KeyError):
            continue
        if normalized(existing["name"]) == normalized(tid):
            raise Conflict(f"「{tid}」已被 .gnf/Tasks/{entry.name} 使用，请换一个名称")
    base.mkdir()
    try:
        for sub in ("Runtime", "Events", "Logs", "States"):
            (base / sub).mkdir()
        write_text(
            base / "task.json",
            dump_json(
                {
                    "id": tid,
                    "name": tid,
                    "workflow": flow_id,
                    "requirement": requirement,
                    "instance": uuid.uuid4().hex,
                }
            ),
        )
        write_text(base / "task.md", requirement + "\n")
        write_text(base / "AGENTS.md", render_task_guide(tid, flow_id))
        write_text(base / "Runtime/definition.json", dump_json({"flow": flow, "roles": roles}))
        documents.initialize(base, flow, roles)
        journal = Journal(base)
        journal.state["documents"] = True
        journal.record("task-created", message=f"登记需求，关联流程「{flow_id}」")
    except Exception:
        remove_dir(base)
        raise
    return tid


def task_revision(data: dict, state: dict) -> str:
    return digest([data, state["seq"]])


def delete_task(root: Path, key: str, revision: str | None) -> dict:
    base = task_path(root, key)
    # Only an existing task with matching metadata may be removed.
    data = load_task(base)
    if revision is not None and task_revision(data, Journal(base).state) != revision:
        raise Conflict("任务记录已变化，请核对最新状态后再删除")
    remove_dir(base)
    return {"deleted": f".gnf/Tasks/{key}"}
