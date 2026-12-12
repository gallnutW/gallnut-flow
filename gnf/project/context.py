"""Resolve the calling checkout, independently of the Python installation."""
import os
from pathlib import Path
import subprocess


def project_root(explicit=None, *, optional=False):
    if explicit:
        return Path(explicit).resolve()
    cwd = Path(os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()).resolve()
    git = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=cwd,
                         capture_output=True, text=True)
    if git.returncode:
        if optional:
            return cwd
        raise ValueError("请在 Git 项目内运行 gnf")
    root = Path(git.stdout.strip()).resolve()
    # Only the workflow's own linked worktrees share their coordinator's state.
    if root.parent.name == ".worktrees" and (root / ".git").is_file():
        owner = root.parent.parent
        common = subprocess.check_output(
            ["git", "rev-parse", "--git-common-dir"], text=True, cwd=root).strip()
        if (root / common).resolve() == (owner / ".git").resolve():
            return owner
    return root
