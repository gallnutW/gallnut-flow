"""Discover locally installed agent CLIs and their available models.

Only non-secret model identifiers and CLI versions are read; tokens and URLs are never exposed.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

from .runner import EFFORTS, RUNNERS

CACHE_TTL = 120.0
_CACHE: dict[tuple[str, ...], tuple[float, dict]] = {}
_CACHE_LOCK = threading.Lock()

CLAUDE_MODEL_ENV_KEYS = (
    "ANTHROPIC_MODEL",
    "ANTHROPIC_DEFAULT_OPUS_MODEL",
    "ANTHROPIC_DEFAULT_SONNET_MODEL",
    "ANTHROPIC_DEFAULT_HAIKU_MODEL",
    "CLAUDE_CODE_SUBAGENT_MODEL",
)
CLAUDE_ALIASES = (
    ("sonnet", "Sonnet（别名）"),
    ("opus", "Opus（别名）"),
    ("haiku", "Haiku（别名）"),
)
OTHER_CLIS = ("gemini", "opencode", "aider")


def _cli_version(binary: str) -> str:
    try:
        proc = subprocess.run(
            [binary, "--version"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        out = (proc.stdout or proc.stderr or "").strip().splitlines()
        return out[0][:80] if out else ""
    except (OSError, subprocess.TimeoutExpired):
        return ""


def _add_model(items: list[dict], seen: set[str], model_id: str, label: str = "", source: str = "config", is_default: bool = False) -> None:
    mid = str(model_id or "").strip()
    if not mid or mid in seen or mid.startswith("-"):
        return
    seen.add(mid)
    items.append({
        "id": mid,
        "label": label or mid,
        "source": source,
        "default": is_default,
    })


def _cli_efforts(binary: str | None) -> list[str]:
    """Only offer levels advertised by the installed CLI's --effort option."""
    if not binary:
        return []
    try:
        proc = subprocess.run(
            [binary, "--help"], stdin=subprocess.DEVNULL, capture_output=True,
            text=True, errors="replace", timeout=3, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    section = re.search(r"(?ms)^\s*--effort\b(.*?)(?=^\s*-\w|^\s*--|\Z)", proc.stdout + "\n" + proc.stderr)
    if not section:
        return []
    words = set(re.findall(r"[a-z]+", section[1].lower()))
    return [level for level in EFFORTS if level in words]


def _discover_claude(directory: Path) -> tuple[str, list[dict], str]:
    models: list[dict] = []
    seen: set[str] = set()
    default_model = ""

    effort = ""
    settings_file = directory / "settings.json"
    if settings_file.is_file() and not settings_file.is_symlink():
        try:
            data = json.loads(settings_file.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                if data.get("effortLevel") in EFFORTS:
                    effort = data["effortLevel"]
                if isinstance(data.get("model"), str) and data["model"].strip():
                    default_model = data["model"].strip()
                    _add_model(models, seen, default_model, f"{default_model}（默认配置）", "config", True)
                env = data.get("env")
                if isinstance(env, dict):
                    for key in CLAUDE_MODEL_ENV_KEYS:
                        val = env.get(key)
                        if isinstance(val, str) and val.strip():
                            is_def = not default_model and key == "ANTHROPIC_MODEL"
                            if is_def:
                                default_model = val.strip()
                            suffix = "默认配置" if is_def else key.removeprefix("ANTHROPIC_").removeprefix("CLAUDE_CODE_").lower()
                            _add_model(models, seen, val.strip(), f"{val.strip()}（{suffix}）", "config", is_def)
        except (OSError, ValueError):
            pass

    stats_file = directory / "stats-cache.json"
    if stats_file.is_file() and not stats_file.is_symlink():
        try:
            stats = json.loads(stats_file.read_text(encoding="utf-8"))
            usage = stats.get("modelUsage") if isinstance(stats, dict) else None
            if isinstance(usage, dict):
                for mid in usage:
                    if isinstance(mid, str):
                        _add_model(models, seen, mid, f"{mid}（近期使用）", "cache", False)
        except (OSError, ValueError):
            pass

    for mid, label in CLAUDE_ALIASES:
        _add_model(models, seen, mid, label, "alias", False)

    return default_model, models, effort


def _codex_defaults(path: Path) -> tuple[str, str]:
    if not path.is_file() or path.is_symlink():
        return "", ""
    try:
        text = path.read_text(encoding="utf-8")
        try:
            import tomllib
        except ImportError:  # Python 3.10, top-level strings only
            parsed = {}
            for line in text.splitlines():
                if line.lstrip().startswith("["):
                    break
                match = re.match(r"""^\s*(model|model_reasoning_effort)\s*=\s*["']([^"']+)["']""", line)
                if match:
                    parsed[match[1]] = match[2]
        else:
            parsed = tomllib.loads(text)
    except (OSError, ValueError):
        return "", ""
    model = parsed.get("model")
    effort = parsed.get("model_reasoning_effort")
    return (model.strip() if isinstance(model, str) else "", effort if effort in EFFORTS else "")


def _discover_codex(directory: Path) -> tuple[str, list[dict], str]:
    models: list[dict] = []
    seen: set[str] = set()
    default_model, effort = _codex_defaults(directory / "config.toml")
    cache_file = directory / "models_cache.json"
    if cache_file.is_file() and not cache_file.is_symlink():
        try:
            cache = json.loads(cache_file.read_text(encoding="utf-8"))
            rows = cache.get("models") if isinstance(cache, dict) else None
            if isinstance(rows, list):
                for row in rows:
                    if not isinstance(row, dict):
                        continue
                    if row.get("visibility") == "hide":
                        continue
                    slug = str(row.get("slug") or "").strip()
                    label = str(row.get("display_name") or slug).strip()
                    if not slug or slug in seen or slug.startswith("-"):
                        continue
                    _add_model(models, seen, slug, label, "cache", slug == default_model)
                    levels = row.get("supported_reasoning_levels", row.get("supported_reasoning_efforts"))
                    if isinstance(levels, list):
                        values = [v.get("effort") if isinstance(v, dict) else v for v in levels]
                        models[-1]["efforts"] = [v for v in EFFORTS if v in values]
                    default = row.get("default_reasoning_level")
                    if default in EFFORTS:
                        models[-1]["default_effort"] = default
        except (OSError, ValueError):
            pass

    if default_model and default_model not in seen:
        _add_model(models, seen, default_model, f"{default_model}（默认配置）", "config", True)

    return default_model, models, effort


def _discover_agy(binary: str | None) -> tuple[str, list[dict]]:
    models: list[dict] = []
    seen: set[str] = set()
    if not binary or os.environ.get("GNF_SKIP_AGY_MODELS") == "1":
        return "", models
    try:
        proc = subprocess.run(
            [binary, "models"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        if proc.returncode == 0:
            for line in proc.stdout.splitlines():
                stripped = line.strip()
                if not stripped or stripped.lower().startswith("fetching "):
                    continue
                if "\t" in stripped:
                    slug, label = stripped.split("\t", 1)
                else:
                    parts = stripped.split(None, 1)
                    slug, label = parts[0], (parts[1] if len(parts) > 1 else parts[0])
                _add_model(models, seen, slug, label.strip(), "cli", False)
    except (OSError, subprocess.TimeoutExpired):
        pass
    return "", models


def discover_agents(*, refresh: bool = False) -> dict:
    home = Path.home()
    codex_dir = Path(os.environ.get("CODEX_HOME") or home / ".codex")
    claude_dir = Path(os.environ.get("CLAUDE_CONFIG_DIR") or home / ".claude")
    cache_key = (str(codex_dir), str(claude_dir), os.environ.get("PATH", ""), os.environ.get("GNF_SKIP_AGY_MODELS", ""))
    now = time.monotonic()
    if not refresh:
        with _CACHE_LOCK:
            cached = _CACHE.get(cache_key)
            if cached and now - cached[0] < CACHE_TTL:
                return cached[1]

    labels = {"claude": "Claude Code", "codex": "Codex", "agy": "agy"}
    agents: list[dict] = []
    for name in RUNNERS:
        binary = shutil.which(name)
        version = _cli_version(binary) if binary else ""
        default_effort = ""
        if name == "claude":
            default_model, models, default_effort = _discover_claude(claude_dir)
        elif name == "codex":
            default_model, models, default_effort = _discover_codex(codex_dir)
        else:
            default_model, models = _discover_agy(binary)
        if name == "codex":
            efforts = [level for level in EFFORTS if any(level in m.get("efforts", []) for m in models)]
            if not efforts:
                efforts = ["low", "medium", "high", "xhigh"]
        else:
            efforts = _cli_efforts(binary)
        if default_effort and default_effort not in efforts:
            efforts.append(default_effort)
        agents.append({
            "id": name,
            "name": labels.get(name, name),
            "installed": bool(binary),
            "path": binary or "",
            "version": version,
            "default_model": default_model,
            "models": models,
            "efforts": efforts,
            "default_effort": default_effort,
        })

    other: list[dict] = []
    for name in OTHER_CLIS:
        binary = shutil.which(name)
        if binary:
            other.append({"id": name, "path": binary, "supported": False})

    payload = {
        "agents": agents,
        "other": other,
        "checked_at": time.strftime("%H:%M:%S"),
    }
    with _CACHE_LOCK:
        _CACHE[cache_key] = (now, payload)
    return payload
