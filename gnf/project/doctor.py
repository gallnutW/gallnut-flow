from pathlib import Path
from shutil import which

from gnf.adapters.claude.installer import plan
from gnf.core import dispatch, wf


def check(root):
    changes, dirs = plan(root)
    problems = [f"缺少或需要合并 {p.relative_to(root)}" for p in [*changes, *dirs]]
    config = wf.load_config(root)
    try:
        specs = dispatch.resolve_planners(config, None)
        specs.extend(dispatch.resolve_role_spec(config, role)
                     for role in dispatch.ROLE_LABELS if role != "planner")
    except (TypeError, AttributeError, ValueError) as exc:
        raise ValueError(f"角色配置无效，{exc}") from exc
    binaries = {"claude", "gnf"}
    for spec in specs:
        for runner in (spec, spec.get("fallback")):
            if runner:
                if runner["runner"] not in {"claude", "codex", "agy"}:
                    problems.append(f"未知执行器 {runner['runner']}")
                binaries.add(runner["bin"])
    for binary in sorted(binaries):
        if not which(binary):
            problems.append(f"找不到命令 {binary}")
    for name in ("scout", "planner", "synthesizer", "designer", "architect",
                 "dispatch", "reviewer", "archivist"):
        if not (Path(dispatch.__file__).parent / "templates" / f"{name}.md").is_file():
            problems.append(f"缺少模板 {name}")
    print("项目", root)
    print("命令", ", ".join(sorted(binaries)))
    current, warning = wf.active_task(root)
    print("当前任务", current or "无")
    if warning:
        print(warning)
    for problem in problems:
        print("✗", problem)
    if not problems:
        print("✓ 本地工作流检查通过")
    return int(bool(problems))
