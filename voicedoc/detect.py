"""Microsoft Teams meeting detection.

Rule: Teams process running AND (meeting window title OR Teams UDP media sockets).
DETECT_MODE: auto | window | media | process | off
  auto    process AND (window OR media)    <- default
  window  process AND window
  media   process AND media
  process process only (any Teams running counts as a meeting)
  off     never a meeting -> mic only
Which signal fired is returned and logged.

External commands go through an injectable `runner` so the parsing and the
decision logic are testable off-Mac. The commands themselves (osascript, lsof)
can only be verified on the Mac: run `voicedoc doctor` during a meeting.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional

from .config import Config
from .util import run

Runner = Callable[..., "object"]

# Lists window titles of every Teams process, one per line.
# Needs Accessibility permission for the calling app (Shortcuts); if denied we
# report window_unavailable and (in auto mode) fall through to the media signal.
TITLES_SCRIPT = '''
tell application "System Events"
  set out to {}
  repeat with p in (every process whose name is in {%s})
    try
      repeat with w in windows of p
        set end of out to name of w
      end repeat
    end try
  end repeat
  set AppleScript's text item delimiters to linefeed
  return out as text
end tell
'''


@dataclass
class Detection:
    meeting: bool
    mode: str
    signals: Dict[str, str] = field(default_factory=dict)  # fired signal -> detail
    notes: List[str] = field(default_factory=list)          # unavailable / not-fired info

    def describe(self) -> str:
        if self.meeting:
            return "teams(%s)" % ",".join("%s=%s" % kv for kv in self.signals.items())
        return "no-meeting(%s)" % (";".join(self.notes) or self.mode)


# ---------- pure parsers (unit-tested) ----------

def parse_process_list(ps_output: str, names: List[str]) -> Optional[str]:
    """`ps -axo comm=` lines -> first command whose basename starts with a Teams name."""
    wanted = [n.lower() for n in names]
    for line in ps_output.splitlines():
        base = os.path.basename(line.strip()).lower()
        if base and any(base.startswith(n) for n in wanted):
            return line.strip()
    return None


def meeting_title_match(titles: List[str], meeting_re: str, main_re: str) -> Optional[str]:
    """First window title that looks like a meeting/call window (heuristic)."""
    mre, xre = re.compile(meeting_re), re.compile(main_re)
    for t in titles:
        t = t.strip()
        if not t:
            continue
        if xre.search(t):
            continue
        if mre.search(t):
            return t
    return None


def parse_lsof_udp(text: str, names: List[str], ports: List[int]) -> List[str]:
    """`lsof +c 0 -nP -iUDP` output -> lines of Teams sockets touching `ports`."""
    hits: List[str] = []
    wanted = [n.lower() for n in names]
    for line in text.splitlines()[1:]:
        parts = line.split()
        if len(parts) < 9:
            continue
        cmd = parts[0].replace("\\x20", " ").lower()
        if not any(cmd.startswith(n) or n.startswith(cmd) for n in wanted):
            continue
        name_field = " ".join(parts[8:])
        for m in re.finditer(r":(\d+)", name_field):
            if int(m.group(1)) in ports:
                hits.append("%s %s" % (parts[0].replace("\\x20", " "), name_field))
                break
    return hits


# ---------- signal probes (call external commands) ----------

def _teams_process(cfg: Config, runner: Runner) -> Optional[str]:
    r = runner(["ps", "-axo", "comm="])
    return parse_process_list(r.stdout, cfg.teams_names) if r.returncode == 0 else None


def _window_titles(cfg: Config, runner: Runner):
    """-> (titles, error). error is set when the probe itself failed."""
    quoted = ", ".join('"%s"' % n for n in cfg.teams_names)
    r = runner(["osascript", "-e", TITLES_SCRIPT % quoted], timeout=8)
    if r.returncode != 0:
        return [], (r.stderr.strip() or "osascript rc=%s" % r.returncode)[:160]
    return [t for t in r.stdout.splitlines() if t.strip()], None


def _media_hits(cfg: Config, runner: Runner) -> List[str]:
    r = runner(["lsof", "+c", "0", "-nP", "-iUDP"], timeout=10)
    if r.returncode not in (0, 1):  # lsof returns 1 when nothing matches
        return []
    return parse_lsof_udp(r.stdout, cfg.teams_names, cfg.teams_ports)


def detect_teams(cfg: Config, runner: Runner = run) -> Detection:
    mode = cfg.detect_mode
    det = Detection(meeting=False, mode=mode)
    if mode == "off":
        det.notes.append("detection off")
        return det

    proc = _teams_process(cfg, runner)
    if not proc:
        det.notes.append("teams process not running")
        return det
    det.signals["process"] = os.path.basename(proc)
    if mode == "process":
        det.meeting = True
        return det

    if mode in ("auto", "window"):
        titles, err = _window_titles(cfg, runner)
        if err:
            det.notes.append("window_unavailable: " + err)
        else:
            hit = meeting_title_match(titles, cfg.teams_title_re, cfg.teams_main_re)
            if hit:
                det.signals["window"] = hit
                det.meeting = True
                return det
            det.notes.append("no meeting window (%d windows)" % len(titles))

    if mode in ("auto", "media"):
        hits = _media_hits(cfg, runner)
        if hits:
            det.signals["media"] = hits[0]
            det.meeting = True
            return det
        det.notes.append("no teams udp %s-%s sockets" % (min(cfg.teams_ports), max(cfg.teams_ports)))

    # process alone is not enough in auto/window/media: drop the process-only signal
    det.signals.clear()
    return det
