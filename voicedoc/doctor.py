"""`voicedoc doctor`: environment checks + hints. Exit code 1 if any FAIL.

TCC permissions (Microphone, Screen & System Audio Recording, Accessibility)
cannot be queried reliably from a script, and they attach to the *calling app*
(Shortcuts), not to Terminal. So doctor prints exact toggles to check instead of
claiming a pass. Use --mic-test and a real hotkey press to prove them.
"""
from __future__ import annotations

import platform
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from .config import Config, ROOT
from .detect import detect_teams, _window_titles
from .logs import Logger
from .providers.base import Transcriber
from .util import run

OK, WARN, FAIL, INFO = "OK  ", "WARN", "FAIL", "INFO"
Result = Tuple[str, str, str]

PROBE_LINES = [
    ("Samantha", "Good morning everyone. Let us start with the budget review for this quarter. "
                 "I think we should approve the plan before Friday."),
    ("Daniel", "Thanks. I agree with the plan, but I have a question about the timeline. "
               "Can we move the launch to the following week?"),
]


def probe_stt(cfg: Config, transcriber: Transcriber,
              make_audio: Optional[Callable[[Path], Path]] = None) -> Tuple[bool, str]:
    """One real STT call on a two-voice clip. Verifies the model really diarizes."""
    with tempfile.TemporaryDirectory() as tmp:
        tmpd = Path(tmp)
        try:
            clip = (make_audio or _make_say_clip)(tmpd)
        except RuntimeError as e:
            return False, str(e)
        res = transcriber.transcribe(clip)
    n = res.speaker_count()
    if not res.diarized:
        return False, ("model %s returned NO speaker labels. Pick a diarizing STT_MODEL or set "
                       "STT_PROVIDER_OPTIONS." % cfg.stt_model)
    if n < 2:
        return False, "diarization on, but only %d speaker found in a 2-voice clip (try another model)" % n
    return True, "model %s diarized %d speakers, %d segments" % (cfg.stt_model, n, len(res.segments))


def _make_say_clip(tmp: Path) -> Path:
    """Two macOS voices -> one mp3 (macOS only)."""
    if not shutil.which("say"):
        raise RuntimeError("`say` not available (not a Mac). Test with: voicedoc process-file <2-speaker clip>")
    pieces: List[Path] = []
    for i, (voice, text) in enumerate(PROBE_LINES):
        p = tmp / ("v%d.aiff" % i)
        if subprocess.run(["say", "-v", voice, "-o", str(p), text]).returncode != 0:
            raise RuntimeError("`say -v %s` failed (voice not installed?)" % voice)
        pieces.append(p)
    out = tmp / "probe.mp3"
    cmd = ["ffmpeg", "-nostdin", "-loglevel", "error", "-y"]
    for p in pieces:
        cmd += ["-i", str(p)]
    cmd += ["-filter_complex", "concat=n=%d:v=0:a=1" % len(pieces), "-ac", "1", "-ar", "16000",
            "-b:a", "32k", str(out)]
    if run(cmd, timeout=60).returncode != 0:
        raise RuntimeError("ffmpeg could not build the probe clip")
    return out


def run_doctor(cfg: Config, log: Logger, build: bool = False, probe: bool = False,
               mic_test: bool = False) -> int:
    res: List[Result] = []
    add = lambda s, n, d="": res.append((s, n, d))  # noqa: E731
    mac = sys.platform == "darwin"

    # --- platform
    add(OK if sys.version_info >= (3, 9) else FAIL, "python", platform.python_version())
    if mac:
        ver = platform.mac_ver()[0]
        major = int(ver.split(".")[0]) if ver else 0
        add(OK if major >= 13 else WARN, "macOS", "%s (system audio needs 13+)" % ver)
    else:
        add(WARN, "platform", "not macOS: capture/notify/Teams checks are skipped")

    # --- binaries
    for b, hint in (("ffmpeg", "brew install ffmpeg"), ("ffprobe", "ships with ffmpeg")):
        p = shutil.which(b)
        add(OK if p else FAIL, b, p or hint)
    enc = run(["ffmpeg", "-hide_banner", "-encoders"]).stdout
    if enc:
        add(OK if "libmp3lame" in enc else FAIL, "ffmpeg libmp3lame", "MP3 encoder")
    if mac:
        dev = run(["ffmpeg", "-hide_banner", "-devices"]).stdout
        add(OK if "avfoundation" in dev else FAIL, "ffmpeg avfoundation", "mic capture")
        for b in ("osascript", "afplay", "lsof", "say"):
            add(OK if shutil.which(b) else WARN, b, shutil.which(b) or "missing")

    # --- system audio tool
    binary = ROOT / "bin" / "syscap"
    if build:
        swiftc = shutil.which("swiftc")
        if not swiftc:
            add(FAIL, "build syscap", "swiftc not found: run `xcode-select --install`")
        else:
            binary.parent.mkdir(exist_ok=True)
            for src, out in (("syscap.swift", "syscap"), ("indicator.swift", "vdindicator")):
                r = run([swiftc, "-O", "-swift-version", "5", str(ROOT / "swift" / src),
                         "-o", str(ROOT / "bin" / out)], timeout=600)
                add(OK if r.returncode == 0 else FAIL, "build " + out,
                    "bin/%s built" % out if r.returncode == 0 else r.stderr.strip()[-400:])
    if binary.exists():
        add(OK, "system audio tool", str(binary))
    elif shutil.which("swift"):
        add(WARN, "system audio tool", "bin/syscap not built (slow JIT fallback). Run: voicedoc doctor --build")
    else:
        add(WARN, "system audio tool", "no swift: Teams meetings will record mic only")

    ind = ROOT / "bin" / "vdindicator"
    add(OK if ind.exists() else WARN, "menu-bar indicator",
        str(ind) if ind.exists() else "not built: run voicedoc doctor --build")

    # --- editor
    code = shutil.which("code")
    add(OK if code else WARN, "VS Code CLI (`code`)",
        code or "not on PATH: falling back to `open -a \"Visual Studio Code\"`")

    # --- config
    for problem in cfg.validate():
        add(FAIL, "config", problem)
    add(OK if cfg.api_key else FAIL, "OPENROUTER_API_KEY", "set (%d chars)" % len(cfg.api_key) if cfg.api_key else "empty")
    add(INFO, "models", "stt=%s formatter=%s" % (cfg.stt_model, cfg.fmt_model))
    add(INFO, "privacy routing", "zdr=%s data_collection=%s" % (cfg.zdr, cfg.data_collection))
    for label, path in (("DATA_DIR", cfg.data_dir), ("TRANSCRIPTS_DIR", cfg.transcripts_dir)):
        try:
            path.mkdir(parents=True, exist_ok=True)
            probe_file = path / ".write_test"
            probe_file.write_text("x")
            probe_file.unlink()
            add(OK, label, str(path))
        except OSError as e:
            add(FAIL, label, "not writable: %s" % e)

    # --- Teams detection, live (run this during a meeting to verify the signals)
    det = detect_teams(cfg)
    add(INFO, "teams detection now", det.describe())
    if mac:
        titles, err = _window_titles(cfg, run)
        add(WARN if err else INFO, "teams window titles",
            ("unavailable: %s -> enable Accessibility for Shortcuts" % err) if err else (" | ".join(titles) or "(none)"))

    # --- optional live tests
    if mic_test and mac:
        out = Path(tempfile.gettempdir()) / "voicedoc_mic_test.wav"
        from .recorder import build_mic_cmd
        cmd = build_mic_cmd(cfg, out)
        cmd[cmd.index("-y") + 1:cmd.index("-y") + 1] = ["-t", "1"]
        r = run(cmd, timeout=15)
        ok = r.returncode == 0 and out.exists() and out.stat().st_size > 1000
        add(OK if ok else FAIL, "mic test (from this terminal)",
            "1 s recorded" if ok else (r.stderr.strip()[-200:] or "failed; check MIC_DEVICE / permission"))
    if probe:
        from .providers.factory import build_providers
        tr, _ = build_providers(cfg)
        try:
            ok, msg = probe_stt(cfg, tr)
        except Exception as e:  # network/auth errors are the useful output here
            ok, msg = False, "probe call failed: %s" % e
        add(OK if ok else FAIL, "stt probe", msg)

    # --- permission hints (cannot be verified from a script)
    hints = [
        "Shortcuts > Settings > Advanced: enable 'Allow Running Scripts' (and Run Shell Script).",
        "Privacy & Security > Microphone: Shortcuts ON.",
        "Privacy & Security > Screen & System Audio Recording: Shortcuts ON (only for Teams system audio).",
        "Privacy & Security > Accessibility: Shortcuts ON (only for the window-title Teams signal).",
        "Notifications: allow 'Script Editor' (osascript notifications appear under it).",
        "If IT locks a switch, mic-only still works; set DETECT_MODE=media or off to skip window checks.",
    ]
    for h in hints:
        add(INFO, "permission", h)

    for status, name, detail in res:
        print("[%s] %-28s %s" % (status, name, detail))
    failed = sum(1 for s, _, _ in res if s == FAIL)
    print("\n%s" % ("%d check(s) FAILED" % failed if failed else "No failures."))
    return 1 if failed else 0
