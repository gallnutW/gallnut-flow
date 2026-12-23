"""Role configuration. Execution preferences are hints to the calling agent."""

from __future__ import annotations

from .store import ConfigError, ident

RUNNERS = ("claude", "codex", "agy")
EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra", "persistent")


def normalize_model(model) -> str | None:
    if model is None:
        return None
    text = str(model).strip()
    return None if not text or text.lower() in ("null", "none", "default") else text


def normalize_role(raw: dict) -> dict:
    if not isinstance(raw, dict):
        raise ConfigError("角色定义必须是对象")
    key = ident(raw.get("id"))
    name = str(raw.get("name") or key).strip() or key
    runner = str(raw.get("runner") or "current").strip()
    if runner != "current" and runner not in RUNNERS:
        raise ConfigError(f"执行偏好只支持 current, {', '.join(RUNNERS)}，收到 {runner!r}")
    model = normalize_model(raw.get("model"))
    if model and model.startswith("-"):
        raise ConfigError("模型名称无效")
    effort = str(raw.get("effort") or "").strip()
    if effort and effort not in EFFORTS:
        raise ConfigError(f"无效的思考强度：{effort}")
    prompt = str(raw.get("prompt") or "").strip()
    skills_raw = raw.get("skills", [])
    if not isinstance(skills_raw, list):
        raise ConfigError("skills 必须是数组")
    skills = list(dict.fromkeys(ident(str(s).strip()) for s in skills_raw if str(s).strip()))
    entry = {
        **raw,
        "id": key,
        "name": name,
        "runner": runner,
        "model": model or "",
        "prompt": prompt,
    }
    if effort:
        entry["effort"] = effort
    else:
        entry.pop("effort", None)
    if skills:
        entry["skills"] = skills
    else:
        entry.pop("skills", None)
    return entry
