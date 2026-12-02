"""Command line: toggle | retry [--all] | process-file | status | report | devices | doctor."""
from __future__ import annotations

import argparse
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import jobs, recorder, state as st
from .config import Config, ROOT
from .detect import detect_teams
from .errors import RecorderError
from .logs import Logger
from .notify import notify
from .pipeline import Pipeline, sweep_retention
from .providers.factory import build_providers
from .report import run_report
from .util import file_lock, read_json, run, atomic_write_text


# ------------------------------------------------------------------ toggle

def do_toggle(cfg: Config, log: Logger, doc_mode: Optional[str] = None,
              detector: Callable = detect_teams) -> Tuple[int, str, str]:
    """One hotkey press. Returns (exit_code, action, message).

    action: start | stop | recover | ignored | busy | error
    Same key starts and stops. A stale state (recorder died: crash/reboot) is
    treated as a stop, so its audio is queued instead of orphaned.
    """
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    with file_lock(cfg.data_dir / "toggle.lock", blocking=False) as got:
        if not got:  # a press is already being handled: guard against double presses
            log.info("toggle_busy")
            return 0, "busy", "Busy: previous press still being handled"
        stamp = cfg.data_dir / "last_toggle"
        try:
            last = float(stamp.read_text())
        except (OSError, ValueError):
            last = 0.0
        if time.time() - last < cfg.debounce_sec:
            log.info("toggle_debounced")
            return 0, "ignored", "Ignored double press"
        try:
            return _handle_press(cfg, log, doc_mode, detector)
        finally:
            # debounce window runs from when handling FINISHED (start takes ~1 s)
            atomic_write_text(stamp, repr(time.time()))


def do_start_stop(cfg: Config, log: Logger, action: str, doc_mode: Optional[str] = None,
                  detector: Callable = detect_teams) -> Tuple[int, str, str]:
    """Idempotent start/stop for push-to-talk. No debounce: a short hold must still stop.

    action: "start" (no-op if already recording; a stale state is recovered first)
            "stop"  (no-op if not recording)
    """
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    with file_lock(cfg.data_dir / "toggle.lock", blocking=False) as got:
        if not got:
            return 0, "busy", "Busy: previous press still being handled"
        try:
            state = st.read_state(cfg.state_file)
            if action == "start":
                if state and st.is_active(state):
                    return 0, "noop", "Already recording"
                if state:  # stale: queue its audio, then start fresh
                    recorder.stop_recording(cfg, log, state)
            elif not state:
                return 0, "noop", "Not recording"
            return _handle_press(cfg, log, doc_mode, detector)
        finally:
            atomic_write_text(cfg.data_dir / "last_toggle", repr(time.time()))


def _handle_press(cfg: Config, log: Logger, doc_mode: Optional[str],
                  detector: Callable) -> Tuple[int, str, str]:
    """Stop if a recording exists (live or stale), otherwise start one."""
    state = st.read_state(cfg.state_file)
    if state:
        d, stale = recorder.stop_recording(cfg, log, state)
        if d is None:
            msg = "Stopped, but no audio was captured"
            notify(cfg, log, msg, "error")
            return 1, "stop", msg
        msg = ("Recovered an unfinished recording (crash/reboot). " if stale else "Stopped. ") \
            + "Processing in background."
        notify(cfg, log, msg, "stop")
        return 0, "recover" if stale else "stop", msg

    try:
        state = recorder.start_recording(cfg, log, doc_mode, detector)
    except RecorderError as e:
        log.error("record_start_failed", error=str(e))
        notify(cfg, log, str(e)[:200], "error")
        return 1, "error", str(e)
    if state["mode"] == "mic+system":
        msg = "Recording: mic + system audio (%s)" % state["signals"]
    else:
        msg = "Recording: mic only"
        if state.get("note"):
            msg += ". " + state["note"]
    notify(cfg, log, msg, "start")
    spawn_detached(cfg, log, ["_silence_check", state["id"]])
    return 0, "start", msg


def silence_check(cfg: Config, log: Logger, rec_id: str, wait: float = 4.0) -> str:
    """Runs detached a few seconds after start. Alerts at once if the mic gives pure silence."""
    time.sleep(wait)
    state = st.read_state(cfg.state_file)
    if not state or state.get("id") != rec_id:
        return "gone"
    peak = recorder.wav_peak(Path(state["dir"]) / state.get("mic_file", "mic.wav"))
    if peak is None:
        log.warn("silence_check_no_data", id=rec_id)
        return "nodata"
    log.info("silence_check", id=rec_id, peak=peak, device=cfg.mic_device)
    if peak == 0:
        notify(cfg, log, "MIC IS SILENT - nothing is being recorded. Stop (press hotkey) and check "
                         "MIC_DEVICE / Microphone permission.", "error")
        return "silent"
    return "ok"


def spawn_worker(cfg: Config, log: Logger) -> None:
    """Start a detached background worker (no daemon: it exits when the queue is idle)."""
    spawn_detached(cfg, log, ["_worker"])


def spawn_detached(cfg: Config, log: Logger, subcmd: List[str]) -> None:
    """Run `python -m voicedoc <subcmd>` fully detached (Shortcuts returns instantly)."""
    if not cfg.spawn_worker:
        return
    try:
        cfg.logs_dir.mkdir(parents=True, exist_ok=True)
        out = open(str(cfg.logs_dir / "worker.out"), "a")
        env = dict(os.environ)
        env["PYTHONPATH"] = str(ROOT) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        subprocess.Popen([sys.executable, "-m", "voicedoc"] + subcmd, cwd=str(ROOT), env=env,
                         stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                         start_new_session=True)
        out.close()
    except OSError as e:
        log.error("spawn_worker_failed", error=str(e))


# ------------------------------------------------------------------ worker / retry

def run_worker(cfg: Config, log: Logger, *, force: bool = False, only: Optional[str] = None,
               open_after: bool = True, pipeline: Optional[Pipeline] = None) -> List[Dict[str, Any]]:
    """Process due jobs (all unfinished jobs when force; one job when `only`).

    Per-job file locks make concurrent workers safe: a locked job is skipped.
    """
    sweep_retention(cfg, log)
    pipe = pipeline or Pipeline(cfg, log, *build_providers(cfg))
    done: List[Dict[str, Any]] = []
    for d, job in jobs.list_jobs(cfg):
        if only and job["id"] != only:
            continue
        if job["status"] == jobs.DONE:
            continue
        if not (force or only) and not jobs.is_due(job):
            continue
        with file_lock(d / ".lock", blocking=False) as got:
            if not got:
                continue
            job = jobs.load(d) or job              # re-read under the lock
            if job["status"] == jobs.DONE:
                continue
            if force or only:
                jobs.force_ready(job)
                jobs.save(d, job)
            elif not jobs.is_due(job):
                continue
            done.append(pipe.process(d, open_after))
    return done


def _need_key(cfg: Config) -> Optional[str]:
    if not cfg.api_key and ("openrouter.ai" in cfg.base_url or "openrouter.ai" in cfg.fmt_base_url):
        return "OPENROUTER_API_KEY is empty. Edit .env (see .env.example), then run: voicedoc doctor"
    return None


def cmd_retry(cfg: Config, log: Logger, args: argparse.Namespace) -> int:
    err = _need_key(cfg)
    if err:
        print(err)
        return 2
    res = run_worker(cfg, log, force=args.all, only=args.job_id, open_after=cfg.open_editor)
    if not res:
        print("Nothing to retry.")
        return 0
    for j in res:
        print("%s: %s%s" % (j["id"], j["status"], (" - " + j["last_error"]) if j["last_error"] else ""))
    return 0 if all(j["status"] == jobs.DONE for j in res) else 1


def cmd_process_file(cfg: Config, log: Logger, args: argparse.Namespace) -> int:
    src = Path(args.audio).expanduser()
    if not src.is_file():
        print("No such file: %s" % src)
        return 2
    err = _need_key(cfg)
    if err:
        print(err)
        return 2
    job_id = jobs.new_job_id()
    while (cfg.recordings_dir / job_id).exists():      # two files in the same second
        time.sleep(1.0)
        job_id = jobs.new_job_id()
    d = cfg.recordings_dir / job_id
    d.mkdir(parents=True)
    dst = d / ("input" + (src.suffix.lower() or ".audio"))
    shutil.copy2(str(src), str(dst))                   # never touch the original
    d, job = jobs.create_job(cfg, source="file", doc_mode=args.mode, recording_mode="file",
                             files={"mic": None, "sys": None, "input": dst.name},
                             signals="process-file", job_id=job_id)
    job["next_attempt_epoch"] = time.time() + 600      # keep hotkey workers off it while we run
    jobs.save(d, job)
    res = run_worker(cfg, log, only=job_id, open_after=cfg.open_editor and not args.no_open)
    j = res[0] if res else jobs.load(d) or job
    if j["status"] == jobs.DONE:
        for o in j["outputs"]:
            print(o)
        if j.get("empty"):
            print("No speech detected (%s)." % j["empty"])
        return 0
    print("Job %s %s: %s" % (j["id"], j["status"], j["last_error"]))
    print("Audio kept in %s. Retry later: voicedoc retry %s" % (d, j["id"]))
    return 1


# ------------------------------------------------------------------ status / devices

def cmd_status(cfg: Config, log: Logger, args: argparse.Namespace) -> int:
    state = st.read_state(cfg.state_file)
    if state is None:
        print("Recording: idle")
    elif st.is_active(state):
        print("Recording: ACTIVE since %s  id=%s mode=%s doc=%s signals=%s%s" % (
            state.get("started_iso"), state["id"], state["mode"], state.get("doc_mode"),
            state.get("signals"), ("  note=" + state["note"]) if state.get("note") else ""))
    else:
        print("Recording: STALE state (id=%s). Next hotkey press recovers its audio." % state["id"])
    allj = jobs.list_jobs(cfg)
    counts: Dict[str, int] = {}
    for _, j in allj:
        counts[j["status"]] = counts.get(j["status"], 0) + 1
    print("Queue: " + (", ".join("%d %s" % (n, s) for s, n in sorted(counts.items())) or "empty"))
    now = time.time()
    for _, j in allj:
        if j["status"] == jobs.DONE:
            continue
        nxt = ""
        if j["status"] == jobs.QUEUED and j.get("next_attempt_epoch", 0) > now:
            nxt = " next=%s" % datetime.fromtimestamp(j["next_attempt_epoch"]).strftime("%H:%M")
        print("  %s %-9s attempts=%d%s %s" % (j["id"], j["status"], j.get("attempts", 0), nxt,
                                             j.get("last_error", "")[:100]))
    done = [j for _, j in allj if j["status"] == jobs.DONE and j.get("outputs")]
    if done:
        print("Last output: " + done[-1]["outputs"][0])
    print("Logs: %s" % cfg.logs_dir)
    return 0


def parse_avf_audio_devices(text: str) -> List[Tuple[int, str]]:
    """Parse `ffmpeg -f avfoundation -list_devices true -i ""` stderr."""
    devices: List[Tuple[int, str]] = []
    in_audio = False
    for line in text.splitlines():
        if "AVFoundation audio devices" in line:
            in_audio = True
            continue
        if "AVFoundation video devices" in line:
            in_audio = False
            continue
        m = re.search(r"\]\s*\[(\d+)\]\s+(.+?)\s*$", line)
        if in_audio and m:
            devices.append((int(m.group(1)), m.group(2)))
    return devices


def cmd_devices(cfg: Config, log: Logger, args: argparse.Namespace) -> int:
    r = run(["ffmpeg", "-hide_banner", "-f", "avfoundation", "-list_devices", "true", "-i", ""], timeout=20)
    if r.returncode == 127:
        print("ffmpeg not found: brew install ffmpeg")
        return 1
    devs = parse_avf_audio_devices(r.stderr)
    if not devs:
        print("No audio devices parsed. Raw ffmpeg output:\n" + r.stderr[-800:])
        return 1
    print("Audio input devices (set MIC_DEVICE in .env to the index or name):")
    for idx, name in devs:
        mark = "  <- MIC_DEVICE" if cfg.mic_device in (str(idx), name, ":" + str(idx), ":" + name) else ""
        print("  [%d] %s%s" % (idx, name, mark))
    return 0


# ------------------------------------------------------------------ main

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="voicedoc", description="Hotkey voice-to-document pipeline")
    sub = p.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("toggle", help="start/stop recording (bind this to the hotkey)")
    t.add_argument("--mode", choices=["meeting", "dictation"], help="force the document type")
    sa = sub.add_parser("start", help="start recording if idle (push-to-talk)")
    sa.add_argument("--mode", choices=["meeting", "dictation"])
    sub.add_parser("stop", help="stop recording if active (push-to-talk)")
    r = sub.add_parser("retry", help="retry unfinished jobs")
    r.add_argument("--all", action="store_true", help="ignore backoff, include blocked/exhausted")
    r.add_argument("job_id", nargs="?", help="retry only this job id")
    f = sub.add_parser("process-file", help="process an existing audio file")
    f.add_argument("audio")
    f.add_argument("--mode", choices=["meeting", "dictation"], default="dictation")
    f.add_argument("--no-open", action="store_true", help="do not open the result in VS Code")
    sub.add_parser("status", help="recording + queue state")
    sub.add_parser("report", help="spend, hours, latency, run-rate verdict")
    sub.add_parser("devices", help="list audio input devices")
    d = sub.add_parser("doctor", help="check binaries, key, permissions hints, VS Code CLI")
    d.add_argument("--build", action="store_true", help="compile bin/syscap with swiftc")
    d.add_argument("--probe", action="store_true", help="one real STT call: verify diarization (uses `say`)")
    d.add_argument("--mic-test", action="store_true", help="record 1 s from the mic")
    sub.add_parser("_worker", help=argparse.SUPPRESS)
    sc = sub.add_parser("_silence_check", help=argparse.SUPPRESS)
    sc.add_argument("rec_id")
    return p


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        cfg = Config.load()
    except (ValueError, OSError) as e:
        print("Bad configuration: %s" % e)
        return 2
    log = Logger(cfg.logs_dir)
    cmd = args.cmd
    if cmd == "toggle":
        rc, action, msg = do_toggle(cfg, log, args.mode)
        print(msg)
        spawn_worker(cfg, log)  # stop -> process the new job; any press -> retry due jobs
        return rc
    if cmd in ("start", "stop"):
        rc, action, msg = do_start_stop(cfg, log, cmd, getattr(args, "mode", None))
        print(msg)
        spawn_worker(cfg, log)
        return rc
    if cmd == "_worker":
        signal.signal(signal.SIGHUP, signal.SIG_IGN)
        try:
            run_worker(cfg, log)
        except Exception as e:  # worker must never leave a traceback in a notification
            log.error("worker_crash", error=repr(e))
            return 1
        return 0
    if cmd == "_silence_check":
        silence_check(cfg, log, args.rec_id)
        return 0
    if cmd == "retry":
        return cmd_retry(cfg, log, args)
    if cmd == "process-file":
        return cmd_process_file(cfg, log, args)
    if cmd == "status":
        return cmd_status(cfg, log, args)
    if cmd == "report":
        print(run_report(cfg))
        return 0
    if cmd == "devices":
        return cmd_devices(cfg, log, args)
    if cmd == "doctor":
        from .doctor import run_doctor
        return run_doctor(cfg, log, build=args.build, probe=args.probe, mic_test=args.mic_test)
    return 2
