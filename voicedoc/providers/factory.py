"""Build the configured providers."""
from __future__ import annotations

from typing import Tuple

from ..config import Config
from .base import Formatter, Transcriber
from .openrouter import OpenAICompatFormatter, OpenRouterTranscriber


def build_providers(cfg: Config) -> Tuple[Transcriber, Formatter]:
    return OpenRouterTranscriber(cfg), OpenAICompatFormatter(cfg)
