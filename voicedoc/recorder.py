"""Start/stop recording.

Mic    : ffmpeg avfoundation, 16 kHz mono WAV, started detached (own session, no
         inherited pipes, so Shortcuts' "Run Shell Script" returns instantly) and
         stopped with SIGINT so ffmpeg finalises the file.
System : swift/syscap.swift (ScreenCaptureKit, macOS 13+) -> .m4a, finalises on
         SIGINT. Only started in a detected Teams meeting. If it fails or Screen
         Recording is denied we fall back to mic only and say so.
The state file is written right after the mic starts, so a crash mid-start can
never leave an unrecorded-but-running ffmpeg.
"""
from __future__ import annotations

import os
import shlex
import signal
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import jobs, state as st
from .config import Config, ROOT
from .detect import Detection, detect_teams
from .errors import RecorderError
from .logs import Logger
from .util import now_iso, tail


def wav_peak(path: Path, skip: int = 4096) -> Optional[int]:
    """Peak |sample| of a 16-bit PCM WAV that may still be growing. None = not enough data.

    Skips the header area; a denied microphone yields exact zeros (peak 0).
    """
    import array
    try:
        with open(str(path), "rb") as f:
            f.seek(skip)
            data = f.read(16000 * 2 * 3)  # up to 3 s
    except OSError:
        return None
    if len(data) < 16000:  # < 0.5 s of audio
        return None
    a = array.array("h")
    a.frombytes(data[: len(data) // 2 * 2])
    return max(abs(x) for x in a)


def build_mic_cmd(cfg: Config, out: Path) -> List[str]:
    if cfg.mic_input_override:  # test hook (e.g. "-f lavfi -i sine=frequency=440")
        src = shlex.split(cfg.mic_input_override)
    else:
        src = ["-f", "avfoundation", "-i", cfg.mic_spec()]
    return (["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y"] + src +
            ["-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
             # flush every packet to disk: after a crash/reboot almost nothing is lost
             "-flush_packets", "1", str(out)])


def resolve_syscap(cfg: Config) -> Optional[List[str]]:
    """Command prefix for the system-audio capture; the output path is appended."""
    if cfg.syscap_cmd:
        return shlex.split(cfg.syscap_cmd)
    binary = ROOT / "bin" / "syscap"
    if binary.exists() and os.access(str(binary), os.X_OK):
        return [str(binary)]
    src = ROOT / "swift" / "syscap.swift"
    if src.exists() and subprocess.run(["which", "swift"], capture_output=True).returncode == 0:
        return ["swift", str(src)]  # slow start (JIT); build once: voicedoc doctor --build
    return None


def _spawn(cmd: List[str], log_path: Path) -> subprocess.Popen:
    """Fully detached child: new session, stdin from /dev/null, output to a file."""
    fh = open(str(log_path), "w")
    try:
        return subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=fh, stderr=subprocess.STDOUT,
                                start_new_session=True)
    finally:
        fh.close()


def _start_indicator(cfg: Config, state: Dict[str, Any], log: Logger) -> Optional[int]:
    """Red menu-bar timer while recording. Optional: absent binary = no indicator."""
    if not cfg.indicator:
        return None
    if cfg.indicator_cmd:
        cmd = shlex.split(cfg.indicator_cmd)
    else:
        binary = ROOT / "bin" / "vdindicator"
        if not (binary.exists() and os.access(str(binary), os.X_OK)):
            return None
        cmd = [str(binary)]
    cmd += [str(int(state["started_at"])), state["mode"], str(ROOT / "bin" / "voicedoc"),
            str(state["mic_pid"])]
    try:
        return _spawn(cmd, Path(state["dir"]) / "indicator.log").pid
    except OSError as e:
        log.warn("indicator_failed", error=str(e))
        return None


def _start_system_audio(cfg: Config, rec_dir: Path, log: Logger) -> Tuple[Optional[int], Optional[str], str]:
    """-> (pid or None, filename or None, note). note explains a fallback."""
    cmd = resolve_syscap(cfg)
    if not cmd:
        return None, None, "system audio unavailable: capture tool not built (voicedoc doctor --build)"
    out = rec_dir / "system.m4a"
    logf = rec_dir / "syscap.log"
    try:
        proc = _spawn(cmd + [str(out)], logf)
    except OSError as e:
        return None, None, "system audio unavailable: %s" % e
    deadline = time.time() + 6.0   # SCK normally reports READY in ~1-2 s
    while time.time() < deadline:
        text = tail(logf, 2000)
        if "READY" in text:
            return proc.pid, out.name, ""
        if proc.poll() is not None:
            break
        time.sleep(0.2)
    if proc.poll() is not None:
        msg = (tail(logf, 300) or "exit code %s" % proc.returncode).replace("\n", " ")
        hint = " (Screen & System Audio Recording denied for Shortcuts?)" \
            if ("declin" in msg.lower() or "permission" in msg.lower() or "not authorized" in msg.lower()) else ""
        log.warn("syscap_failed", error=msg[:200])
        return None, None, "system audio failed%s: mic only" % hint
    log.warn("syscap_no_ready", pid=proc.pid)  # alive but silent: maybe a permission prompt is open
    return proc.pid, out.name, ""


def start_recording(cfg: Config, log: Logger, doc_mode: Optional[str] = None,
                    detector=detect_teams) -> Dict[str, Any]:
    """Start recording; returns the state dict. Raises RecorderError if the mic fails."""
    rec_id = jobs.new_job_id()
    rec_dir = cfg.recordings_dir / rec_id
    rec_dir.mkdir(parents=True, exist_ok=True)
    mic_path = rec_dir / "mic.wav"
    mic_log = rec_dir / "ffmpeg_mic.log"

    try:
        mic = _spawn(build_mic_cmd(cfg, mic_path), mic_log)
    except OSError as e:
        raise RecorderError("cannot start ffmpeg: %s (brew install ffmpeg)" % e)
    time.sleep(0.7)  # an immediate exit means no mic permission / bad device
    if mic.poll() is not None:
        err = tail(mic_log, 300).replace("\n", " ")
        raise RecorderError("mic failed to start: %s. Check Microphone permission for "
                            "Shortcuts and MIC_DEVICE (voicedoc devices)" % (err or "exit %s" % mic.returncode))

    state: Dict[str, Any] = {
        "id": rec_id, "dir": str(rec_dir), "started_at": time.time(), "started_iso": now_iso(),
        "mode": "mic", "doc_mode": doc_mode or "dictation", "mic_pid": mic.pid, "sys_pid": None,
        "mic_file": mic_path.name, "sys_file": None, "signals": "", "note": "",
    }
    st.write_state(cfg.state_file, state)  # protect the running mic immediately

    det: Detection = detector(cfg)
    log.info("detect", result=det.describe())
    state["signals"] = det.describe()
    if det.meeting:
        if not doc_mode:
            state["doc_mode"] = "meeting"
        pid, fname, note = _start_system_audio(cfg, rec_dir, log)
        if pid:
            state.update(mode="mic+system", sys_pid=pid, sys_file=fname)
        state["note"] = note
    state["ind_pid"] = _start_indicator(cfg, state, log)
    st.write_state(cfg.state_file, state)
    log.info("record_start", id=rec_id, mode=state["mode"], signals=state["signals"], note=state["note"])
    return state


def _wait_gone(pid: Optional[int], needle: Optional[str], seconds: float) -> bool:
    end = time.time() + seconds
    while time.time() < end:
        if not st.pid_alive(pid, needle):
            return True
        time.sleep(0.1)
    return not st.pid_alive(pid, needle)


def _terminate(pid: Optional[int], needle: Optional[str], wait: float, log: Logger, what: str) -> None:
    """SIGINT (lets the tool finalise its file), then SIGTERM, then SIGKILL."""
    if not st.pid_alive(pid, needle):
        return
    for sig, grace in ((signal.SIGINT, wait), (signal.SIGTERM, 3.0), (signal.SIGKILL, 2.0)):
        try:
            os.kill(int(pid), sig)  # type: ignore[arg-type]
        except (ProcessLookupError, PermissionError):
            return
        if _wait_gone(pid, needle, grace):
            return
        log.warn("stop_escalate", what=what, sig=sig.name)


def stop_recording(cfg: Config, log: Logger, state: Dict[str, Any]) -> Tuple[Optional[Path], bool]:
    """Stop recorders, queue a job. Returns (job_dir or None, was_stale).

    Works for a stale state too (processes already dead): whatever audio made it
    to disk is queued, so nothing is orphaned.
    """
    stale = not st.is_active(state)
    _terminate(state.get("ind_pid"), None, 1.0, log, "indicator")  # hide the red timer first
    sys_needle = None  # system capture binary name varies (syscap / swift / test hook)
    _terminate(state.get("sys_pid"), sys_needle, cfg.stop_wait_sec, log, "system")
    _terminate(state.get("mic_pid"), "ffmpeg", cfg.stop_wait_sec, log, "mic")

    rec_dir = Path(state["dir"])
    files: Dict[str, Optional[str]] = {"mic": None, "sys": None, "input": None}
    mic = rec_dir / (state.get("mic_file") or "mic.wav")
    if mic.exists() and mic.stat().st_size > 44:  # > bare WAV header
        files["mic"] = mic.name
    if state.get("sys_file"):
        sysf = rec_dir / state["sys_file"]
        if sysf.exists() and sysf.stat().st_size > 0:
            files["sys"] = sysf.name
    st.clear_state(cfg.state_file)

    if not files["mic"] and not files["sys"]:
        log.warn("stop_no_audio", id=state["id"], stale=stale)
        return None, stale
    mode = "mic+system" if files["sys"] else "mic"
    d, job = jobs.create_job(cfg, source="hotkey", doc_mode=state.get("doc_mode", "dictation"),
                             recording_mode=mode, files=files, signals=state.get("signals", ""),
                             job_id=state["id"])
    log.info("record_stop", id=state["id"], stale=stale, mode=mode)
    return d, stale
