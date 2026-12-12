#!/usr/bin/env python3
"""任务工具：建档、阶段闸门、检查、归档。

  gnf task new --slug <简称> --title "<标题>" [--requirement-file 文件] [--short] [--ui]
  gnf task current [--require]
  gnf task status <任务ID> [--set 键=值 ...] [--note "说明"] [--force]
  gnf task check <任务ID> [--require-approved]
  gnf task archive <任务ID>

阶段闸门：把 phase 设成某个阶段之前，检查前序阶段的产物已经落盘。
--force 可以跳过闸门（会记进经过记录），只在该产物确实不适用时使用。
"""
from __future__ import annotations

import argparse
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path

from gnf.core import wf

ROLES = ("frontend", "backend")
REQUIREMENT_TEMPLATE = """# 需求记录 — {task}

- 记录时间：{now}
- 来源：用户通过 `/dev` 提交的需求，“用户原话”一字未改

## 用户原话

{words}

## 主控复述

<!-- 摸底阶段填写：用主控的话复述需求、范围和验收标准；有歧义的地方写明向用户确认的结果 -->
"""
SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


def nonempty(path: Path) -> bool:
    try:
        return bool(path.read_text(encoding="utf-8").strip())
    except OSError:
        return False


def has_independent_plans(task: Path) -> bool:
    """plans/ 下是否有除 context.md 以外的非空独立方案（兼容 plan-*.md 与历史 gemini.md）。"""
    plans_dir = task / "plans"
    if not plans_dir.is_dir():
        return False
    return any(p.name != "context.md" and nonempty(p) for p in sorted(plans_dir.glob("*.md")))


# ---------------------------------------------------------------- 闸门

def artifact_problems(root: Path, task: Path, phase: str, status: dict) -> list[str]:
    """进入 phase 还缺哪些产物。"""
    short = status.get("short") == "true"
    ui = status.get("ui") == "true"
    need = wf.ARTIFACTS.get(phase, {})
    problems = []
    if "context" in need and not nonempty(task / "plans" / "context.md"):
        problems.append(need["context"])
    if "plan" in need and not nonempty(task / "02-plan.md"):
        problems.append(need["plan"])
    if "independent_plans" in need and not short and not has_independent_plans(task):
        problems.append(need["independent_plans"])
    if "design" in need and ui and not any((task / "03-design").glob("*.html")):
        problems.append(need["design"])
    if "approval" in need:
        ok, why = wf.is_approved(task)
        if not ok:
            problems.append(f"{need['approval']}：{why}")
    if "contract" in need and not short and not nonempty(task / "04-contract.md"):
        problems.append(need["contract"])
    if "receipts" in need:
        problems.extend(wf.missing_receipts(task, root, status))
    if phase == "review" and not wf.verification_passed(task):
        problems.append("请先通过 verify 验收")
    if "review" in need:
        problems.extend(wf.release_problems(task))
    if "release" in need and not nonempty(task / "07-release.md"):
        problems.append(need["release"])
    return problems


# ---------------------------------------------------------------- 子命令

def cmd_new(args, root: Path) -> int:
    active, note = wf.active_task(root)
    if active:
        where = f"（{note}）" if note else ""
        raise wf.WFError(f"已有进行中的任务 {active}{where}。先归档它，再建新任务。")
    if not SLUG_RE.match(args.slug or ""):
        raise wf.WFError("--slug 只能用小写字母、数字和连字符，例如 todo-list")
    task_id = f"{wf.today_local()}-{args.slug}"
    task = wf.task_dir(root, task_id)
    if task.exists():
        raise wf.WFError(f"任务目录已存在：{task}")
    words = "（没有提供原话，请在这里补录用户的需求描述）"
    if args.requirement_file:
        source = Path(args.requirement_file)
        if not source.is_file():
            raise wf.WFError(f"找不到需求文件：{source}")
        words = source.read_text(encoding="utf-8") or words

    wf.require_repo(root)
    base_branch = wf.git_out(root, "branch", "--show-current")
    if not base_branch:
        raise wf.WFError("请先切换到任务的基线分支再建档")
    for name in ("plans", "03-design", "05-dispatch"):
        (task / name).mkdir(parents=True, exist_ok=True)
    now = wf.now_iso()
    (task / "01-requirement.md").write_text(
        REQUIREMENT_TEMPLATE.format(task=task_id, now=now, words=words), encoding="utf-8")
    (task / "status.md").write_text(
        wf.STATUS_TEMPLATE.format(
            task=task_id, title=args.title, phase="scout",
            short=str(bool(args.short)).lower(), ui=str(bool(args.ui)).lower(),
            base_branch=base_branch,
            next=f"摸底：运行 gnf dispatch scout {task_id}", now=now),
        encoding="utf-8")
    scratch = root / ".ai" / ".scratch" / task_id
    scratch.mkdir(parents=True, exist_ok=True)
    (root / ".ai" / "CURRENT").write_text(task_id + "\n", encoding="utf-8")
    if args.requirement_file and source.absolute() == root / ".ai/.scratch/requirement.md":
        try:
            source.unlink()
        except OSError:
            pass

    print(f"已建档：{task_id}（{args.title}）")
    print(f"  目录：{task.relative_to(root)}/    基线分支：{base_branch}")
    print(f"  路径：{'短路径' if args.short else '完整流程'}；涉及界面：{'是' if args.ui else '否'}")
    print(f"  下一步：运行 gnf dispatch scout {task_id}，"
          f"再运行 gnf task status {task_id} --set phase=plan")
    return 0


def cmd_current(args, root: Path) -> int:
    active, note = wf.active_task(root)
    if not active:
        print("没有进行中的任务")
        return 2 if args.require else 0
    phase = wf.phase_of(wf.task_dir(root, active)) if wf.task_dir(root, active).is_dir() else "?"
    print(active)
    print(f"  阶段：{phase}" + (f"  注意：{note}" if note else ""))
    return 0


def cmd_status(args, root: Path) -> int:
    task = wf.task_dir(root, args.task)
    if not task.is_dir():
        raise wf.WFError(f"任务目录不存在：{task}")
    updates = {}
    for item in args.set or []:
        if "=" not in item:
            raise wf.WFError(f"--set 的格式是 键=值，收到：{item}")
        key, value = item.split("=", 1)
        updates[key.strip()] = value.strip()
    if args.next_step is not None:
        updates["next"] = args.next_step.strip()
    if args.blockers is not None:
        updates["blockers"] = args.blockers.strip()
    if not updates and not args.note:
        cur = wf.read_status(task)
        print(f"{args.task}  阶段：{cur.get('phase') or '（未填写）'}  下一步：{cur.get('next') or '（未填写）'}")
        if cur.get("blockers") and cur.get("blockers") != "无":
            print(f"  阻塞点：{cur['blockers']}")
        return 0
    for key in updates:
        allowed = {"phase", "short", "ui", "base_branch", "self_implemented", "next", "blockers", "title"}
        if key not in allowed:
            raise wf.WFError(f"不能修改 status.md 的键 {key!r}，可修改：{', '.join(sorted(allowed))}")
    for key in ("short", "ui", "self_implemented"):
        if key in updates and updates[key] not in ("true", "false"):
            raise wf.WFError(f"{key} 只能是 true 或 false")
    if "phase" in updates and updates["phase"] not in wf.PHASES:
        raise wf.WFError(f"未知阶段 {updates['phase']!r}，可选：{', '.join(wf.PHASES)}")

    if "phase" in updates:
        old = wf.read_status(task)
        merged = dict(old)
        merged.update(updates)
        problems = artifact_problems(root, task, updates["phase"], merged)
        if problems:
            listing = "\n  - ".join(problems)
            if args.force:
                print(f"跳过闸门（--force）：进入 {updates['phase']} 前缺少\n  - {listing}")
            else:
                raise wf.WFError(
                    f"不能进入阶段 {updates['phase']}，前序产物还没有落盘：\n  - {listing}\n"
                    "先把产物写入任务目录；确实不适用时加 --force 跳过。")

    before = wf.read_status(task)
    note = args.note
    if "phase" in updates:
        note = note or f"阶段 {before.get('phase', '?')} → {updates['phase']}"
    elif not note:
        note = "更新 " + "、".join(updates)
    after = wf.write_status(task, updates, note)
    print(f"{args.task}  阶段：{after.get('phase')}  下一步：{after.get('next') or '（未填写）'}")
    if after.get("blockers") and after.get("blockers") != "无":
        print(f"  阻塞点：{after['blockers']}")
    return 0


def mark(ok: bool) -> str:
    return "✓" if ok else "✗"


def cmd_check(args, root: Path) -> int:
    task = wf.task_dir(root, args.task)
    if not task.is_dir():
        raise wf.WFError(f"任务目录不存在：{task}")
    st = wf.read_status(task)
    approved, why = wf.is_approved(task)
    print(f"任务：{args.task} — {st.get('title', '')}")
    print(f"阶段：{st.get('phase', '?')}    短路径：{st.get('short')}    涉及界面：{st.get('ui')}")
    print(f"拍板：{'已拍板' if approved else '未拍板'}（{why}）")
    print(f"下一步：{st.get('next') or '（未填写）'}    阻塞点：{st.get('blockers') or '无'}")
    rows = [
        ("01 需求", nonempty(task / "01-requirement.md")),
        ("摸底报告 plans/context.md", nonempty(task / "plans" / "context.md")),
        ("02 方案", nonempty(task / "02-plan.md")),
        ("独立方案 plans/*.md", has_independent_plans(task)),
        ("03 设计稿", any((task / "03-design").glob("*.html"))),
        ("04 接口约定", nonempty(task / "04-contract.md")),
        ("05 回执", bool(list((task / "05-dispatch").glob("receipt-*.md")))),
        ("06 审查", nonempty(task / "06-review.md")),
        ("07 发布", nonempty(task / "07-release.md")),
        ("summary.md", nonempty(task / "summary.md")),
    ]
    print("产物：" + "  ".join(f"{mark(ok)} {name}" for name, ok in rows))
    print("闸门检查（进入下一阶段还缺什么）：")
    order = list(wf.PHASES)
    current = order.index(st.get("phase", "scout")) if st.get("phase") in order else 0
    upcoming = [p for p in order[current + 1:] if p != "abandoned"][:3]
    for phase in upcoming:
        problems = artifact_problems(root, task, phase, st)
        print(f"  {phase}：{'可以进入' if not problems else '缺 ' + '；'.join(problems)}")
    if git_available(root):
        base = f"task/{args.task}"
        names = [base] + [f"{base}-{role}" for role in ROLES]
        print("分支：" + "  ".join(
            f"{mark(wf.branch_exists(root, name))} {name}" for name in names))
        paths = [w["path"] for w in wf.worktrees(root) if f"{args.task}-" in Path(w["path"]).name]
        print("worktree：" + (", ".join(paths) if paths else "无"))
    return 0 if approved or not args.require_approved else 2


def git_available(root: Path) -> bool:
    return wf.git(root, "rev-parse", "--git-dir", check=False).returncode == 0


def archived_copy(root: Path, task_id: str) -> Path | None:
    base = root / ".ai" / "archive"
    if not base.is_dir():
        return None
    hits = sorted(base.glob(f"*/{task_id}"))
    return hits[0] if hits else None


def cmd_archive(args, root: Path) -> int:
    task = wf.task_dir(root, args.task)
    already = archived_copy(root, args.task)
    if not task.is_dir():
        if already:
            clear_current(root, args.task)
            print(f"{args.task} 已经归档在 {already.relative_to(root)}；已确认 CURRENT 不再指向它")
            return 0
        raise wf.WFError(f"任务目录不存在：{task}")

    st = wf.read_status(task)
    phase = st.get("phase")
    if phase not in wf.TERMINAL_PHASES:
        raise wf.WFError(
            f"任务阶段是 {phase or '（未填写）'}，只有 done 或 abandoned 才能归档。\n"
            f"先运行：gnf task status {args.task} --set phase=<done|abandoned>")
    if not nonempty(task / "summary.md"):
        raise wf.WFError("缺少 summary.md：先写任务总结（做了什么、结果、遗留问题、外部模型是否由主控接手）")
    changelog = root / "CHANGELOG.md"
    if not changelog.is_file() or args.task not in changelog.read_text(encoding="utf-8"):
        raise wf.WFError(f"CHANGELOG.md 里没有 {args.task} 的记录：先更新 CHANGELOG")
    problems = wf.archive_problems(task)
    if problems:
        raise wf.WFError("归档里不放密钥和大段原始日志，先处理：\n  - " + "\n  - ".join(problems))

    kept = []
    if git_available(root):
        for role in ("plan",) + ROLES:
            path = root / ".worktrees" / f"{args.task}-{role}"
            if path.exists():
                wf.git(root, "worktree", "remove", "--force", str(path))
        wt_root = root / ".worktrees"
        if wt_root.is_dir() and not any(wt_root.iterdir()):
            wt_root.rmdir()
        branches = [f"task/{args.task}-{role}" for role in ROLES] + [f"task/{args.task}"]
        if phase == "done":
            for name in branches:
                if wf.branch_exists(root, name) and wf.git(root, "branch", "-d", name, check=False).returncode != 0:
                    kept.append(name)
        else:
            kept = [name for name in branches if wf.branch_exists(root, name)]

    wf.write_status(task, {"phase": "archived", "next": "已归档", "blockers": "无"}, note="归档")
    dest_dir = root / ".ai" / "archive" / datetime.now().strftime("%Y-%m")
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / args.task
    if dest.exists():
        raise wf.WFError(f"归档位置已有同名目录：{dest}", code=1)
    shutil.move(str(task), str(dest))
    clear_current(root, args.task)
    shutil.rmtree(root / ".ai" / ".scratch" / args.task, ignore_errors=True)
    print(f"已归档：{dest.relative_to(root)}/")
    if kept:
        print(f"保留了未合并的分支：{', '.join(kept)}")
    print("CURRENT 已清空。别忘了提交归档产生的改动（.ai/、CHANGELOG.md、docs/decisions/）。")
    return 0


def clear_current(root: Path, task_id: str) -> None:
    f = root / ".ai" / "CURRENT"
    if f.is_file() and f.read_text(encoding="utf-8").strip() == task_id:
        f.write_text("", encoding="utf-8")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="多模型协作开发工作流：任务工具")
    wf.root_option(parser)
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("new", help="创建任务目录，把用户原话存为需求记录")
    p.add_argument("--slug", required=True, help="任务简称，小写字母、数字、连字符")
    p.add_argument("--title", required=True, help="任务标题")
    p.add_argument("--requirement-file", help="存有用户原话的文件，内容会原样放进 01-requirement.md")
    p.add_argument("--short", action="store_true", help="小改动，走短路径")
    p.add_argument("--ui", action="store_true", help="涉及界面，需要设计稿")
    p.set_defaults(func=cmd_new)

    p = sub.add_parser("current", help="显示当前任务")
    p.add_argument("--require", action="store_true", help="没有当前任务时退出码为 2")
    p.set_defaults(func=cmd_current)

    p = sub.add_parser("status", help="查看或更新 status.md")
    p.add_argument("task")
    p.add_argument("--set", action="append", help="键=值，可重复：phase short ui self_implemented next blockers title")
    p.add_argument("--next", dest="next_step", help="更新下一步（等价于 --set next=...）")
    p.add_argument("--blockers", help="更新阻塞点（等价于 --set blockers=...）")
    p.add_argument("--note", help="写进经过记录的说明")
    p.add_argument("--force", action="store_true", help="跳过阶段闸门")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("check", help="查看任务状态、产物和拍板情况")
    p.add_argument("task")
    p.add_argument("--require-approved", action="store_true", help="未拍板时退出码为 2")
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("archive", help="任务结束后归档")
    p.add_argument("task")
    p.set_defaults(func=cmd_archive)

    args = parser.parse_args(argv)
    try:
        return args.func(args, wf.project_root(args.root))
    except wf.WFError as error:
        print(f"错误：{error}", file=sys.stderr)
        return error.code


if __name__ == "__main__":
    sys.exit(main())
