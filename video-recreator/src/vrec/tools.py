"""Thin wrappers around external binaries (ffmpeg/ffprobe)."""

from __future__ import annotations

import shutil
import subprocess
from collections.abc import Sequence
from pathlib import Path

from vrec.errors import ToolMissingError

_INSTALL_HINT = "Install it with:  winget install Gyan.FFmpeg   (then open a new terminal)"


def require_tool(name: str) -> str:
    path = shutil.which(name)
    if path is None:
        raise ToolMissingError(f"'{name}' was not found on PATH.", hint=_INSTALL_HINT)
    return path


def run(cmd: Sequence[str], cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    """Run a command with list args (never shell=True, so paths with spaces are safe)."""
    return subprocess.run(
        list(cmd), capture_output=True, text=True, encoding="utf-8", errors="replace",
        check=False, cwd=cwd,
    )
