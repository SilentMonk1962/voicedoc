"""Small helpers: time, files, locks, subprocess."""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator, List, Sequence


def now_iso() -> str:
    """Local time with UTC offset, second precision."""
    return datetime.now().astimezone().isoformat(timespec="seconds")


def fmt_hms(sec: float) -> str:
    sec = int(max(0, sec))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return "%02d:%02d:%02d" % (h, m, s)


def slugify(text: str, maxlen: int = 50) -> str:
    # keep letters, combining marks (Devanagari vowel signs) and digits; rest -> "-"
    import unicodedata
    kept = "".join(c if unicodedata.category(c)[0] in "LMN" else "-" for c in text)
    s = re.sub(r"-+", "-", kept).strip("-").lower()
    return s[:maxlen].strip("-") or "untitled"


def atomic_write_text(path: Path, text: str) -> None:
    """Write via temp file + rename so readers never see a half file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(str(tmp), str(path))


def atomic_write_json(path: Path, obj: Any) -> None:
    atomic_write_text(path, json.dumps(obj, indent=2, ensure_ascii=False))


def read_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


@contextlib.contextmanager
def file_lock(path: Path, blocking: bool = True) -> Iterator[bool]:
    """flock() based lock. Yields True if acquired, False if busy (non-blocking)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(str(path), "a+")
    got = True
    try:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        except (BlockingIOError, OSError):
            got = False
        yield got
    finally:
        if got:
            try:
                fcntl.flock(fh, fcntl.LOCK_UN)
            except OSError:
                pass
        fh.close()


def run(cmd: Sequence[str], timeout: float = 20) -> "subprocess.CompletedProcess[str]":
    """Run a command, never raise: missing binary -> rc 127, timeout -> rc 124."""
    try:
        return subprocess.run(
            list(cmd), capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout,
        )
    except FileNotFoundError as e:
        return subprocess.CompletedProcess(list(cmd), 127, "", str(e))
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(list(cmd), 124, "", "timeout")


def tail(path: Path, n: int = 400) -> str:
    try:
        data = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return data[-n:].strip()


def human_list(items: List[str]) -> str:
    return ", ".join(items) if items else "-"
