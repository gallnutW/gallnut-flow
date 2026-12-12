#!/usr/bin/env python3
"""共享工具：任务状态、拍板记录、git 调用、Bash 命令分析。只依赖 Python 标准库。

被 gnf task、gnf dispatch、gnf hook、selftest.py 共用。
"""
from __future__ import annotations

from gnf.project.context import project_root

import hashlib
import json
import os
import re
import shlex
import subprocess
from datetime import datetime, timezone
from pathlib import Path

TASK_ID_RE = re.compile(r"^[0-9]{8}-[a-z0-9]+(?:-[a-z0-9]+)*$")
# 阶段顺序：scout → plan → design → approval → contract → dispatch → verify → review → release → done
PHASES = (
    "scout", "plan", "design", "approval", "contract",
    "dispatch", "verify", "review", "release", "done", "abandoned",
)
# 进入这些阶段后，任务目录必须归档才算结束
TERMINAL_PHASES = ("done", "abandoned")
# 每个阶段必须先有的产物（“每个阶段的产物一生成就落盘，之后才能进入下一阶段”）
ARTIFACTS = {
    "scout": {"task_dir": "任务目录"},
    "plan": {"context": "摸底报告 plans/context.md"},
    "design": {"plan": "最终方案 02-plan.md"},
    "approval": {"plan": "最终方案 02-plan.md", "independent_plans": "独立方案 plans/*.md（除 context.md 外）", "design": "设计稿 03-design/*.html"},
    "contract": {"approval": "用户拍板（APPROVED 且与 02-plan.md 一致）"},
    "dispatch": {"approval": "用户拍板（APPROVED 且与 02-plan.md 一致）", "contract": "接口约定 04-contract.md"},
    "verify": {"receipts": "派活回执 05-dispatch/receipt-*.md（若非纯调度模式由主控自写，则在 status.md 标记 self_implemented: true）"},
    "review": {},
    "release": {"review": "审查记录 06-review.md"},
    "done": {"release": "发布记录 07-release.md"},
    "abandoned": {},
}


class WFError(Exception):
    """给使用者看的错误。code 是进程退出码：1 = 环境/命令失败，2 = 被规则拒绝。"""

    def __init__(self, message: str, code: int = 2):
        super().__init__(message)
        self.code = code


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def today_local() -> str:
    return datetime.now().strftime("%Y%m%d")


DEFAULT_CONFIG = {
    "orchestrator": {"pure_mode": True},
    "verify_commands": [],
    "release_commands": [],
    "runners": {
        "codex": {"bin": "codex"},
        "agy": {"bin": "agy"},
        "claude": {"bin": "claude"},
    },
    "roles": {
        "scout": {"runner": "claude", "model": None, "timeout": 300},
        "planners": [
            {"name": "plan-1", "runner": "codex", "model": None, "timeout": 600},
            {"name": "plan-2", "runner": "agy", "model": None, "timeout": 600},
        ],
        "synthesizer": {"runner": "codex", "model": None, "timeout": 600},
        "designer": {"runner": "codex", "model": None, "timeout": 900},
        "architect": {"runner": "codex", "model": None, "timeout": 600},
        "frontend": {"runner": "codex", "model": None, "timeout": 1800, "fix_rounds": 0},
        "backend": {"runner": "codex", "model": None, "timeout": 1800, "fix_rounds": 2},
        "reviewer": {"runner": "claude", "model": None, "timeout": 600},
        "archivist": {"runner": "claude", "model": None, "timeout": 300},
    },
}


def _deep_merge(base: dict, override: dict) -> dict:
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def load_config(root: Path, *, strict: bool = True) -> dict:
    """加载工作流配置：内置默认 <- .claude/workflow/config.json <- .claude/workflow/config.local.json。"""
    import copy
    config = copy.deepcopy(DEFAULT_CONFIG)
    for rel in (".claude/workflow/config.json", ".claude/workflow/config.local.json"):
        path = root / rel
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            if strict:
                raise WFError(f"配置文件 {rel} 读取失败：{error}", code=1)
            continue
        if not isinstance(data, dict):
            if strict:
                raise WFError(f"配置文件 {rel} 顶层必须是 JSON 对象", code=1)
            continue
        config = _deep_merge(config, data)
    return config


def pure_orchestrator_enabled(root: Path) -> bool:
    cfg = load_config(root, strict=False)
    orch = cfg.get("orchestrator") if isinstance(cfg.get("orchestrator"), dict) else {}
    return bool(orch.get("pure_mode", True))


WRITE_ROLES = ("frontend", "backend")


def missing_receipts(task: Path, root: Path, status: dict) -> list[str]:
    if status.get("self_implemented") == "true" and not pure_orchestrator_enabled(root):
        return []
    sheets = task / "05-dispatch"
    roles = [name for name in WRITE_ROLES if (sheets / f"{name}.md").is_file()]
    if roles:
        return [f"receipt-{role}.md" for role in roles if not (sheets / f"receipt-{role}.md").is_file()]
    return [] if any(sheets.glob("receipt-*.md")) else ["receipt-*.md"]


def review_section(task: Path, title: str) -> str:
    record = task / "06-review.md"
    if not record.is_file():
        return ""
    match = re.search(rf"^## {re.escape(title)}[ \t]*\n(.*?)(?=^## |\Z)",
                      record.read_text(encoding="utf-8"), re.M | re.S)
    return match[1].strip() if match else ""


def review_findings(review: str) -> str | None:
    """None 表示缺少结论，空字符串表示明确没有必须改项。"""
    match = re.search(r"^### 必须改[ \t]*\n(.*?)(?=^#{1,3} |\Z)", review, re.M | re.S)
    if not match or not match[1].strip():
        return None
    body = match[1].strip()
    return "" if body in ("无", "- 无", "None") else body


def verification_passed(task: Path) -> bool:
    counts = re.search(r"^- 验收命令：(\d+) 条，通过 (\d+) 条$", review_section(task, "验收记录"), re.M)
    return bool(counts and counts[1] == counts[2])


def release_problems(task: Path) -> list[str]:
    problems = []
    approved, why = is_approved(task)
    if not approved:
        problems.append(f"任务尚未拍板（{why}）")
    if not verification_passed(task):
        problems.append("发布前需要通过 verify 验收")
    if review_findings(review_section(task, "代码审查")) != "":
        problems.append("发布前需要完成独立审查并清零必须改项")
    return problems


def root_option(parser) -> None:
    parser.add_argument("--root", help="项目根目录（默认取 CLAUDE_PROJECT_DIR，或按脚本位置推算）")


# ---------------------------------------------------------------- 路径与任务定位

def ai_dir(root: Path) -> Path:
    return root / ".ai"


def tasks_dir(root: Path) -> Path:
    return root / ".ai" / "tasks"


def task_dir(root: Path, task_id: str) -> Path:
    check_task_id(task_id)
    return root / ".ai" / "tasks" / task_id


def check_task_id(task_id: str) -> None:
    if not TASK_ID_RE.match(task_id or ""):
        raise WFError(f"任务 ID 不合法：{task_id!r}（格式：日期-简称，例如 20261208-todo-list）")


def current_task_id(root: Path) -> str | None:
    f = root / ".ai" / "CURRENT"
    if not f.is_file():
        return None
    value = f.read_text(encoding="utf-8").strip()
    return value or None


def unarchived_tasks(root: Path) -> list[str]:
    d = tasks_dir(root)
    if not d.is_dir():
        return []
    items = [p for p in d.iterdir() if p.is_dir() and TASK_ID_RE.match(p.name)]
    items.sort(key=lambda p: p.stat().st_mtime)
    return [p.name for p in items]


def active_task(root: Path) -> tuple[str | None, str]:
    """当前任务。CURRENT 为空或失效时，只要 .ai/tasks/ 下还有未归档任务就视为有任务。

    返回 (任务 ID 或 None, 说明)。这样清空 CURRENT 不能绕开“未拍板只能写 .ai/”的限制。
    """
    cur = current_task_id(root)
    if cur:
        if task_dir(root, cur).is_dir():
            return cur, ""
        return cur, f"CURRENT 指向任务 {cur}，但目录 .ai/tasks/{cur} 不存在"
    left = unarchived_tasks(root)
    if not left:
        return None, ""
    if len(left) > 1:
        return left[-1], f"CURRENT 为空，但 .ai/tasks/ 下有多个未归档任务：{', '.join(left)}"
    return left[0], f"CURRENT 为空，但任务 {left[0]} 还没有归档"


# ---------------------------------------------------------------- status.md

STATUS_FM_RE = re.compile(r"\A---\n(.*?)\n---\n", re.S)

STATUS_TEMPLATE = """---
task: {task}
title: {title}
phase: {phase}
short: {short}
ui: {ui}
base_branch: {base_branch}
self_implemented: false
next: {next}
blockers:
updated: {now}
---

# {task} — {title}

当前阶段、下一步和阻塞点以文件开头的设置区为准，用下面的命令修改：

```
gnf task status {task} --set phase=<阶段> --next "<下一步>" --blockers "<阻塞点，没有就写 无>"
```

## 经过记录

- {now} 建档
"""


def status_path(task: Path) -> Path:
    return task / "status.md"


def read_status(task: Path) -> dict:
    """读取 status.md 开头设置区里的 key: value。文件缺失或没有设置区时返回 {}。"""
    f = status_path(task)
    if not f.is_file():
        return {}
    match = STATUS_FM_RE.match(f.read_text(encoding="utf-8"))
    if not match:
        return {}
    data = {}
    for line in match.group(1).splitlines():
        if line[:1] in (" ", "\t", "#") or ":" not in line:
            continue
        key, value = line.split(":", 1)
        data[key.strip()] = value.strip()
    return data


def write_status(task: Path, updates: dict, note: str | None = None) -> dict:
    """更新设置区（其他键保持不变），刷新 updated，并在“经过记录”末尾追加一行。"""
    f = status_path(task)
    data = dict(read_status(task))
    order = ["task", "title", "phase", "short", "ui", "base_branch", "self_implemented", "next", "blockers", "updated"]
    keys = [k for k in order if k in data or k in updates] + [k for k in data if k not in order]
    data.update(updates)
    data["updated"] = now_iso()
    lines = ["---"]
    for key in keys:
        lines.append(f"{key}: {str(data.get(key, '')).replace(chr(10), ' ')}")
    lines.append("---")
    head = "\n".join(lines) + "\n"
    match = STATUS_FM_RE.match(f.read_text(encoding="utf-8")) if f.is_file() else None
    body = f.read_text(encoding="utf-8")[match.end():] if match else "\n# 任务\n\n## 经过记录\n"
    if note:
        if "## 经过记录" not in body:
            body = body.rstrip("\n") + "\n\n## 经过记录\n"
        body = body.rstrip("\n") + f"\n- {data['updated']} {note}\n"
    tmp = f.with_suffix(".md.tmp")
    tmp.write_text(head + body, encoding="utf-8")
    os.replace(tmp, f)
    return data


def phase_of(task: Path) -> str:
    return read_status(task).get("phase", "")


# ---------------------------------------------------------------- 拍板记录

def plan_digest(task: Path) -> str | None:
    f = task / "02-plan.md"
    return hashlib.sha256(f.read_bytes()).hexdigest() if f.is_file() else None


def approval(task: Path) -> dict | None:
    """读取 APPROVED。文件不存在返回 None；内容损坏返回 {'__invalid__': True}。"""
    f = task / "APPROVED"
    if not f.is_file():
        return None
    try:
        record = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"__invalid__": True}
    return record if isinstance(record, dict) else {"__invalid__": True}


def is_approved(task: Path) -> tuple[bool, str]:
    """拍板有效 = 有 APPROVED，且 02-plan.md 与拍板时完全一致。"""
    record = approval(task)
    if record is None:
        return False, "没有 APPROVED：用户还没有以“拍板”开头的消息通过方案"
    if record.get("generated_by") != "claude-code-hook/UserPromptSubmit":
        return False, "APPROVED 不是由钩子生成的，无效"
    if record.get("plan_sha256") != plan_digest(task):
        return False, "02-plan.md 在拍板后被改动，这次拍板已失效，需要用户重新拍板"
    return True, f"用户已于 {record.get('approved_at', '?')} 拍板（方案 {str(record.get('plan_sha256', ''))[:12]}）"


# ---------------------------------------------------------------- git

def git(root: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    proc = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True)
    if check and proc.returncode != 0:
        raise WFError(f"git {' '.join(args)} 失败：{proc.stderr.strip() or proc.stdout.strip()}", code=1)
    return proc


def git_out(root: Path, *args: str) -> str:
    return git(root, *args).stdout.strip()


def require_repo(root: Path) -> None:
    if git(root, "rev-parse", "--git-dir", check=False).returncode != 0:
        raise WFError(f"{root} 不是 git 仓库。工作流依赖任务分支和 worktree，请先 git init 并提交一次。", code=1)
    if git(root, "rev-parse", "--verify", "HEAD", check=False).returncode != 0:
        raise WFError("仓库还没有任何提交。请先提交一次，再使用工作流。", code=1)


def branch_exists(root: Path, branch: str) -> bool:
    return git(root, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}", check=False).returncode == 0


def default_branch(root: Path, task: Path | None = None) -> str:
    """确定任务的基线分支：优先取 status.md 记录的 base_branch，其次 origin/HEAD、main、master、当前 HEAD。"""
    if task is not None:
        recorded = read_status(task).get("base_branch", "")
        if recorded and branch_exists(root, recorded):
            return recorded
    sym = git(root, "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD", check=False)
    if sym.returncode == 0 and sym.stdout.strip():
        candidate = sym.stdout.strip().split("/", 1)[-1]
        if branch_exists(root, candidate):
            return candidate
    for candidate in ("main", "master"):
        if branch_exists(root, candidate):
            return candidate
    head = git(root, "rev-parse", "--abbrev-ref", "HEAD", check=False)
    if head.returncode == 0:
        name = head.stdout.strip()
        if name and name != "HEAD" and not name.startswith("task/"):
            return name
    return "main"


def worktrees(root: Path) -> list[dict]:
    out = git(root, "worktree", "list", "--porcelain").stdout
    items, cur = [], {}
    for line in out.splitlines() + [""]:
        if line.startswith("worktree "):
            cur = {"path": line[len("worktree "):]}
        elif line.startswith("branch "):
            cur["branch"] = line[len("branch refs/heads/"):]
        elif line == "detached":
            cur["branch"] = None
        elif line == "":
            if cur:
                items.append(cur)
                cur = {}
    return items


def changed_files(worktree: Path) -> list[str]:
    """worktree 里相对 HEAD 的改动（含未跟踪文件）。"""
    tracked = git(worktree, "diff", "--name-only", "-z", "HEAD").stdout
    others = git(worktree, "ls-files", "--others", "--exclude-standard", "-z").stdout
    names = [p for p in tracked.split("\0") if p] + [p for p in others.split("\0") if p]
    return sorted(set(names))


# ---------------------------------------------------------------- Bash 命令分析
#
# 这些函数是“防失误”的启发式规则，不是安全边界：用足够曲折的写法可以绕过。
# 真正的边界是 Claude Code 自己的权限系统，以及外部模型各自的沙箱。

_WRITE_CMDS = (
    "tee", "touch", "rm", "rmdir", "mv", "cp", "ln", "mkdir", "chmod", "chown",
    "truncate", "dd", "install", "shred", "rsync", "unlink", "patch",
)
# 命令位置：行首，或管道/分隔符/子 shell 之后；前面可以带 sudo、timeout 之类的包装
_CMD_POS = r"(?:^|[|;&(`\n]\s*)(?:(?:sudo|nohup|time|command|exec|env(?:\s+\S+=\S+)*|timeout\s+\S+|xargs(?:\s+\S+)*)\s+)*"
WRITE_CMD_RE = re.compile(_CMD_POS + r"(" + "|".join(_WRITE_CMDS) + r")(?=\s|$)", re.M)
SED_INPLACE_RE = re.compile(_CMD_POS + r"(?:sed|perl)\b[^|;&\n]*?(?:(?<=\s)-[a-zA-Z]*i[a-zA-Z]*(?=\s|$)|--in-place)", re.M)
_GIT_WRAPPED = r"\bgit\s+(?:-C\s+\S+\s+|-c\s+\S+\s+)*"
# 会改动仓库状态或工作区的 git 子命令（status、log、diff、show、fetch、branch 列表等不在其中）
GIT_MUT_RE = re.compile(
    _GIT_WRAPPED + r"(?:add|commit|stash|checkout|restore|reset|rebase|merge|cherry-pick|revert|apply|am|"
    r"push|pull|init|switch|clean|rm|mv|update-ref|reflog|clone)\b"
)
GIT_MUT_RE2 = re.compile(
    _GIT_WRAPPED + r"(?:worktree\s+(?:add|remove|move|prune|repair|lock|unlock)|"
    r"branch\s+(?:-\S+\s+)*-[a-zA-Z]*[dDmM]|"
    r"config\s+(?:--\S+\s+)*\S+\s+\S+|config\s+--(?:global|system|add|unset|replace-all|edit)\b)"
)
PKG_INSTALL_RE = re.compile(
    r"\b(?:npm|pnpm|yarn|bun)\s+(?:i|install|add|ci|uninstall|remove|rm)\b|\bpip3?\s+install\b|"
    r"\bpython3?\s+-m\s+pip\s+install\b|\b(?:apt|apt-get)\s+install\b|\bbrew\s+install\b|"
    r"\bcargo\s+add\b|\bgo\s+get\b"
)
FIND_MUT_RE = re.compile(r"\bfind\s[^|;&\n]*\s-(?:delete|exec|execdir|ok|okdir|fprint\w*)\b")
# 既有源又有目标的命令：只有最后一个路径是写入位置
_SRC_DST_CMDS = {"cp", "mv", "ln", "install", "rsync"}
# >、>>、&>、2>。排除 2>&1、->、=>、>=、<<
REDIRECT_RE = re.compile(r"(?:&>{1,2}(?!=)|(?<![<>&\w\-=\"'])>{1,2}(?![=>])|(?<=\d)>{1,2}(?![=>&]))\s*([^\s&|;<>()]+)")
NULL_DEVICES = ("/dev/null", "/dev/stdout", "/dev/stderr", "/dev/tty")
# 内联代码：python3 -c、python3 -（接 heredoc）、node -e、bash -c 等
INLINE_CODE_RE = re.compile(r"\b(?:python3?|node|perl|ruby|php)\s+(?:-[a-zA-Z]*[cEepr](?=\s|$)|-\s|$)|\b(?:bash|sh|zsh)\s+-c\b")
# --no-verify；git commit 的 -n；把 hooks 指到别处
NO_VERIFY_RE = re.compile(
    r"--no-verify\b|-c\s+core\.hooksPath=|"
    r"\bgit\b[^|;&\n]*?\bcommit\b[^|;&\n]*?(?:\s-(?![a-zA-Z]*-)[a-zA-Z]*n[a-zA-Z]*(?=\s|$))"
)
# --force、-f、--force-with-lease、--force-if-includes、+分支
FORCE_PUSH_RE = re.compile(
    r"\bgit\b[^|;&\n]*?\bpush\b[^|;&\n]*?(?:\s--force(?:-with-lease|-if-includes)?(?:\s|=|$)|"
    r"\s-[a-zA-Z]*f[a-zA-Z]*(?=\s|$)|\s\+[^\s]+)"
)
APPROVED_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_])APPROVED(?![A-Za-z0-9_])")
AI_REF_RE = re.compile(r"(?:^|[\s'\"])(?:\./)?\.ai(?:/|(?=[\s'\"]|$))")


def split_tokens(command: str) -> list[str]:
    try:
        return shlex.split(command, posix=True)
    except ValueError:
        return command.split()


def path_tokens(command: str) -> list[str]:
    """命令里看起来像路径的参数（含 --opt=/path 形式的值）。"""
    found = []
    for token in split_tokens(command):
        if token.startswith("-"):
            if "=" in token:
                token = token.split("=", 1)[1]
            else:
                continue
        if not token or token.startswith("$") or re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", token):
            continue
        if "/" in token or token.startswith((".", "~")) or re.search(r"\.[A-Za-z0-9]{1,5}$", token):
            found.append(token)
    return found


def redirect_targets(command: str) -> list[str]:
    return [m.group(1) for m in REDIRECT_RE.finditer(command)]


def git_mutates(command: str) -> bool:
    return bool(GIT_MUT_RE.search(command) or GIT_MUT_RE2.search(command))


def is_write_command(command: str) -> bool:
    return bool(
        WRITE_CMD_RE.search(command) or SED_INPLACE_RE.search(command) or FIND_MUT_RE.search(command)
        or git_mutates(command) or PKG_INSTALL_RE.search(command)
        or [t for t in redirect_targets(command) if t not in NULL_DEVICES and not t.startswith("/dev/fd/")]
    )


def resolve_token(token: str, root: Path) -> str:
    """把命令里的路径参数换算成绝对路径（相对路径按项目根目录算，并解开符号链接）。"""
    if token.startswith("~"):
        return os.path.realpath(os.path.expanduser(token))
    if os.path.isabs(token):
        return os.path.realpath(token)
    return os.path.realpath(os.path.join(root, token))


def under(path: str, base: str) -> bool:
    """path 是否在 base 目录里（或正好是 base）。两者都必须是绝对路径。"""
    return path == base or path.startswith(base.rstrip(os.sep) + os.sep)


def preapproval_bash_reason(
    command: str, root: Path, allow_files=(), allow_dirs=(), *, allow_git: bool = False
) -> str | None:
    """检查 Bash 命令是否会改动 .ai/ 以外的地方。不会则返回 None。

    allow_files / allow_dirs 是 .ai/ 之外额外允许写入的位置（相对项目根目录）。
    allow_git=True 时放行 git 状态变更命令（用于已拍板后的纯调度模式）。
    """
    allowed = [os.path.realpath(root / ".ai")]
    allowed += [os.path.realpath(os.path.join(root, name)) for name in allow_files]
    allowed += [os.path.realpath(os.path.join(root, name)) for name in allow_dirs]

    def permitted(token: str) -> bool:
        path = resolve_token(token, root)
        return any(under(path, base) for base in allowed)

    reasons = []
    for target in redirect_targets(command):
        if target in NULL_DEVICES or target.startswith("/dev/fd/"):
            continue
        if not permitted(target):
            reasons.append(f"重定向写入 {target}")
    names = {m.group(1) for m in WRITE_CMD_RE.finditer(command)}
    if names or SED_INPLACE_RE.search(command) or FIND_MUT_RE.search(command):
        tokens = path_tokens(command)
        if names and names <= _SRC_DST_CMDS and tokens:
            tokens = tokens[-1:]
        outside = [t for t in tokens if not permitted(t)]
        if not tokens:
            reasons.append("会新建或修改文件，但看不出写在哪里")
        elif outside:
            reasons.append("修改 " + "、".join(outside[:3]))
    if not allow_git and git_mutates(command):
        reasons.append("改动 git 状态")
    if PKG_INSTALL_RE.search(command):
        reasons.append("安装依赖")
    return "；".join(dict.fromkeys(reasons)) or None


# 钩子、设置、命令、子代理、工作流脚本和 CLAUDE.md：任务进行期间冻结
PROTECTED_REL = (
    ".claude/settings.json", ".claude/settings.local.json", ".claude/workflow",
    ".claude/commands", ".claude/agents", "CLAUDE.md",
)


def is_protected(path: str, root: Path) -> bool:
    for rel in PROTECTED_REL:
        base = os.path.join(str(root), rel)
        if path == base or path.startswith(base + os.sep):
            return True
    return False


def bash_protected_reason(command: str, root: Path) -> str | None:
    """Bash 命令是否会改动被冻结的工作流文件。"""
    if not is_write_command(command) and not INLINE_CODE_RE.search(command):
        return None
    candidates = path_tokens(command) + redirect_targets(command)
    hits = [t for t in candidates if is_protected(resolve_token(t, root), root)]
    return f"改动工作流自身的文件 {'、'.join(list(dict.fromkeys(hits))[:3])}" if hits else None


# ---------------------------------------------------------------- 归档前的检查

SECRET_PATTERNS = (
    ("私钥", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("API 密钥（sk- 开头）", re.compile(r"\bsk-[A-Za-z0-9_-]{20,}")),
    ("AWS Access Key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("GitHub Token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}")),
    ("Slack Token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    ("Google OAuth Token", re.compile(r"\bya29\.[A-Za-z0-9_-]{20,}")),
    ("Bearer Token", re.compile(r"\bBearer\s+[A-Za-z0-9._~+/-]{24,}")),
    ("JWT", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")),
)
LOG_EXTENSIONS = (".log", ".jsonl", ".out", ".err")
MAX_ARCHIVE_FILE_BYTES = 200 * 1024


def find_secret_in_text(text: str) -> tuple[str, int] | None:
    """检测文本中疑似敏感凭据，命中时返回 (类型标签, 1-based 行号)。"""
    for label, pattern in SECRET_PATTERNS:
        match = pattern.search(text)
        if match:
            return label, text.count("\n", 0, match.start()) + 1
    return None


def archive_problems(task: Path) -> list[str]:
    """归档里不放密钥和大段原始日志。返回问题列表，空列表表示可以归档。"""
    problems = []
    for path in sorted(task.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(task).as_posix()
        if path.suffix.lower() in LOG_EXTENSIONS:
            problems.append(f"{rel}：原始日志不应归档（把要点摘进 summary.md 后删除该文件）")
            continue
        size = path.stat().st_size
        if size > MAX_ARCHIVE_FILE_BYTES:
            problems.append(f"{rel}：文件 {size // 1024} KB，超过 200 KB，不应整份归档")
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        secret = find_secret_in_text(text)
        if secret:
            label, line_no = secret
            problems.append(f"{rel}：疑似包含{label}（第 {line_no} 行），请删除后再归档")
    return problems
