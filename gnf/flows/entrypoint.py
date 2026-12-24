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


_OLD_ROOT_GUIDE = """<!-- GNF:START -->
## Gallnut Flow

仅在用户询问工作流、查看任务或明确要求使用 gnf、执行或继续已有任务时使用以下指引。普通开发请求无需启动工作流。

- 在项目根目录运行 `gnf flow flows` 查看工作流，运行 `gnf flow list` 查找任务。
- 执行或继续任务前，确认任务名，读取 `.gnf/Tasks/<任务名>/AGENTS.md`，按其中的指引读取需求、工作流 Skill 并用 `gnf resume` 核对进度。
- 仅在用户明确要求时新建任务。遇到人工确认时等待用户决定。
<!-- GNF:END -->
"""


ROOT_GUIDE = """<!-- GNF:START -->
## Gallnut Flow

- 收到需要动手实施的独立新需求时，先在项目根目录运行 `gnf flow flows` 和 `gnf flow list`。纯问答、当前工作的补充修改、用户明确跳过工作流时无需询问。继续已有任务时直接定位该任务，不要重复创建。
- 根据需求、工作流名称、状态和事件推荐合适的现有工作流，列出可用选项（名称、ID、简短理由），同时提供“不使用工作流，直接处理”。如可能是已有任务，提供继续该任务的选项。没有可用工作流时说明情况，可直接处理。
- 询问用户选择并等待明确答复，即使只有一个工作流也要询问。用户已明确指定新任务使用的工作流时无需重复询问。确认前不要创建任务或开始实施。选择直接处理时不创建任务。
- 用户选定工作流后，按原始需求拟定不重名的简短任务名，运行 `gnf start 工作流ID --name "任务名" --requirement "完整需求"`，正确转义参数。不要覆盖或自动接续同名目录。
- 执行或继续任务前，读取 `.gnf/Tasks/<任务名>/AGENTS.md`，按其中的指引读取需求、工作流 Skill 并用 `gnf resume` 核对当前状态和事件。遇到人工确认时等待用户决定。
<!-- GNF:END -->
"""


def install_root_guide(path: Path) -> bool:
    """Install once or upgrade an untouched legacy block, preserving local instructions."""
    checked(path)
    data = path.read_bytes() if path.exists() else b""
    newline = b"\r\n" if b"\r\n" in data else b"\n"
    if b"<!-- GNF:START -->" in data.splitlines():
        old = _OLD_ROOT_GUIDE.encode().replace(b"\n", newline)
        if old not in data:
            return False
        path.write_bytes(data.replace(old, ROOT_GUIDE.encode().replace(b"\n", newline), 1))
        return True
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
    return f"""# 执行或继续任务

在项目根目录操作。先读本目录的 `task.md` 和工作流执行指引 `.gnf/skills/{skill_name(workflow)}/SKILL.md`，再核对进度。

~~~sh
gnf resume {task}
~~~

确认 `workflow` 为 `{workflow}`。查看 `current_states` 中的状态说明。仅当 `started` 为 false 且用户要求执行时，运行下面的命令。

~~~sh
gnf flow start {task}
~~~

已有进度时直接接续 `ready` 中的事件。按执行指引读取资料、记录进度和提交交接。等待人工确认时向用户展示待审内容。任务已完成时汇报结果和文件位置。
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

在项目根目录操作。当前 Agent 会话承担角色工作，角色中的模型和执行器设置仅供参考。

## 定位任务

- 已有任务先读任务目录的 `AGENTS.md` 和 `task.md`。使用其中已转义的路径作为一个参数，运行 `gnf resume 任务路径`，核对 `workflow` 为 `{key}`。不确定任务名时用 `gnf flow list` 查找。
- 核对 `current_states` 中的状态说明。仅当 `started` 为 false 且用户要求执行时，运行 `gnf flow start 任务路径`。已有进度时直接接续。
- 新需求先用 `gnf flow flows` 列出工作流并让用户选择或跳过。仅当用户选定此工作流新建任务时，运行 `gnf start {key} --name "任务名" --requirement "需求"`。

## 处理当前事件

只处理 `ready` 中的事件，优先接续 `in_progress`。每条命令都用当前事件的 `event` 和 `round`。组合事件只执行其子事件。遇到 `human` 事件，直接按下方「人工确认」处理。

### 角色执行与交接

1. 先读 `event_file`，按 `read_first` 顺序读状态说明、全部输入的产物说明及角色技能。按说明找到实际文件。若 `missing_files` 或 `missing_skills` 非空，报告缺失项并确认如何继续。
2. 对照 `progress`、`feedback` 和工作区核对进展。若事件的 `draft` 为真，先检查 `output` 中的未提交稿，避免重复操作。
3. 开始工作、取得关键进展、遇到阻塞或切换会话前，运行 `gnf progress 任务路径 --event 事件ID --round 轮次 --note "已做什么、相关路径和下一步"`。
4. 实际成果留在项目原位。在 `output` 指向的目标状态产物说明中写明结果、文件位置、使用方法、验证情况和注意事项。不要改写上游文件。运行 `gnf complete 任务路径 --event 事件ID --round 轮次` 提交，也可加 `--file 路径.md` 提交已有说明。

### 人工确认

遇到 `human` 事件，展示待审内容，等待用户明确决定。换会话后仍需核对决定，不得代为批准。

- 通过时运行 `gnf approve 任务路径 --event 事件ID --round 轮次 --comment "用户意见"`。
- 退回时运行 `gnf reject 任务路径 --event 事件ID --round 轮次 --comment "修改要求"`。

## 核对进度

提交后或命令失败时，运行 `gnf next 任务路径` 核对最新进度。遇到阻塞、退回草稿或任务结束时停止，报告任务路径、结果和文件位置。不要直接修改运行记录。

本指引由 gnf 生成。请在控制台修改并保存工作流。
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


def sync_skills(root: Path, *, include_tasks: bool = True) -> dict:
    entries = {}
    for flow in list_resources(root, "flows"):
        if "error" not in flow:
            entries[flow["id"]] = publish(root, flow).relative_to(root).as_posix()
    if not include_tasks:
        return entries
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
