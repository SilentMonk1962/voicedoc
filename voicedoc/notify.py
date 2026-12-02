"""User feedback: macOS notification (osascript) + sound (afplay). No menu-bar icon.

Both are fire-and-forget and fully detached so the hotkey returns instantly and
Shortcuts' "Run Shell Script" never waits on an inherited pipe.
Note: osascript notifications are shown under "Script Editor" in
System Settings > Notifications; allow it there.
"""
from __future__ import annotations

import subprocess
import sys
from typing import Optional

from .config import Config
from .logs import Logger

SOUNDS = {"start": "Tink", "stop": "Pop", "done": "Glass", "error": "Basso"}


def _applescript_escape(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', '\\"')


def _detached(cmd: list) -> None:
    try:
        subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError:
        pass


def notify(cfg: Config, log: Logger, message: str, sound: Optional[str] = None,
           title: str = "VoiceDoc") -> None:
    """Show a notification and/or play one of SOUNDS ('start','stop','done','error')."""
    log.info("notify", msg=message, sound=sound or "")
    if not cfg.notify or sys.platform != "darwin":
        return
    script = 'display notification "%s" with title "%s"' % (
        _applescript_escape(message), _applescript_escape(title))
    _detached(["osascript", "-e", script])
    if sound in SOUNDS:
        _detached(["afplay", "/System/Library/Sounds/%s.aiff" % SOUNDS[sound]])
