#!/usr/bin/env python3
"""Claude Code 钩子。拦截时退出码为 2，原因写到 stderr；放行时退出码为 0。

  gnf hook user-prompt        UserPromptSubmit：用户消息以“拍板”开头时，为当前任务生成 APPROVED
  gnf hook pre-tool           PreToolUse：未拍板时禁止修改 .ai/ 以外的文件；任何时候禁止几类危险操作
  gnf hook post-tool          PostToolUse：按顺序记录执行过的命令与改动过的文件
  gnf hook post-tool-failure  PostToolUseFailure：记录执行失败的命令及部分改动的文件
  gnf hook stop               Stop：任务已完成却没归档，或 status.md 缺失时拦住

钩子只读 stdin 里的 JSON（Claude Code 提供），项目根目录取 CLAUDE_PROJECT_DIR。
钩子由 Claude Code 触发，模型不能直接运行（pre-tool 会拦截这种命令）。
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

from gnf.core import recorder
from gnf.core import wf

READ_ONLY_AGENTS = ("scout", "reviewer", "archivist")
FILE_TOOLS = {"Write": "file_path", "Edit": "file_path", "MultiEdit": "file_path", "NotebookEdit": "notebook_path"}
# 放弃任务也要更新 CHANGELOG 和决定记录，所以这个阶段放行这两处
ABANDON_EXEMPT_FILES = ("CHANGELOG.md",)
ABANDON_EXEMPT_DIRS = ("docs/decisions",)
STOP_MAX_BLOCKS = 2  # 每个会话里，同一个任务最多拦几次（避免死循环）
APPROVED_GENERATED_BY = "claude-code-hook/UserPromptSubmit"
# 直接运行钩子脚本（例如 gnf hook pre-tool），用来伪造钩子输入
HOOK_RUN_RE = re.compile(
    r"\bgnf[\x22']?\s+hook\b|"
    r"\b(?:python3?|bash|sh)\s+(?:-\S+\s+)*(?:\S*/)?hooks\.py\b|(?:^|[|;&(`\n]\s*)(?:\S*/)?hooks\.py\b",
    re.M,
)


def deny(message: str) -> int:
    sys.stderr.write(f"[工作流] 已拦截：{message}\n")
    return 2


def under_any(path: str, root: Path, files=(), dirs=()) -> bool:
    for name in files:
        if path == os.path.join(str(root), name):
            return True
    for name in dirs:
        if wf.under(path, os.path.join(str(root), name)):
            return True
    return False


# ---------------------------------------------------------------- UserPromptSubmit

def user_prompt(data: dict, root: Path) -> int:
    prompt = (data.get("prompt") or "").strip()
    if not prompt.startswith("拍板"):
        return 0
    task_id, _note = wf.active_task(root)
    if not task_id:
        context = "当前没有进行中的任务，“拍板”没有生效。"
    else:
        task = wf.task_dir(root, task_id)
        plan = task / "02-plan.md"
        if not task.is_dir():
            context = (f"CURRENT 指向任务 {task_id}，但目录 .ai/tasks/{task_id} 不存在，“拍板”没有生效。"
                       f"请用户在终端运行：gnf task archive {task_id}")
        elif not plan.is_file() or not plan.read_text(encoding="utf-8").strip():
            context = f"任务 {task_id} 还没有方案 02-plan.md，没有可拍板的内容，“拍板”没有生效。"
        else:
            comment = prompt[len("拍板"):].strip("，,：: \t\n")
            record = {
                "task": task_id,
                "approved_at": wf.now_iso(),
                "session_id": data.get("session_id", ""),
                "plan_sha256": wf.plan_digest(task),
                "comment": comment,
                "generated_by": APPROVED_GENERATED_BY,
            }
            tmp = task / f".APPROVED.{os.getpid()}.tmp"
            tmp.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            os.chmod(tmp, 0o444)
            os.replace(tmp, task / "APPROVED")
            context = (f"用户已拍板：任务 {task_id}，方案指纹 {record['plan_sha256'][:12]}。"
                       f"附言：{comment or '无'}。现在可以进入“定接口”阶段"
                       "（流程见 .claude/commands/dev.md 第 5 步；在新会话里先运行 /dev resume 再继续）。"
                       "拍板附言写进 04-contract.md 或派活单，不要改动已拍板的 02-plan.md（改了会让拍板失效）。")
    print(json.dumps(
        {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": context}},
        ensure_ascii=False))
    return 0


def _extract_tool_call(data: dict, root: Path) -> tuple[str, str, str | None, str | None]:
    tool = data.get("tool_name") or ""
    agent = (data.get("agent_type") or "").strip()
    tool_input = data.get("tool_input") if isinstance(data.get("tool_input"), dict) else {}
    key = FILE_TOOLS.get(tool)
    target = None
    if key and isinstance(tool_input.get(key), str):
        target = os.path.realpath(os.path.join(root, os.path.expanduser(tool_input[key])))
    command = tool_input.get("command") if tool == "Bash" else None
    if not isinstance(command, str):
        command = None
    return tool, agent, target, command


# ---------------------------------------------------------------- PreToolUse

def pre_tool(data: dict, root: Path) -> int:
    tool, agent, target, command = _extract_tool_call(data, root)

    # 1) 子代理的写入范围
    if agent in READ_ONLY_AGENTS and (target or command is not None):
        return deny(f"{agent} 是只读助手，不能修改文件或运行命令。")
    # 2) 任何时候都禁止的操作
    if target and os.path.basename(target) == "APPROVED":
        return deny("APPROVED 只能由钩子在用户以“拍板”开头的消息后生成，模型不能写、改、删这个文件。")
    if command is not None:
        if wf.APPROVED_TOKEN_RE.search(command):
            return deny("命令里出现了 APPROVED。这个文件只能由钩子生成；查看拍板状态请用 "
                        "gnf task check <任务ID>。")
        if wf.NO_VERIFY_RE.search(command):
            return deny("不允许使用 --no-verify（或 git commit -n、改写 hooksPath）跳过 git 钩子。")
        if wf.FORCE_PUSH_RE.search(command):
            return deny("不允许强制推送。")
        if HOOK_RUN_RE.search(command) or "hook_event_name" in command:
            return deny("钩子只能由 Claude Code 触发，模型不能自己运行钩子或伪造钩子输入。")
        if wf.INLINE_CODE_RE.search(command) and wf.AI_REF_RE.search(command):
            return deny("不要用内联脚本（python -c、heredoc 等）读写 .ai/，请用 Write/Edit 工具或 gnf task。")

    # 3) 未拍板：只能修改 .ai/；4) 任务进行期间：工作流自身的文件冻结
    task_id, note = wf.active_task(root)
    if task_id:
        task = wf.task_dir(root, task_id)
        approved, why = (False, note or "任务目录不存在")
        phase = ""
        if task.is_dir():
            status = wf.read_status(task)
            phase = status.get("phase", "")
            approved, why = wf.is_approved(task)
        if not approved:
            abandoned = phase == "abandoned"
            if target:
                inside = wf.under(target, os.path.realpath(root / ".ai"))
                exempt = abandoned and under_any(target, root, ABANDON_EXEMPT_FILES, ABANDON_EXEMPT_DIRS)
                if not inside and not exempt:
                    return deny(f"任务 {task_id} 还没有拍板（{why}）。拍板前只能修改 .ai/ 下的文件，"
                                "不能改其他文件。需要用户决定时，把方案写进 .ai/ 并停下等用户。")
            if command is not None:
                extra_files, extra_dirs = (("CHANGELOG.md",), ABANDON_EXEMPT_DIRS) if abandoned else ((), ())
                reason = wf.preapproval_bash_reason(command, root, extra_files, extra_dirs)
                if reason:
                    return deny(f"任务 {task_id} 还没有拍板（{why}）。这条命令会改动 .ai/ 以外的内容：{reason}。"
                                "拍板前只能修改 .ai/ 下的文件。")
        elif phase != "abandoned" and wf.pure_orchestrator_enabled(root):
            if target and not wf.under(target, os.path.realpath(root / ".ai")):
                return deny(
                    f"任务 {task_id} 处于纯调度模式：主控只负责调度角色，不能直接修改 {recorder.normalize_path(root, target)}。"
                    "请通过 gnf dispatch 派发给对应角色执行。"
                )
            if command is not None:
                reason = wf.preapproval_bash_reason(command, root, allow_git=True)
                if reason:
                    return deny(
                        f"任务 {task_id} 处于纯调度模式：主控不能直接改动工作区文件（{reason}）。"
                        "请通过 gnf dispatch 派发给对应角色执行。"
                    )
        if target and wf.is_protected(target, root):
            return deny(f"任务 {task_id} 进行期间不能修改工作流自身的文件（.claude/ 下的设置、钩子脚本、命令、"
                        "子代理，以及 CLAUDE.md）。要改工作流，先结束或放弃当前任务，或由用户手动修改。")
        if command is not None:
            reason = wf.bash_protected_reason(command, root)
            if reason:
                return deny(f"任务 {task_id} 进行期间不能修改工作流自身的文件：{reason}。")

    if command is not None and command.strip():
        recorder.save_pre_tool_state(root, data, command=command)
    elif target is not None:
        recorder.save_pre_tool_state(root, data, target=target)
    return 0


# ---------------------------------------------------------------- PostToolUse / PostToolUseFailure

_EXIT_CODE_RE = re.compile(r"(?:exit code|exited with code)\s+(-?\d+)", re.I)
_PRE_EXEC_BLOCK_RE = re.compile(
    r"(?:permission to use \w+.*denied|user doesn't want to proceed|user rejected|blocked by .*hook|pretooluse)",
    re.I,
)


def _record_bash_diff(root: Path, actor: str, state: dict | None) -> None:
    if not state or not isinstance(state.get("snapshot"), dict):
        return
    after = recorder.snapshot_dir(root)
    for rel_path, action in recorder.diff_snapshots(state["snapshot"], after):
        recorder.record_file(root, path=rel_path, source="claude-code", actor=actor, tool="Bash", action=action)


def _bash_response_status(data: dict) -> str:
    resp = data.get("tool_response")
    if isinstance(resp, dict):
        if resp.get("interrupted"):
            return "interrupted"
        for key in ("exitCode", "exit_code", "returncode"):
            if isinstance(resp.get(key), int) and resp[key] != 0:
                return f"failed(exit={resp[key]})"
    return "ok"


def post_tool(data: dict, root: Path) -> int:
    tool, agent, target, command = _extract_tool_call(data, root)
    actor = agent or "lead"
    state = recorder.pop_pre_tool_state(root, data)
    if tool == "Bash" and command is not None:
        recorder.record_command(
            root, command=command, source="claude-code", actor=actor, status=_bash_response_status(data)
        )
        _record_bash_diff(root, actor, state)
    elif target is not None:
        rel = recorder.normalize_path(root, target)
        if rel != recorder.RECORDS_DIRNAME and not rel.startswith(recorder.RECORDS_DIRNAME + "/"):
            existed = bool(state and state.get("existed"))
            action = "modify" if existed or tool != "Write" else "create"
            recorder.record_file(root, path=rel, source="claude-code", actor=actor, tool=tool, action=action)
    return 0


def post_tool_failure(data: dict, root: Path) -> int:
    tool, agent, _target, command = _extract_tool_call(data, root)
    actor = agent or "lead"
    state = recorder.pop_pre_tool_state(root, data)
    if tool != "Bash" or command is None:
        return 0
    error = str(data.get("error") or "")
    match = _EXIT_CODE_RE.search(error)
    if _PRE_EXEC_BLOCK_RE.search(error) and not match:
        return 0
    if data.get("is_interrupt"):
        status = "interrupted"
    elif match:
        status = f"failed(exit={match.group(1)})"
    else:
        status = "failed"
    recorder.record_command(root, command=command, source="claude-code", actor=actor, status=status)
    _record_bash_diff(root, actor, state)
    return 0


# ---------------------------------------------------------------- Stop

def stop(data: dict, root: Path) -> int:
    task_id, note = wf.active_task(root)
    if not task_id:
        return 0
    task = wf.task_dir(root, task_id)
    problems = []
    if not task.is_dir():
        problems.append(f"CURRENT 指向任务 {task_id}，但目录 .ai/tasks/{task_id} 不存在。"
                        f"请修复：在终端运行 gnf task archive {task_id}")
    else:
        status_file = wf.status_path(task)
        if not status_file.is_file():
            problems.append(f"任务 {task_id} 缺少 .ai/tasks/{task_id}/status.md。"
                            "按模板补写它（阶段、下一步、阻塞点、经过记录），再结束。")
        else:
            phase = wf.read_status(task).get("phase", "")
            if phase in wf.TERMINAL_PHASES:
                problems.append(
                    f"任务 {task_id} 已标记为 {phase}，但还没有归档。现在做完：\n"
                    f"  1. 写 .ai/tasks/{task_id}/summary.md，更新 CHANGELOG.md（长期有效的决定写入 docs/decisions/）\n"
                    f"  2. 运行 gnf task archive {task_id}\n"
                    f"  3. 提交归档产生的改动")
    if not problems:
        return 0
    blocks = bump_stop_latch(root, str(data.get("session_id") or ""), task_id)
    if blocks > STOP_MAX_BLOCKS:
        sys.stderr.write(f"[工作流] 提醒：{task_id} 仍未处理：{' '.join(problems)}（已提醒 {STOP_MAX_BLOCKS} 次，不再拦截）\n")
        return 0
    return deny("\n".join(problems) + f"\n处理完再结束。（本次是第 {blocks} 次提醒，最多提醒 {STOP_MAX_BLOCKS} 次）")


def bump_stop_latch(root: Path, session_id: str, task_id: str) -> int:
    """记下本会话对这个任务已经拦了几次，返回包含本次的次数。"""
    runtime = root / ".ai" / ".runtime"
    runtime.mkdir(parents=True, exist_ok=True)
    path = runtime / "stop-latch.json"
    data = {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    data = {key: value for key, value in data.items() if key.endswith(":" + task_id)}
    key = f"{session_id}:{task_id}"
    data[key] = int(data.get(key, 0)) + 1
    path.write_text(json.dumps(data), encoding="utf-8")
    return data[key]


# ---------------------------------------------------------------- 入口

HANDLERS = {
    "user-prompt": user_prompt,
    "pre-tool": pre_tool,
    "post-tool": post_tool,
    "post-tool-failure": post_tool_failure,
    "stop": stop,
}


def main(argv=None) -> int:
    if os.environ.get("WF_DISPATCH_CHILD") == "1":
        return 0
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1 or argv[0] not in HANDLERS:
        sys.stderr.write("用法：gnf hook user-prompt | pre-tool | post-tool | post-tool-failure | stop\n")
        return 2
    try:
        data = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    root = wf.project_root()
    if not root.is_dir():
        root = Path(data.get("cwd") or os.getcwd()).resolve()
    try:
        return HANDLERS[argv[0]](data, root)
    except Exception as error:  # 钩子自身出错不应卡住整个会话：放行，并把错误喊出来
        sys.stderr.write(f"[工作流] 钩子出错（已放行，请检查）：{type(error).__name__}: {error}\n")
        return 0


if __name__ == "__main__":
    sys.exit(main())
