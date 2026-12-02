"""OpenRouter transcriber + OpenAI-compatible chat formatter."""
from __future__ import annotations

import base64
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from ..config import Config
from ..errors import PermanentError
from . import http as httpmod
from .base import FormatResult, Formatter, Segment, Transcriber, TranscriptResult, Usage

PostFn = Callable[..., Dict[str, Any]]


# ---------------------------------------------------------------- parsing

def _speaker_raw(obj: Dict[str, Any]) -> Optional[str]:
    for k in ("speaker", "speaker_label", "speaker_id"):
        v = obj.get(k)
        if v is not None and v != "":
            return str(v)
    return None


def parse_verbose_json(resp: Dict[str, Any], gap_merge: float = 1.5,
                       max_chars: int = 700) -> TranscriptResult:
    """Normalise a verbose_json reply into Segments labelled "Speaker N".

    Handles the shapes seen from diarizing providers:
      1. segments[] each carrying a speaker           -> use as is
      2. words[] carrying speaker, segments without   -> rebuild turns from words
      3. no speaker info at all                       -> one speaker, diarized=False
    Raw ids ("A", "speaker_0", 1...) are renamed by order of first appearance.
    """
    segs_in: List[Dict[str, Any]] = resp.get("segments") or []
    words_in: List[Dict[str, Any]] = resp.get("words") or []
    for s in segs_in:  # some providers nest words inside segments
        words_in = words_in or s.get("words") or []

    turns: List[Dict[str, Any]] = []
    diarized = True
    if segs_in and all(_speaker_raw(s) is not None for s in segs_in):
        turns = [{"start": float(s.get("start", 0)), "end": float(s.get("end", 0)),
                  "spk": _speaker_raw(s), "text": str(s.get("text", "")).strip()} for s in segs_in]
    elif words_in and sum(1 for w in words_in if _speaker_raw(w) is not None) >= 0.5 * len(words_in):
        cur: Optional[Dict[str, Any]] = None
        for w in words_in:
            spk = _speaker_raw(w) or (cur["spk"] if cur else "?")
            token = str(w.get("word", w.get("text", ""))).strip()
            if not token:
                continue
            st, en = float(w.get("start", 0)), float(w.get("end", 0))
            if cur and cur["spk"] == spk:
                cur["text"] += " " + token
                cur["end"] = en
            else:
                cur = {"start": st, "end": en, "spk": spk, "text": token}
                turns.append(cur)
    elif segs_in:
        diarized = False
        turns = [{"start": float(s.get("start", 0)), "end": float(s.get("end", 0)),
                  "spk": "0", "text": str(s.get("text", "")).strip()} for s in segs_in]
    elif str(resp.get("text", "")).strip():
        diarized = False
        turns = [{"start": 0.0, "end": float(resp.get("duration") or 0), "spk": "0",
                  "text": str(resp["text"]).strip()}]

    # merge same-speaker neighbours separated by a short gap (readability)
    merged: List[Dict[str, Any]] = []
    for t in turns:
        if not t["text"]:
            continue
        if merged and merged[-1]["spk"] == t["spk"] and \
                t["start"] - merged[-1]["end"] <= gap_merge and \
                len(merged[-1]["text"]) + len(t["text"]) <= max_chars:
            merged[-1]["text"] += " " + t["text"]
            merged[-1]["end"] = t["end"]
        else:
            merged.append(dict(t))

    labels: Dict[str, str] = {}
    segments: List[Segment] = []
    for t in merged:
        label = labels.setdefault(t["spk"], "Speaker %d" % (len(labels) + 1))
        segments.append(Segment(t["start"], t["end"], label, t["text"]))

    u = resp.get("usage") or {}
    usage = Usage(
        cost_usd=_num(u.get("cost")),
        tokens_in=_int(u.get("input_tokens", u.get("prompt_tokens"))),
        tokens_out=_int(u.get("output_tokens", u.get("completion_tokens"))),
        audio_sec=_num(u.get("seconds", u.get("duration", resp.get("duration")))),
    )
    return TranscriptResult(segments=segments, diarized=diarized,
                            language=str(resp.get("language") or ""), usage=usage)


def _num(v: Any) -> Optional[float]:
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def _int(v: Any) -> Optional[int]:
    try:
        return int(v) if v is not None else None
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------- transcriber

class OpenRouterTranscriber(Transcriber):
    """POST {base}/audio/transcriptions with base64 input_audio (JSON)."""

    def __init__(self, cfg: Config, post: PostFn = httpmod.post_json):
        self.cfg = cfg
        self.model = cfg.stt_model
        self._post = post

    def build_payload(self, audio_b64: str, fmt: str = "mp3") -> Dict[str, Any]:
        c = self.cfg
        payload: Dict[str, Any] = {
            "model": c.stt_model,
            "input_audio": {"data": audio_b64, "format": fmt},
            "response_format": "verbose_json",
            "timestamp_granularities": ["word", "segment"],
        }
        if c.stt_diarize:
            payload["diarize"] = True
        if c.stt_language:
            payload["language"] = c.stt_language
        provider: Dict[str, Any] = {}
        if c.zdr:
            provider["zdr"] = True
        if c.data_collection:
            provider["data_collection"] = c.data_collection
        if c.stt_provider_options:
            provider["options"] = c.stt_provider_options
        if provider:
            payload["provider"] = provider
        return payload

    def transcribe(self, audio_path: Path) -> TranscriptResult:
        if not self.cfg.api_key:
            raise PermanentError("OPENROUTER_API_KEY is not set")
        b64 = base64.b64encode(audio_path.read_bytes()).decode("ascii")
        t0 = time.time()
        resp = self._post(
            self.cfg.base_url + "/audio/transcriptions",
            {"Authorization": "Bearer " + self.cfg.api_key},
            self.build_payload(b64, audio_path.suffix.lstrip(".") or "mp3"),
            timeout=self.cfg.http_timeout, retries=self.cfg.http_retries,
            ca_bundle=self.cfg.ca_bundle)
        result = parse_verbose_json(resp)
        result.usage.latency_ms = int((time.time() - t0) * 1000)
        return result


# ---------------------------------------------------------------- formatter

class OpenAICompatFormatter(Formatter):
    """POST {base}/chat/completions. Works with OpenRouter, Ollama, LM Studio, vLLM..."""

    def __init__(self, cfg: Config, post: PostFn = httpmod.post_json):
        self.cfg = cfg
        self.model = cfg.fmt_model
        self._post = post

    def _is_openrouter(self) -> bool:
        return "openrouter.ai" in self.cfg.fmt_base_url

    def build_payload(self, system_prompt: str, user_content: str) -> Dict[str, Any]:
        c = self.cfg
        payload: Dict[str, Any] = {
            "model": c.fmt_model,
            "messages": [{"role": "system", "content": system_prompt},
                         {"role": "user", "content": user_content}],
            "max_tokens": c.fmt_max_tokens,
            "temperature": 0.2,
        }
        use_prefs = c.fmt_provider_prefs == "always" or \
            (c.fmt_provider_prefs == "auto" and self._is_openrouter())
        if use_prefs:
            provider: Dict[str, Any] = {}
            if c.zdr:
                provider["zdr"] = True
            if c.data_collection:
                provider["data_collection"] = c.data_collection
            provider.update(c.fmt_provider_extra)
            if provider:
                payload["provider"] = provider
        if c.fmt_reasoning_effort:
            # keep hidden "thinking" short: it is billed as output and eats max_tokens
            payload["reasoning"] = {"effort": c.fmt_reasoning_effort}
        if self._is_openrouter():
            payload["usage"] = {"include": True}  # ask for usage.cost
        return payload

    def format(self, system_prompt: str, user_content: str) -> FormatResult:
        c = self.cfg
        if not c.fmt_api_key and self._is_openrouter():
            raise PermanentError("OPENROUTER_API_KEY is not set")
        headers = {"Authorization": "Bearer " + c.fmt_api_key} if c.fmt_api_key else {}
        t0 = time.time()
        resp = self._post(c.fmt_base_url + "/chat/completions", headers,
                          self.build_payload(system_prompt, user_content),
                          timeout=c.http_timeout, retries=c.http_retries,
                          ca_bundle=c.ca_bundle)
        try:
            choice = resp["choices"][0]
            text = choice["message"]["content"] or ""
        except (KeyError, IndexError, TypeError):
            raise PermanentError("formatter reply has no choices: %s" % str(resp)[:200])
        u = resp.get("usage") or {}
        return FormatResult(
            text=text, finish_reason=str(choice.get("finish_reason") or ""),
            usage=Usage(cost_usd=_num(u.get("cost")), tokens_in=_int(u.get("prompt_tokens")),
                        tokens_out=_int(u.get("completion_tokens")),
                        latency_ms=int((time.time() - t0) * 1000)))
