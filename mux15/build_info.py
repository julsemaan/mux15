"""Identify this build: commit, date, branch, and release or dev."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess

# Standard library only: install.sh imports this before dependencies exist.
PACKAGE = Path(__file__).resolve().parent
STAMP = PACKAGE / "_build_info.json"  # written by tools/stamp_build.py


def from_git(root: Path) -> dict:
    def git(*args: str) -> str:
        return subprocess.run(["git", "-C", str(root), *args],
                              capture_output=True, text=True, check=True).stdout.strip()
    commit, date = git("log", "-1", "--no-show-signature", "--format=%H%n%cI").splitlines()
    return {"commit": commit, "date": date, "branch": git("branch", "--show-current")}


def read() -> dict:
    try:
        if (PACKAGE.parent / ".git").exists():  # a checkout beats a stale stamp
            return from_git(PACKAGE.parent) | {"release": False}
        return json.loads(STAMP.read_text())
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}
