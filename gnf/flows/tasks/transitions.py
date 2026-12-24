"""Apply task actions, advance eligible events and handle rework."""

from __future__ import annotations

import uuid
from pathlib import Path

from .. import documents
from ..graph import as_list, build_plan, ordered_events
from ..store import Conflict, checked, digest, ident, now_iso, read_text, task_path, write_text
from .journal import Journal
from .repository import load_definition, load_task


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
        links = [f"- .gnf/Tasks/{base.name}/{state['handoffs'][sid]}" for sid in as_list(edge["from"])]
        content = f"# {edge['name']} · 已通过\n\n{comment}\n\n## 已确认的交接文件\n\n" + "\n".join(links) + "\n"
    if content is None:
        if not path.is_file():
            raise ValueError(f"请先写入 .gnf/Tasks/{base.name}/{path.relative_to(base)} 或使用 --file 指定 Markdown")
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
    flow, _ = load_definition(root, base, data, state)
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
                    raise Conflict(f"必读 Markdown 缺失或为空：.gnf/Tasks/{key}/{path}")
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
