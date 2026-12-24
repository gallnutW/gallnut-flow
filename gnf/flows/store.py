"""Safe JSON storage and project-scoped file helpers for flows, roles, and tasks."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import shutil
import tempfile
import unicodedata
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

LIMIT = 1024 * 1024
ID_RE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]*")
RESERVED_KEYS = ("constructor", "__proto__", "prototype")


class ConfigError(ValueError):
    """User-editable JSON or a resource definition has an invalid shape or value."""


class Conflict(ValueError):
    pass


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def ident(value: str) -> str:
    if not isinstance(value, str) or not value:
        raise ConfigError("请填写标识")
    if len(value) > 80:
        raise ConfigError("标识最多 80 个字符")
    if value in RESERVED_KEYS:
        raise ConfigError("标识为系统保留字，请换一个")
    if not ID_RE.fullmatch(value):
        raise ConfigError(f"标识 {value!r} 无效，请用英文字母或数字开头，仅支持字母、数字、短横线和下划线")
    return value


def checked(path: Path) -> Path:
    if ".." in path.parts or path.resolve() != path or path.is_symlink():
        raise ValueError(f"拒绝越界路径或符号链接：{path.name}")
    return path


def unique(path: Path) -> Path:
    checked(path)
    if path.parent.is_dir():
        for entry in path.parent.iterdir():
            if entry.name != path.name and entry.name.casefold() == path.name.casefold():
                raise Conflict(f"名称与 {entry.name} 大小写冲突")
    return path


@contextmanager
def lock(directory: Path, wait: bool = True, shared: bool = False):
    checked(directory).mkdir(parents=True, exist_ok=True)
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        mode = fcntl.LOCK_SH if shared else fcntl.LOCK_EX
        fcntl.flock(fd, mode | (0 if wait else fcntl.LOCK_NB))
        yield fd
    finally:
        os.close(fd)


def _strict_pairs(pairs: list[tuple[str, object]]) -> dict:
    result: dict = {}
    for key, value in pairs:
        if not isinstance(key, str) or key in RESERVED_KEYS:
            raise ConfigError(f"非法键名：{key!r}")
        if key in result:
            raise ConfigError(f"JSON 存在重复键：{key}")
        result[key] = value
    return result


def _reject_constant(token: str):
    raise ConfigError(f"JSON 不允许常量：{token}")


def parse_json(raw: str) -> dict:
    try:
        data = json.loads(
            raw,
            object_pairs_hook=_strict_pairs,
            parse_constant=_reject_constant,
        )
    except (json.JSONDecodeError, RecursionError) as exc:
        raise ConfigError(f"JSON 格式有误：{exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError("JSON 顶层必须为对象")
    return data


def dump_json(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n"


def encode_json(data) -> str:
    return json.dumps(data, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":"))


def digest(data) -> str:
    raw = data if isinstance(data, bytes) else encode_json(data).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def read_text(path: Path) -> str:
    checked(path)
    if path.stat().st_size > LIMIT:
        raise ValueError(f"{path.name} 超过 1 MiB")
    return path.read_text(encoding="utf-8")


def write_text(path: Path, content: str) -> None:
    checked(path)
    raw = content.encode("utf-8")
    if len(raw) > LIMIT:
        raise ValueError(f"{path.name} 超过 1 MiB")
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        temp = Path(tmp.name)
        try:
            tmp.write(raw)
            tmp.flush()
            os.fsync(tmp.fileno())
            os.replace(temp, checked(path))
        finally:
            temp.unlink(missing_ok=True)


def remove_dir(path: Path) -> None:
    checked(path)
    if path.exists():
        shutil.rmtree(path)


def flow_root(root: Path) -> Path:
    return checked(root / ".gnf/Flow")


def global_dir() -> Path:
    config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    if not config.is_absolute():
        config = Path.home() / ".config"
    return checked(config / "gnf" / "Flow")


@contextmanager
def resource_lock(root: Path, scope: str):
    with lock(root):
        if scope == "global" and root != global_dir():
            with lock(global_dir()):
                yield
        else:
            yield


def resource_dir(root: Path, kind: str, scope: str = "project") -> Path:
    if scope not in ("project", "global"):
        raise ConfigError("保存范围必须是 project 或 global")
    base = global_dir() if scope == "global" else flow_root(root)
    if kind == "flows":
        return base
    if kind == "roles":
        return checked(base / "Roles")
    raise ValueError(f"不支持的资源类型：{kind}")


def resource_path(root: Path, kind: str, key: str, scope: str = "project") -> Path:
    return unique(resource_dir(root, kind, scope) / f"{ident(key)}.json")


def task_name(value: str) -> str:
    """Task names are directory names, independent of workflow identifiers."""
    if not isinstance(value, str) or not value.strip():
        raise ConfigError("请填写任务名称")
    if (
        value != value.strip()
        or value.casefold() in (".", "..", ".git")
        or "/" in value
        or "\\" in value
        or any(unicodedata.category(ch) in ("Cc", "Cs") for ch in value)
    ):
        raise ConfigError("任务名称须为单个目录名，不能含路径分隔符、控制字符或首尾空格")
    if len(value.encode("utf-8")) > 255:
        raise ConfigError("任务名称超过目录名长度限制（255 字节）")
    return value


def task_path(root: Path, key: str) -> Path:
    return checked(root / ".gnf/Tasks" / task_name(key))


def task_names(root: Path) -> list[str]:
    items = []
    for entry in sorted(checked(root / ".gnf/Tasks").glob("*")):
        if entry.is_symlink() or not entry.is_dir() or not (entry / "task.json").is_file():
            continue
        try:
            items.append(task_name(entry.name))
        except ConfigError:
            continue
    return items


def list_ids(base: Path, *, suffix: str = ".json") -> list[str]:
    checked(base)
    if not base.is_dir():
        return []
    result = []
    pattern = f"*{suffix}"
    for entry in sorted(base.glob(pattern)):
        if entry.is_symlink() or entry.is_dir():
            continue
        name = entry.stem
        if ID_RE.fullmatch(name) and name not in RESERVED_KEYS:
            result.append(name)
    return result


def resource_scope(root: Path, kind: str, key: str) -> str:
    return "project" if resource_path(root, kind, key).exists() else "global"


def load_resource(root: Path, kind: str, key: str, scope: str | None = None) -> dict:
    path = resource_path(root, kind, key, scope or resource_scope(root, kind, key))
    if not path.is_file():
        raise ValueError(f"找不到 {kind}/{key}")
    data = parse_json(read_text(path))
    if data.get("id") != key:
        raise ValueError(f"{path.name} 的 id 必须与文件名一致")
    try:
        return _normalize_resource(kind, data)
    except ConfigError as exc:
        raise ConfigError(f"{path.name}：{exc}") from exc


def _normalize_resource(kind: str, data: dict) -> dict:
    """Apply the same defaults and schema to file edits and console saves."""
    if kind == "roles":
        from .runner import normalize_role

        return normalize_role(data)
    from .graph import normalize_flow

    return normalize_flow(data)


def list_resources(root: Path, kind: str, scope: str | None = None) -> list[dict]:
    scopes = [scope] if scope is not None else ["global", "project"]
    sources = {key: level for level in scopes for key in list_ids(resource_dir(root, kind, level))}
    items = []
    for key, level in sorted(sources.items()):
        try:
            items.append(load_resource(root, kind, key, level))
        except (ValueError, OSError) as exc:
            items.append({"id": key, "name": key, "error": str(exc)})
    return items


def save_resource(root: Path, kind: str, key: str, data: dict, scope: str = "project", *, promote: bool = False) -> dict:
    key = ident(key)
    path = resource_path(root, kind, key, scope)
    source = resource_path(root, kind, key) if promote else None
    if source is not None and (scope != "global" or not source.is_file() or path.exists()):
        raise Conflict("项目配置已变化或全局 ID 已存在，无法转为全局配置")
    if not isinstance(data, dict):
        raise ConfigError("数据必须是对象")
    payload = _normalize_resource(kind, dict(data, id=key))
    if kind == "flows":
        from .graph import validate_flow

        available = list_resources(root, "roles", "global" if scope == "global" else None)
        roles = {r["id"] for r in available if "error" not in r}
        errors = validate_flow(payload, roles)
        if errors:
            prefix = "全局工作流只能引用全局角色。" if scope == "global" else ""
            raise ConfigError(prefix + "；".join(e["message"] for e in errors))
    text = dump_json(payload)
    parse_json(text)
    publish_skill = kind == "flows" and (promote or scope == "project" or resource_scope(root, kind, key) == "global")
    previous = read_text(path) if publish_skill and path.is_file() else None
    write_text(path, text)
    try:
        if publish_skill:
            from .entrypoint import publish

            publish(root, payload)
        if source is not None:
            source.unlink()
    except (ValueError, OSError):
        if previous is None:
            path.unlink()
        else:
            write_text(path, previous)
        if source is not None and publish_skill and source.is_file():
            publish(root, load_resource(root, kind, key, "project"))
        raise
    return load_resource(root, kind, key, scope)


def delete_resource(root: Path, kind: str, key: str, scope: str = "project") -> dict:
    path = resource_path(root, kind, key, scope)
    if not path.is_file():
        raise ValueError(f"找不到 {kind}/{key}")
    visible = scope == resource_scope(root, kind, key)
    fallback = scope == "project" and resource_path(root, kind, key, "global").is_file()
    refs = []
    if kind == "roles":
        flows = list_resources(root, "flows", "global") if scope == "global" else []
        if visible and not fallback:
            flows.extend(list_resources(root, "flows", "project"))
        for flow in flows:
            for ev in (flow.get("events") or {}).values():
                if ev.get("type") == "role" and ev.get("role") == key:
                    refs.append(f"flows/{flow['id']}")
                    break
    elif kind == "flows" and visible and not fallback:
        for tid in task_names(root):
            tf = checked(root / ".gnf/Tasks" / tid / "task.json")
            if tf.is_file():
                try:
                    t = parse_json(read_text(tf))
                    if t.get("workflow") == key:
                        refs.append(f"tasks/{tid}")
                except (ValueError, OSError):
                    continue
    if refs:
        raise Conflict("仍被以下项引用，无法删除：" + "、".join(sorted(set(refs))))
    if kind == "flows" and fallback:
        from .entrypoint import publish

        publish(root, load_resource(root, kind, key, "global"))
    elif kind == "flows" and visible:
        from .entrypoint import managed_path

        entry = managed_path(root, key)
        if entry.is_file():
            entry.unlink()
            if not any(entry.parent.iterdir()):
                entry.parent.rmdir()
    path.unlink()
    return {"deleted": f"{kind}/{key}"}
