from __future__ import annotations

import os
import sys
from pathlib import Path


def bootstrap_repo_python(repo_root: Path) -> None:
    repo_root = repo_root.resolve()
    src_path = repo_root / "src"
    src_str = str(src_path)
    if src_path.exists() and src_str not in sys.path:
        sys.path.insert(0, src_str)

    venv_python = repo_root / ".venv" / "bin" / "python"
    if not venv_python.exists():
        return

    active_prefix = Path(getattr(sys, "prefix", "")).resolve()
    target_prefix = (repo_root / ".venv").resolve()
    if active_prefix == target_prefix:
        return
    if os.environ.get("KALSHI_BOT_VENV_BOOTSTRAPPED") == "1":
        return

    os.environ["KALSHI_BOT_VENV_BOOTSTRAPPED"] = "1"
    os.execv(str(venv_python), [str(venv_python), *sys.argv])
