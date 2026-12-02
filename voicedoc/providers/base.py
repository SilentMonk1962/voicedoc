"""Provider interfaces and the data they exchange.

Transcriber: audio file -> diarized segments with generic labels "Speaker N"
             (labels are LOCAL to one audio part and restart for every part).
Formatter:   transcript text -> formatted Markdown. Takes any OpenAI-compatible
             chat endpoint, so Ollama can drop in later with config only.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional


@dataclass
class Usage:
    """What one API call cost. cost_usd None -> pipeline estimates from .env prices."""
    cost_usd: Optional[float] = None
    tokens_in: Optional[int] = None
    tokens_out: Optional[int] = None
    audio_sec: Optional[float] = None
    latency_ms: int = 0


@dataclass
class Segment:
    start: float
    end: float
    speaker: str      # "Speaker 1".."Speaker N", local to the part
    text: str

    def to_dict(self) -> Dict[str, Any]:
        return {"start": self.start, "end": self.end, "speaker": self.speaker, "text": self.text}


@dataclass
class TranscriptResult:
    segments: List[Segment]
    diarized: bool                      # False -> provider returned no speaker info
    language: str = ""
    usage: Usage = field(default_factory=Usage)

    @property
    def text(self) -> str:
        return " ".join(s.text for s in self.segments).strip()

    def speaker_count(self) -> int:
        return len({s.speaker for s in self.segments})


@dataclass
class FormatResult:
    text: str
    finish_reason: str = ""             # "length" means output was cut off
    usage: Usage = field(default_factory=Usage)


class Transcriber(ABC):
    model: str = ""

    @abstractmethod
    def transcribe(self, audio_path: Path) -> TranscriptResult:
        """Raise TransientError (retry later) or PermanentError (needs the user)."""


class Formatter(ABC):
    model: str = ""

    @abstractmethod
    def format(self, system_prompt: str, user_content: str) -> FormatResult:
        """Raise TransientError or PermanentError, same contract as Transcriber."""
