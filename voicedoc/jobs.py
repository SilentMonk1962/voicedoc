"""File-based job queue.

Each recording lives in  DATA_DIR/recordings/<id>/  with a job.json.
The folder (and its audio) stays until the job succeeds. No daemon: workers are
spawned on hotkey presses or by `voicedoc retry`.

status:  queued     waiting (possibly with next_attempt_epoch in the future)
         done       finished; outputs written
         blocked    permanent error (401/402/400, missing ffmpeg...); needs the user
         exhausted  MAX_ATTEMPTS transient failures; needs `voicedoc retry`
"""
from __future__ import annotations

import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .config import Config
from .util import atomic_write_json, now_iso, read_json

QUEUED, DONE, BLOCKED, EXHAUSTED = "queued", "done", "blocked", "exhausted"
UNFINISHED = (QUEUED, BLOCKED, EXHAUSTED)

Job = Dict[str, Any]


def new_job_id(now: Optional[float] = None) -> str:
    return datetime.fromtimestamp(now or time.time()).strftime("%Y%m%d-%H%M%S")


def backoff_minutes(attempts: int, base: float, cap: float) -> float:
    """Delay after the Nth failed attempt: base * 2^(N-1), capped. (2, 4, 8, ... 360)"""
    return min(cap, base * (2 ** max(0, attempts - 1)))


def create_job(cfg: Config, *, source: str, doc_mode: str, recording_mode: str,
               files: Dict[str, Optional[str]], signals: str = "",
               job_id: Optional[str] = None) -> Tuple[Path, Job]:
    job_id = job_id or new_job_id()
    d = cfg.recordings_dir / job_id
    d.mkdir(parents=True, exist_ok=True)
    job: Job = {
        "id": job_id, "created_at": now_iso(), "created_epoch": time.time(),
        "source": source, "doc_mode": doc_mode, "recording_mode": recording_mode,
        "signals": signals, "files": files, "status": QUEUED, "attempts": 0,
        "next_attempt_epoch": 0, "last_error": "", "outputs": [], "title": "",
        "audio_seconds": None, "audio_expires_epoch": None,
    }
    save(d, job)
    return d, job


def load(job_dir: Path) -> Optional[Job]:
    data = read_json(Path(job_dir) / "job.json", None)
    return data if isinstance(data, dict) and data.get("id") else None


def save(job_dir: Path, job: Job) -> None:
    atomic_write_json(Path(job_dir) / "job.json", job)


def list_jobs(cfg: Config) -> List[Tuple[Path, Job]]:
    out: List[Tuple[Path, Job]] = []
    if not cfg.recordings_dir.is_dir():
        return out
    for d in sorted(cfg.recordings_dir.iterdir()):
        if d.is_dir():
            j = load(d)
            if j:
                out.append((d, j))
    return out


def is_due(job: Job, now: Optional[float] = None) -> bool:
    now = time.time() if now is None else now
    return job["status"] == QUEUED and job.get("next_attempt_epoch", 0) <= now


def record_failure(cfg: Config, job: Job, message: str, permanent: bool,
                   now: Optional[float] = None) -> Job:
    """Update job after a failed run. Caller saves it."""
    now = time.time() if now is None else now
    job["attempts"] = int(job.get("attempts", 0)) + 1
    job["last_error"] = message[:500]
    job["last_failed_at"] = now_iso()
    if permanent:
        job["status"] = BLOCKED
        job["next_attempt_epoch"] = 0
    elif job["attempts"] >= cfg.max_attempts:
        job["status"] = EXHAUSTED
        job["next_attempt_epoch"] = 0
    else:
        job["status"] = QUEUED
        job["next_attempt_epoch"] = now + 60 * backoff_minutes(
            job["attempts"], cfg.backoff_base_min, cfg.backoff_cap_min)
    return job


def record_success(job: Job) -> Job:
    job["status"] = DONE
    job["last_error"] = ""
    job["completed_at"] = now_iso()
    job["next_attempt_epoch"] = 0
    return job


def force_ready(job: Job) -> Job:
    """Manual retry: ignore backoff, clear attempt counter, unblock."""
    if job["status"] != DONE:
        job["status"] = QUEUED
        job["next_attempt_epoch"] = 0
        job["attempts"] = 0
    return job
