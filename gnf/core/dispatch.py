#!/usr/bin/env python3
"""统一角色派活与自动化流转脚本（配置驱动，无硬编码模型名）。

所有角色的能力约束绑定在“角色”本身，具体使用的智能体（codex / agy / claude）与模型名
读取自 .claude/workflow/config.json（及本机 config.local.json / 环境变量 / CLI 参数）：

  gnf dispatch scout <任务ID>
  gnf dispatch plan <任务ID> [--short] [--only all|planners|synthesize]
  gnf dispatch design <任务ID>
  gnf dispatch contract <任务ID> [--short]
  gnf dispatch overlap <任务ID>
  gnf dispatch frontend <任务ID> [--rework]
  gnf dispatch backend <任务ID> [--rework]
  gnf dispatch merge <任务ID> [--role frontend|backend|all]
  gnf dispatch verify <任务ID> [--no-merge]
  gnf dispatch review <任务ID>
  gnf dispatch release <任务ID> [--no-merge]
  gnf dispatch archivist <任务ID>

退出码：0 完成；1 环境或命令失败；2 被规则拒绝；3 外部角色重试后仍无输出；4 有越界改动；5 验收/发布命令未通过。
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import fnmatch
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

from gnf.core import recorder
from gnf.core import wf

HERE = Path(__file__).resolve().parent
WRITE_ROLES = wf.WRITE_ROLES
ROLE_LABELS = {
    "scout": "摸底",
    "planner": "独立方案",
    "synthesizer": "方案合成",
    "designer": "设计稿",
    "architect": "接口与派活",
    "frontend": "前端",
    "backend": "后端",
    "reviewer": "独立审查",
    "archivist": "归档整理",
}
REQUIRED_SECTIONS = ("目标", "背景", "允许修改", "接口约定", "验收标准", "禁止事项", "回执格式")
META_RE = re.compile(r"<!--\s*wf-meta\s*(\{.*?\})\s*-->", re.S)
SUMMARY_RE = re.compile(
    r"<!--\s*wf-summary:start\s*-->\s*(.*?)\s*<!--\s*wf-summary:end\s*-->"
    r"|<!--\s*wf-summary\s*(?:-->)?\s*\n(.*?)\n\s*(?:<!--\s*)?/wf-summary\s*-->",
    re.S,
)
FILE_BLOCK_RE = re.compile(r"<!--\s*wf-file:\s*([^\s>]+)\s*-->\s*\n?(.*?)\n?\s*<!--\s*/wf-file\s*-->", re.S)
FENCED_BLOCK_RE = re.compile(r"```[\s\S]*?```")
AGY_SETTINGS = {
    "permissions": {
        "deny": [
            "command(git commit)",
            "command(git push)",
            "command(git add)",
            "command(sudo)",
            "command(rm)",
        ]
    }
}
NEVER_ALLOWED = (".ai/", ".claude/", ".git/", ".worktrees/", "CLAUDE.md", f"{recorder.RECORDS_DIRNAME}/")
_PRINT_LOCK = threading.Lock()
_MAX_DIFF_INLINE_BYTES = 48 * 1024
_MAX_ARCHIVIST_BYTES = 120 * 1024


def nonempty(path: Path) -> bool:
    try:
        return bool(path.read_text(encoding="utf-8").strip())
    except OSError:
        return False


def say(message: str) -> None:
    with _PRINT_LOCK:
        print(message, flush=True)


def seconds_text(seconds: float) -> str:
    return f"{seconds:.0f} 秒"


def normalize_model(value) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text or text.lower() in ("null", "none", "default"):
        return None
    return text


def model_display(model: str | None) -> str:
    return model or "default"


def _env_key(name: str) -> str:
    return re.sub(r"[^A-Z0-9]+", "_", name.upper()).strip("_")


def resolve_role_spec(
    config: dict,
    role: str,
    *,
    cli_runner: str | None = None,
    cli_model: str | None = None,
    cli_timeout: int | None = None,
    cli_fix_rounds: int | None = None,
    slot_cfg: dict | None = None,
) -> dict:
    """按 CLI > 环境变量 > config.local.json > config.json 解析角色配置。"""
    roles = config.get("roles") if isinstance(config.get("roles"), dict) else {}
    raw = dict(slot_cfg) if slot_cfg is not None else dict(roles.get(role) or {})

    env_prefixes = []
    if slot_cfg is not None and slot_cfg.get("name"):
        slot_key = _env_key(str(slot_cfg["name"]))
        env_prefixes.extend([f"WF_PLANNER_{slot_key}", f"WF_PLAN_{slot_key}"])
    else:
        env_prefixes.append(f"WF_{_env_key(role)}")

    env_runner = None
    env_model = None
    for prefix in env_prefixes:
        if not env_runner:
            env_runner = os.environ.get(f"{prefix}_RUNNER")
        if env_model is None and f"{prefix}_MODEL" in os.environ:
            env_model = os.environ.get(f"{prefix}_MODEL")

    runner = (cli_runner or env_runner or raw.get("runner") or "codex").strip()
    if cli_model is not None:
        model = normalize_model(cli_model)
    elif env_model is not None:
        model = normalize_model(env_model)
    else:
        model = normalize_model(raw.get("model"))

    timeout = int(cli_timeout if cli_timeout is not None else (raw.get("timeout") or 600))
    default_fix = 2 if role == "backend" else 0
    fix_rounds = int(cli_fix_rounds if cli_fix_rounds is not None else raw.get("fix_rounds", default_fix))

    fallback = None
    fb_raw = raw.get("fallback")
    if isinstance(fb_raw, dict) and fb_raw.get("runner"):
        fallback = {
            "runner": str(fb_raw["runner"]).strip(),
            "model": normalize_model(fb_raw.get("model")),
            "reasoning_effort": fb_raw.get("reasoning_effort"),
            "timeout": int(fb_raw.get("timeout") or timeout),
        }

    runners_cfg = config.get("runners") if isinstance(config.get("runners"), dict) else {}
    runner_bin = str((runners_cfg.get(runner) or {}).get("bin") or runner)
    if fallback:
        fb_runner = fallback["runner"]
        fallback["bin"] = str((runners_cfg.get(fb_runner) or {}).get("bin") or fb_runner)

    return {
        "name": raw.get("name") or role,
        "role": role,
        "runner": runner,
        "bin": runner_bin,
        "model": model,
        "reasoning_effort": raw.get("reasoning_effort"),
        "timeout": timeout,
        "fix_rounds": fix_rounds,
        "fallback": fallback,
    }


def resolve_planners(config: dict, args) -> list[dict]:
    roles = config.get("roles") if isinstance(config.get("roles"), dict) else {}
    raw_list = roles.get("planners")
    if not isinstance(raw_list, list) or not raw_list:
        raise wf.WFError("roles.planners 需要至少一个方案槽位")
    names = set()
    env_keys = set()
    for slot in raw_list:
        name = slot.get("name") if isinstance(slot, dict) else None
        if not isinstance(name, str) or not re.fullmatch(r"[\w-][\w.-]*", name) or name.casefold() == "context":
            raise wf.WFError(f"无效方案槽位名 {name!r}，请使用独立文件名并避开 context")
        key = _env_key(name)
        if not key or key in env_keys:
            raise wf.WFError(f"方案槽位 {name!r} 的环境变量前缀为空或与其他槽位重复")
        names.add(name)
        env_keys.add(key)
    selected = getattr(args, "planner", None)
    if selected and selected not in names:
        raise wf.WFError(f"找不到方案槽位 {selected!r}，可选：{', '.join(sorted(names))}")
    return [
        resolve_role_spec(config, "planner", slot_cfg=slot,
                          cli_runner=getattr(args, "runner", None),
                          cli_model=getattr(args, "model", None),
                          cli_timeout=getattr(args, "timeout", None))
        for slot in raw_list if not selected or slot["name"] == selected
    ]


# ---------------------------------------------------------------- 摘要与派活单

def extract_summary(text: str, max_lines: int = 20) -> str:
    match = SUMMARY_RE.search(text or "")
    if match:
        body = (match.group(1) if match.group(1) is not None else match.group(2) or "").strip()
        if body:
            return body
    lines = [line for line in (text or "").strip().splitlines() if line.strip() and not line.lstrip().startswith("<!--")]
    if not lines:
        return "（无摘要输出）"
    snippet = lines[:max_lines]
    if len(lines) > max_lines:
        snippet.append("…（详见落盘文件）")
    return "\n".join(snippet)


def strip_summary_markers(text: str) -> str:
    text = re.sub(r"<!--\s*wf-summary:start\s*-->\s*\n?", "", text)
    text = re.sub(r"\n?\s*<!--\s*wf-summary:end\s*-->", "", text)
    return text.strip()


def load_sheet(path: Path, role: str, root: Path, need_prototype: bool = True) -> tuple[str, dict]:
    """读取并检查派活单。"""
    if not path.is_file():
        raise wf.WFError(f"找不到派活单：{path.relative_to(root) if path.is_relative_to(root) else path}")
    text = path.read_text(encoding="utf-8")
    if role == "frontend":
        prototypes = re.findall(r"[A-Za-z0-9_./~-]*03-design/[\w.-]+\.html", text)
        if need_prototype and not prototypes:
            raise wf.WFError("任务涉及界面，前端派活单要写上已拍板的原型路径（.ai/tasks/<任务ID>/03-design/index.html）")
        if prototypes and not any(Path(p if os.path.isabs(p) else os.path.join(root, p)).is_file() for p in prototypes):
            raise wf.WFError(f"前端派活单引用的原型不存在：{prototypes[0]}")
    missing = [name for name in REQUIRED_SECTIONS if name not in text]
    if missing:
        raise wf.WFError(f"派活单缺少这些内容：{'、'.join(missing)}。模板见 gallnut-flow/gnf/core/templates/dispatch.md")
    match = META_RE.search(text)
    if not match:
        raise wf.WFError("派活单缺少 wf-meta 块（允许修改的路径和验收命令）。模板见 gallnut-flow/gnf/core/templates/dispatch.md")
    try:
        meta = json.loads(match.group(1))
    except ValueError as error:
        raise wf.WFError(f"派活单的 wf-meta 不是合法 JSON：{error}")
    paths = meta.get("allowed_paths")
    commands = meta.get("test_commands")
    if not isinstance(paths, list) or not paths or not all(isinstance(p, str) and p.strip() for p in paths):
        raise wf.WFError("wf-meta 的 allowed_paths 必须是非空的路径列表")
    if not isinstance(commands, list) or not all(isinstance(c, str) and c.strip() for c in commands):
        raise wf.WFError("wf-meta 的 test_commands 必须是命令列表（没有验收命令就写 []）")
    return text, {"allowed_paths": paths, "test_commands": commands}


def prepare_frontend_sheet_for_runner(sheet: str, runner: str) -> str:
    """按前端执行器的习惯适配 frontend-design skill 注入。"""
    lines = sheet.splitlines()
    has_codex_header = bool(lines and lines[0].strip() == "$frontend-design")
    body = "\n".join(lines[1:]).lstrip("\n") if has_codex_header else sheet.lstrip("\n")
    if runner == "codex":
        return "$frontend-design\n\n" + body
    hint = (
        "（视觉规范提示：若本地存在 ~/.agents/skills/frontend-design/SKILL.md 或 "
        "~/.claude/skills/frontend-design/SKILL.md，请先读取并遵循其视觉设计规范。）\n\n"
    )
    return hint + body


def footer() -> str:
    return """


---

以上是派活单。下面是派活脚本附加的硬性规定，优先级最高：

- 不提交（git commit）、不推送（git push）、不新建或切换分支；不使用 --no-verify。
- 只修改“允许修改的路径”里列出的位置，不修改范围外的文件，不安装未列出的依赖。
- 不修改 .ai/ 和 .claude/ 下的任何文件，不修改 CLAUDE.md。
- 接口已经约定好，不要改接口。拿不准的地方按最小实现处理，并在回执里写明，不要自行扩大范围。
- 可以在沙箱里运行验收命令。沙箱不能联网，也不能写工作目录以外的位置（/tmp 除外）。
- 完成后，你的最后一条消息必须是一份回执，四项都要写（没有就写“无”）：
  ## 回执
  - 改了哪些文件：
  - 跑了什么命令及结果：
  - 没做完的部分：
  - 拿不准的地方：
"""


def allowed_path(path: str, allowed: list[str]) -> bool:
    """改动是否落在允许的路径里。没有通配符的条目可以是文件，也可以是目录（目录下全部允许）。"""
    if any(path == name.rstrip("/") or path.startswith(name) for name in NEVER_ALLOWED):
        return False
    for entry in allowed:
        pattern = entry[2:] if entry.startswith("./") else entry
        if pattern.endswith("/"):
            pattern += "**"
        if fnmatch.fnmatch(path, pattern):
            return True
        if not any(ch in pattern for ch in "*?[") and path.startswith(pattern.rstrip("/") + "/"):
            return True
    return False


# ---------------------------------------------------------------- worktree

def link_node_modules(root: Path, worktree: Path) -> None:
    """新 worktree 里没有 node_modules：主仓库有的话，链接过来，省得每个 worktree 都装一遍依赖。"""
    source, target = root / "node_modules", worktree / "node_modules"
    if source.is_dir() and not target.exists():
        try:
            os.symlink(os.path.relpath(source, worktree), target)
        except OSError:
            pass


def create_temp_worktree(root: Path, name: str, ref: str) -> tuple[Path, str]:
    wf.require_repo(root)
    revision = wf.git_out(root, "rev-parse", "--short", ref)
    worktree = root / ".worktrees" / name
    if worktree.exists():
        wf.git(root, "worktree", "remove", "--force", str(worktree), check=False)
        if worktree.exists():
            shutil.rmtree(worktree, ignore_errors=True)
            wf.git(root, "worktree", "prune", check=False)
    wf.git(root, "worktree", "add", "--detach", str(worktree), ref)
    return worktree, revision


def remove_temp_worktree(root: Path, worktree: Path) -> None:
    wf.git(root, "worktree", "remove", "--force", str(worktree), check=False)
    if worktree.exists():
        shutil.rmtree(worktree, ignore_errors=True)
        wf.git(root, "worktree", "prune", check=False)


def prepare_write_worktree(root: Path, task_id: str, role: str) -> tuple[Path, str]:
    wf.require_repo(root)
    base, branch = f"task/{task_id}", f"task/{task_id}-{role}"
    path = root / ".worktrees" / f"{task_id}-{role}"
    if not wf.branch_exists(root, base):
        raise wf.WFError(f"任务分支 {base} 不存在。先在“定接口”阶段把接口约定提交到任务分支，再派活。")
    wf.git(root, "worktree", "prune")
    if path.exists():
        say(f"沿用已有的 worktree：{path.relative_to(root)}")
        return path, branch
    if wf.branch_exists(root, branch):
        wf.git(root, "worktree", "add", str(path), branch)
    else:
        wf.git(root, "worktree", "add", "-b", branch, str(path), base)
    link_node_modules(root, path)
    say(f"已创建 worktree：{path.relative_to(root)}（分支 {branch}，基于 {base}）")
    return path, branch


# ---------------------------------------------------------------- 外部模型执行器

def tail(text: str, lines: int = 30) -> str:
    rows = (text or "").rstrip().splitlines()
    return "\n".join(rows[-lines:])


def _child_env() -> dict[str, str]:
    env = dict(os.environ)
    env["WF_DISPATCH_CHILD"] = "1"
    env.pop("CLAUDE_PROJECT_DIR", None)
    return env


def parse_agy(stdout: str) -> dict:
    for line in reversed(stdout.splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                data = json.loads(line)
            except ValueError:
                continue
            if isinstance(data, dict) and ("conversation_id" in data or "response" in data or "status" in data):
                return data
    return {}


def parse_claude(stdout: str) -> dict:
    text = (stdout or "").strip()
    if not text:
        return {}
    candidates = [text] + [line.strip() for line in reversed(text.splitlines()) if line.strip().startswith("{")]
    idx = text.find("{")
    if idx > 0:
        candidates.append(text[idx:])
    for raw in candidates:
        try:
            data = json.loads(raw)
        except ValueError:
            continue
        if isinstance(data, dict):
            return data
    return {}


def _record_worktree_diff(
    root: Path,
    worktree: Path,
    before: dict[str, list[int]],
    *,
    actor: str,
    tool: str,
    task_id: str | None,
) -> None:
    after = recorder.snapshot_dir(worktree)
    prefix = recorder.normalize_path(root, worktree).rstrip("/")
    for rel, action in recorder.diff_snapshots(before, after):
        recorder.record_file(
            root, path=f"{prefix}/{rel}", source="dispatch", actor=actor, tool=tool, action=action, task_id=task_id
        )


def _run_agy(
    prompt: str,
    workdir: Path,
    *,
    runner_bin: str,
    mode: str,
    model: str | None,
    effort: str | None,
    timeout: int,
    cli_log: Path,
    root: Path | None,
    task_id: str | None,
    role: str,
) -> dict:
    agy_mode = "plan" if mode == "readonly" else "accept-edits"
    cmd = [
        runner_bin, "-p", prompt, "--mode", agy_mode, "--output-format", "json",
        "--print-timeout", f"{timeout}s", "--sandbox",
    ]
    if effort:
        cmd += ["--effort", effort]
    if model:
        cmd += ["--model", model]
    cmd += ["--log-file", str(cli_log), "--settings", json.dumps(AGY_SETTINGS)]
    display_cmd = f"{runner_bin} -p <派活单> --mode {agy_mode} --output-format json --print-timeout {timeout}s --sandbox"
    if effort:
        display_cmd += f" --effort {effort}"
    if model:
        display_cmd += f" --model {model}"

    started = time.monotonic()
    info = {
        "tool": "agy",
        "runner": "agy",
        "model": model_display(model),
        "cmd": display_cmd,
        "response": "",
        "status": "",
        "error": "",
        "denied": [],
        "stderr": "",
        "is_error": False,
    }
    before = recorder.snapshot_dir(workdir) if (root is not None and mode != "readonly") else {}
    try:
        proc = subprocess.run(
            cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True,
            timeout=timeout + 120, cwd=workdir, env=_child_env(),
        )
        info["returncode"], stdout, info["stderr"] = proc.returncode, proc.stdout, proc.stderr[-2000:]
    except subprocess.TimeoutExpired:
        info.update(returncode="timeout", status="TIMEOUT", error=f"超过 {timeout + 120} 秒仍未结束")
        stdout = ""
    except FileNotFoundError:
        raise wf.WFError(f"找不到 {runner_bin} 命令。请确认 Antigravity CLI 已安装并在 PATH 里。", code=1)

    info["seconds"] = round(time.monotonic() - started, 1)
    data = parse_agy(stdout)
    info.update(
        response=(data.get("response") or "").strip(),
        status=data.get("status", ""),
        error=data.get("error", "") or info["error"],
        denied=[d.get("display_name") or d.get("action") for d in data.get("denied_actions") or []],
        conversation_id=data.get("conversation_id") or "",
    )
    try:
        info["sandbox"] = "Terminal sandbox unavailable" not in cli_log.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        info["sandbox"] = None
    if root is not None:
        cmd_status = "ok" if succeeded(info) else f"failed({info.get('status') or info.get('returncode')})"
        actor = f"{role}(agy:{info['model']})"
        recorder.record_command(root, command=info["cmd"], source="dispatch", actor=actor, status=cmd_status, task_id=task_id)
        if mode != "readonly":
            _record_worktree_diff(root, workdir, before, actor=actor, tool="agy", task_id=task_id)
    return info


def _run_codex(
    prompt: str,
    workdir: Path,
    *,
    runner_bin: str,
    mode: str,
    model: str | None,
    effort: str | None,
    timeout: int,
    last_file: Path,
    log_file: Path,
    root: Path | None,
    task_id: str | None,
    role: str,
) -> dict:
    sandbox = "read-only" if mode == "readonly" else "workspace-write"
    cmd = [runner_bin, "exec", "--sandbox", sandbox, "-c", 'approval_policy="never"']
    if effort:
        cmd += ["-c", "model_reasoning_effort=" + json.dumps(effort)]
    if model:
        cmd += ["-m", model]
    cmd += ["-C", str(workdir), "-o", str(last_file), "-"]

    display_cmd = f"{runner_bin} exec --sandbox {sandbox} -c approval_policy=never"
    if effort:
        display_cmd += f" -c model_reasoning_effort={effort}"
    if model:
        display_cmd += f" -m {model}"
    display_cmd += " -C <worktree> -o <回执文件> -"

    started = time.monotonic()
    info = {
        "tool": "codex",
        "runner": "codex",
        "model": model_display(model),
        "cmd": display_cmd,
        "response": "",
        "status": "",
        "error": "",
        "denied": [],
        "stderr": "",
        "is_error": False,
    }
    before = recorder.snapshot_dir(workdir) if (root is not None and mode != "readonly") else {}
    try:
        proc = subprocess.run(
            cmd, input=prompt.encode("utf-8"), capture_output=True,
            timeout=timeout + 60, cwd=workdir, env=_child_env(),
        )
        info["returncode"] = proc.returncode
        log_file.write_bytes(proc.stdout + b"\n--- stderr ---\n" + proc.stderr)
        info["stderr"] = proc.stderr.decode("utf-8", errors="ignore")[-2000:]
    except subprocess.TimeoutExpired:
        info.update(returncode="timeout", status="TIMEOUT", error=f"超过 {timeout + 60} 秒仍未结束")
    except FileNotFoundError:
        raise wf.WFError(f"找不到 {runner_bin} 命令。请确认 Codex CLI 已安装并在 PATH 里。", code=1)

    info["seconds"] = round(time.monotonic() - started, 1)
    info["response"] = last_file.read_text(encoding="utf-8").strip() if last_file.is_file() else ""
    if root is not None:
        cmd_status = "ok" if succeeded(info) else f"failed({info.get('status') or info.get('returncode')})"
        actor = f"{role}(codex:{info['model']})"
        recorder.record_command(root, command=info["cmd"], source="dispatch", actor=actor, status=cmd_status, task_id=task_id)
        if mode != "readonly":
            _record_worktree_diff(root, workdir, before, actor=actor, tool="codex", task_id=task_id)
    return info


def _run_claude(
    prompt: str,
    workdir: Path,
    *,
    runner_bin: str,
    mode: str,
    model: str | None,
    effort: str | None,
    timeout: int,
    log_file: Path,
    root: Path | None,
    task_id: str | None,
    role: str,
) -> dict:
    cmd = [runner_bin, "-p", "--output-format", "json", "--no-session-persistence"]
    if effort:
        cmd += ["--effort", effort]
    if model:
        cmd += ["--model", model]
    if mode == "readonly":
        cmd += ["--permission-mode", "plan", "--permission-prompts", "none", "--tools", "Read,Grep,Glob"]
    elif mode == "write_docs":
        cmd += ["--permission-mode", "acceptEdits", "--permission-prompts", "none", "--tools", "Read,Grep,Glob,Write,Edit"]
    else:
        cmd += [
            "--permission-mode", "acceptEdits", "--tools", "Read,Grep,Glob,Write,Edit,Bash",
            "--allowedTools", "Read,Grep,Glob,Write,Edit,Bash",
        ]

    display_cmd = f"{runner_bin} -p --output-format json --no-session-persistence"
    if effort:
        display_cmd += f" --effort {effort}"
    if model:
        display_cmd += f" --model {model}"

    started = time.monotonic()
    info = {
        "tool": "claude",
        "runner": "claude",
        "model": model_display(model),
        "cmd": display_cmd,
        "response": "",
        "status": "",
        "error": "",
        "denied": [],
        "stderr": "",
        "is_error": False,
    }
    before = recorder.snapshot_dir(workdir) if (root is not None and mode != "readonly") else {}
    stdout = ""
    try:
        proc = subprocess.run(
            cmd, input=prompt.encode("utf-8"), capture_output=True,
            timeout=timeout + 60, cwd=workdir, env=_child_env(),
        )
        info["returncode"] = proc.returncode
        log_file.write_bytes(proc.stdout + b"\n--- stderr ---\n" + proc.stderr)
        stdout = proc.stdout.decode("utf-8", errors="ignore")
        info["stderr"] = proc.stderr.decode("utf-8", errors="ignore")[-2000:]
    except subprocess.TimeoutExpired:
        info.update(returncode="timeout", status="TIMEOUT", error=f"超过 {timeout + 60} 秒仍未结束")
    except FileNotFoundError:
        raise wf.WFError(f"找不到 {runner_bin} 命令。请确认 Claude Code CLI 已安装并在 PATH 里。", code=1)

    info["seconds"] = round(time.monotonic() - started, 1)
    data = parse_claude(stdout)
    if data:
        info["is_error"] = bool(data.get("is_error"))
        info["response"] = (data.get("result") or "").strip()
        info["denied"] = [d.get("tool_name") or str(d) for d in (data.get("permission_denials") or [])]
        usage = data.get("modelUsage")
        if not model and isinstance(usage, dict) and usage:
            info["model"] = ",".join(str(k) for k in usage.keys())
        if info["is_error"] and not info["error"]:
            info["error"] = info["response"][:300] or "claude 返回 is_error=true"
    if root is not None:
        cmd_status = "ok" if succeeded(info) else f"failed({info.get('status') or info.get('returncode')})"
        actor = f"{role}(claude:{info['model']})"
        recorder.record_command(root, command=info["cmd"], source="dispatch", actor=actor, status=cmd_status, task_id=task_id)
        if mode != "readonly":
            _record_worktree_diff(root, workdir, before, actor=actor, tool="claude", task_id=task_id)
    return info


def run_runner(
    spec: dict,
    prompt: str,
    workdir: Path,
    *,
    mode: str,
    scratch: Path,
    log_stem: str,
    root: Path | None,
    task_id: str | None,
    role: str,
    attempt_no: int,
) -> dict:
    runner = spec["runner"]
    runner_bin = spec.get("bin") or runner
    model = spec.get("model")
    timeout = spec["timeout"]
    effort = spec.get("reasoning_effort")
    if effort is not None and (not isinstance(effort, str) or not effort.strip()):
        raise wf.WFError("reasoning_effort 应为 CLI 支持的档位字符串或 null")
    if spec["role"] == "frontend":
        prompt = prepare_frontend_sheet_for_runner(prompt, runner)
    elif spec["role"] == "designer" and runner == "codex":
        prompt = "$frontend-design\n\n" + prompt
    if runner == "agy":
        return _run_agy(
            prompt, workdir, runner_bin=runner_bin, mode=mode, model=model, effort=effort, timeout=timeout,
            cli_log=scratch / f"{log_stem}-{attempt_no}.cli.log", root=root, task_id=task_id, role=role,
        )
    if runner == "codex":
        last_file = scratch / f"{log_stem}-last-message.md"
        if last_file.exists():
            last_file.unlink()
        return _run_codex(
            prompt, workdir, runner_bin=runner_bin, mode=mode, model=model, effort=effort, timeout=timeout,
            last_file=last_file, log_file=scratch / f"{log_stem}-{attempt_no}.log",
            root=root, task_id=task_id, role=role,
        )
    if runner == "claude":
        return _run_claude(
            prompt, workdir, runner_bin=runner_bin, mode=mode, model=model, effort=effort, timeout=timeout,
            log_file=scratch / f"{log_stem}-{attempt_no}.log", root=root, task_id=task_id, role=role,
        )
    raise wf.WFError(f"不支持的智能体 runner：{runner!r}（可选：codex、agy、claude）", code=1)


def succeeded(info: dict) -> bool:
    if info.get("tool") == "agy":
        return info.get("status") == "SUCCESS" and bool(info.get("response"))
    if info.get("tool") == "claude":
        return info.get("returncode") == 0 and not info.get("is_error") and bool(info.get("response"))
    return info.get("returncode") == 0 and bool(info.get("response"))


def attempt_with_retry(label: str, run_fn, log_name: str, scratch: Path) -> tuple[dict, int]:
    """外部角色超时、限额或没有输出时重试一次。"""
    info = {}
    for tries in (1, 2):
        say(f"[{label}] 第 {tries} 次调用…")
        info = run_fn(tries)
        info["log"] = str(log_name)
        (scratch / log_name).write_text(
            f"# {label} 第 {tries} 次\n# runner={info.get('runner')} model={info.get('model')} "
            f"status={info.get('status')} returncode={info.get('returncode')} "
            f"seconds={info.get('seconds')}\n# error={info.get('error')}\n# stderr\n{info.get('stderr', '')}\n",
            encoding="utf-8",
        )
        if succeeded(info):
            say(f"[{label}] 第 {tries} 次调用成功（{info.get('runner')}:{info.get('model')}），用时 {seconds_text(info['seconds'])}")
            return info, tries
        say(
            f"[{label}] 第 {tries} 次调用没有输出：{info.get('error') or info.get('status') or info.get('returncode')}"
            + ("，重试一次" if tries == 1 else "")
        )
    return info, 2


def execute_role(
    spec: dict,
    prompt: str,
    workdir: Path,
    *,
    mode: str,
    scratch: Path,
    log_stem: str,
    root: Path,
    task_id: str,
    role_label: str,
) -> dict:
    """执行主配置，若失败且配置了 fallback 则切换备用智能体/模型再试一次。"""
    label = f"{role_label} {spec['runner']}({model_display(spec.get('model'))})"
    try:
        info, _ = attempt_with_retry(
            label,
            lambda n: run_runner(
                spec, prompt, workdir, mode=mode, scratch=scratch, log_stem=log_stem,
                root=root, task_id=task_id, role=spec["name"], attempt_no=n,
            ),
            f"{log_stem}.log",
            scratch,
        )
        if succeeded(info) or not spec.get("fallback"):
            return info

    except wf.WFError as error:
        if error.code != 1 or not spec.get("fallback"):
            raise
        say(f"[{label}] 执行器启动失败：{error}")
    fb = dict(spec["fallback"])
    fb["role"] = spec["role"]
    fb["name"] = spec["name"]
    fb_label = f"{role_label}[备用] {fb['runner']}({model_display(fb.get('model'))})"
    say(f"[{label}] 主配置失败，切换到备用 {fb['runner']}({model_display(fb.get('model'))})…")
    return attempt_with_retry(
        fb_label,
        lambda n: run_runner(
            fb, prompt, workdir, mode=mode, scratch=scratch, log_stem=f"{log_stem}-fallback",
            root=root, task_id=task_id, role=spec["name"], attempt_no=n,
        ),
        f"{log_stem}-fallback.log",
        scratch,
    )[0]


# ---------------------------------------------------------------- 验收命令与范围检查

def run_tests(
    worktree: Path,
    commands: list[str],
    timeout: int = 600,
    *,
    root: Path | None = None,
    task_id: str | None = None,
    role: str = "verify",
) -> list[dict]:
    results = []
    for command in commands:
        started = time.monotonic()
        before = recorder.snapshot_dir(worktree) if root is not None else {}
        try:
            proc = subprocess.run(command, shell=True, cwd=worktree, capture_output=True, text=True, timeout=timeout)
            code, output = proc.returncode, (proc.stdout or "") + (proc.stderr or "")
        except subprocess.TimeoutExpired:
            code, output = "timeout", f"超过 {timeout} 秒"
        if root is not None:
            cmd_status = "ok" if code == 0 else f"failed(exit={code})"
            actor = f"test({role})"
            recorder.record_command(root, command=command, source="dispatch", actor=actor, status=cmd_status, task_id=task_id)
            _record_worktree_diff(root, worktree, before, actor=actor, tool="test", task_id=task_id)
        results.append({
            "command": command,
            "code": code,
            "passed": code == 0,
            "seconds": round(time.monotonic() - started, 1),
            "output": tail(output),
        })
    return results


def scope_report(worktree: Path, allowed: list[str]) -> tuple[list[str], list[str]]:
    changed = wf.changed_files(worktree)
    return changed, [path for path in changed if not allowed_path(path, allowed)]


# ---------------------------------------------------------------- 回执与产物落盘

def write_receipt(
    task: Path,
    role: str,
    runner: str,
    model: str,
    worktree: Path,
    branch: str,
    reply: str,
    rounds: list[dict],
    changed: list[str],
    violations: list[str],
    tests: list[dict],
) -> Path:
    folder = task / "05-dispatch"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"receipt-{role}.md"
    if path.exists():
        path.rename(folder / f"receipt-{role}.prev-{time.strftime('%Y%m%d-%H%M%S')}.md")
    lines = [
        f"# 回执 — {role}（{runner}:{model}）",
        "",
        "<!-- 由派活脚本生成。“模型回执”是外部角色的最终回复，没有经过验证；"
        "“脚本检查”是脚本自己跑出来的结果。两者不一致时以脚本检查为准。 -->",
        "",
        "## 模型回执（未经主控验证）",
        "",
        reply.strip() or "（模型没有输出回执）",
        "",
        "## 脚本检查",
        "",
        f"- 执行器：`{runner}`，模型：`{model}`",
        f"- worktree：`{worktree.name}`，分支 `{branch}`",
        f"- 改动文件 {len(changed)} 个，越界 {len(violations)} 个",
    ]
    lines += [f"  - 改动：`{p}`" for p in changed]
    lines += [f"  - 越界：`{p}`" for p in violations]
    lines.append(f"- 脚本代跑的验收命令：{len(tests)} 条，通过 {sum(1 for t in tests if t['passed'])} 条")
    for test in tests:
        lines += [
            f"  - `{test['command']}` → {'通过' if test['passed'] else '未通过'}"
            f"（退出码 {test['code']}，{seconds_text(test['seconds'])}）",
            "",
            "    ```",
            *(f"    {row}" for row in test["output"].splitlines()),
            "    ```",
            "",
        ]
    lines += ["## 运行信息", ""]
    for index, info in enumerate(rounds, 1):
        lines += [
            f"### 第 {index} 轮",
            "",
            f"- 智能体：{info.get('runner')}；模型：{info.get('model')}；用时 {seconds_text(info.get('seconds', 0))}；"
            f"状态 {info.get('status') or info.get('returncode')}",
            f"- 命令：`{info.get('cmd')}`",
        ]
        if info.get("denied"):
            lines.append(f"- 模型尝试过被拒绝的操作：{', '.join(info['denied'])}")
        if info.get("sandbox") is False:
            lines.append("- agy 报告本次终端沙箱不可用，请核对执行器日志")
        if info.get("log"):
            lines.append(f"- 原始日志：`.ai/.scratch/{task.name}/{info['log']}`（不归档）")
        lines.append("")
    path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
    return path


def need_task(root: Path, task_id: str) -> Path:
    task = wf.task_dir(root, task_id)
    if not task.is_dir():
        raise wf.WFError(f"任务目录不存在：{task.relative_to(root)}")
    return task


def scratch_dir(root: Path, task_id: str) -> Path:
    folder = root / ".ai" / ".scratch" / task_id
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _write_doc(root: Path, path: Path, content: str, *, actor: str, task_id: str) -> None:
    existed = path.exists()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    if not recorder.has_active_bash_snapshot(root):
        recorder.record_file(
            root,
            path=recorder.normalize_path(root, path),
            source="dispatch",
            actor=actor,
            tool="dispatch",
            action="modify" if existed else "create",
            task_id=task_id,
        )


def _print_result_summary(label: str, path: Path, root: Path, raw_text: str) -> None:
    rel = path.relative_to(root) if path.is_relative_to(root) else path
    say(f"[{label}] 已写入 {rel}")
    say("--- 摘要 ---")
    say(extract_summary(raw_text))


# ---------------------------------------------------------------- 各角色阶段命令

def cmd_scout(args, root: Path) -> int:
    task = need_task(root, args.task)
    requirement = task / "01-requirement.md"
    if not nonempty(requirement):
        raise wf.WFError("缺少需求记录 01-requirement.md")
    config = wf.load_config(root)
    spec = resolve_role_spec(config, "scout", cli_runner=args.runner, cli_model=args.model, cli_timeout=args.timeout)
    worktree, revision = create_temp_worktree(root, f"{args.task}-scout", "HEAD")
    say(f"已创建一次性只读 worktree：{worktree.relative_to(root)}（HEAD@{revision}）")
    template = (HERE / "templates" / "scout.md").read_text(encoding="utf-8")
    prompt = template.replace("{requirement}", requirement.read_text(encoding="utf-8").strip())
    scratch = scratch_dir(root, args.task)
    try:
        info = execute_role(
            spec, prompt, worktree, mode="readonly", scratch=scratch, log_stem="scout",
            root=root, task_id=args.task, role_label="摸底",
        )
    finally:
        remove_temp_worktree(root, worktree)

    if not succeeded(info):
        raise wf.WFError(
            f"摸底角色未产出报告（{info.get('error') or info.get('status') or info.get('returncode')}）。"
            "请检查对应 CLI 配置或用 --runner/--model 重试。",
            code=3,
        )

    header = (
        f"<!-- 由派活脚本生成：只读摸底报告。\n"
        f"     智能体 {info['runner']}；模型 {info['model']}；基线 HEAD@{revision}；时间 {wf.now_iso()} -->\n\n"
    )
    out_file = task / "plans" / "context.md"
    _write_doc(root, out_file, header + info["response"].strip() + "\n", actor=f"scout({info['runner']}:{info['model']})", task_id=args.task)
    _print_result_summary("摸底", out_file, root, info["response"])
    return 0


def _run_single_planner(
    slot: dict,
    prompt: str,
    worktree: Path,
    ref: str,
    revision: str,
    task: Path,
    root: Path,
    scratch: Path,
) -> tuple[dict, Path | None, dict]:
    info = execute_role(
        slot, prompt, worktree, mode="readonly", scratch=scratch,
        log_stem=f"plan-{slot['name']}", root=root, task_id=task.name, role_label=f"方案[{slot['name']}]",
    )
    if not succeeded(info):
        return slot, None, info
    plan_file = task / "plans" / f"{slot['name']}.md"
    header = (
        f"<!-- 由派活脚本生成：独立方案（{slot['name']}）。只给了需求和代码背景。\n"
        f"     智能体 {info['runner']}；模型 {info['model']}；只读 worktree 基于 {ref}@{revision}；时间 {wf.now_iso()} -->\n\n"
    )
    _write_doc(
        root, plan_file, header + info["response"].strip() + "\n",
        actor=f"planner:{slot['name']}({info['runner']}:{info['model']})", task_id=task.name,
    )
    return slot, plan_file, info


def cmd_plan(args, root: Path) -> int:
    task = need_task(root, args.task)
    context, requirement = task / "plans" / "context.md", task / "01-requirement.md"
    if not nonempty(context):
        raise wf.WFError("缺少代码背景 plans/context.md。先运行 gnf dispatch scout，再出方案。")
    if not nonempty(requirement):
        raise wf.WFError("缺少需求记录 01-requirement.md")

    config = wf.load_config(root)
    short = args.short or wf.read_status(task).get("short") == "true"
    ref = f"task/{args.task}" if wf.branch_exists(root, f"task/{args.task}") else "HEAD"
    scratch = scratch_dir(root, args.task)
    req_text = requirement.read_text(encoding="utf-8").strip()
    ctx_text = context.read_text(encoding="utf-8").strip()
    ui_flag = wf.read_status(task).get("ui") == "true"

    plan_files: list[Path] = []
    if args.only != "synthesize":
        planners = resolve_planners(config, args)
        if short and len(planners) > 1 and not args.planner:
            planners = planners[:1]

        template = (HERE / "templates" / "planner.md").read_text(encoding="utf-8")
        prompt = template.replace("{context}", ctx_text).replace("{requirement}", req_text)

        worktrees: list[tuple[dict, Path, str]] = []
        try:
            for slot in planners:
                wt, rev = create_temp_worktree(root, f"{args.task}-plan-{slot['name']}", ref)
                say(f"已创建一次性只读 worktree：{wt.relative_to(root)}（{ref}@{rev}）")
                worktrees.append((slot, wt, rev))

            if len(worktrees) == 1:
                slot, wt, rev = worktrees[0]
                results = [_run_single_planner(slot, prompt, wt, ref, rev, task, root, scratch)]
            else:
                with ThreadPoolExecutor(max_workers=len(worktrees)) as pool:
                    futures = [
                        pool.submit(_run_single_planner, slot, prompt, wt, ref, rev, task, root, scratch)
                        for slot, wt, rev in worktrees
                    ]
                    results = [f.result() for f in futures]
        finally:
            for _slot, wt, _rev in worktrees:
                remove_temp_worktree(root, wt)

        failures = []
        for slot, pfile, info in results:
            if pfile is not None:
                plan_files.append(pfile)
                say(f"已写入 {pfile.relative_to(root)}")
            else:
                failures.append(f"{slot['name']}({slot['runner']}): {info.get('error') or info.get('status') or info.get('returncode')}")
        if not plan_files:
            raise wf.WFError("所有独立方案角色都未给出方案：" + "；".join(failures), code=3)
        if failures:
            say("部分方案槽位未产出（继续用已产出方案合成）：" + "；".join(failures))

    if args.only == "planners":
        return 0

    if not plan_files:
        plan_files = sorted(p for p in (task / "plans").glob("*.md") if p.name != "context.md" and nonempty(p))
    if not plan_files:
        raise wf.WFError("plans/ 下没有可合成的独立方案，请先运行 --only planners 或完整 plan。")

    synth_spec = resolve_role_spec(
        config, "synthesizer",
        cli_runner=args.runner if args.only == "synthesize" else None,
        cli_model=args.model if args.only == "synthesize" else None,
        cli_timeout=args.timeout,
    )
    synth_wt, synth_rev = create_temp_worktree(root, f"{args.task}-synth", ref)
    try:
        plans_blob = "\n\n---\n\n".join(
            f"### 方案：{p.name}\n\n{p.read_text(encoding='utf-8').strip()}" for p in plan_files
        )
        synth_tpl = (HERE / "templates" / "synthesizer.md").read_text(encoding="utf-8")
        ui_hint = f"是（拍板前请运行 gnf dispatch design {args.task} 生成原型 .ai/tasks/{args.task}/03-design/index.html）" if ui_flag else "否"
        summary_hint = f"共对比 {len(plan_files)} 份方案（{', '.join(p.name for p in plan_files)}）"
        synth_prompt = (
            synth_tpl.replace("{short}", str(short).lower())
            .replace("{requirement}", req_text)
            .replace("{context}", ctx_text)
            .replace("{plans}", plans_blob)
            .replace("{ui_hint}", ui_hint)
            .replace("{plan_summary_hint}", summary_hint)
        )
        synth_info = execute_role(
            synth_spec, synth_prompt, synth_wt, mode="readonly", scratch=scratch,
            log_stem="synthesizer", root=root, task_id=args.task, role_label="方案合成",
        )
    finally:
        remove_temp_worktree(root, synth_wt)

    if not succeeded(synth_info):
        raise wf.WFError(
            f"方案合成角色未产出结果（{synth_info.get('error') or synth_info.get('status') or synth_info.get('returncode')}）。",
            code=3,
        )

    header = (
        f"<!-- 由派活脚本合成：基于 {', '.join(p.name for p in plan_files)}。\n"
        f"     智能体 {synth_info['runner']}；模型 {synth_info['model']}；时间 {wf.now_iso()} -->\n\n"
    )
    final_plan = task / "02-plan.md"
    _write_doc(
        root, final_plan, header + synth_info["response"].strip() + "\n",
        actor=f"synthesizer({synth_info['runner']}:{synth_info['model']})", task_id=args.task,
    )
    _print_result_summary("最终方案", final_plan, root, synth_info["response"])
    return 0


def _sync_allowed_worktree_outputs(
    worktree: Path,
    before_files: set[str],
    allowed_prefixes: tuple[str, ...],
    root: Path,
    *,
    actor: str,
    task_id: str,
) -> tuple[list[Path], list[str]]:
    after_files = set(wf.changed_files(worktree))
    produced = sorted(after_files - before_files)
    # Also check modified files if any existed beforehand
    violations = [p for p in produced if not any(p == pref.rstrip("/") or (pref.endswith("/") and p.startswith(pref)) for pref in allowed_prefixes)]
    if violations:
        return [], violations
    copied: list[Path] = []
    for rel in produced:
        src = worktree / rel
        if not src.is_file():
            continue
        dst = root / rel
        existed = dst.exists()
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        copied.append(dst)
        if not recorder.has_active_bash_snapshot(root):
            recorder.record_file(
                root, path=rel, source="dispatch", actor=actor, tool="dispatch",
                action="modify" if existed else "create", task_id=task_id,
            )
    return copied, []


def cmd_design(args, root: Path) -> int:
    task = need_task(root, args.task)
    requirement, plan = task / "01-requirement.md", task / "02-plan.md"
    if not nonempty(plan):
        raise wf.WFError("缺少最终方案 02-plan.md。先完成出方案，再生成设计稿。")
    config = wf.load_config(root)
    spec = resolve_role_spec(config, "designer", cli_runner=args.runner, cli_model=args.model, cli_timeout=args.timeout)
    worktree, revision = create_temp_worktree(root, f"{args.task}-design", "HEAD")
    say(f"已创建一次性设计 worktree：{worktree.relative_to(root)}（HEAD@{revision}）")
    scratch = scratch_dir(root, args.task)
    try:
        (worktree / ".ai" / "tasks" / args.task / "03-design").mkdir(parents=True, exist_ok=True)
        before_files = set(wf.changed_files(worktree))
        template = (HERE / "templates" / "designer.md").read_text(encoding="utf-8")
        prompt = (
            template.replace("{task_id}", args.task)
            .replace("{requirement}", requirement.read_text(encoding="utf-8").strip() if requirement.is_file() else "")
            .replace("{plan}", plan.read_text(encoding="utf-8").strip())
        )
        info = execute_role(
            spec, prompt, worktree, mode="write_docs", scratch=scratch, log_stem="designer",
            root=root, task_id=args.task, role_label="设计稿",
        )
        if not succeeded(info):
            raise wf.WFError(
                f"设计角色未产出原型（{info.get('error') or info.get('status') or info.get('returncode')}）。",
                code=3,
            )
        prefix = f".ai/tasks/{args.task}/03-design/"
        copied, violations = _sync_allowed_worktree_outputs(
            worktree, before_files, (prefix + "index.html", prefix + "README.md"), root,
            actor=f"designer({info['runner']}:{info['model']})", task_id=args.task,
        )
    finally:
        remove_temp_worktree(root, worktree)

    if violations:
        raise wf.WFError(f"设计角色修改了允许范围以外的文件：{', '.join(violations)}", code=4)
    if not nonempty(task / "03-design/index.html"):
        raise wf.WFError("设计角色未生成 .html 原型文件（预期 .ai/tasks/<ID>/03-design/index.html）。", code=3)
    say(f"[设计稿] 已生成 {len(copied)} 个文件：{', '.join(str(p.relative_to(root)) for p in copied)}")
    say("--- 摘要 ---")
    say(extract_summary(info["response"]))
    return 0


def cmd_contract(args, root: Path) -> int:
    task = need_task(root, args.task)
    approved, why = wf.is_approved(task)
    if not approved:
        raise wf.WFError(f"拒绝定接口：任务 {args.task} 还没有拍板（{why}）。")
    plan = task / "02-plan.md"
    if not nonempty(plan):
        raise wf.WFError("缺少已拍板方案 02-plan.md")

    config = wf.load_config(root)
    spec = resolve_role_spec(config, "architect", cli_runner=args.runner, cli_model=args.model, cli_timeout=args.timeout)
    status = wf.read_status(task)
    short = args.short or status.get("short") == "true"
    ui = status.get("ui") == "true"
    htmls = sorted((task / "03-design").glob("*.html"))
    prototype_path = str(htmls[0].relative_to(root)) if htmls else "无"

    ref = f"task/{args.task}" if wf.branch_exists(root, f"task/{args.task}") else "HEAD"
    worktree, revision = create_temp_worktree(root, f"{args.task}-architect", ref)
    say(f"已创建一次性架构 worktree：{worktree.relative_to(root)}（{ref}@{revision}）")
    scratch = scratch_dir(root, args.task)
    try:
        (worktree / ".ai" / "tasks" / args.task / "05-dispatch").mkdir(parents=True, exist_ok=True)
        before_files = set(wf.changed_files(worktree))
        template = (HERE / "templates" / "architect.md").read_text(encoding="utf-8")
        dispatch_tpl = (HERE / "templates" / "dispatch.md").read_text(encoding="utf-8")
        req_file = task / "01-requirement.md"
        ctx_file = task / "plans" / "context.md"
        contract_rule = "短路径可不写 04-contract.md" if short else f".ai/tasks/{args.task}/04-contract.md"
        prototype_rule = (
            f"本次涉及界面，frontend.md 必须引用原型路径 `{prototype_path}`。"
            if ui
            else "本次不涉及界面原型引用。"
        )
        prompt = (
            template.replace("{task_id}", args.task)
            .replace("{short}", str(short).lower())
            .replace("{ui}", str(ui).lower())
            .replace("{prototype_path}", prototype_path)
            .replace("{approval_comment}", str((wf.approval(task) or {}).get("comment") or "无"))
            .replace("{contract_rule}", contract_rule)
            .replace("{prototype_rule}", prototype_rule)
            .replace("{requirement}", req_file.read_text(encoding="utf-8").strip() if req_file.is_file() else "")
            .replace("{context}", ctx_file.read_text(encoding="utf-8").strip() if ctx_file.is_file() else "")
            .replace("{plan}", plan.read_text(encoding="utf-8").strip())
            .replace("{dispatch_template}", dispatch_tpl)
        )
        info = execute_role(
            spec, prompt, worktree, mode="write_docs", scratch=scratch, log_stem="architect",
            root=root, task_id=args.task, role_label="接口与派活",
        )
        if not succeeded(info):
            raise wf.WFError(
                f"架构角色未产出接口/派活单（{info.get('error') or info.get('status') or info.get('returncode')}）。",
                code=3,
            )
        allowed_prefixes = (
            f".ai/tasks/{args.task}/04-contract.md",
            *(f".ai/tasks/{args.task}/05-dispatch/{role}.md" for role in WRITE_ROLES),
        )
        copied, violations = _sync_allowed_worktree_outputs(
            worktree, before_files, allowed_prefixes, root,
            actor=f"architect({info['runner']}:{info['model']})", task_id=args.task,
        )
    finally:
        remove_temp_worktree(root, worktree)

    if violations:
        raise wf.WFError(f"架构角色修改了允许范围以外的文件：{', '.join(violations)}", code=4)
    if not short and not nonempty(task / "04-contract.md"):
        raise wf.WFError("架构角色未生成 04-contract.md。", code=3)

    sheets = [r for r in WRITE_ROLES if (task / "05-dispatch" / f"{r}.md").is_file()]
    if not sheets:
        raise wf.WFError("架构角色未生成任何派活单（05-dispatch/frontend.md 或 backend.md）。", code=3)
    for r in sheets:
        load_sheet(task / "05-dispatch" / f"{r}.md", r, root, need_prototype=ui)

    say(f"[接口与派活] 已生成：{', '.join(str(p.relative_to(root)) for p in copied)}")
    say("--- 摘要 ---")
    say(extract_summary(info["response"]))
    return 0


def build_fix_prompt(sheet_prompt: str, tests: list[dict]) -> str:
    failed = [t for t in tests if not t["passed"]]
    details = "\n\n".join(f"$ {t['command']}\n（退出码 {t['code']}）\n{t['output']}" for t in failed)
    return (
        "上一次实现后，派活脚本在 worktree 里复跑验收命令仍未通过，下面是失败输出（末尾若干行）。\n"
        "请只修复失败部分，不要扩大改动范围，不要改接口，可在沙箱内运行验收命令验证。"
        "修完后按原派活单格式输出完整回执。\n\n"
        f"{details}\n\n---\n\n原派活单参考：\n{sheet_prompt}"
    )


def cmd_write(args, root: Path, role: str) -> int:
    task = need_task(root, args.task)
    approved, why = wf.is_approved(task)
    if not approved:
        raise wf.WFError(f"拒绝派活：任务 {args.task} 还没有拍板（{why}）。用户拍板之后才能让外部角色写代码。")
    short = wf.read_status(task).get("short") == "true"
    if not nonempty(task / "04-contract.md") and not short:
        say("警告：没有找到 04-contract.md。完整流程应先把接口约定写好再派活。")
    sheet_path = Path(args.sheet) if args.sheet else task / "05-dispatch" / f"{role}.md"
    need_prototype = wf.read_status(task).get("ui") == "true"
    sheet, meta = load_sheet(sheet_path.resolve(), role, root, need_prototype)

    config = wf.load_config(root)
    spec = resolve_role_spec(
        config, role, cli_runner=args.runner, cli_model=args.model,
        cli_timeout=args.timeout, cli_fix_rounds=args.fix_rounds,
    )
    worktree, branch = prepare_write_worktree(root, args.task, role)
    scratch = scratch_dir(root, args.task)

    adapted_sheet = sheet
    rework_parts = []
    if getattr(args, "rework", False):
        must_fix = wf.review_findings(wf.review_section(task, "代码审查"))
        if must_fix:
            rework_parts.append(must_fix)
    if getattr(args, "rework_note", None):
        rework_parts.append(args.rework_note.strip())
    if rework_parts:
        adapted_sheet = adapted_sheet.rstrip() + "\n\n## 本次返工要求（审查/验收发现的问题）\n\n" + "\n\n".join(rework_parts)

    prompt = adapted_sheet.rstrip() + footer()
    rounds, tests, reply = [], [], ""

    total = 1 + max(0, spec["fix_rounds"])
    for round_no in range(1, total + 1):
        round_prompt = prompt if round_no == 1 else build_fix_prompt(prompt, tests)
        round_label = ROLE_LABELS[role] if total == 1 else f"{ROLE_LABELS[role]} 第 {round_no} 轮"
        log_stem = f"{role}-{spec['runner']}" if total == 1 else f"{role}-{spec['runner']}-{round_no}"
        info_run = execute_role(
            spec, round_prompt, worktree, mode="write_code", scratch=scratch,
            log_stem=log_stem, root=root, task_id=args.task, role_label=round_label,
        )
        rounds.append(info_run)
        reply = info_run["response"] or reply
        if not succeeded(info_run):
            break
        tests = run_tests(worktree, meta["test_commands"], args.test_timeout, root=root, task_id=args.task, role=role)
        if all(t["passed"] for t in tests):
            break
        if round_no == total and total > 1:
            say(f"[{round_label}] 验收命令仍未通过，已用完 {spec['fix_rounds']} 轮修复机会")

    changed, violations = scope_report(worktree, meta["allowed_paths"])
    used_runner = rounds[-1].get("runner", spec["runner"]) if rounds else spec["runner"]
    used_model = rounds[-1].get("model", model_display(spec["model"])) if rounds else model_display(spec["model"])
    receipt_existed = (task / "05-dispatch" / f"receipt-{role}.md").exists()
    receipt = write_receipt(
        task, role, used_runner, used_model, worktree, branch, reply, rounds, changed, violations, tests
    )
    if not recorder.has_active_bash_snapshot(root):
        recorder.record_file(
            root,
            path=recorder.normalize_path(root, receipt),
            source="dispatch",
            actor=f"{role}({used_runner}:{used_model})",
            tool="dispatch",
            action="modify" if receipt_existed else "create",
            task_id=args.task,
        )
    say(f"回执已写入 {receipt.relative_to(root)}（改动 {len(changed)} 个，越界 {len(violations)} 个）")
    if violations:
        say(f"发现 {len(violations)} 个越界改动：{', '.join(violations)}")
    if not succeeded(rounds[-1]):
        say("外部角色没有输出。请检查 CLI/配置后重试，或切换备用模型。")
        return 3
    if violations:
        return 4
    if tests and not all(t["passed"] for t in tests):
        say("验收命令未全部通过。")
        return 5
    return 0


def cmd_overlap(args, root: Path) -> int:
    task = need_task(root, args.task)
    metas = {}
    for role in WRITE_ROLES:
        path = task / "05-dispatch" / f"{role}.md"
        if path.is_file():
            _text, metas[role] = load_sheet(path.resolve(), role, root, need_prototype=False)
    if not metas:
        raise wf.WFError("没有派活单，请先运行 contract")
    if len(metas) == 1:
        say(f"单角色：只派 {next(iter(metas))}，完成后进入验收。")
        return 0

    def prefix(pattern: str) -> str:
        if pattern.startswith("./"):
            pattern = pattern[2:]
        cuts = [pattern.find(ch) for ch in "*?[" if ch in pattern]
        if not cuts:
            return pattern.rstrip("/")
        # The wildcard can match part of the last component (e.g. web/app*.js).
        return pattern[:min(cuts)].rpartition("/")[0]

    def overlaps(a: str, b: str) -> bool:
        pa, pb = prefix(a), prefix(b)
        if not pa or not pb:
            return True
        return pa == pb or pa.startswith(pb + "/") or pb.startswith(pa + "/")

    hits = [
        (a, b)
        for a in metas["frontend"]["allowed_paths"]
        for b in metas["backend"]["allowed_paths"]
        if overlaps(a, b)
    ]
    if hits:
        say("串行：前后端的允许路径可能重叠 → " + "；".join(f"{a} × {b}" for a, b in hits))
        say("先派一方，merge 并验收后再派另一方。")
        return 0
    say("可以并行：前后端允许修改的路径不重叠。")
    return 0


# ---------------------------------------------------------------- 合并、验收、审查、发布、归档

def _merge_role_branches(root: Path, task: Path, task_id: str, roles: list[str]) -> list[str]:
    wf.require_repo(root)
    task_branch = f"task/{task_id}"
    if not wf.branch_exists(root, task_branch):
        raise wf.WFError(f"任务分支 {task_branch} 不存在。")

    merged: list[str] = []
    for role in roles:
        wt = root / ".worktrees" / f"{task_id}-{role}"
        branch = f"task/{task_id}-{role}"
        sheet_path = task / "05-dispatch" / f"{role}.md"
        if not sheet_path.is_file():
            if wt.is_dir() or wf.branch_exists(root, branch):
                raise wf.WFError(f"{role} 存在角色分支或工作区但缺少派活单，请检查任务状态")
            continue
        if wt.is_dir():
            _t, meta = load_sheet(sheet_path.resolve(), role, root, need_prototype=False)
            _changed, violations = scope_report(wt, meta["allowed_paths"])
            if violations:
                raise wf.WFError(f"{role} worktree 存在越界改动，拒绝合并：{', '.join(violations)}", code=4)
            if wf.changed_files(wt):
                wf.git(wt, "add", "-A")
                wf.git(wt, "commit", "-m", f"feat({role}): 验收前提交({task_id})")
        if not wf.branch_exists(root, branch):
            continue
        cur_branch = wf.git_out(root, "rev-parse", "--abbrev-ref", "HEAD")
        if cur_branch != task_branch:
            wf.git(root, "switch", task_branch)
        is_anc = wf.git(root, "merge-base", "--is-ancestor", branch, task_branch, check=False).returncode == 0
        if not is_anc:
            wf.git(root, "merge", "--no-ff", branch, "-m", f"dev({task_id}): 合并 {role}")
            merged.append(branch)
    return merged


def cmd_merge(args, root: Path) -> int:
    task = need_task(root, args.task)
    approved, why = wf.is_approved(task)
    if not approved:
        raise wf.WFError(f"任务尚未拍板（{why}）")
    roles = [args.role] if args.role != "all" else list(WRITE_ROLES)
    merged = _merge_role_branches(root, task, args.task, roles)
    if merged:
        say(f"[合并] 已合并分支到 task/{args.task}：{', '.join(merged)}")
    else:
        say(f"[合并] task/{args.task} 已包含全部角色改动（无需新增合并提交）")
    return 0


def _collect_all_test_commands(root: Path, task: Path, config: dict, extra_key: str) -> list[str]:
    commands: list[str] = []
    for role in WRITE_ROLES:
        sheet_path = task / "05-dispatch" / f"{role}.md"
        if sheet_path.is_file():
            try:
                _t, meta = load_sheet(sheet_path.resolve(), role, root, need_prototype=False)
                commands.extend(meta["test_commands"])
            except wf.WFError:
                pass
    extra = config.get(extra_key)
    if isinstance(extra, list):
        commands.extend(str(c).strip() for c in extra if str(c).strip())
    return list(dict.fromkeys(commands))


def _update_review_doc(task: Path, section_title: str, content: str) -> Path:
    path = task / "06-review.md"
    existing = path.read_text(encoding="utf-8") if path.is_file() else f"# 验收与审查记录 — {task.name}\n"
    pattern = re.compile(rf"(?ms)^## {re.escape(section_title)}\b.*?(?=^## |\Z)")
    block = f"## {section_title}\n\n{content.strip()}\n\n"
    if pattern.search(existing):
        updated = pattern.sub(block, existing, count=1)
    else:
        updated = existing.rstrip() + "\n\n" + block
    path.write_text(updated.rstrip() + "\n", encoding="utf-8")
    return path


def _generate_review_diff(root: Path, task: Path, task_id: str, base_override: str | None = None) -> tuple[Path, str, str]:
    base = base_override or wf.default_branch(root, task)
    task_branch = f"task/{task_id}"
    diff_ref = f"{base}...{task_branch}" if wf.branch_exists(root, task_branch) else f"{base}...HEAD"
    diff_text = wf.git(root, "diff", diff_ref, check=False).stdout
    diff_stat = wf.git(root, "diff", "--stat", diff_ref, check=False).stdout.strip()
    diff_file = scratch_dir(root, task_id) / "review.diff"
    diff_file.write_text(diff_text, encoding="utf-8")
    return diff_file, diff_stat, diff_ref


def cmd_verify(args, root: Path) -> int:
    task = need_task(root, args.task)
    approved, why = wf.is_approved(task)
    if not approved:
        raise wf.WFError(f"任务尚未拍板（{why}）")
    config = wf.load_config(root)

    missing = wf.missing_receipts(task, root, wf.read_status(task))
    if missing:
        raise wf.WFError("验收前缺少派活回执：" + "、".join(missing))
    merged = []
    if not args.no_merge:
        merged = _merge_role_branches(root, task, args.task, list(WRITE_ROLES))

    task_branch = f"task/{args.task}"
    if wf.branch_exists(root, task_branch):
        cur = wf.git_out(root, "rev-parse", "--abbrev-ref", "HEAD")
        if cur != task_branch:
            wf.git(root, "switch", task_branch)

    commands = _collect_all_test_commands(root, task, config, "verify_commands")
    tests = run_tests(root, commands, timeout=args.test_timeout, root=root, task_id=args.task, role="verify")
    diff_file, diff_stat, diff_ref = _generate_review_diff(root, task, args.task, args.base)

    passed_count = sum(1 for t in tests if t["passed"])
    lines = [
        f"- 时间：{wf.now_iso()}",
        f"- 合并分支：{', '.join(merged) if merged else '无新合并（或已跳过）'}",
        f"- Diff 基线：`{diff_ref}`（已存入 `.ai/.scratch/{args.task}/review.diff`）",
        f"- 验收命令：{len(tests)} 条，通过 {passed_count} 条",
    ]
    if diff_stat:
        lines += ["", "### 变更统计", "", "```", diff_stat, "```"]
    for t in tests:
        lines += [
            "",
            f"- `{t['command']}` → {'通过' if t['passed'] else '未通过'}（退出码 {t['code']}，{seconds_text(t['seconds'])}）",
            "  ```",
            *(f"  {row}" for row in t["output"].splitlines()),
            "  ```",
        ]
    # 新的验收覆盖上一轮结论，后续 release 必须等本轮独立审查。
    review_path = task / "06-review.md"
    if review_path.is_file():
        previous = review_path.read_text(encoding="utf-8")
        review_path.write_text(re.sub(r"(?ms)^## 代码审查\s*\n.*?(?=^## |\Z)", "", previous), encoding="utf-8")
    review_doc = _update_review_doc(task, "验收记录", "\n".join(lines))
    say(f"[验收] 已写入 {review_doc.relative_to(root)}；命令 {passed_count}/{len(tests)} 通过")
    if diff_stat:
        say(diff_stat)
    if tests and passed_count < len(tests):
        return 5
    return 0


def cmd_review(args, root: Path) -> int:
    task = need_task(root, args.task)
    if not wf.verification_passed(task):
        raise wf.WFError("请先通过 verify 验收再独立审查")
    config = wf.load_config(root)
    spec = resolve_role_spec(config, "reviewer", cli_runner=args.runner, cli_model=args.model, cli_timeout=args.timeout)
    diff_file, _diff_stat, diff_ref = _generate_review_diff(root, task, args.task, args.base)

    task_branch = f"task/{args.task}"
    ref = task_branch if wf.branch_exists(root, task_branch) else "HEAD"
    worktree, revision = create_temp_worktree(root, f"{args.task}-review", ref)
    say(f"已创建一次性审查 worktree：{worktree.relative_to(root)}（{ref}@{revision}）")
    scratch = scratch_dir(root, args.task)
    try:
        bundle = worktree / ".wf-review"
        bundle.mkdir(parents=True, exist_ok=True)
        req_file = task / "01-requirement.md"
        short = wf.read_status(task).get("short") == "true"
        contract_file = (task / "02-plan.md") if short and not nonempty(task / "04-contract.md") else (task / "04-contract.md")
        verify_file = task / "06-review.md"

        if req_file.is_file():
            shutil.copy2(req_file, bundle / "01-requirement.md")
        if contract_file.is_file():
            shutil.copy2(contract_file, bundle / contract_file.name)
        if verify_file.is_file():
            shutil.copy2(verify_file, bundle / "06-review.md")
        shutil.copy2(diff_file, bundle / "review.diff")

        diff_bytes = diff_file.read_bytes()
        if len(diff_bytes) <= _MAX_DIFF_INLINE_BYTES:
            diff_excerpt = diff_bytes.decode("utf-8", errors="ignore")
        else:
            diff_excerpt = (
                f"（diff 较长，共 {len(diff_bytes) // 1024} KB，请分段读取 `.wf-review/review.diff` 完整审查；"
                "下面仅附前 12 KB 预览）\n" + diff_bytes[:12288].decode("utf-8", errors="ignore")
            )

        materials_excerpt = (
            f"### 需求记录\n{req_file.read_text(encoding='utf-8').strip() if req_file.is_file() else '无'}\n\n"
            f"### 接口/方案约定\n{contract_file.read_text(encoding='utf-8').strip() if contract_file.is_file() else '无'}\n\n"
            f"### Diff（{diff_ref}）\n```diff\n{diff_excerpt}\n```"
        )
        template = (HERE / "templates" / "reviewer.md").read_text(encoding="utf-8")
        prompt = (
            template.replace("{requirement_path}", ".wf-review/01-requirement.md")
            .replace("{contract_path}", f".wf-review/{contract_file.name}" if contract_file.is_file() else "无")
            .replace("{verify_path}", ".wf-review/06-review.md" if verify_file.is_file() else "无")
            .replace("{diff_path}", ".wf-review/review.diff")
            .replace("{materials_excerpt}", materials_excerpt)
        )
        info = execute_role(
            spec, prompt, worktree, mode="readonly", scratch=scratch, log_stem="reviewer",
            root=root, task_id=args.task, role_label="独立审查",
        )
    finally:
        remove_temp_worktree(root, worktree)

    if not succeeded(info):
        raise wf.WFError(
            f"审查角色未给出结论（{info.get('error') or info.get('status') or info.get('returncode')}）。",
            code=3,
        )

    findings = wf.review_findings(info["response"])
    if findings is None:
        raise wf.WFError("独立审查缺少必须改章节或结论，请重新审查", code=3)

    review_body = (
        f"<!-- 智能体 {info['runner']}；模型 {info['model']}；时间 {wf.now_iso()} -->\n\n"
        + info["response"].strip()
    )
    review_doc = _update_review_doc(task, "代码审查", review_body)
    items = re.findall(r"^(?:\d+\.|[-*])\s+", findings, re.M)
    must_fix = len(items) or int(bool(findings))
    say(f"[独立审查] 已写入 {review_doc.relative_to(root)}；必须改：{must_fix} 项")
    say("--- 摘要 ---")
    say(extract_summary(info["response"]))
    return 0


def cmd_release(args, root: Path) -> int:
    task = need_task(root, args.task)
    problems = wf.release_problems(task)
    if problems:
        raise wf.WFError("；".join(problems))
    config = wf.load_config(root)
    wf.require_repo(root)

    task_branch = f"task/{args.task}"
    if not args.no_merge and not wf.branch_exists(root, task_branch):
        raise wf.WFError(f"发布需要任务分支 {task_branch}")
    if wf.branch_exists(root, task_branch):
        cur = wf.git_out(root, "rev-parse", "--abbrev-ref", "HEAD")
        if cur != task_branch:
            wf.git(root, "switch", task_branch)

    commands = config.get("release_commands") or []
    if not commands:
        commands = _collect_all_test_commands(root, task, config, "verify_commands")
    tests = run_tests(root, list(commands), timeout=args.test_timeout, root=root, task_id=args.task, role="release")
    if tests and not all(t["passed"] for t in tests):
        raise wf.WFError("发布前检查未全部通过，已停止合并。", code=5)

    if wf.branch_exists(root, task_branch):
        wf.git(root, "add", f".ai/tasks/{args.task}")
        if wf.git(root, "diff", "--cached", "--quiet", check=False).returncode != 0:
            wf.git(root, "commit", "-m", f"dev({args.task}): 记录验收与审查")

    base = args.base or wf.default_branch(root, task)
    merge_sha = "（未合并）"
    if not args.no_merge and wf.branch_exists(root, task_branch):
        wf.git(root, "switch", base)
        wf.git(root, "merge", "--no-ff", task_branch, "-m", f"dev({args.task}): 合并发布")
        merge_sha = wf.git_out(root, "rev-parse", "--short", "HEAD")

    lines = [
        f"# 发布记录 — {args.task}",
        "",
        f"- 时间：{wf.now_iso()}",
        f"- 目标分支：`{base}`（合并提交 `{merge_sha}`）",
        f"- 发布检查：{len(tests)} 条，全部通过" if tests else "- 发布检查：无配置检查命令",
    ]
    for t in tests:
        lines.append(f"  - `{t['command']}` → 通过（{seconds_text(t['seconds'])}）")
    out_file = task / "07-release.md"
    _write_doc(root, out_file, "\n".join(lines) + "\n", actor="dispatch(release)", task_id=args.task)
    say(f"[合并发布] 已写入 {out_file.relative_to(root)}；基线 `{base}` @ {merge_sha}")
    return 0


def _collect_archivist_materials(task: Path) -> str:
    parts: list[str] = []
    total = 0
    for path in sorted(task.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(task).as_posix()
        if rel == "APPROVED" or path.suffix.lower() in wf.LOG_EXTENSIONS or rel.startswith("03-design/") and path.suffix.lower() == ".html":
            continue
        text = path.read_text(encoding="utf-8", errors="ignore").strip()
        if not text:
            continue
        if wf.find_secret_in_text(text):
            text = "（检测到疑似凭据内容，脚本已脱敏省略）"
        if len(text) > 12000:
            text = text[:12000] + "\n…（内容过长已截断）"
        block = f"### {rel}\n\n{text}"
        if total + len(block) > _MAX_ARCHIVIST_BYTES:
            parts.append(f"### {rel}\n\n（超出归档输入长度预算，已省略）")
            continue
        parts.append(block)
        total += len(block)
    return "\n\n".join(parts)


def _insert_changelog_entry(changelog: Path, task_id: str, entry: str) -> bool:
    bullet = entry.strip()
    if not bullet.startswith("- "):
        bullet = f"- {bullet}"
    if task_id not in bullet:
        bullet = f"- {task_id}：{bullet.lstrip('- ')}"
    content = changelog.read_text(encoding="utf-8") if changelog.is_file() else "# Changelog\n\n## [Unreleased]\n"
    if task_id in content:
        return False
    marker = "## [Unreleased]"
    if marker in content:
        head, tail_part = content.split(marker, 1)
        new_content = head + marker + "\n\n" + bullet + "\n" + tail_part.lstrip("\n")
    else:
        new_content = content.rstrip() + f"\n\n{marker}\n\n{bullet}\n"
    changelog.write_text(new_content, encoding="utf-8")
    return True


def cmd_archivist(args, root: Path) -> int:
    task = need_task(root, args.task)
    status = wf.read_status(task)
    config = wf.load_config(root)
    spec = resolve_role_spec(config, "archivist", cli_runner=args.runner, cli_model=args.model, cli_timeout=args.timeout)
    worktree, _rev = create_temp_worktree(root, f"{args.task}-archivist", "HEAD")
    scratch = scratch_dir(root, args.task)
    try:
        template = (HERE / "templates" / "archivist.md").read_text(encoding="utf-8")
        prompt = (
            template.replace("{task_id}", args.task)
            .replace("{title}", status.get("title", ""))
            .replace("{phase}", status.get("phase", ""))
            .replace("{materials}", _collect_archivist_materials(task))
        )
        info = execute_role(
            spec, prompt, worktree, mode="readonly", scratch=scratch, log_stem="archivist",
            root=root, task_id=args.task, role_label="归档整理",
        )
    finally:
        remove_temp_worktree(root, worktree)

    if not succeeded(info):
        raise wf.WFError(
            f"归档角色未产出内容（{info.get('error') or info.get('status') or info.get('returncode')}）。",
            code=3,
        )

    blocks = {
        m.group(1).strip(): m.group(2).strip()
        for m in FILE_BLOCK_RE.finditer(info["response"])
        if m.group(1).strip() != "docs/decisions/YYYYMMDD-slug.md"
    }
    if "summary.md" not in blocks or not blocks["summary.md"]:
        raise wf.WFError("归档角色输出缺少 <!-- wf-file: summary.md --> 块。", code=3)
    if "CHANGELOG.md:append" not in blocks or not blocks["CHANGELOG.md:append"]:
        raise wf.WFError("归档角色输出缺少 <!-- wf-file: CHANGELOG.md:append --> 块。", code=3)

    for target_key, body in blocks.items():
        if wf.find_secret_in_text(body):
            raise wf.WFError(f"归档产出 {target_key} 疑似包含敏感密钥，拒绝写入。", code=2)

    actor = f"archivist({info['runner']}:{info['model']})"
    written: list[str] = []
    _write_doc(root, task / "summary.md", blocks["summary.md"] + "\n", actor=actor, task_id=args.task)
    written.append(str((task / "summary.md").relative_to(root)))

    changelog = root / "CHANGELOG.md"
    if _insert_changelog_entry(changelog, args.task, blocks["CHANGELOG.md:append"]):
        written.append("CHANGELOG.md")
        if not recorder.has_active_bash_snapshot(root):
            recorder.record_file(root, path="CHANGELOG.md", source="dispatch", actor=actor, tool="dispatch", action="modify", task_id=args.task)

    for target_key, body in blocks.items():
        if target_key in ("summary.md", "CHANGELOG.md:append"):
            continue
        if not re.match(r"^docs/decisions/[0-9]{8}-[a-z0-9-]+\.md$", target_key):
            raise wf.WFError(f"归档角色输出了不允许的路径：{target_key}", code=4)
        dest = root / target_key
        _write_doc(root, dest, body + "\n", actor=actor, task_id=args.task)
        written.append(target_key)

    say(f"[归档整理] 已写入：{', '.join(written)}")
    say("--- 摘要 ---")
    say(extract_summary(info["response"]))
    return 0


# ---------------------------------------------------------------- CLI

def _add_role_overrides(parser: argparse.ArgumentParser, default_timeout: int | None = None) -> None:
    parser.add_argument("--runner", choices=("codex", "agy", "claude"), help="临时覆盖执行智能体")
    parser.add_argument("--model", help="临时覆盖模型名（默认按配置或 CLI 全局默认）")
    parser.add_argument("--timeout", type=int, default=default_timeout, help="单次调用超时秒数")


def cmd_config(args, root: Path) -> int:
    config = wf.load_config(root)
    roles = {}
    def display(spec):
        return {key: spec[key] for key in ("name", "runner", "model", "reasoning_effort", "fix_rounds")}
    for role in ROLE_LABELS:
        if role == "planner":
            roles["planners"] = [display(slot) for slot in resolve_planners(config, args)]
        else:
            roles[role] = display(resolve_role_spec(config, role))
    print(json.dumps({"roles": roles, "pureMode": config["orchestrator"]["pure_mode"],
                      "hasLocalOverride": (root / ".claude/workflow/config.local.json").is_file()},
                     ensure_ascii=False, indent=2))
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="多模型协作开发工作流：统一配置驱动派活脚本")
    wf.root_option(parser)
    sub = parser.add_subparsers(dest="mode", required=True)

    sub.add_parser("config", help="显示当前环境中的角色配置").set_defaults(func=cmd_config)

    p = sub.add_parser("scout", help="只读摸底代码库，生成 plans/context.md")
    p.add_argument("task")
    _add_role_overrides(p)
    p.set_defaults(func=cmd_scout)

    p = sub.add_parser("plan", help="运行独立方案与合成，生成 02-plan.md")
    p.add_argument("task")
    p.add_argument("--planner", help="仅重跑配置里的指定方案槽位（如 plan-1）")
    p.add_argument("--short", action="store_true", help="短路径单方案模式")
    p.add_argument("--only", choices=("all", "planners", "synthesize"), default="all", help="只运行独立方案或只运行合成")
    _add_role_overrides(p)
    p.set_defaults(func=cmd_plan)

    p = sub.add_parser("design", help="生成静态 HTML 原型（03-design/index.html）")
    p.add_argument("task")
    _add_role_overrides(p)
    p.set_defaults(func=cmd_design)

    p = sub.add_parser("contract", help="生成接口约定（04-contract.md）与派活单（05-dispatch/*.md）")
    p.add_argument("task")
    p.add_argument("--short", action="store_true", help="短路径模式（可不写 04-contract.md）")
    _add_role_overrides(p)
    p.set_defaults(func=cmd_contract)

    for role in WRITE_ROLES:
        p = sub.add_parser(role, help=f"在独立 worktree 里执行{ROLE_LABELS[role]}编码任务")
        p.add_argument("task")
        p.add_argument("--sheet", help="派活单路径，默认 .ai/tasks/<任务ID>/05-dispatch/<角色>.md")
        p.add_argument("--test-timeout", type=int, default=600, help="每条验收命令的超时秒数")
        p.add_argument("--fix-rounds", type=int, default=None, help="验收未通过时的自动修复轮数")
        p.add_argument("--rework", action="store_true", help="自动提取 06-review.md 里的“必须改”项作为返工要求")
        p.add_argument("--rework-note", help="额外附加的返工要求说明")
        _add_role_overrides(p)
        p.set_defaults(func=lambda a, r, role=role: cmd_write(a, r, role))

    p = sub.add_parser("overlap", help="判断前后端能否并行")
    p.add_argument("task")
    p.set_defaults(func=cmd_overlap)

    p = sub.add_parser("merge", help="校验越界后提交并将角色分支合并到 task/<ID>")
    p.add_argument("task")
    p.add_argument("--role", choices=("frontend", "backend", "all"), default="all")
    p.set_defaults(func=cmd_merge)

    p = sub.add_parser("verify", help="合并角色分支、跑验收命令、生成 review.diff 与 06-review.md 验收记录")
    p.add_argument("task")
    p.add_argument("--no-merge", action="store_true", help="跳过合并角色分支步骤")
    p.add_argument("--test-timeout", type=int, default=600)
    p.add_argument("--base", help="基线分支（默认自动识别）")
    p.set_defaults(func=cmd_verify)

    p = sub.add_parser("review", help="只读独立审查，写入 06-review.md 代码审查章节")
    p.add_argument("task")
    p.add_argument("--base", help="基线分支（默认自动识别）")
    _add_role_overrides(p)
    p.set_defaults(func=cmd_review)

    p = sub.add_parser("release", help="跑发布检查、合并任务分支到基线分支并生成 07-release.md")
    p.add_argument("task")
    p.add_argument("--no-merge", action="store_true", help="只跑检查并写记录，不合并到基线分支")
    p.add_argument("--test-timeout", type=int, default=600)
    p.add_argument("--base", help="目标基线分支（默认自动识别）")
    p.set_defaults(func=cmd_release)

    p = sub.add_parser("archivist", help="生成任务总结、CHANGELOG 条目及可选决策记录")
    p.add_argument("task")
    _add_role_overrides(p)
    p.set_defaults(func=cmd_archivist)

    args = parser.parse_args(argv)
    try:
        return args.func(args, wf.project_root(args.root))
    except wf.WFError as error:
        print(f"错误：{error}", file=sys.stderr)
        return error.code
    except KeyboardInterrupt:
        print("已中断", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
