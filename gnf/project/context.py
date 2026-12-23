"""Resolve the calling checkout, independently of the Python installation."""
import os
from pathlib import Path


def project_root(explicit=None, *, optional=False):
    if explicit:
        return Path(explicit).resolve()
    cwd = Path(os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()).resolve()
    for folder in (cwd, *cwd.parents):
        if (folder / "Flow").is_dir() or (folder / "Workflow/Flows").is_dir() or (folder / ".git").exists():
            return folder
    if optional:
        return cwd
    raise ValueError("请在项目目录内运行 gnf")
