"""Plain-text logs.

app.log   : one line per event/error:  <time> <LEVEL> <event> k=v k=v
usage.log : TSV, one line per paid API call (columns in USAGE_COLUMNS).
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Optional

from .util import now_iso

USAGE_COLUMNS = ["time", "job", "stage", "model", "audio_sec", "tokens_in",
                 "tokens_out", "latency_ms", "cost_usd", "cost_inr"]
MAX_LOG_BYTES = 5 * 1024 * 1024


def _clean(v: Any) -> str:
    return str(v).replace("\t", " ").replace("\r", " ").replace("\n", " ")


class Logger:
    def __init__(self, logs_dir: Path):
        self.dir = Path(logs_dir)
        self.app_path = self.dir / "app.log"
        self.usage_path = self.dir / "usage.log"

    def _rotate(self, path: Path) -> None:
        try:
            if path.exists() and path.stat().st_size > MAX_LOG_BYTES:
                os.replace(str(path), str(path) + ".1")
        except OSError:
            pass

    def event(self, level: str, event: str, **kv: Any) -> None:
        """Never raises: logging must not break recording."""
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            self._rotate(self.app_path)
            extra = " ".join("%s=%s" % (k, _clean(v)) for k, v in kv.items())
            with open(str(self.app_path), "a", encoding="utf-8") as f:
                f.write("%s %s %s %s\n" % (now_iso(), level.upper(), event, extra))
        except OSError:
            pass

    def info(self, event: str, **kv: Any) -> None:
        self.event("INFO", event, **kv)

    def warn(self, event: str, **kv: Any) -> None:
        self.event("WARN", event, **kv)

    def error(self, event: str, **kv: Any) -> None:
        self.event("ERROR", event, **kv)

    def usage(self, job: str, stage: str, model: str, audio_sec: float,
              tokens_in: Optional[int], tokens_out: Optional[int],
              latency_ms: int, cost_usd: float, cost_inr: float) -> None:
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            self._rotate(self.usage_path)
            new = not self.usage_path.exists()
            row = [now_iso(), job, stage, model, "%.2f" % audio_sec,
                   "" if tokens_in is None else tokens_in,
                   "" if tokens_out is None else tokens_out,
                   latency_ms, "%.6f" % cost_usd, "%.4f" % cost_inr]
            with open(str(self.usage_path), "a", encoding="utf-8") as f:
                if new:
                    f.write("#" + "\t".join(USAGE_COLUMNS) + "\n")
                f.write("\t".join(_clean(x) for x in row) + "\n")
        except OSError:
            pass
