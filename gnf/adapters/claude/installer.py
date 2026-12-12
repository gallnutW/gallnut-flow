"""Plan every change before writing. Keep existing project policy and user files."""
import json
from pathlib import Path

from gnf.core import wf

HERE = Path(__file__).parent
IGNORE = (".worktrees/", ".ai/.scratch/", ".ai/.runtime/", ".ai/CURRENT",
          "workflow_records/", ".claude/settings.local.json", ".claude/workflow/config.local.json")
BEGIN, END = "<!-- GNF:BEGIN -->", "<!-- GNF:END -->"


def merge_settings(old):
    settings = json.loads(old)
    defaults = json.loads((HERE / "settings.json").read_text())
    if not isinstance(settings, dict):
        raise ValueError("settings.json 顶层必须是对象")
    for section, groups in defaults.items():
        target = settings.setdefault(section, {})
        if not isinstance(target, dict):
            raise ValueError(f"settings.json 的 {section} 必须是对象")
        for name, entries in groups.items():
            existing = target.setdefault(name, [])
            if not isinstance(existing, list):
                raise ValueError(f"{section}.{name} 必须是数组")
            for entry in entries:
                if section == "hooks":
                    commands = [h.get("command", "") for group in existing if isinstance(group, dict)
                                for h in group.get("hooks", []) if isinstance(h, dict)]
                    if any(".claude/workflow/hooks.py" in c for c in commands):
                        raise ValueError(f"{name} 已注册旧版工作流，请先处理冲突")
                    if entry["hooks"][0]["command"] in commands and entry not in existing:
                        raise ValueError(f"{name} 已有不同的 gnf 注册，请检查配置")
                if entry not in existing:
                    existing.append(entry)
    if settings == json.loads(old):
        return old
    return json.dumps(settings, ensure_ascii=False, indent=2) + "\n"


def plan(root):
    wf.require_repo(root)
    changes = {}

    def read(name):
        path = root / name
        if path.resolve() != path:
            raise ValueError(f"拒绝通过符号链接安装 {name}")
        return path.read_bytes().decode() if path.exists() else None

    def put(name, content):
        old = read(name)
        if old != content:
            changes[root / name] = (old, content)

    dev = ".claude/commands/dev.md"
    command = (HERE / "dev.md").read_text()
    if read(dev) not in (None, command):
        raise ValueError(f"{dev} 已被占用，未覆盖")
    put(dev, command)
    config = ".claude/workflow/config.json"
    if read(config) is None:
        put(config, (HERE.parents[1] / "project/config.json").read_text())
    wf.load_config(root)
    settings = ".claude/settings.json"
    old = read(settings)
    put(settings, merge_settings("{}" if old is None else old))
    rules = read("CLAUDE.md") or ""
    block = BEGIN + "\n" + (HERE / "rules.md").read_text().rstrip() + "\n" + END
    if BEGIN in rules or END in rules:
        if rules.count(BEGIN) != 1 or rules.count(END) != 1 or block not in rules:
            raise ValueError("CLAUDE.md 中的 GNF 规则已修改，请检查冲突")
    else:
        put("CLAUDE.md", rules + ("\n\n" if rules else "") + block + "\n")
    ignore = read(".gitignore") or ""
    missing = [pattern for pattern in IGNORE if pattern not in ignore.splitlines()]
    if missing:
        put(".gitignore", ignore + "\n# Gallnut Flow\n" + "\n".join(missing) + "\n")
    dirs = [root / ".ai" / d for d in ("tasks", "archive", ".runtime", ".scratch")]
    for path in dirs:
        if path.resolve() != path or (path.exists() and not path.is_dir()):
            raise ValueError(f"目录冲突 {path}")
    return changes, [p for p in dirs if not p.exists()]


def install(root, dry_run=False):
    changes, dirs = plan(root)
    for path, (old, _) in changes.items():
        print("CREATE" if old is None else "MERGE", path.relative_to(root))
    for path in dirs:
        print("MKDIR", path.relative_to(root))
    if not changes and not dirs:
        print("已初始化，无变更")
        return
    if wf.active_task(root)[0]:
        raise ValueError("当前有进行中的任务，暂不修改工作流")
    if dry_run:
        return
    created, written = [], []
    try:
        for path in dirs + [p.parent for p in changes]:
            for folder in (path.parent, path):
                if not folder.exists():
                    folder.mkdir()
                    created.append(folder)
        for path, (old, content) in changes.items():
            written.append((path, old))
            path.write_bytes(content.encode())
    except OSError:
        for path, old in reversed(written):
            if old is None:
                path.unlink(missing_ok=True)
            elif path.read_bytes() != old.encode():
                path.write_bytes(old.encode())
        for folder in reversed(created):
            folder.rmdir()
        raise
    print("已接入 Gallnut Flow")
