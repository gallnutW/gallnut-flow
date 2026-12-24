"""Markdown input and output paths for a task's state graph."""

from pathlib import Path

from .graph import as_list, build_plan
from .store import checked, ident, read_text, write_text


def description(sid: str) -> str:
    return f"States/{ident(sid)}/状态说明.md"


def handoff(sid: str) -> str:
    return f"States/{ident(sid)}/产物说明.md"


def instruction(eid: str) -> str:
    return f"Events/{ident(eid)}.md"


def reading_order(edge: dict) -> list[str]:
    paths = [instruction(edge["id"])]
    for sid in as_list(edge["from"]):
        paths.extend([description(sid), handoff(sid)])
    paths.append(description(edge["to"]))
    return paths


def present(path: Path) -> bool:
    return checked(path).is_file() and bool(read_text(path).strip())


def initialize(base: Path, flow: dict, roles: dict) -> None:
    """Materialize the graph without marking any event as started."""
    prefix = f".gnf/Tasks/{base.name}/"
    plan = build_plan(flow)

    def create(path: str, content: str):
        if not checked(base / path).exists():
            write_text(base / path, content)

    for sid, name in flow["states"].items():
        detail = flow.get("state_descriptions", {}).get(sid, "")
        incoming = [e["name"] for e in plan.values() if e["to"] == sid]
        outgoing = [e["name"] for e in plan.values() if sid in as_list(e["from"])]
        text = (
            f"# {name}\n\n"
            + (f"{detail}\n\n" if detail else "")
            + f"- 来源：{'、'.join(incoming) or '任务需求'}\n"
            + f"- 后续事件：{'、'.join(outgoing) or '任务结束'}\n"
        )
        create(description(sid), text)
        initial = f"请先阅读 {prefix}task.md，按其中的需求和资料路径开始工作。\n"
        create(handoff(sid), initial if sid == flow["initial"] else "")

    for eid, edge in plan.items():
        role = roles.get(edge.get("role"), {})
        who = f"由「{role.get('name') or edge.get('role')}」执行。" if role else "由用户确认。"
        if role.get("prompt"):
            who += "\n\n" + role["prompt"]
        prompt = edge.get("prompt") or edge["name"]
        inputs = "\n".join(f"- {prefix}{path}" for path in reading_order(edge)[1:])
        output = prefix + handoff(edge["to"])
        title = " / ".join([*edge.get("parent_path", []), edge["name"]])
        text = f"""# {title}

{who}

## 本次工作

{prompt}

## 执行前必读

{inputs}

逐项阅读，按各前置状态的产物说明找到并核对实际资料。缺少必读文件时停止并报告。

## 交接

目标状态为「{flow["states"][edge["to"]]}」。交接文件为 `{output}`。

"""
        if edge["type"] == "human":
            text += "展示待审内容，等待用户明确决定。通过后用 gnf approve 记录意见，退回时用 gnf reject 记录修改要求。\n"
        else:
            text += (
                "在交接文件中写明结果、文件位置、使用方法、验证情况和下一步。"
                "产物保留在项目原位。\n"
            )
        create(instruction(eid), text)


def node_documents(base: Path, flow: dict, kind: str, key: str) -> list[dict]:
    if kind == "state" and key in flow["states"]:
        paths = [description(key), handoff(key)]
    elif kind == "event" and key in flow["events"]:
        edge = flow["events"][key]
        paths = [instruction(key), *(handoff(sid) for sid in as_list(edge["from"])), handoff(edge["to"])]
    else:
        raise ValueError("找不到对应状态或事件")
    result = []
    for path in paths:
        file = checked(base / path)
        result.append(
            {"path": f".gnf/Tasks/{base.name}/{path}", "content": read_text(file) if file.is_file() else None}
        )
    return result
