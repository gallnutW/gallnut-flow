"""Generate one portable project skill for each saved workflow."""

from __future__ import annotations

import json
import re
import shlex
from pathlib import Path

from .store import (
    Conflict,
    checked,
    digest,
    ident,
    list_resources,
    parse_json,
    read_text,
    task_names,
    task_path,
    write_text,
)


ROOT_GUIDE = """<!-- GNF:START -->
## Gallnut Flow

仅在用户询问工作流、查看任务或明确要求使用 gnf、执行或继续已有任务时使用以下指引。普通开发请求无需启动工作流。

- 在项目根目录运行 `gnf flow flows` 查看工作流，运行 `gnf flow list` 查找任务。
- 执行或继续任务前，确认任务名，读取 `.gnf/Tasks/<任务名>/AGENTS.md`，按其中的指引读取需求、工作流 Skill 并用 `gnf resume` 核对进度。
- 仅在用户明确要求时新建任务。遇到人工确认时等待用户决定。
<!-- GNF:END -->
"""


def install_root_guide(path: Path) -> bool:
    """Append once, keeping project instructions and local edits intact."""
    checked(path)
    data = path.read_bytes() if path.exists() else b""
    if b"<!-- GNF:START -->" in data.splitlines():
        return False
    newline = b"\r\n" if b"\r\n" in data else b"\n"
    with path.open("ab") as file:
        if data:
            file.write(newline if data.endswith(b"\n") else newline * 2)
        file.write(ROOT_GUIDE.encode().replace(b"\n", newline))
    return True


def skill_name(key: str) -> str:
    slug = re.sub("[^a-z0-9]+", "-", ident(key).lower()).strip("-")
    if slug != key or len(slug) > 59:
        slug = slug[:48].rstrip("-") + "-" + digest(key)[:10]
    return "gnf-" + slug


def skill_path(root: Path, key: str) -> Path:
    return checked(root / ".gnf/skills" / skill_name(key) / "SKILL.md")


def _signed(key: str, body: str) -> str:
    return body + f"<!-- gnf:{key}:{digest(body.encode())} -->\n"


def render_task_guide(name: str, workflow: str) -> str:
    """A local entry point for any CLI that can read the task directory."""
    task = shlex.quote(f".gnf/Tasks/{name}")
    return f"""# 任务执行入口

仅在用户要求执行或继续本目录的任务时使用。由当前 Agent 会话负责执行，保留已有记录，不新建同名任务。

1. 阅读本目录的 `task.md` 和项目根目录下的 `.gnf/skills/{skill_name(workflow)}/SKILL.md`。从项目根目录读取进度，确认 workflow 为 `{workflow}`。

    ~~~sh
    gnf resume {task}
    ~~~

2. 仅当 status 为 draft 且用户要求执行时，用以下命令记录任务入口。已有进度时跳过此命令。

    ~~~sh
    gnf flow start {task}
    ~~~

3. 依据返回的 ready 及 read_first 接续，按 Skill 记录进度、提交交接。每个角色必须先读 event_file 中的事件说明和 inputs 里的所有前置状态产物说明，按指引读取项目资料。实际产物留在项目原位，交接只写入目标状态的 output。需要人工确认时等待用户答复，已完成时直接汇报结果。
"""


def render_skill(flow: dict) -> str:
    key = flow["id"]
    title = " ".join(flow["name"].split()).replace("<", "〈").replace(">", "〉")[:160]
    description = f"用户要求使用「{title}」工作流（{key}）创建或继续项目任务时使用。"
    return _signed(
        key,
        f"""---
name: {skill_name(key)}
description: {json.dumps(description, ensure_ascii=False)}
---

# {title}

在项目根目录工作。由用户打开的当前会话承担各角色，遵循流程范本，及时记录进度。gnf 只读写项目记录，不会调度 Agent。runner、model 和 effort 仅为偏好。

1. 用户指定 .gnf/Tasks 下的任务时，先读该目录的 AGENTS.md 和 task.md，执行 `gnf resume 任务路径`，核对 workflow 是 `{key}`。所有命令的任务路径都是一个参数，使用本目录 AGENTS.md 中已转义的路径。仅当 status 为 draft 且用户要求执行时，使用 `gnf flow start 任务路径` 记录任务入口。已登记的任务直接接续，不确定时用 `gnf flow list` 核对。仅用户明确要求新建任务时才用 `gnf start {key} --name "任务名" --requirement "需求"`。
2. 只处理 ready 中的事件，优先接续 in_progress。每次承担角色时必须先读 event_file 指定的事件说明，再依 read_first 顺序读状态说明、全部 inputs 中的产物说明和角色技能。按文档指向的位置读取真实资料。结合 progress、feedback 和工作区现状核对进展。draft 为真时检查 output 中的未提交稿。不要重复有副作用的操作。missing_files 或 missing_skills 非空时先报告缺失内容并确认如何继续。
3. 开始角色工作、取得关键进展、遇到阻塞或准备交接会话时，用 `gnf progress 任务路径 --event 事件ID --round 轮次 --note "已做什么、正在做什么、关键路径和下一步"` 留下断点。所有命令使用本轮返回的 event 和 round。
4. 真实产物留在所属项目的位置，无需复制到任务目录。完成后只在 output 指向的目标状态 `产物说明.md` 写自由格式 Markdown。总结结果，告诉下一位执行者要读什么、去哪里读、如何使用、验证结果及注意事项。再执行 `gnf complete 任务路径 --event 事件ID --round 轮次`，也可加 `--file 路径.md` 提交已有说明。不要改写上游状态文件。
5. human 事件向用户展示待确认内容，等待明确决定。通过后用 `gnf approve 任务路径 --event 事件ID --round 轮次 --comment "用户意见"`，退回用 `gnf reject 任务路径 --event 事件ID --round 轮次 --comment "修改要求"`。恢复时仍需确认，绝不代替用户批准。
6. 每次提交或命令失败后重新读取 `gnf next 任务路径`。旧的暂停记录须用户明确要求继续。遇到阻塞、退回到草稿或任务结束时停止，报告任务路径、结果及文件位置。不要直接改写运行记录。

此文件由 gnf 根据工作流生成。修改工作流请在控制台保存。
""",
    )


def managed_path(root: Path, key: str) -> Path:
    path = skill_path(root, key)
    if path.exists():
        content = read_text(path)
        body = content.rpartition("<!-- gnf:")[0]
        if not body or content != _signed(key, body):
            raise Conflict(f"{path.relative_to(root)} 已有其他内容，请先移走该文件或更换工作流 ID")
    return path


def publish(root: Path, flow: dict) -> Path:
    path = managed_path(root, flow["id"])
    content = render_skill(flow)
    if not path.exists() or read_text(path) != content:
        write_text(path, content)
    return path


def sync_skills(root: Path) -> dict:
    entries = {}
    for flow in list_resources(root, "flows"):
        if "error" not in flow:
            entries[flow["id"]] = publish(root, flow).relative_to(root).as_posix()
    # Give pre-existing tasks the same entry point without replacing local instructions.
    for name in task_names(root):
        base = task_path(root, name)
        guide = base / "AGENTS.md"
        if guide.is_symlink():
            continue
        try:
            data = parse_json(read_text(base / "task.json"))
        except (OSError, ValueError):
            continue
        workflow = data.get("workflow")
        if data.get("id") == name and isinstance(workflow, str) and workflow in entries:
            if not guide.exists():
                write_text(guide, render_task_guide(name, workflow))
    return entries
