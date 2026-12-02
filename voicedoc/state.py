"""Recording state: a small JSON file (PIDs, id, mode).

A state whose recorder process is gone (crash, reboot, killed) is "stale".
toggle treats a stale state as a *stop*, so audio is never orphaned.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any, Dict, Optional

from .util import atomic_write_json, read_json


def pid_alive(pid: Optional[int], needle: Optional[str] = None) -> bool:
    """True if pid exists, is not a zombie, and (optionally) its command contains `needle`.

    The needle check guards against PID reuse after a reboot: an unrelated process
    that inherited our old PID must not be mistaken for the recorder.
    """
    if not pid:
        return False
    try:
        os.kill(int(pid), 0)
    except (ProcessLookupError, PermissionError, ValueError):
        return False
    try:
        out = subprocess.run(["ps", "-p", str(pid), "-o", "stat=,command="],
                             capture_output=True, text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return True  # cannot inspect; assume alive
    if not out:
        return False
    parts = out.split(None, 1)
    stat = parts[0]
    cmd = parts[1] if len(parts) > 1 else ""
    if stat.startswith("Z"):
        return False
    if needle and needle not in cmd:
        return False
    return True


def read_state(path: Path) -> Optional[Dict[str, Any]]:
    data = read_json(path, None)
    return data if isinstance(data, dict) and data.get("id") else None


def write_state(path: Path, state: Dict[str, Any]) -> None:
    atomic_write_json(path, state)


def clear_state(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        pass


def is_active(state: Dict[str, Any]) -> bool:
    """Recording is live only if the mic recorder (ffmpeg) is still running."""
    return pid_alive(state.get("mic_pid"), "ffmpeg")
