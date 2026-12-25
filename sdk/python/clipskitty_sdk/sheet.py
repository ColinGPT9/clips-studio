# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ColinGPT9. The Clips Kitty SDK; see sdk/python/LICENSE.
"""A recording at a glance: pages of small pictures, each with its time above
it, for a person or an assistant that can look at pictures.

`python -m clipskitty_sdk sheet` uses this. It shows what the normal game
looks like and where the menus, loading screens and cuts are, before anybody
writes a plugin; with a region and pictures close together it shows what
changes on the screen at one moment.

Only the standard library and FFmpeg. Raises samples.SampleError with a
sentence when something can't be read or written.
"""

from __future__ import annotations

import math
import subprocess
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

from . import media, samples

PAGE_WIDE, PAGE_HIGH = 1600, 1200  # a page's size at most, in pixels
WIDE = 316                         # a picture's width: five of them side by side
MAX_PICTURES = 2000                # about six a second are read
GAP, BAR, DOT = 4, 20, 3           # pixels between pictures, height of the line with the time, size of a digit's dot
# Five rows of three dots for each digit, as bits.
_DIGITS = {"0": "75557", "1": "26227", "2": "71747", "3": "71717", "4": "55711", "5": "74717", "6": "74757",
           "7": "71111", "8": "75757", "9": "75717", ":": "02020", ".": "00002"}


def clock(t: float) -> str:
    """13:51, 1:02:03, or 13:51.5 between two whole seconds."""
    seconds, tenth = divmod(round(t * 10), 10)
    minutes, second = divmod(seconds, 60)
    hours, minute = divmod(minutes, 60)
    text = f"{hours}:{minute:02d}:{second:02d}" if hours else f"{minute}:{second:02d}"
    return f"{text}.{tenth}" if tenth else text


def label(text: str, wide: int) -> bytes:
    """`text` (a time) in yellow on black as RGB, `wide` pixels wide and BAR
    high; what doesn't fit is cut off."""
    out = bytearray(wide * BAR * 3)
    for n, sign in enumerate(text):
        for y in range(5 * DOT):
            for x in range(3 * DOT):
                across = 2 + n * 4 * DOT + x
                if across < wide and int(_DIGITS[sign][y // DOT]) & 4 >> x // DOT:
                    at = ((y + 2) * wide + across) * 3
                    out[at:at + 3] = b"\xff\xff\x00"
    return bytes(out)


def _picture(ffmpeg: str, video: Path, t: float, crop: str, wide: int, high: int) -> bytes:
    """The picture at `t` seconds as RGB, or grey where the video has none (right at its end)."""
    try:
        done = subprocess.run([ffmpeg, "-v", "error", "-nostdin", "-ss", f"{t:.3f}", "-i", str(video), "-frames:v", "1",
                               "-an", "-vf", f"{crop}scale={wide}:{high}", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                              capture_output=True, timeout=120)
    except (OSError, subprocess.SubprocessError) as e:
        raise samples.SampleError(f"FFmpeg couldn't read {video} ({e})") from e
    size = wide * high * 3
    return done.stdout if len(done.stdout) == size else b"\x60" * size


def _page(pictures: list[tuple[float, bytes]], columns: int, wide: int, high: int) -> tuple[int, int, bytes]:
    """The pictures side by side in rows, each under its time: (width, height, RGB)."""
    full = columns * (wide + GAP)
    out = bytearray()
    for n in range(0, len(pictures), columns):
        row = [label(clock(t), wide) + rgb for t, rgb in pictures[n:n + columns]]
        for y in range(BAR + high):
            line = b"".join(cell[y * wide * 3:(y + 1) * wide * 3] + bytes(GAP * 3) for cell in row)
            out += line.ljust(full * 3, b"\0")
    return full, len(out) // (full * 3), bytes(out)


def write_pages(ffmpeg: str, ffprobe: str, video: Path, out: Path, *, every: float = 15, start: float = 0,
                end: float | None = None, region=None, wide: int = WIDE) -> Iterator[tuple[Path, float, float]]:
    """Write `out`-01.jpg, `out`-02.jpg and so on: a picture every `every`
    seconds from `start` to `end` (the video's end when None), each `wide`
    pixels wide, of the whole screen or of `region` (fractions, as
    samples.parse_region gives). Yields (page, first time, last time) as each
    page is written."""
    if not (math.isfinite(every) and every > 0 and math.isfinite(start) and start >= 0):
        raise samples.SampleError("the seconds between two pictures have to be over 0, and the first second 0 or more")
    if not 40 <= wide <= PAGE_WIDE - GAP:
        raise samples.SampleError(f"a picture can be 40 to {PAGE_WIDE - GAP} pixels wide")
    job = SimpleNamespace(data={"tools": {"ffmpeg": ffmpeg}}, tools=SimpleNamespace(ffprobe=ffprobe),
                          video=SimpleNamespace(path=str(video)))  # as much of a job as media.probe reads
    try:
        info = media.probe(job)
    except media.MediaError as e:
        raise samples.SampleError(f"{e} ({video})") from e
    if not info.duration:
        raise samples.SampleError(f"FFprobe couldn't say how long {video} is")
    last = info.duration if end is None else min(end, info.duration)
    count = math.floor((last - start) / every + 1e-6) + 1
    if start + (count - 1) * every >= info.duration:
        count -= 1  # no picture is left at the very end
    if count < 1:
        raise samples.SampleError(f"there is nothing to show: the video is {clock(info.duration)} long")
    if count > MAX_PICTURES:
        raise samples.SampleError(f"that would be {count} pictures, and {MAX_PICTURES} is the most: take more seconds "
                                  "between two pictures, or a shorter part of the video")
    times = [start + n * every for n in range(count)]
    x, y, w, h = samples.region_pixels(region or (0, 0, 1, 1), info.width, info.height)
    crop = f"crop={w}:{h}:{x}:{y}:exact=1," if region else ""
    high = min(PAGE_HIGH - BAR, max(2, round(wide * h / w)))
    columns = PAGE_WIDE // (wide + GAP)
    each = columns * (PAGE_HIGH // (BAR + high))
    folder = out.parent
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise samples.SampleError(f"couldn't make the folder {folder}: {e.strerror or e}") from e
    for n in range(0, len(times), each):
        some = times[n:n + each]
        with ThreadPoolExecutor(3) as pool:
            pictures = list(pool.map(lambda t: _picture(ffmpeg, video, t, crop, wide, high), some))
        full, tall, rgb = _page(list(zip(some, pictures)), min(columns, len(some)), wide, high)
        page = folder / f"{out.name}-{n // each + 1:02d}.jpg"
        try:
            done = subprocess.run([ffmpeg, "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s",
                                   f"{full}x{tall}", "-i", "-", "-frames:v", "1", "-q:v", "3", str(page)],
                                  input=rgb, capture_output=True, timeout=120)
        except (OSError, subprocess.SubprocessError) as e:
            raise samples.SampleError(f"FFmpeg couldn't write {page} ({e})") from e
        if done.returncode or not page.is_file():
            raise samples.SampleError(f"FFmpeg couldn't write {page}: {done.stderr.decode('utf-8', 'replace').strip()}")
        yield page, some[0], some[-1]


__all__ = ["BAR", "GAP", "MAX_PICTURES", "PAGE_HIGH", "PAGE_WIDE", "WIDE", "clock", "label", "write_pages"]
