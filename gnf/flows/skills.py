"""Project skill manager and safe read-only project inspector."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from .entrypoint import skill_name
from .store import (
    ID_RE,
    LIMIT,
    RESERVED_KEYS,
    ConfigError,
    Conflict,
    checked,
    flow_root,
    ident,
    list_resources,
    read_text,
    remove_dir,
    unique,
    write_text,
)

SKILL_EXTS = {".md", ".txt", ".json", ".yaml", ".yml"}
TEXT_EXTS = {
    ".md", ".txt", ".json", ".toml", ".yaml", ".yml",
    ".ini", ".cfg", ".csv", ".py", ".js", ".mjs", ".cjs",
    ".ts", ".tsx", ".jsx", ".css", ".html", ".sh", ".xml",
}
SPECIAL_TEXT_NAMES = {"Makefile", "Dockerfile", "LICENSE", "README"}
BLOCKED_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__", ".worktrees", "Tasks", ".ruff_cache", "build", "dist", "gallnut_flow.egg-info"}
SECRET_RE = re.compile(r"(^\.env($|\.)|auth\.json$|credentials|secret|token|\.pem$|\.key$|\.p12$|id_rsa|id_ed25519)", re.IGNORECASE)
EXTERNAL_SKILL_DIRS = (".claude/skills", ".agents/skills", ".codex/skills")
MAIN_SKILL_NAMES = ("SKILL.md", "skill.md", "README.md", "readme.md")


def skills_dir(root: Path) -> Path:
    return checked(flow_root(root) / "Skills")


def slugify_id(raw: str) -> str:
    stem = Path(raw).stem if "." in raw else raw
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "-", stem).strip("-_")
    if cleaned and ID_RE.fullmatch(cleaned) and cleaned not in RESERVED_KEYS:
        return cleaned[:80]
    if cleaned and cleaned[0].isalnum():
        candidate = re.sub(r"[^a-zA-Z0-9_-]+", "-", cleaned)[:70].strip("-_")
        if candidate and candidate not in RESERVED_KEYS:
            return candidate
    return "skill-" + hashlib.sha1(raw.encode("utf-8", errors="ignore")).hexdigest()[:8]


def _check_chain_inside(root: Path, rel: str) -> Path:
    if not isinstance(rel, str) or not rel or rel.startswith("/") or "\\" in rel or "\x00" in rel:
        raise ValueError("无效的相对路径")
    parts = rel.split("/")
    if any(p in ("", ".", "..") for p in parts):
        raise ValueError("路径不允许包含空段或 ..")
    cur = root.resolve()
    for part in parts:
        cur = cur / part
        if cur.is_symlink():
            raise ValueError(f"拒绝访问符号链接：{part}")
    resolved = cur.resolve()
    if not resolved.is_relative_to(root.resolve()):
        raise ValueError("拒绝越界路径")
    return resolved


def _is_secret_name(name: str) -> bool:
    return bool(SECRET_RE.search(name))


def _is_text_file(path: Path) -> bool:
    return path.suffix.lower() in TEXT_EXTS or path.name in SPECIAL_TEXT_NAMES


def _parse_frontmatter(text: str, suffix: str, fallback_id: str) -> tuple[str, str]:
    name = fallback_id
    desc = ""
    if suffix.lower() == ".json":
        try:
            obj = json.loads(text)
            if isinstance(obj, dict):
                name = str(obj.get("name") or fallback_id).strip() or fallback_id
                desc = str(obj.get("description") or "").strip()
                return name, desc
        except ValueError:
            pass
    lines = text.splitlines()
    body_start = 0
    if lines and lines[0].strip() == "---":
        for i in range(1, min(len(lines), 40)):
            if lines[i].strip() == "---":
                body_start = i + 1
                break
            if ":" in lines[i]:
                k, v = lines[i].split(":", 1)
                k = k.strip().lower()
                v = v.strip().strip("\"'")
                if k == "name" and v:
                    name = v
                elif k == "description" and v:
                    desc = v
    if not desc:
        for line in lines[body_start:]:
            stripped = line.strip()
            if not stripped:
                continue
            if stripped.startswith("#"):
                heading = stripped.lstrip("#").strip()
                if name == fallback_id and heading:
                    name = heading
                continue
            desc = stripped[:140]
            break
    return name, desc


def _pick_main_file(directory: Path) -> Path | None:
    files = sorted(
        f for f in directory.rglob("*")
        if f.is_file() and not f.is_symlink() and not f.name.startswith(".") and f.suffix.lower() in SKILL_EXTS
    )
    if not files:
        return None
    for preferred in MAIN_SKILL_NAMES:
        for f in files:
            if f.parent == directory and f.name == preferred:
                return f
    return files[0]


def _describe_entry(root: Path, entry: Path, skill_id: str, rel_prefix: str) -> dict | None:
    if entry.is_symlink() or entry.name.startswith("."):
        return None
    if entry.is_file():
        if entry.suffix.lower() not in SKILL_EXTS or _is_secret_name(entry.name):
            return None
        try:
            content = read_text(entry)
        except (ValueError, OSError):
            return None
        name, desc = _parse_frontmatter(content, entry.suffix, skill_id)
        st = entry.stat()
        return {
            "id": skill_id,
            "name": name,
            "description": desc,
            "kind": "file",
            "path": f"{rel_prefix}/{entry.name}",
            "main_file": entry.name,
            "files": [{"path": entry.name, "size": st.st_size}],
            "size": st.st_size,
        }
    if entry.is_dir():
        main = _pick_main_file(entry)
        files = []
        total = 0
        for f in sorted(entry.rglob("*")):
            if not f.is_file() or f.is_symlink() or f.name.startswith(".") or _is_secret_name(f.name):
                continue
            if not f.resolve().is_relative_to(entry.resolve()):
                continue
            if not _is_text_file(f):
                continue
            sz = f.stat().st_size
            total += sz
            files.append({"path": f.relative_to(entry).as_posix(), "size": sz})
            if len(files) >= 50:
                break
        if not files:
            return None
        name, desc = skill_id, ""
        main_rel = files[0]["path"]
        if main:
            main_rel = main.relative_to(entry).as_posix()
            try:
                name, desc = _parse_frontmatter(read_text(main), main.suffix, skill_id)
            except (ValueError, OSError):
                pass
        return {
            "id": skill_id,
            "name": name,
            "description": desc,
            "kind": "dir",
            "path": f"{rel_prefix}/{entry.name}",
            "main_file": main_rel,
            "files": files,
            "size": total,
        }
    return None


def _skill_entry_path(root: Path, key: str) -> Path | None:
    key = ident(key)
    base = skills_dir(root)
    if not base.is_dir():
        return None
    dir_path = base / key
    if dir_path.is_dir() and not dir_path.is_symlink():
        return checked(dir_path)
    for ext in (".md", ".txt", ".json", ".yaml", ".yml"):
        fp = base / f"{key}{ext}"
        if fp.is_file() and not fp.is_symlink():
            return checked(fp)
    return None


def ensure_new_skill(root: Path, key: str) -> None:
    if _skill_entry_path(root, key):
        raise Conflict("技能 ID 已存在，请换一个标识")


def _skill_refs(root: Path, key: str) -> list[str]:
    refs = []
    for role in list_resources(root, "roles"):
        if key in (role.get("skills") or []):
            refs.append(f"roles/{role['id']}")
    return sorted(set(refs))


def list_skills(root: Path) -> list[dict]:
    base = skills_dir(root)
    if not base.is_dir():
        return []
    items: list[dict] = []
    seen: set[str] = set()
    role_usage: dict[str, list[str]] = {}
    for role in list_resources(root, "roles"):
        for sid in role.get("skills") or []:
            role_usage.setdefault(sid, []).append(role["id"])
    for entry in sorted(base.iterdir()):
        if entry.name.startswith(".") or entry.is_symlink():
            continue
        raw_id = entry.name if entry.is_dir() else entry.stem
        if not ID_RE.fullmatch(raw_id) or raw_id in RESERVED_KEYS or raw_id in seen:
            continue
        info = _describe_entry(root, entry, raw_id, skills_dir(root).relative_to(root).as_posix())
        if info:
            seen.add(raw_id)
            info["used_by"] = sorted(set(role_usage.get(raw_id, [])))
            items.append(info)
    return items


def load_skill(root: Path, key: str, rel_file: str = "") -> dict:
    entry = _skill_entry_path(root, key)
    if entry is None:
        raise ValueError(f"找不到技能 {key}")
    info = _describe_entry(root, entry, key, skills_dir(root).relative_to(root).as_posix())
    if not info:
        raise ValueError(f"技能 {key} 无可读文件")
    if info["kind"] == "file":
        content = read_text(entry)
        selected = entry.name
    else:
        target_rel = rel_file or info["main_file"]
        target = _check_chain_inside(entry, target_rel)
        if not target.is_file() or not _is_text_file(target) or _is_secret_name(target.name):
            raise ValueError(f"技能文件不可读取：{target_rel}")
        content = read_text(target)
        selected = target_rel
    info["used_by"] = [r.removeprefix("roles/") for r in _skill_refs(root, key)]
    info["file"] = selected
    info["content"] = content
    return info


def read_skill_prompt_text(root: Path, key: str) -> str:
    data = load_skill(root, key)
    return data["content"].strip()


def _safe_skill_filename(name: str, default: str = "SKILL.md") -> str:
    cleaned = Path(str(name or default).replace("\\", "/")).name
    if not cleaned or cleaned.startswith(".") or _is_secret_name(cleaned):
        raise ValueError(f"无效的技能文件名：{name!r}")
    if Path(cleaned).suffix.lower() not in SKILL_EXTS:
        raise ValueError(f"仅支持 {', '.join(sorted(SKILL_EXTS))} 格式文件")
    return cleaned


def _safe_rel_skill_file(rel: str) -> str:
    if not isinstance(rel, str) or not rel or rel.startswith("/") or "\\" in rel or "\x00" in rel:
        raise ValueError(f"无效的文件路径：{rel!r}")
    parts = rel.split("/")
    if any(p in ("", ".", "..") or p.startswith(".") for p in parts):
        raise ValueError(f"文件路径不允许隐藏文件或 ..：{rel!r}")
    if _is_secret_name(parts[-1]) or Path(parts[-1]).suffix.lower() not in TEXT_EXTS:
        raise ValueError(f"不支持的文件类型：{parts[-1]}")
    return "/".join(parts)


def save_skill(root: Path, key: str, payload: dict) -> dict:
    key = ident(key)
    if not isinstance(payload, dict):
        raise ConfigError("技能数据必须是对象")
    base = skills_dir(root)
    base.mkdir(parents=True, exist_ok=True)
    existing = _skill_entry_path(root, key)
    files = payload.get("files")

    if isinstance(files, list) and files:
        if len(files) > 50:
            raise ConfigError("单个技能最多包含 50 个文件")
        prepared: list[tuple[str, str]] = []
        total_bytes = 0
        for item in files:
            if not isinstance(item, dict):
                raise ConfigError("files 元素必须是对象")
            rel = _safe_rel_skill_file(item.get("path", ""))
            content = str(item.get("content") or "")
            total_bytes += len(content.encode("utf-8"))
            if total_bytes > LIMIT:
                raise ConfigError("技能总大小超过 1 MiB")
            prepared.append((rel, content))
        target_dir = unique(base / key)
        if existing and existing.is_file():
            existing.unlink()
        if payload.get("replace") and target_dir.is_dir():
            remove_dir(target_dir)
        target_dir.mkdir(parents=True, exist_ok=True)
        for rel, content in prepared:
            dest = checked(target_dir / rel)
            if not dest.resolve().is_relative_to(target_dir.resolve()):
                raise ConfigError("拒绝越界写入")
            write_text(dest, content)
        return load_skill(root, key)

    content = str(payload.get("content") or "")
    if len(content.encode("utf-8")) > LIMIT:
        raise ConfigError("技能内容超过 1 MiB")
    if existing and existing.is_dir():
        rel = _safe_rel_skill_file(str(payload.get("file") or "SKILL.md"))
        dest = _check_chain_inside(existing, rel)
        write_text(dest, content)
        return load_skill(root, key, rel)

    if existing and existing.is_file():
        target_name = existing.name
        if payload.get("filename"):
            fn = _safe_skill_filename(str(payload["filename"]))
            ext = Path(fn).suffix.lower()
            target_name = f"{key}{ext}"
            if target_name != existing.name:
                existing.unlink()
        write_text(unique(base / target_name), content)
        return load_skill(root, key)

    ext = ".md"
    if payload.get("filename"):
        fn = _safe_skill_filename(str(payload["filename"]))
        ext = Path(fn).suffix.lower()
    if not content.strip():
        name = str(payload.get("name") or key).strip() or key
        desc = str(payload.get("description") or "").strip()
        content = f"---\nname: {name}\ndescription: {desc}\n---\n\n# {name}\n\n"
    write_text(unique(base / f"{key}{ext}"), content)
    return load_skill(root, key)


def delete_skill(root: Path, key: str) -> dict:
    entry = _skill_entry_path(root, key)
    if entry is None:
        raise ValueError(f"找不到技能 {key}")
    refs = _skill_refs(root, key)
    if refs:
        raise Conflict("技能仍被以下角色引用，无法删除：" + "、".join(refs))
    if entry.is_dir():
        remove_dir(entry)
    else:
        entry.unlink()
    return {"deleted": f"skills/{key}"}


def inspect_project(root: Path) -> dict:
    root = root.resolve()
    wf_files: list[dict] = []
    wf_dir = flow_root(root)
    if wf_dir.is_dir() and not wf_dir.is_symlink():
        for f in sorted(wf_dir.rglob("*")):
            if len(wf_files) >= 120:
                break
            if not f.is_file() or f.is_symlink() or f.name.startswith("."):
                continue
            if _is_secret_name(f.name) or not _is_text_file(f):
                continue
            rel = f.relative_to(root).as_posix()
            group = f.relative_to(wf_dir).parts[0] if len(f.relative_to(wf_dir).parts) > 1 else "root"
            wf_files.append({"path": rel, "name": f.name, "group": group, "size": f.stat().st_size})

    configs: list[dict] = []
    for entry in sorted(root.iterdir()):
        if entry.is_dir() or entry.is_symlink() or entry.name.startswith("."):
            continue
        if _is_secret_name(entry.name) or not _is_text_file(entry):
            continue
        if entry.stat().st_size > LIMIT:
            continue
        configs.append({"path": entry.name, "name": entry.name, "size": entry.stat().st_size})
        if len(configs) >= 50:
            break

    docs: list[dict] = []
    docs_dir = root / "docs"
    if docs_dir.is_dir() and not docs_dir.is_symlink():
        for f in sorted(docs_dir.rglob("*")):
            if len(docs) >= 40:
                break
            if not f.is_file() or f.is_symlink() or f.name.startswith("."):
                continue
            if _is_secret_name(f.name) or not _is_text_file(f):
                continue
            docs.append({"path": f.relative_to(root).as_posix(), "name": f.name, "size": f.stat().st_size})

    generated = {skill_name(f["id"]) for f in list_resources(root, "flows") if "error" not in f}
    detected_skills: list[dict] = []
    for rel_dir in EXTERNAL_SKILL_DIRS:
        base = root / rel_dir
        if not base.is_dir() or base.is_symlink():
            continue
        for entry in sorted(base.iterdir()):
            if entry.is_symlink() or entry.name.startswith("."):
                continue
            if rel_dir == ".agents/skills" and entry.name in generated:
                continue
            sid = slugify_id(entry.name)
            info = _describe_entry(root, entry, sid, rel_dir)
            if info:
                info["source"] = info["path"]
                info["origin"] = rel_dir
                detected_skills.append(info)
            if len(detected_skills) >= 60:
                break

    return {
        "root": root.name,
        "workflow": wf_files,
        "configs": configs,
        "docs": docs,
        "detected_skills": detected_skills,
        "skills": list_skills(root),
    }


def read_project_file(root: Path, rel_path: str) -> dict:
    root = root.resolve()
    target = _check_chain_inside(root, rel_path)
    rel_parts = target.relative_to(root).parts
    if any(p in BLOCKED_DIRS for p in rel_parts):
        raise ValueError("拒绝读取受保护目录中的文件")
    if _is_secret_name(target.name) or any(p.startswith(".env") for p in rel_parts):
        raise ValueError("拒绝读取可能包含密钥的文件")
    if not target.is_file() or not _is_text_file(target):
        raise ValueError("不支持读取该文件类型")
    content = read_text(target)
    return {
        "path": target.relative_to(root).as_posix(),
        "name": target.name,
        "size": target.stat().st_size,
        "content": content,
    }


def import_project_skill(root: Path, source_rel: str, target_id: str = "") -> dict:
    root = root.resolve()
    src = _check_chain_inside(root, source_rel)
    rel = src.relative_to(root).as_posix()
    if not any(rel.startswith(prefix + "/") for prefix in EXTERNAL_SKILL_DIRS):
        raise ValueError("仅支持从项目 .claude/skills、.agents/skills 或 .codex/skills 导入")
    if not src.exists():
        raise ValueError(f"找不到源技能：{source_rel}")
    key = ident(target_id) if target_id else ident(slugify_id(src.name))
    if src.is_file():
        if src.suffix.lower() not in SKILL_EXTS or _is_secret_name(src.name):
            raise ValueError("不支持的技能文件类型")
        return save_skill(root, key, {"filename": src.name, "content": read_text(src)})
    files = []
    for f in sorted(src.rglob("*")):
        if not f.is_file() or f.is_symlink() or f.name.startswith(".") or _is_secret_name(f.name):
            continue
        if not _is_text_file(f):
            continue
        files.append({"path": f.relative_to(src).as_posix(), "content": read_text(f)})
        if len(files) >= 50:
            break
    if not files:
        raise ValueError("源技能目录中没有可导入的文本文件")
    return save_skill(root, key, {"files": files, "replace": True})
