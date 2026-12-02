"""`voicedoc report`: spend, audio hours, latency and run-rate vs SPEND_THRESHOLD.

Window: EVALUATION_DAYS (60) starting EVALUATION_START_DATE (blank = first usage
row). The verdict answers: should we add local models (Whisper-class STT and an
Ollama formatter) instead of paying OpenRouter?
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional

from .config import Config
from .logs import USAGE_COLUMNS

MIN_DAYS_FOR_VERDICT = 14


@dataclass
class Row:
    when: datetime
    job: str
    stage: str
    model: str
    audio_sec: float
    tokens_in: int
    tokens_out: int
    latency_ms: int
    cost_usd: float
    cost_inr: float


def parse_usage_log(text: str) -> List[Row]:
    rows: List[Row] = []
    for line in text.splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        f = line.rstrip("\n").split("\t")
        if len(f) < len(USAGE_COLUMNS):
            continue
        try:
            rows.append(Row(
                when=datetime.fromisoformat(f[0]), job=f[1], stage=f[2], model=f[3],
                audio_sec=float(f[4] or 0), tokens_in=int(f[5] or 0), tokens_out=int(f[6] or 0),
                latency_ms=int(f[7] or 0), cost_usd=float(f[8] or 0), cost_inr=float(f[9] or 0)))
        except ValueError:
            continue  # skip corrupt line
    return rows


def load_rows(cfg: Config) -> List[Row]:
    try:
        return parse_usage_log((cfg.logs_dir / "usage.log").read_text(encoding="utf-8"))
    except OSError:
        return []


def compute_report(rows: List[Row], start: Optional[date], days: int, threshold_usd: float,
                   usd_inr: float, now: Optional[datetime] = None) -> Dict[str, object]:
    """Pure maths (unit-tested). Returns a dict the CLI prints."""
    now = now or datetime.now().astimezone()
    if start is None:
        start = min((r.when.date() for r in rows), default=now.date())
    win_start = datetime.combine(start, datetime.min.time(), tzinfo=now.tzinfo)
    win_end = win_start + timedelta(days=days)
    inwin = [r for r in rows if win_start <= r.when < win_end]

    elapsed_days = max(1.0, (min(now, win_end) - win_start).total_seconds() / 86400.0)
    spend = sum(r.cost_usd for r in inwin)
    stt = [r for r in inwin if r.stage == "transcribe"]
    audio_hours = sum(r.audio_sec for r in stt) / 3600.0
    run_rate = spend / elapsed_days * 30.0

    by_stage: Dict[str, Dict[str, float]] = defaultdict(lambda: {"calls": 0, "usd": 0.0, "lat": 0.0})
    for r in inwin:
        s = by_stage[r.stage]
        s["calls"] += 1
        s["usd"] += r.cost_usd
        s["lat"] += r.latency_ms
    for s in by_stage.values():
        s["avg_latency_ms"] = s["lat"] / s["calls"] if s["calls"] else 0

    window_over = now >= win_end
    if elapsed_days < MIN_DAYS_FOR_VERDICT and not window_over:
        verdict = ("TOO EARLY: %.0f of %d days. Provisional run-rate $%.2f/mo vs threshold $%.2f."
                   % (elapsed_days, days, run_rate, threshold_usd))
    elif run_rate > threshold_usd:
        verdict = ("ADD LOCAL MODELS: run-rate $%.2f/mo exceeds the $%.2f threshold (%.0f%%). "
                   "Start with the formatter (Ollama via FORMATTER_BASE_URL, config only), "
                   "then local STT if diarization quality allows."
                   % (run_rate, threshold_usd, run_rate / threshold_usd * 100 if threshold_usd else 0))
    elif threshold_usd and run_rate >= 0.7 * threshold_usd:
        verdict = ("BORDERLINE: run-rate $%.2f/mo is %.0f%% of the $%.2f threshold. Re-check in a month."
                   % (run_rate, run_rate / threshold_usd * 100, threshold_usd))
    else:
        verdict = ("STAY ON OPENROUTER: run-rate $%.2f/mo is under the $%.2f threshold; "
                   "local models would cost more effort than they save." % (run_rate, threshold_usd))
    if window_over and elapsed_days >= days:
        verdict = "[evaluation window complete] " + verdict

    return {
        "window_start": start.isoformat(), "window_end": win_end.date().isoformat(),
        "elapsed_days": elapsed_days, "calls": len(inwin),
        "jobs": len({r.job for r in inwin}), "spend_usd": spend, "spend_inr": spend * usd_inr,
        "audio_hours": audio_hours, "run_rate_usd": run_rate, "run_rate_inr": run_rate * usd_inr,
        "threshold_usd": threshold_usd, "by_stage": dict(by_stage), "verdict": verdict,
    }


def format_report(rep: Dict[str, object]) -> str:
    L = ["VoiceDoc report  window %s -> %s  (%.1f days elapsed)" % (
            rep["window_start"], rep["window_end"], rep["elapsed_days"]),
         "jobs: %d   API calls: %d   audio: %.2f h" % (rep["jobs"], rep["calls"], rep["audio_hours"]),
         "spend: $%.4f  (INR %.2f)" % (rep["spend_usd"], rep["spend_inr"]),
         "run-rate (30d): $%.2f  (INR %.0f)  vs threshold $%.2f" % (
             rep["run_rate_usd"], rep["run_rate_inr"], rep["threshold_usd"]),
         "by stage:"]
    for name, s in sorted(rep["by_stage"].items()):  # type: ignore[union-attr]
        L.append("  %-11s calls=%-4d cost=$%.4f  avg latency=%.0f ms" % (
            name, s["calls"], s["usd"], s["avg_latency_ms"]))
    L.append("verdict: " + str(rep["verdict"]))
    return "\n".join(L)


def run_report(cfg: Config, now: Optional[datetime] = None) -> str:
    rep = compute_report(load_rows(cfg), cfg.eval_start, cfg.eval_days,
                         cfg.spend_threshold, cfg.usd_inr, now)
    return format_report(rep)
