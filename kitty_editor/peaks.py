"""A last hold on the peaks of a clip's Save, on Clips Kitty's side.

The editor's Save can let a very short peak go a little over full volume:
right at a cut its join can overshoot, and a voice-over on top of the clip's
own sound reaches full volume. When the editor's Save comes back in as the
clip's video (kitty_editor/intake.py), its sound is measured once (FFmpeg's
ebur128 true peak); only when a peak is over LIMIT_DBTP does one pass run:
the sound through a true-peak limiter (held at four times the rate, so the
peaks between samples are held too) and encoded again as it was, the
picture copied untouched, same length, same sync, same tags. The result is
measured again AFTER encoding (lossy sound adds its own peaks between
samples), and a lower ceiling is tried when it is still over.

This lives in Clips Kitty, not in the editor, so it survives every update of
the editor (Concat) underneath.

Never raises: whatever goes wrong, the editor's own file is kept as it was
and a plain line is printed. Standard library only when imported.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
from pathlib import Path

LIMIT_DBTP = -1.0                 # the saved file's true peak, at most
CEILINGS_DBTP = (-1.5, -2.0, -2.5)  # the limiter's ceiling, lower each try
_TIMEOUT = 600
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
# The container FFmpeg writes for each export suffix (the work file's own
# name ends in .tmp, so nothing that looks for exports ever takes it).
_FORMATS = {".mp4": "mp4", ".mov": "mov", ".mkv": "matroska", ".webm": "webm"}
# The sound encoder for each codec the editor's Save can carry, with a
# bitrate when it is lossy.
_ENCODERS = {"aac": ("aac", True), "opus": ("libopus", True), "mp3": ("libmp3lame", True),
             "vorbis": ("libvorbis", True), "flac": ("flac", False), "alac": ("alac", False),
             "pcm_s16le": ("pcm_s16le", False), "pcm_s24le": ("pcm_s24le", False),
             "pcm_f32le": ("pcm_f32le", False)}


def _ffmpeg() -> str:
    from core.binaries import ffmpeg

    return ffmpeg()


def _ffprobe() -> str:
    from core.binaries import ffprobe

    return ffprobe()


def measure(path) -> tuple[float | None, float | None]:
    """(integrated loudness in LUFS, true peak in dBTP) of a file's sound,
    from FFmpeg's ebur128; (None, None) when it has no sound or can't be
    read."""
    try:
        done = subprocess.run(
            [_ffmpeg(), "-hide_banner", "-nostats", "-i", str(path), "-map", "0:a:0", "-vn", "-sn", "-dn",
             "-af", "ebur128=peak=true", "-f", "null", "-"],
            capture_output=True, text=True, timeout=_TIMEOUT, creationflags=_NO_WINDOW)
        err = done.stderr or ""
        loud = re.findall(r"I:\s+(-?[\d.]+|-inf) LUFS", err)
        peak = re.findall(r"Peak:\s+(-?[\d.]+|-inf) dBFS", err)
        if done.returncode != 0 or not loud or not peak:
            return None, None
        return float(loud[-1]), float(peak[-1])
    except (OSError, ValueError, subprocess.SubprocessError):
        return None, None


def _streams(path) -> dict | None:
    """The file's streams and length from ffprobe, or None."""
    try:
        done = subprocess.run(
            [_ffprobe(), "-v", "error", "-show_entries",
             "stream=index,codec_type,codec_name,sample_rate,channels,bit_rate,start_time:format=duration",
             "-of", "json", str(path)],
            capture_output=True, text=True, timeout=60, creationflags=_NO_WINDOW)
        if done.returncode != 0:
            return None
        data = json.loads(done.stdout or "{}")
        return data if isinstance(data, dict) else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def _kind(data: dict, kind: str) -> list[dict]:
    return [s for s in data.get("streams") or () if isinstance(s, dict) and s.get("codec_type") == kind]


def _num(value, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _same_shape(before: dict, after: dict) -> bool:
    """The limited file has the same picture, sound and length as before,
    the sound starting where it did (the sync kept)."""
    if len(_kind(after, "video")) != len(_kind(before, "video")) or not _kind(after, "audio"):
        return False
    long_before = _num((before.get("format") or {}).get("duration"))
    long_after = _num((after.get("format") or {}).get("duration"))
    if abs(long_before - long_after) > 0.05:
        return False
    starts = [_num(s.get("start_time")) for s in (_kind(before, "audio")[0], _kind(after, "audio")[0])]
    return abs(starts[0] - starts[1]) <= 0.005


def _command(path: Path, part: Path, sound: dict, ceiling: float, length: float) -> list[str] | None:
    codec = str(sound.get("codec_name") or "")
    encoder = _ENCODERS.get(codec)
    form = _FORMATS.get(path.suffix.lower())
    if encoder is None or form is None:
        return None
    rate = int(_num(sound.get("sample_rate"))) or 48000
    channels = int(_num(sound.get("channels"))) or 2
    name, lossy = encoder
    bitrate = []
    if lossy:
        # At least what the editor gave it, and never under 192 kb/s.
        bitrate = ["-b:a", f"{max(192, int(_num(sound.get('bit_rate')) / 1000 + 0.5))}k"]
    limit = round(10 ** (ceiling / 20), 4)
    return [_ffmpeg(), "-hide_banner", "-v", "error", "-y", "-i", str(path),
            "-map", "0:v?", "-map", "0:a", "-map", "0:s?", "-dn", "-map_metadata", "0", "-map_chapters", "0",
            "-c", "copy",
            # latency=1 takes the limiter's look-ahead back out, so the sound
            # stays on the picture to the sample.
            "-af", f"aresample={4 * rate},alimiter=limit={limit}:attack=1:release=50:level=disabled:latency=1,"
                   f"aresample={rate}",
            "-c:a", name, *bitrate, "-ar", str(rate), "-ac", str(channels),
            # No longer than before: the new sound's last frame can't run past the end.
            *(["-t", f"{length:.6f}"] if length > 0 else []),
            *(["-movflags", "+faststart"] if form in ("mp4", "mov") else []),
            "-f", form, str(part)]


def hold(path) -> dict:
    """Hold the true peak of a saved clip's sound at or under LIMIT_DBTP, in
    place. Answers {"result": "fine" | "limited" | "skipped" | "failed",
    "peak_before", "peak_after", "loudness_before", "loudness_after",
    "seconds"}; the file is changed only on "limited". Never raises."""
    path = Path(path)
    began = time.monotonic()
    answer: dict = {"result": "skipped", "peak_before": None, "peak_after": None,
                    "loudness_before": None, "loudness_after": None, "seconds": 0.0}

    def done(result: str, line: str | None = None) -> dict:
        answer["result"] = result
        answer["seconds"] = round(time.monotonic() - began, 2)
        if line:
            print(f"  Editor Save: {line}")
        return answer

    part = path.with_name(f".{path.stem}.peaks.tmp")
    try:
        loud, peak = measure(path)
        answer["loudness_before"], answer["peak_before"] = loud, peak
        if peak is None:
            return done("skipped")          # no sound, or none FFmpeg can read
        if peak <= LIMIT_DBTP:
            return done("fine")
        before = _streams(path)
        sound = _kind(before, "audio") if before else []
        if not sound:
            return done("skipped")
        for ceiling in CEILINGS_DBTP:
            command = _command(path, part, sound[0], ceiling, _num((before.get("format") or {}).get("duration")))
            if command is None:
                return done("skipped", f"peaks at {peak:+.1f} dBTP kept as the editor saved them "
                                       f"(its sound format can't be limited here).")
            run = subprocess.run(command, capture_output=True, text=True, timeout=_TIMEOUT,
                                 creationflags=_NO_WINDOW)
            if run.returncode != 0 or not part.is_file():
                raise RuntimeError((run.stderr or "").strip()[-300:] or "FFmpeg failed")
            after = _streams(part)
            if after is None or not _same_shape(before, after):
                raise RuntimeError("the limited file's length or streams differ")
            loud_after, peak_after = measure(part)
            if peak_after is None:
                raise RuntimeError("the limited file's sound can't be measured")
            answer["loudness_after"], answer["peak_after"] = loud_after, peak_after
            if peak_after <= LIMIT_DBTP or ceiling == CEILINGS_DBTP[-1]:
                os.replace(part, path)
                return done("limited", f"peaks held from {peak:+.1f} to {peak_after:+.1f} dBTP "
                                       f"in {time.monotonic() - began:.1f} s.")
        return done("skipped")
    except Exception as e:   # the person's Save lands whatever happens here
        return done("failed", f"the peak limiter could not run ({str(e)[:200]}); "
                              f"the editor's file is kept as it saved it.")
    finally:
        try:
            part.unlink(missing_ok=True)
        except OSError:
            pass
