"""Shared test helpers: temp config, real ffmpeg audio, fake providers."""
from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Dict, List, Optional

from voicedoc.config import Config
from voicedoc.logs import Logger
from voicedoc.providers.base import (FormatResult, Formatter, Segment, Transcriber,
                                     TranscriptResult, Usage)

HERE = Path(__file__).resolve().parent


def make_cfg(tmp: Path, **overrides: str) -> Config:
    values = {
        "OPENROUTER_API_KEY": "sk-test", "DATA_DIR": str(tmp / "data"),
        "TRANSCRIPTS_DIR": str(tmp / "transcripts"), "NOTIFY": "false",
        "OPEN_EDITOR": "false", "SPAWN_WORKER": "false", "DEBOUNCE_SEC": "0.5",
        "STOP_WAIT_SEC": "8",
    }
    values.update(overrides)
    return Config.from_values(values, root=tmp)


def gen_audio(path: Path, seconds: float, freq: int = 440) -> Path:
    """Real audio via ffmpeg (sine). Format follows the file extension."""
    codec = ["-c:a", "aac"] if path.suffix == ".m4a" else []
    r = subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                        "sine=frequency=%d:sample_rate=16000:duration=%s" % (freq, seconds),
                        "-ac", "1"] + codec + [str(path)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return path


class TmpTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name)
        self.addCleanup(self._td.cleanup)


class FakeTranscriber(Transcriber):
    """Records calls; `fail[name]` is a list of exceptions raised one per call."""
    model = "fake-stt"

    def __init__(self, fail: Optional[Dict[str, list]] = None, empty: bool = False):
        self.calls: List[str] = []
        self.fail = fail or {}
        self.empty = empty

    def transcribe(self, audio_path: Path) -> TranscriptResult:
        self.calls.append(audio_path.name)
        queue = self.fail.get(audio_path.name)
        if queue:
            raise queue.pop(0)
        if self.empty:
            return TranscriptResult([], True, usage=Usage(latency_ms=5))
        n = audio_path.stem
        segs = [Segment(0.5, 3.0, "Speaker 1", "Hello from %s." % n),
                Segment(4.0, 6.0, "Speaker 2", "Reply from %s." % n)]
        return TranscriptResult(segs, True, "en", Usage(latency_ms=12))


class FakeFormatter(Formatter):
    model = "fake-fmt"

    def __init__(self, fail: Optional[list] = None, finish_reason: str = "stop"):
        self.calls: List[tuple] = []
        self.fail = fail or []
        self.finish_reason = finish_reason

    def format(self, system_prompt: str, user_content: str) -> FormatResult:
        self.calls.append((system_prompt, user_content))
        if self.fail:
            raise self.fail.pop(0)
        return FormatResult("# Weekly Sync\n\n## Summary\nWe talked.\n", self.finish_reason,
                            Usage(tokens_in=100, tokens_out=50, cost_usd=0.001, latency_ms=20))
