"""Task storage, append-only event journal, and state transitions."""

from __future__ import annotations

import json
import os
import unicodedata
import uuid
from copy import deepcopy
from pathlib import Path

from . import documents
from .entrypoint import render_task_guide, skill_path
from .graph import as_list, build_plan, ordered_events, validate_flow
from .skills import list_skills
from .store import (
    Conflict,
    checked,
    digest,
    dump_json,
    encode_json,
    ident,
    list_resources,
    load_resource,
    now_iso,
    parse_json,
    read_text,
    remove_dir,
    task_name,
    task_names,
    task_path,
    write_text,
)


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


def read_events(base: Path, after: int = 0, offset: int = 0):
    path = checked(base / "Logs/events.jsonl")
    if not path.is_file():
        return
    with path.open("rb") as fh:
        fh.seek(offset)
        for line in fh:
            if not line.endswith(b"\n"):
                break
            event = json.loads(line)
            if event["seq"] > after:
                yield event, fh.tell()


def public_event(event: dict) -> dict:
    return {k: v for k, v in event.items() if k != "changes"}


class Journal:
    def __init__(self, base: Path):
        self.base = base
        self.snapshot = checked(base / "Runtime/state.json")
        self.state = {
            "seq": 0,
            "offset": 0,
            "status": "draft",
            "handoffs": {},
            "reached": {},
            "steps": {},
            "artifacts": {},
            "error": "",
        }
        # Only complete journal entries count. A missing or damaged cache is
        # reconstructed in memory, even when the reader is the web console.
        if self.snapshot.is_file():
            try:
                saved = parse_json(read_text(self.snapshot))
            except ValueError:
                saved = {}
            if (
                self.state.keys() <= saved.keys()
                and all(isinstance(saved[k], type(v)) for k, v in self.state.items())
                and saved["offset"] > 0
                and saved["seq"] > 0
            ):
                self.state.update(saved)
        for event, offset in read_events(base, self.state["seq"], self.state["offset"]):
            if event["seq"] != self.state["seq"] + 1:
                raise ValueError("运行事件序号中断")
            self.state.update(event.get("changes", {}), seq=event["seq"], offset=offset)
        self.previous = deepcopy(self.state)

    def record(
        self,
        event_type: str,
        *,
        cat: str = "task",
        event: str = "",
        state: str = "",
        role: str = "",
        runner: str = "",
        model: str = "",
        message: str = "",
        error: str = "",
        artifact: str = "",
    ) -> dict:
        s = self.state
        changes = {k: v for k, v in s.items() if self.previous.get(k) != v}
        record = {
            "seq": s["seq"] + 1,
            "time": now_iso(),
            "task": self.base.name,
            "cat": cat,
            "type": event_type,
            "event": event,
            "state": state,
            "role": role,
            "runner": runner,
            "model": model,
            "message": message,
            "error": error,
            "artifact": artifact,
            "changes": changes,
        }
        log = checked(self.base / "Logs/events.jsonl")
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("a+b") as fh:
            if fh.tell() < s["offset"]:
                raise ValueError("运行事件文件损坏")
            fh.truncate(s["offset"])
            fh.write((encode_json(record) + "\n").encode("utf-8"))
            fh.flush()
            os.fsync(fh.fileno())
            s["seq"] = record["seq"]
            s["offset"] = fh.tell()
        write_text(self.snapshot, encode_json(s))
        self.previous = deepcopy(s)
        return public_event(record)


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
    flow, _ = _definition(root, base, load_task(base), Journal(base).state)
    return documents.node_documents(base, flow, kind, node)


def _validate_task_flow(root: Path, flow_id: str) -> tuple[dict, dict[str, dict]]:
    flow = load_resource(root, "flows", flow_id)
    roles = {r["id"]: r for r in list_resources(root, "roles") if "error" not in r}
    errors = validate_flow(flow, set(roles))
    if errors:
        raise ValueError("；".join(e["message"] for e in errors))
    return flow, {e["role"]: roles[e["role"]] for e in flow["events"].values() if e["type"] == "role"}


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
            raise Conflict(f"「{tid}」已被 Tasks/{entry.name} 使用，请换一个名称")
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


def delete_task(root: Path, key: str, revision: str | None) -> dict:
    base = task_path(root, key)
    # Only an existing task with matching metadata may be removed.
    load_task(base)
    if revision is not None and task_detail(root, key, brief=True)["revision"] != revision:
        raise Conflict("任务记录已变化，请核对最新状态后再删除")
    remove_dir(base)
    return {"deleted": f"Tasks/{key}"}


def task_detail(root: Path, key: str, brief: bool = False) -> dict:
    base = task_path(root, key)
    if not base.is_dir():
        raise ValueError(f"找不到任务 {key}")
    data = load_task(base)
    state = Journal(base).state
    info = {
        "id": data["id"],
        "name": data["name"],
        "workflow": data["workflow"],
        "status": state["status"],
        "seq": state["seq"],
        "revision": digest([data, state["seq"]]),
        "in_progress": [eid for eid, step in state["steps"].items() if step["status"] == "in_progress"],
    }
    if brief:
        return info
    if checked(base / "task.md").is_file():
        data["requirement"] = read_text(base / "task.md")
    try:
        flow, roles = _definition(root, base, data, state)
    except (ValueError, OSError) as exc:
        flow, roles = None, {}
        state["error"] = str(exc)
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


def reset_branch(state: dict, plan: dict[str, dict], roots: list[str], feedback: str) -> set[str]:
    affected = set(roots)
    while True:
        before = len(affected)
        for eid, edge in plan.items():
            if affected.intersection(edge["deps"]):
                affected.add(eid)
        if len(affected) == before:
            break
    for eid in affected:
        old = state["steps"].get(eid, {})
        state["reached"].pop(plan[eid]["state"], None)
        state["handoffs"].pop(plan[eid]["state"], None)
        state["steps"][eid] = {
            "status": "pending",
            "round": int(old.get("round", 0)) + 1,
            "output": "",
            "error": "",
            "feedback": feedback if eid in roots else "",
        }
    for meta in state["artifacts"].values():
        if meta["event"] in affected:
            meta["expired"] = True
    return affected


def _definition(root: Path, base: Path, data: dict, state: dict) -> tuple[dict, dict]:
    """A running task keeps the workflow and roles it started with."""
    path = checked(base / "Runtime/definition.json")
    if state.get("documents") or (state["status"] != "draft" and state["handoffs"]):
        if not path.is_file():
            raise ValueError(f"缺少原工作流快照 Tasks/{base.name}/Runtime/definition.json，请从项目历史恢复")
        saved = parse_json(read_text(path))
        if not isinstance(saved.get("roles"), dict) or not isinstance(saved.get("flow"), dict):
            raise ValueError("原工作流快照格式错误，请从项目历史恢复 Runtime/definition.json")
        return saved["flow"], saved["roles"]
    return _validate_task_flow(root, data["workflow"])


def sync_task_documents(root: Path) -> None:
    """Upgrade the numbered Markdown files from pre-0.8 tasks on explicit CLI sync."""
    for key in task_names(root):
        base = task_path(root, key)
        journal = Journal(base)
        state = journal.state
        if state.get("documents") or (state["status"] != "draft" and not state["handoffs"]):
            continue
        data = load_task(base)
        flow, roles = _definition(root, base, data, state)
        if state["status"] == "draft":
            write_text(base / "Runtime/definition.json", dump_json({"flow": flow, "roles": roles}))
        documents.initialize(base, flow, roles)
        # Keep old revisions outside States. Only move paths produced by the old
        # journal, plus an unsubmitted draft for the currently active round.
        previous = {}
        for meta in state["artifacts"].values():
            sid = flow["events"][meta["event"]]["to"]
            path = Path(meta["path"])
            if path.parent == Path("States") / ident(sid) and path.suffix == ".md" and path.stem.isdecimal():
                previous[str(path)] = meta
        for eid, step in state["steps"].items():
            if step["status"] in ("ready", "in_progress"):
                sid = flow["events"][eid]["to"]
                draft = f"States/{ident(sid)}/{int(step['round'])}.md"
                if checked(base / draft).is_file():
                    previous[draft] = None
        for old, meta in previous.items():
            original = checked(base / old)
            archive = checked(base / "Logs/Handoffs" / old)
            if not original.is_file():
                continue
            if archive.exists() and read_text(archive) != read_text(original):
                raise Conflict(f"已有不同的历史说明：{archive}")
            write_text(archive, read_text(original))
            if meta is not None and meta.get("expired"):
                meta["path"] = str(archive.relative_to(base))
                continue
            target = documents.handoff(original.parent.name)
            text = read_text(original)
            for sid, link in state["handoffs"].items():
                if link in previous:
                    text = text.replace(f"Tasks/{key}/{link}", f"Tasks/{key}/{documents.handoff(sid)}")
            if documents.present(base / target) and read_text(base / target) != text:
                raise Conflict(f"请核对新旧产物说明：Tasks/{key}/{target}")
            write_text(base / target, text)
            if meta is not None:
                meta.update(path=target, digest=digest(text.encode()))
        state["handoffs"] = {sid: documents.handoff(sid) for sid in state["handoffs"]}
        state["documents"] = True
        journal.record("task-documents-upgraded", message="更新事件说明和状态交接路径")
        for old in previous:
            original = checked(base / old)
            archive = checked(base / "Logs/Handoffs" / old)
            if original.is_file() and archive.is_file() and original.read_bytes() == archive.read_bytes():
                original.unlink()


def _ready(root: Path, base: Path, flow: dict, roles: dict, state: dict) -> list[dict]:
    if (
        not state.get("documents")
        or state["status"] not in ("running", "waiting", "paused")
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
    flow, roles = _definition(root, base, data, state)
    if not state.get("documents"):
        raise Conflict("请先运行 gnf flow sync 为旧任务生成 Markdown 说明")
    ready = _ready(root, base, flow, roles, state)
    skill = skill_path(root, data["workflow"])
    return {
        "id": key,
        "completed": [eid for eid, step in state["steps"].items() if step["status"] == "succeeded"],
        "workflow": data["workflow"],
        "status": state["status"],
        "workflow_skill": str(skill.relative_to(root)) if skill.is_file() else None,
        "task_file": f"Tasks/{key}/task.md",
        "ready": ready,
        "handoffs": {sid: f"Tasks/{key}/{path}" for sid, path in state["handoffs"].items()},
        "error": state["error"],
    }


def _advance(journal: Journal, flow: dict, plan: dict) -> None:
    """Expose eligible events to the caller. No execution or polling occurs here."""
    state = journal.state
    if flow["terminal"] in state["reached"]:
        state["status"] = "succeeded"
        return
    for eid, edge in plan.items():
        step = state["steps"][eid]
        if step["status"] != "pending" or not all(s in state["reached"] for s in as_list(edge["from"])):
            continue
        step["status"] = "waiting" if edge["type"] == "human" else "ready"
    state["status"] = (
        "running" if any(s["status"] in ("ready", "in_progress") for s in state["steps"].values()) else "waiting"
    )


def _handoff(journal: Journal, edge: dict, content: str | None, comment: str) -> str:
    base, state = journal.base, journal.state
    path = checked(base / documents.handoff(edge["to"]))
    if edge["type"] == "human":
        links = [f"- Tasks/{base.name}/{state['handoffs'][sid]}" for sid in as_list(edge["from"])]
        content = f"# {edge['name']} · 已通过\n\n{comment}\n\n## 已确认的交接文件\n\n" + "\n".join(links) + "\n"
    if content is None:
        if not path.is_file():
            raise ValueError(f"请先写入 Tasks/{base.name}/{path.relative_to(base)} 或使用 --file 指定 Markdown")
        content = read_text(path)
    if not isinstance(content, str) or not content.strip():
        raise ValueError("交接 Markdown 不能为空")
    write_text(path, content)
    aid = "a" + uuid.uuid4().hex[:12]
    relative = str(path.relative_to(base))
    state["artifacts"][aid] = {
        "id": aid,
        "event": edge["id"],
        "kind": "handoff",
        "path": relative,
        "time": now_iso(),
        "digest": digest(content.encode()),
        "expired": False,
    }
    state["handoffs"][edge["to"]] = relative
    return aid


def task_action(root: Path, key: str, body: dict) -> None:
    """Record an explicit statement by the caller. Never run or schedule a role."""
    base = task_path(root, key)
    data = load_task(base)
    journal = Journal(base)
    state = journal.state
    op, status = body.get("action"), state["status"]
    eid = str(body.get("event") or "")
    comment = str(body.get("comment") or "").strip()
    if status in ("succeeded", "cancelled"):
        raise Conflict("任务已结束")
    if status != "draft" and not state["handoffs"]:
        raise Conflict("此任务由旧调度器创建，保留原记录。请新建任务使用 Markdown 交接。")
    if not state.get("documents"):
        raise Conflict("请先运行 gnf flow sync 为旧任务生成 Markdown 说明")
    flow, _ = _definition(root, base, data, state)
    plan = build_plan(flow)
    if op == "start":
        if status != "draft":
            raise Conflict("任务已登记，请用 gnf resume 查看进度")
        if not checked(base / "task.md").is_file():
            write_text(base / "task.md", data["requirement"] + "\n")
        initial = flow["initial"]
        state["reached"] = {initial: now_iso()}
        state["handoffs"] = {initial: documents.handoff(initial)}
        number = state.get("next_round", 1)
        state["steps"] = {
            event: {"status": "pending", "round": number, "output": "", "error": "", "feedback": ""}
            for event in ordered_events(flow)
        }
        _advance(journal, flow, plan)
        journal.record("task-started", cat="task", message=f"记录工作流「{flow['name']}」")
        journal.record(
            "state-reached", cat="state", state=initial, message=f"到达入口「{flow['states'][initial]}」"
        )
    elif op in ("progress", "complete", "approve", "reject"):
        if status not in ("running", "waiting", "paused") or eid not in plan:
            raise Conflict("任务或事件当前不可记录")
        edge, step = plan[eid], state["steps"][eid]
        human = edge["type"] == "human"
        if human != (op in ("approve", "reject")):
            raise Conflict("人工事件使用 approve 或 reject，角色事件使用 progress 或 complete")
        valid = ("waiting",) if human else ("ready", "in_progress")
        if step["status"] not in valid or not all(sid in state["reached"] for sid in as_list(edge["from"])):
            raise Conflict("事件已完成或前置状态尚未全部达成，请重新读取 next")
        if body.get("round") is not None and body["round"] != step["round"]:
            raise Conflict("此轮次已过期，请重新读取 next")
        if op != "reject":
            for path in documents.reading_order(edge):
                if not documents.present(base / path):
                    raise Conflict(f"必读 Markdown 缺失或为空：Tasks/{key}/{path}")
        if op == "progress":
            if not comment or len(comment) > 4000:
                raise ValueError("请用 1 到 4000 个字符描述工作进度与下一步")
            step.update(status="in_progress", progress=comment, updated=now_iso())
            state["status"] = "running"
            journal.record(
                "role-progress",
                cat="role",
                event=eid,
                role=edge["role"],
                message=f"「{edge['name']}」第 {step['round']} 轮 · {comment}",
            )
        elif op == "reject":
            affected = reset_branch(state, plan, edge["deps"] or [eid], comment or "人工退回修改")
            for meta in state["artifacts"].values():
                if meta["event"] in affected and meta["path"] == documents.handoff(plan[meta["event"]]["to"]):
                    old = checked(base / meta["path"])
                    archive = f"Logs/Handoffs/{ident(meta['id'])}.md"
                    write_text(base / archive, read_text(old))
                    meta["path"] = archive
            _advance(journal, flow, plan)
            journal.record(
                "human-rejected", cat="human", event=eid, message=f"退回「{edge['name']}」 {comment}".strip()
            )
            for event in affected:
                path = base / documents.handoff(plan[event]["to"])
                if documents.present(path):
                    write_text(path, "")
        else:
            aid = _handoff(journal, edge, body.get("markdown"), comment)
            step.update(status="succeeded", ended=now_iso(), output=aid, comment=comment)
            state["reached"][edge["to"]] = step["ended"]
            _advance(journal, flow, plan)
            journal.record(
                "human-approved" if human else "role-completed",
                cat=edge["type"],
                event=eid,
                role=edge.get("role", ""),
                artifact=aid,
                message=f"{'通过' if human else '完成'}「{edge['name']}」第 {step['round']} 轮 {comment}".strip(),
            )
            journal.record(
                "state-reached",
                cat="state",
                event=eid,
                state=edge["to"],
                message=f"到达「{flow['states'][edge['to']]}」",
            )
            if state["status"] == "succeeded":
                journal.record("task-succeeded", cat="task", message="任务完成")
    else:
        raise ValueError(f"不支持的操作：{op}")
