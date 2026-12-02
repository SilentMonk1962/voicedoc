"""Processing pipeline for one job (runs in the background after the hotkey stop).

  mix -> split -> transcribe each part -> format -> write outputs -> retention

Every step is cached inside the job folder, so a retry resumes where it stopped
and never pays twice:
  mixed.mp3            mix cache
  parts/parts.json     split cache (+ part_NNN.mp3)
  transcripts/*.json   one STT result per part
  formatted.json       formatter result
Audio is never deleted unless the job succeeded (and retention says delete).
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import audio, jobs
from .config import Config
from .errors import PermanentError, TransientError
from .logs import Logger
from .notify import notify
from .prompts import (extract_title, front_matter, prompt_for, render_for_llm,
                      render_raw_txt, strip_code_fences)
from .providers.base import Formatter, Transcriber, Usage
from .util import atomic_write_json, atomic_write_text, fmt_hms, read_json, slugify


def estimate_cost(cfg: Config, stage: str, usage: Usage, audio_sec: float) -> float:
    """Real cost if the API reported usage.cost, else estimate from .env prices."""
    if usage.cost_usd is not None:
        return usage.cost_usd
    if stage == "transcribe":
        return audio_sec / 60.0 * cfg.stt_price_per_min
    return ((usage.tokens_in or 0) / 1e6 * cfg.fmt_price_in
            + (usage.tokens_out or 0) / 1e6 * cfg.fmt_price_out)


def cost_text(cfg: Config, usd: float) -> str:
    return "Rs %.2f ($%.4f)" % (usd * cfg.usd_inr, usd)


def open_in_editor(cfg: Config, log: Logger, path: Path) -> None:
    """VS Code via the `code` CLI, falling back to `open -a`. Detached, never raises."""
    candidates: List[List[str]] = []
    code = shutil.which("code")
    if code:
        candidates.append([code, str(path)])
    if sys.platform == "darwin":
        candidates.append(["open", "-a", "Visual Studio Code", str(path)])
    for cmd in candidates:
        try:
            subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
            log.info("opened", cmd=cmd[0], path=path)
            return
        except OSError:
            continue
    log.warn("open_failed", path=path)


def delete_audio(job_dir: Path, job: Dict[str, Any]) -> None:
    for rel in (job.get("files") or {}).values():
        if rel:
            try:
                (job_dir / rel).unlink()
            except FileNotFoundError:
                pass
    try:
        (job_dir / "mixed.mp3").unlink()
    except FileNotFoundError:
        pass
    shutil.rmtree(str(job_dir / "parts"), ignore_errors=True)
    job["audio_deleted"] = True


def apply_retention(cfg: Config, job_dir: Path, job: Dict[str, Any],
                    now: Optional[float] = None) -> None:
    now = time.time() if now is None else now
    kind, days = cfg.retention
    if kind == "keep":
        return
    if kind == "days" and days:
        job["audio_expires_epoch"] = now + days * 86400
        return
    delete_audio(job_dir, job)


def sweep_retention(cfg: Config, log: Logger, now: Optional[float] = None) -> int:
    """Delete audio of finished jobs whose days:N retention has expired."""
    now = time.time() if now is None else now
    n = 0
    for d, job in jobs.list_jobs(cfg):
        exp = job.get("audio_expires_epoch")
        if job["status"] == jobs.DONE and exp and exp <= now and not job.get("audio_deleted"):
            delete_audio(d, job)
            jobs.save(d, job)
            log.info("retention_deleted", job=job["id"])
            n += 1
    return n


class Pipeline:
    def __init__(self, cfg: Config, log: Logger, transcriber: Transcriber, formatter: Formatter):
        self.cfg, self.log = cfg, log
        self.transcriber, self.formatter = transcriber, formatter

    # ------------------------------------------------------------ entry point
    def process(self, job_dir: Path, open_after: bool = True) -> Dict[str, Any]:
        """Run (or resume) one job. Never raises: the outcome is in job['status']."""
        job = jobs.load(job_dir)
        if job is None:
            raise PermanentError("no job.json in %s" % job_dir)
        if job["status"] == jobs.DONE:
            return job
        self.log.info("job_start", job=job["id"], attempt=job.get("attempts", 0) + 1)
        try:
            self._run(Path(job_dir), job, open_after)
        except PermanentError as e:
            self._fail(Path(job_dir), job, str(e), permanent=True)
        except TransientError as e:
            self._fail(Path(job_dir), job, str(e), permanent=False)
        except Exception as e:  # bug or odd input: retry with backoff, capped by MAX_ATTEMPTS
            self.log.error("job_unexpected", job=job["id"], tb=traceback.format_exc()[-800:])
            self._fail(Path(job_dir), job, "unexpected: %s" % e, permanent=False)
        return job

    def _fail(self, job_dir: Path, job: Dict[str, Any], msg: str, permanent: bool) -> None:
        jobs.record_failure(self.cfg, job, msg, permanent)
        jobs.save(job_dir, job)
        self.log.error("job_failed", job=job["id"], status=job["status"],
                       attempts=job["attempts"], permanent=permanent, error=msg)
        if job["status"] in (jobs.BLOCKED, jobs.EXHAUSTED):
            notify(self.cfg, self.log,
                   "Job %s %s: %s. Audio kept. Fix, then: voicedoc retry --all" % (
                       job["id"], job["status"], msg[:90]), "error")

    # ------------------------------------------------------------ stages
    def _run(self, d: Path, job: Dict[str, Any], open_after: bool) -> None:
        cfg = self.cfg
        files = job.get("files") or {}
        sources = [d / files[k] for k in ("mic", "sys", "input") if files.get(k)]
        sources = [p for p in sources if p.exists() and p.stat().st_size > 0]

        mixed = d / "mixed.mp3"
        if not mixed.exists():
            if not sources:
                raise PermanentError("no audio files in %s" % d)
            self._mix(sources, mixed, job)
        if not job.get("audio_seconds"):
            job["audio_seconds"] = round(audio.probe_duration(mixed), 2)
            jobs.save(d, job)
        if job["audio_seconds"] < 0.5:
            return self._finish_empty(d, job, "audio shorter than 0.5 s")

        parts = audio.split_parts(mixed, d / "parts", cfg.chunk_sec)
        results = self._transcribe_parts(d, job, parts)
        if not any(s["text"].strip() for r in results for s in r["segments"]):
            return self._finish_empty(d, job, "no speech detected")

        meta = {"created": job["created_at"], "duration": fmt_hms(job["audio_seconds"]),
                "recording": job.get("recording_mode", "")}
        formatted = self._format(d, job, results, meta)
        self._write_outputs(d, job, results, meta, formatted, open_after)

    def _mix(self, sources: List[Path], mixed: Path, job: Dict[str, Any]) -> None:
        try:
            audio.mix_to_mp3(sources, mixed)
            return
        except PermanentError as e:
            if len(sources) == 1:
                raise
            self.log.warn("mix_failed_trying_single", job=job["id"], error=str(e)[:200])
        # a corrupt system-audio file (e.g. crash before finalise) must not lose the mic audio
        last: Optional[PermanentError] = None
        for src in sources:
            try:
                audio.mix_to_mp3([src], mixed)
                self.log.warn("mixed_single_source", job=job["id"], source=src.name)
                return
            except PermanentError as e:
                last = e
        raise last or PermanentError("mix failed")

    def _log_usage(self, job_id: str, stage: str, model: str, usage: Usage, audio_sec: float,
                   job: Optional[Dict[str, Any]] = None) -> None:
        usd = estimate_cost(self.cfg, stage, usage, audio_sec)
        if job is not None:  # running per-job totals, saved in job.json
            c = job.setdefault("cost", {"usd": 0.0, "stt_audio_sec": 0.0, "tokens_in": 0, "tokens_out": 0})
            c["usd"] += usd
            if stage == "transcribe":
                c["stt_audio_sec"] += audio_sec
            c["tokens_in"] += usage.tokens_in or 0
            c["tokens_out"] += usage.tokens_out or 0
        self.log.usage(job_id, stage, model, audio_sec, usage.tokens_in, usage.tokens_out,
                       usage.latency_ms, usd, usd * self.cfg.usd_inr)

    def _transcribe_parts(self, d: Path, job: Dict[str, Any],
                          parts: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        tdir = d / "transcripts"
        out: List[Dict[str, Any]] = []
        for p in parts:
            cache = tdir / (Path(p["file"]).stem + ".json")
            data = read_json(cache, None)
            if data is None:  # cache miss: this is the only place STT is paid for
                res = self.transcriber.transcribe(d / "parts" / p["file"])
                self._log_usage(job["id"], "transcribe", self.transcriber.model, res.usage,
                                p["duration"], job)
                jobs.save(d, job)
                data = {"segments": [s.to_dict() for s in res.segments],
                        "diarized": res.diarized, "language": res.language}
                atomic_write_json(cache, data)
                if self.cfg.stt_diarize and not res.diarized:
                    self.log.warn("diarization_missing", job=job["id"], part=p["file"],
                                  model=self.transcriber.model)
            else:
                self.log.info("part_cached", job=job["id"], part=p["file"])
            out.append({"offset": p["offset"], "duration": p["duration"], **data})
        return out

    def _format(self, d: Path, job: Dict[str, Any], results: List[Dict[str, Any]],
                meta: Dict[str, str]) -> str:
        cache = d / "formatted.json"
        data = read_json(cache, None)
        if data is not None:
            self.log.info("format_cached", job=job["id"])
            return data["text"]
        res = self.formatter.format(prompt_for(job["doc_mode"]), render_for_llm(results, meta))
        self._log_usage(job["id"], "format", self.formatter.model, res.usage, 0.0, job)
        jobs.save(d, job)
        text = strip_code_fences(res.text)
        if not text.strip():
            raise TransientError("formatter returned empty text")
        if res.finish_reason == "length":
            # output hit the token cap: keep the model's text, append the raw transcript
            self.log.warn("format_truncated", job=job["id"])
            text += "\n\n## Transcript (raw - formatter output was truncated)\n\n" + \
                render_raw_txt(results, meta)
        atomic_write_json(cache, {"text": text, "finish_reason": res.finish_reason})
        return text

    def _write_outputs(self, d: Path, job: Dict[str, Any], results: List[Dict[str, Any]],
                       meta: Dict[str, str], text: str, open_after: bool) -> None:
        cfg = self.cfg
        created = datetime.fromtimestamp(job["created_epoch"])
        folder = cfg.transcripts_dir / created.strftime("%Y") / created.strftime("%m")
        title = extract_title(text) or ("Meeting" if job["doc_mode"] == "meeting" else "Dictation")
        stem = "%s_%s" % (created.strftime("%Y-%m-%d_%H%M%S"), slugify(title))
        speakers = max((len({s["speaker"] for s in r["segments"]}) for r in results), default=0)

        cost = job.get("cost") or {"usd": 0.0, "tokens_in": 0, "tokens_out": 0}
        outputs: List[Path] = []
        if "md" in cfg.output_formats:
            fm = front_matter({
                "title": title, "date": job["created_at"], "type": job["doc_mode"],
                "duration": meta["duration"], "recording": meta["recording"],
                "teams_signal": job.get("signals", ""), "speakers_max_per_part": speakers,
                "parts": len(results), "stt_model": self.transcriber.model,
                "formatter_model": self.formatter.model, "job": job["id"],
                "cost_usd": round(cost["usd"], 5), "cost_inr": round(cost["usd"] * cfg.usd_inr, 2),
                "formatter_tokens_in": cost["tokens_in"], "formatter_tokens_out": cost["tokens_out"],
            })
            path = folder / (stem + ".md")
            atomic_write_text(path, fm + "\n\n" + text.strip() + "\n")
            outputs.append(path)
        if "txt" in cfg.output_formats:
            path = folder / (stem + ".txt")
            atomic_write_text(path, render_raw_txt(results, meta))
            outputs.append(path)

        job["outputs"] = [str(p) for p in outputs]
        job["title"] = title
        jobs.record_success(job)
        apply_retention(cfg, d, job)
        jobs.save(d, job)
        self.log.info("job_done", job=job["id"], title=title, outputs=len(outputs))
        notify(cfg, self.log, "Transcript ready: %s | cost %s" % (title, cost_text(cfg, cost["usd"])), "done")
        if open_after and cfg.open_editor and outputs:
            open_in_editor(cfg, self.log, outputs[0])

    def _finish_empty(self, d: Path, job: Dict[str, Any], why: str) -> None:
        """Nothing to transcribe/format: succeed without paying for a formatter call."""
        job["outputs"], job["title"], job["empty"] = [], "", why
        jobs.record_success(job)  # audio deliberately KEPT: lets you check why it was silent
        jobs.save(d, job)
        self.log.info("job_empty", job=job["id"], why=why)
        notify(self.cfg, self.log, "No speech detected (%s)" % why, "error")
