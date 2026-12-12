#!/usr/bin/env python3
"""独立流程记录器：在 workflow_records/ 下按顺序记录执行过的命令与改动过的文件。

该目录不参与工作流阶段闸门、拍板锁定、git 追踪或归档检查，仅作为只追加的流程审计记录。
所有记录操作均采用 fail-safe 策略，异常不会阻断正常工具执行或工作流脚本。
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import tempfile
import time
from pathlib import Path

from gnf.core import wf

RECORDS_DIRNAME = "workflow_records"
COMMANDS_FILENAME = "commands.log"
FILES_FILENAME = "files.log"

COMMANDS_HEADER = "# 按执行顺序列出所有实际执行过的命令（仅作流程记录，不参与工作流判定）\n"
FILES_HEADER = "# 按发生顺序列出所有改动过的文件（仅作流程记录，不参与工作流判定）\n"

SKIP_DIRS = {
    ".git",
    ".worktrees",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    RECORDS_DIRNAME,
}
SNAPSHOT_TTL_SECONDS = 24 * 3600


def records_dir(root: Path) -> Path:
    return root / RECORDS_DIRNAME


def _ensure_log_file(path: Path, header: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_text(header, encoding="utf-8")


def _append_seq_entry(path: Path, header: str, body: str) -> None:
    """在文件排他锁下计算递增序号并追加一条记录。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+", encoding="utf-8") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            handle.seek(0)
            content = handle.read()
            if not content:
                handle.write(header)
                seq = 1
            else:
                seq = sum(1 for line in content.splitlines() if line.startswith("[")) + 1
            handle.seek(0, os.SEEK_END)
            handle.write(f"[{seq:04d}] {body}\n")
            handle.flush()
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def current_task_label(root: Path) -> str:
    try:
        task_id, _note = wf.active_task(root)
        return task_id or "-"
    except Exception:
        return "-"


def normalize_path(root: Path, raw_path: str | Path) -> str:
    resolved_root = os.path.realpath(root)
    resolved_target = os.path.realpath(raw_path)
    if wf.under(resolved_target, resolved_root):
        rel = os.path.relpath(resolved_target, resolved_root)
        return "." if rel == "." else rel.replace(os.sep, "/")
    return resolved_target


def format_command(command: str) -> str:
    cleaned = command.rstrip("\r\n")
    if "\n" not in cleaned and "\r" not in cleaned:
        return f"cmd: {cleaned}"
    lines = cleaned.splitlines()
    indented = "\n".join(f"    {line}" for line in lines)
    return f"cmd:\n{indented}"


def record_command(
    root: Path,
    *,
    command: str,
    source: str,
    actor: str,
    status: str = "ok",
    task_id: str | None = None,
) -> None:
    if not command or not command.strip():
        return
    try:
        task = task_id or current_task_label(root)
        body = (
            f"{wf.now_iso()} | source={source} | actor={actor} | "
            f"task={task} | status={status} | {format_command(command)}"
        )
        _append_seq_entry(records_dir(root) / COMMANDS_FILENAME, COMMANDS_HEADER, body)
    except OSError:
        pass


def record_file(
    root: Path,
    *,
    path: str,
    source: str,
    actor: str,
    tool: str,
    action: str = "modify",
    task_id: str | None = None,
) -> None:
    if not path:
        return
    try:
        task = task_id or current_task_label(root)
        body = (
            f"{wf.now_iso()} | source={source} | actor={actor} | "
            f"tool={tool} | action={action} | task={task} | path: {path}"
        )
        _append_seq_entry(records_dir(root) / FILES_FILENAME, FILES_HEADER, body)
    except OSError:
        pass


def init_records_dir(root: Path) -> None:
    """创建记录目录与两个空日志文件（带说明头）。"""
    folder = records_dir(root)
    _ensure_log_file(folder / COMMANDS_FILENAME, COMMANDS_HEADER)
    _ensure_log_file(folder / FILES_FILENAME, FILES_HEADER)


# ---------------------------------------------------------------- 文件快照与对比

def snapshot_dir(base: Path, *, skip_ai_runtime: bool = True) -> dict[str, list[int]]:
    """快速扫描目录内所有常规文件的 (mtime_ns, size)，用于识别命令行操作改动的文件。"""
    result: dict[str, list[int]] = {}
    root_real = os.path.realpath(base)
    if not os.path.isdir(root_real):
        return result

    stack = [root_real]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    name = entry.name
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if name in SKIP_DIRS:
                                continue
                            if skip_ai_runtime and name == ".runtime" and os.path.basename(current) == ".ai":
                                continue
                            stack.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            st = entry.stat(follow_symlinks=False)
                            rel = os.path.relpath(entry.path, root_real).replace(os.sep, "/")
                            result[rel] = [int(st.st_mtime_ns), int(st.st_size)]
                    except OSError:
                        continue
        except OSError:
            continue
    return result


def diff_snapshots(before: dict[str, list[int]], after: dict[str, list[int]]) -> list[tuple[str, str]]:
    """对比前后快照，按路径排序返回 [(rel_path, action), ...]。"""
    changes: list[tuple[str, str]] = []
    all_paths = sorted(set(before) | set(after))
    for rel in all_paths:
        old = before.get(rel)
        new = after.get(rel)
        if old is None and new is not None:
            changes.append((rel, "create"))
        elif old is not None and new is None:
            changes.append((rel, "delete"))
        elif old != new:
            changes.append((rel, "modify"))
    return changes


# ---------------------------------------------------------------- Pre/Post 钩子临时状态

def _snapshot_folder(root: Path) -> Path:
    digest = hashlib.sha256(os.path.realpath(root).encode("utf-8")).hexdigest()[:16]
    return Path(tempfile.gettempdir()) / f"wf-hook-snapshots-{digest}"


def _snapshot_key(data: dict) -> str:
    raw = str(data.get("tool_use_id") or data.get("session_id") or "default")
    return re.sub(r"[^A-Za-z0-9_.-]", "_", raw)[:120]


def _prune_old_snapshots(folder: Path) -> None:
    cutoff = time.time() - SNAPSHOT_TTL_SECONDS
    try:
        for entry in folder.iterdir():
            try:
                if entry.is_file() and entry.stat().st_mtime < cutoff:
                    entry.unlink()
            except OSError:
                continue
    except OSError:
        pass


def save_pre_tool_state(
    root: Path,
    data: dict,
    *,
    command: str | None = None,
    target: str | None = None,
) -> None:
    try:
        folder = _snapshot_folder(root)
        folder.mkdir(parents=True, exist_ok=True)
        _prune_old_snapshots(folder)
        payload: dict = {"tool": data.get("tool_name") or "", "saved_at": time.time()}
        if command is not None:
            payload["snapshot"] = snapshot_dir(root)
        elif target is not None:
            payload["existed"] = os.path.exists(target)
        else:
            return
        path = folder / f"{_snapshot_key(data)}.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass


def pop_pre_tool_state(root: Path, data: dict) -> dict | None:
    try:
        path = _snapshot_folder(root) / f"{_snapshot_key(data)}.json"
        if not path.is_file():
            return None
        payload = json.loads(path.read_text(encoding="utf-8"))
        path.unlink(missing_ok=True)
        return payload if isinstance(payload, dict) else None
    except (OSError, ValueError):
        return None


def has_active_bash_snapshot(root: Path) -> bool:
    """是否正处于 Claude Code Bash PreToolUse->PostToolUse 执行窗口内。"""
    folder = _snapshot_folder(root)
    if not folder.is_dir():
        return False
    cutoff = time.time() - 3600
    try:
        for entry in folder.iterdir():
            if entry.is_file() and entry.suffix == ".json" and entry.stat().st_mtime >= cutoff:
                data = json.loads(entry.read_text(encoding="utf-8"))
                if isinstance(data, dict) and "snapshot" in data:
                    return True
    except (OSError, ValueError):
        pass
    return False
