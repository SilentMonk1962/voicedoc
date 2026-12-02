"""Configuration.

Single source: a git-ignored `.env` file in the project root (see .env.example).
Process environment variables override the file, which is handy for tests.
Relative paths resolve against the project root; `~` is expanded.
"""
from __future__ import annotations

import json
import os
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent

# key -> default. Everything configurable lives here so doctor/tests see one list.
DEFAULTS: Dict[str, str] = {
    # --- OpenRouter / transcription ---
    "OPENROUTER_API_KEY": "",
    "OPENROUTER_BASE_URL": "https://openrouter.ai/api/v1",
    "STT_MODEL": "assemblyai/universal-3-5-pro",  # must support diarize; verify: doctor --probe
    "STT_PROVIDER_OPTIONS": "{}",        # JSON, sent as provider.options (e.g. {"assemblyai": {...}})
    "STT_LANGUAGE": "",                  # optional ISO code, blank = auto
    "STT_DIARIZE": "true",
    # --- formatter (any OpenAI-compatible chat endpoint) ---
    "FORMATTER_BASE_URL": "",            # blank = OPENROUTER_BASE_URL. Ollama: http://localhost:11434/v1
    "FORMATTER_API_KEY": "",             # blank = OPENROUTER_API_KEY (Ollama: any/blank)
    "FORMATTER_MODEL": "anthropic/claude-haiku-4.5",
    "FORMATTER_MAX_TOKENS": "16000",
    "FORMATTER_PROVIDER_PREFS": "auto",  # auto (only for openrouter.ai) | always | never
    "FORMATTER_PROVIDER_EXTRA": "{}",
    "FORMATTER_REASONING_EFFORT": "",    # blank = not sent; low/medium/high for reasoning models    # JSON merged into the provider object
    # --- privacy routing (OpenRouter provider preferences) ---
    "ZDR": "true",
    "DATA_COLLECTION": "deny",
    # --- paths ---
    "TRANSCRIPTS_DIR": "~/VoiceDoc/transcripts",
    "DATA_DIR": "data",                  # recordings/, logs/, state.json
    # --- recording / detection ---
    "DETECT_MODE": "auto",               # auto | window | media | process | off
    "TEAMS_PROCESS_NAMES": "MSTeams,Microsoft Teams",
    "TEAMS_MEETING_TITLE_REGEX": r"(?i)\b(meeting|call|meet now|sharing control bar|compact view)\b",
    "TEAMS_MAIN_WINDOW_REGEX": r"(?i)^(chat|calendar|activity|teams|calls|files|apps|communities|copilot|onedrive|viva\b|search|settings|notifications)\b",
    "TEAMS_UDP_PORTS": "3478,3479,3480,3481",
    "MIC_DEVICE": "0",                   # avfoundation audio index or name; see `voicedoc devices`
    "MIC_INPUT_OVERRIDE": "",            # test hook: replaces "-f avfoundation -i :0"
    "INDICATOR": "true",                 # red "● REC mm:ss" in the menu bar while recording
    "INDICATOR_CMD": "",                 # blank = bin/vdindicator (built by doctor --build)
    "SYSCAP_CMD": "",                    # blank = bin/syscap, else `swift swift/syscap.swift`
    "STOP_WAIT_SEC": "10",
    "DEBOUNCE_SEC": "1.0",
    # --- processing ---
    "CHUNK_MINUTES": "10",
    "OUTPUT_FORMATS": "md,txt",
    "OPEN_EDITOR": "true",
    "AUDIO_RETENTION": "delete",         # delete | keep | days:N
    # --- reliability ---
    "MAX_ATTEMPTS": "8",
    "BACKOFF_BASE_MIN": "2",
    "BACKOFF_CAP_MIN": "360",
    "HTTP_TIMEOUT": "100",
    "HTTP_RETRIES": "2",                 # immediate in-call retries (job-level backoff comes after)
    "CA_BUNDLE": "",                     # PEM file, for corporate TLS inspection
    # --- cost / report ---
    "STT_PRICE_PER_MIN_USD": "0.0035",
    "FORMATTER_PRICE_IN_PER_M_USD": "1.0",
    "FORMATTER_PRICE_OUT_PER_M_USD": "5.0",
    "USD_INR": "88.0",
    "SPEND_THRESHOLD": "50",             # USD / month
    "EVALUATION_START_DATE": "",         # YYYY-MM-DD; blank = first usage row
    "EVALUATION_DAYS": "60",
    # --- misc ---
    "NOTIFY": "true",
    "SPAWN_WORKER": "true",              # tests turn this off
}


def parse_env_file(text: str) -> Dict[str, str]:
    """Minimal .env parser: KEY=VALUE, quotes, `export`, # comments."""
    out: Dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        key, val = line.split("=", 1)
        key, val = key.strip(), val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in "'\"":
            val = val[1:-1]
        elif " #" in val:  # inline comment (unquoted values only)
            val = val.split(" #", 1)[0].rstrip()
        out[key] = val
    return out


def parse_retention(value: str) -> Tuple[str, Optional[int]]:
    """'delete' | 'keep' | 'days:N' -> (kind, days)."""
    v = value.strip().lower()
    if v in ("delete", "keep"):
        return v, None
    if v.startswith("days:"):
        try:
            n = int(v.split(":", 1)[1])
        except ValueError:
            raise ValueError("AUDIO_RETENTION days:N needs an integer, got %r" % value)
        if n < 0:
            raise ValueError("AUDIO_RETENTION days must be >= 0")
        return "days", n
    raise ValueError("AUDIO_RETENTION must be delete | keep | days:N, got %r" % value)


def _bool(v: str) -> bool:
    return v.strip().lower() in ("1", "true", "yes", "on", "y")


def _json_obj(v: str, key: str) -> Dict[str, Any]:
    v = v.strip()
    if not v:
        return {}
    try:
        obj = json.loads(v)
    except ValueError as e:
        raise ValueError("%s is not valid JSON: %s" % (key, e))
    if not isinstance(obj, dict):
        raise ValueError("%s must be a JSON object" % key)
    return obj


class Config:
    """Typed view over the merged values. Construct with Config.load() or from_values()."""

    def __init__(self, values: Mapping[str, str], root: Path = ROOT):
        self.root = Path(root)
        v: Dict[str, str] = dict(DEFAULTS)
        v.update({k: str(x) for k, x in values.items()})
        self.values = v

        def p(key: str) -> Path:
            path = Path(os.path.expanduser(v[key]))
            return path if path.is_absolute() else self.root / path

        # OpenRouter
        self.api_key = v["OPENROUTER_API_KEY"].strip()
        self.base_url = v["OPENROUTER_BASE_URL"].strip().rstrip("/")
        self.stt_model = v["STT_MODEL"].strip()
        self.stt_provider_options = _json_obj(v["STT_PROVIDER_OPTIONS"], "STT_PROVIDER_OPTIONS")
        self.stt_language = v["STT_LANGUAGE"].strip()
        self.stt_diarize = _bool(v["STT_DIARIZE"])
        # formatter
        self.fmt_base_url = (v["FORMATTER_BASE_URL"].strip() or self.base_url).rstrip("/")
        self.fmt_api_key = v["FORMATTER_API_KEY"].strip() or self.api_key
        self.fmt_model = v["FORMATTER_MODEL"].strip()
        self.fmt_max_tokens = int(v["FORMATTER_MAX_TOKENS"])
        self.fmt_provider_prefs = v["FORMATTER_PROVIDER_PREFS"].strip().lower()
        self.fmt_reasoning_effort = v["FORMATTER_REASONING_EFFORT"].strip().lower()
        self.fmt_provider_extra = _json_obj(v["FORMATTER_PROVIDER_EXTRA"], "FORMATTER_PROVIDER_EXTRA")
        # privacy
        self.zdr = _bool(v["ZDR"])
        self.data_collection = v["DATA_COLLECTION"].strip()
        # paths
        self.transcripts_dir = p("TRANSCRIPTS_DIR")
        self.data_dir = p("DATA_DIR")
        self.recordings_dir = self.data_dir / "recordings"
        self.logs_dir = self.data_dir / "logs"
        self.state_file = self.data_dir / "state.json"
        # recording
        self.detect_mode = v["DETECT_MODE"].strip().lower()
        self.teams_names = [x.strip() for x in v["TEAMS_PROCESS_NAMES"].split(",") if x.strip()]
        self.teams_title_re = v["TEAMS_MEETING_TITLE_REGEX"]
        self.teams_main_re = v["TEAMS_MAIN_WINDOW_REGEX"]
        self.teams_ports = [int(x) for x in v["TEAMS_UDP_PORTS"].split(",") if x.strip()]
        self.mic_device = v["MIC_DEVICE"].strip()
        self.mic_input_override = v["MIC_INPUT_OVERRIDE"].strip()
        self.syscap_cmd = v["SYSCAP_CMD"].strip()
        self.indicator = _bool(v["INDICATOR"])
        self.indicator_cmd = v["INDICATOR_CMD"].strip()
        self.stop_wait_sec = float(v["STOP_WAIT_SEC"])
        self.debounce_sec = float(v["DEBOUNCE_SEC"])
        # processing
        self.chunk_sec = float(v["CHUNK_MINUTES"]) * 60.0
        self.output_formats = [x.strip().lower() for x in v["OUTPUT_FORMATS"].split(",") if x.strip()]
        self.open_editor = _bool(v["OPEN_EDITOR"])
        self.retention = parse_retention(v["AUDIO_RETENTION"])
        # reliability
        self.max_attempts = int(v["MAX_ATTEMPTS"])
        self.backoff_base_min = float(v["BACKOFF_BASE_MIN"])
        self.backoff_cap_min = float(v["BACKOFF_CAP_MIN"])
        self.http_timeout = float(v["HTTP_TIMEOUT"])
        self.http_retries = int(v["HTTP_RETRIES"])
        ca = v["CA_BUNDLE"].strip()
        self.ca_bundle = str(Path(os.path.expanduser(ca))) if ca else ""
        # cost
        self.stt_price_per_min = float(v["STT_PRICE_PER_MIN_USD"])
        self.fmt_price_in = float(v["FORMATTER_PRICE_IN_PER_M_USD"])
        self.fmt_price_out = float(v["FORMATTER_PRICE_OUT_PER_M_USD"])
        self.usd_inr = float(v["USD_INR"])
        self.spend_threshold = float(v["SPEND_THRESHOLD"])
        sd = v["EVALUATION_START_DATE"].strip()
        self.eval_start: Optional[date] = date.fromisoformat(sd) if sd else None
        self.eval_days = int(v["EVALUATION_DAYS"])
        # misc
        self.notify = _bool(v["NOTIFY"])
        self.spawn_worker = _bool(v["SPAWN_WORKER"])

    # ---- constructors ----
    @classmethod
    def from_values(cls, values: Mapping[str, str], root: Path = ROOT) -> "Config":
        return cls(values, root)

    @classmethod
    def load(cls, env_path: Optional[Path] = None,
             environ: Optional[Mapping[str, str]] = None) -> "Config":
        """Read .env (path from VOICEDOC_ENV or <root>/.env), then apply env overrides."""
        environ = os.environ if environ is None else environ
        if env_path is None:
            env_path = Path(environ.get("VOICEDOC_ENV", str(ROOT / ".env")))
        values: Dict[str, str] = {}
        try:
            values.update(parse_env_file(Path(env_path).read_text(encoding="utf-8")))
        except OSError:
            pass
        for key in list(DEFAULTS) + list(values):
            if key in environ:
                values[key] = environ[key]
        return cls(values, ROOT)

    # ---- helpers ----
    def validate(self) -> List[str]:
        """Human-readable problems (empty list = fine). Used by doctor."""
        problems: List[str] = []
        if not self.api_key and "openrouter.ai" in self.base_url:
            problems.append("OPENROUTER_API_KEY is empty")
        if self.detect_mode not in ("auto", "window", "media", "process", "off"):
            problems.append("DETECT_MODE must be auto|window|media|process|off")
        if self.chunk_sec < 5:
            problems.append("CHUNK_MINUTES is too small")
        if self.fmt_provider_prefs not in ("auto", "always", "never"):
            problems.append("FORMATTER_PROVIDER_PREFS must be auto|always|never")
        bad = [f for f in self.output_formats if f not in ("md", "txt")]
        if bad or not self.output_formats:
            problems.append("OUTPUT_FORMATS must be a list of md,txt")
        return problems

    def mic_spec(self) -> str:
        """ffmpeg avfoundation input spec: audio-only, so it starts with ':'."""
        d = self.mic_device
        return d if d.startswith(":") else ":" + d
