"""ffmpeg helpers: probe, mix to mono 16 kHz MP3, split into parts."""
from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any, Dict, List

from .errors import PermanentError
from .util import atomic_write_json, read_json, run

FFMPEG_BASE = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y"]


def probe_duration(path: Path) -> float:
    r = run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=nw=1:nk=1", str(path)], timeout=30)
    if r.returncode != 0:
        return 0.0
    try:
        return float(r.stdout.strip())
    except ValueError:
        return 0.0


def mix_to_mp3(inputs: List[Path], out: Path) -> None:
    """Mix 1..N inputs to one mono 16 kHz 32 kbps MP3 (atomic: temp then rename)."""
    cmd = list(FFMPEG_BASE)
    for i in inputs:
        cmd += ["-i", str(i)]
    if len(inputs) > 1:
        # sum the streams without halving the level, then limit to avoid clipping
        cmd += ["-filter_complex",
                "amix=inputs=%d:duration=longest:normalize=0,alimiter=limit=0.95" % len(inputs)]
    tmp = out.with_name("mixing.tmp.mp3")
    cmd += ["-ac", "1", "-ar", "16000", "-codec:a", "libmp3lame", "-b:a", "32k", str(tmp)]
    r = run(cmd, timeout=3600)
    if r.returncode == 127:
        raise PermanentError("ffmpeg not found (brew install ffmpeg)")
    if r.returncode != 0 or not tmp.exists() or tmp.stat().st_size == 0:
        tmp.unlink() if tmp.exists() else None
        raise PermanentError("ffmpeg mix failed: " + (r.stderr.strip()[-300:] or "no output"))
    tmp.replace(out)


def split_parts(mixed: Path, parts_dir: Path, chunk_sec: float) -> List[Dict[str, Any]]:
    """Split into ~chunk_sec parts; returns [{file, offset, duration}] and caches parts.json.

    Offsets come from the real duration of each part (cut points land on MP3 frame
    boundaries, so they are close to, not exactly, chunk_sec).
    """
    manifest = parts_dir / "parts.json"
    cached = read_json(manifest, None)
    if cached:
        return cached
    if parts_dir.exists():
        shutil.rmtree(str(parts_dir))
    parts_dir.mkdir(parents=True)
    total = probe_duration(mixed)
    if total <= chunk_sec * 1.15:  # not worth splitting; avoids a tiny trailing part
        dst = parts_dir / "part_000.mp3"
        shutil.copy2(str(mixed), str(dst))
        parts = [{"file": dst.name, "offset": 0.0, "duration": total}]
    else:
        r = run(FFMPEG_BASE + ["-i", str(mixed), "-f", "segment", "-segment_time",
                               "%.3f" % chunk_sec, "-c", "copy", "-reset_timestamps", "1",
                               str(parts_dir / "part_%03d.mp3")], timeout=3600)
        if r.returncode != 0:
            raise PermanentError("ffmpeg split failed: " + r.stderr.strip()[-300:])
        parts, offset = [], 0.0
        for f in sorted(parts_dir.glob("part_*.mp3")):
            dur = probe_duration(f)
            if dur < 0.3:  # sliver at the end; nothing to transcribe
                f.unlink()
                continue
            parts.append({"file": f.name, "offset": round(offset, 3), "duration": round(dur, 3)})
            offset += dur
    atomic_write_json(manifest, parts)
    return parts
