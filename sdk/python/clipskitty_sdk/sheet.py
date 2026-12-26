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
from typing import NamedTuple

from . import media, samples

PAGE_WIDE, PAGE_HIGH = 1600, 1200  # a page's size at most, in pixels
WIDE = 316                         # a picture's width: five of them side by side
MAX_PICTURES = 2000                # about six a second are read
GAP, BAR, DOT = 4, 20, 3           # pixels between pictures, height of the line with the time, size of a digit's dot
# Five rows of three dots for each digit, as bits.
_DIGITS = {"0": "75557", "1": "26227", "2": "71747", "3": "71717", "4": "55711", "5": "74717", "6": "74757",
           "7": "71111", "8": "75757", "9": "75717", ":": "02020", ".": "00002"}


class Page(NamedTuple):
    path: Path
    first: float  # the time of its first picture, in seconds
    last: float
    grey: int     # how many of its pictures the video doesn't have (they are plain grey)


def clock(t: float) -> str:
    """13:51, 1:02:03, or 13:51.5 and 13:51.25 between two whole seconds."""
    seconds, rest = divmod(round(t * 100), 100)
    minutes, second = divmod(seconds, 60)
    hours, minute = divmod(minutes, 60)
    text = f"{hours}:{minute:02d}:{second:02d}" if hours else f"{minute}:{second:02d}"
    return f"{text}.{rest:02d}".rstrip("0") if rest else text


def _label_wide(text: str) -> int:
    return 2 + len(text) * 4 * DOT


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


def _picture(ffmpeg: str, video: Path, t: float, crop: str, wide: int, high: int) -> bytes | None:
    """The picture at `t` seconds as RGB, or None where the video has none
    (right at its end, or where the sound goes on without it)."""
    before, after = samples.seek(video, t)
    try:
        done = subprocess.run([ffmpeg, "-v", "error", "-nostdin", *before, "-i", str(video), *after, "-frames:v", "1",
                               "-an", "-vf", f"{crop}scale={wide}:{high}", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                              capture_output=True, timeout=120)
    except (OSError, subprocess.SubprocessError) as e:
        raise samples.SampleError(f"FFmpeg couldn't read {video} ({e})") from e
    return done.stdout if len(done.stdout) == wide * high * 3 else None


def _page(pictures: list[tuple[float, bytes]], columns: int, cell: int, wide: int, high: int) -> tuple[int, int, bytes]:
    """The pictures side by side in rows, each under its time and in `cell`
    pixels of the page's width: (width, height, RGB)."""
    full = columns * (cell + GAP)
    out = bytearray()
    for n in range(0, len(pictures), columns):
        row = [(label(clock(t), cell), rgb) for t, rgb in pictures[n:n + columns]]
        for y in range(BAR + high):
            part, line, broad = (0, y, cell) if y < BAR else (1, y - BAR, wide)
            out += b"".join(both[part][line * broad * 3:(line + 1) * broad * 3].ljust((cell + GAP) * 3, b"\0")
                            for both in row).ljust(full * 3, b"\0")
    return full, len(out) // (full * 3), bytes(out)


def _write(ffmpeg: str, page: Path, full: int, tall: int, rgb: bytes) -> None:
    try:
        done = subprocess.run([ffmpeg, "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{full}x{tall}",
                               "-i", "-", "-frames:v", "1", "-q:v", "3", "-f", "image2pipe", "-c:v", "mjpeg", "-"],
                              input=rgb, capture_output=True, timeout=120)
    except (OSError, subprocess.SubprocessError) as e:
        raise samples.SampleError(f"FFmpeg couldn't make {page} ({e})") from e
    if done.returncode or not done.stdout:
        raise samples.SampleError(f"FFmpeg couldn't make {page}: {samples._tail(done.stderr.decode('utf-8', 'replace'))}")
    try:
        page.write_bytes(done.stdout)
    except OSError as e:
        raise samples.SampleError(f"couldn't write {page}: {samples._why(e)}") from e


def _named(out: Path, n: int) -> Path:
    return out.parent / f"{out.name}-{n:02d}.jpg"


def older_pages(out: Path, written: int) -> list[Path]:
    """Pages with this name and higher numbers that an earlier, longer run left."""
    old = []
    while _named(out, written + len(old) + 1).is_file():
        old.append(_named(out, written + len(old) + 1))
    return old


def write_pages(ffmpeg: str, ffprobe: str, video: Path, out: Path, *, every: float = 15, start: float = 0,
                end: float | None = None, region=None, wide: int = WIDE) -> Iterator[Page]:
    """Write `out`-01.jpg, `out`-02.jpg and so on: a picture every `every`
    seconds from `start` to `end` (the video's end when None), each `wide`
    pixels wide (narrower when it would be higher than a page), of the whole
    screen or of `region` (fractions, as samples.parse_region gives). Yields
    each Page as it is written."""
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
    if end is not None and end < start:
        raise samples.SampleError(f"the end ({clock(max(0, end))}) is before the start ({clock(start)})")
    steps = (last - start) / every + 1e-6
    times = [start + n * every for n in range(math.floor(min(steps, MAX_PICTURES + 1)) + 1)]
    while times and times[-1] >= info.duration:
        times.pop()  # no picture is left at the very end
    if not times:
        raise samples.SampleError(f"there is nothing to show: the video is {clock(info.duration)} long")
    if len(times) > MAX_PICTURES:
        raise samples.SampleError(f"that would be more than {MAX_PICTURES} pictures: take more seconds between two "
                                  "pictures, or a shorter part of the video")
    x, y, w, h = samples.region_pixels(region or (0, 0, 1, 1), info.width, info.height)
    crop = f"crop={w}:{h}:{x}:{y}:exact=1," if region else ""
    high = max(2, round(wide * h / w))
    if high > PAGE_HIGH - BAR:  # a tall part of the screen gets narrower, so that it keeps its shape
        wide, high = max(2, round(wide * (PAGE_HIGH - BAR) / high)), PAGE_HIGH - BAR
    cell = max(wide, max(_label_wide(clock(t)) for t in times))  # a narrow picture still has its whole time above it
    columns = PAGE_WIDE // (cell + GAP)
    each = columns * (PAGE_HIGH // (BAR + high))
    for n in range(0, len(times), each):
        page = _named(out, n // each + 1)
        samples._folder_for(page, "picture")
        some = times[n:n + each]
        with ThreadPoolExecutor(3) as pool:
            pictures = list(pool.map(lambda t: _picture(ffmpeg, video, t, crop, wide, high), some))
        grey = b"\x60" * (wide * high * 3)
        _write(ffmpeg, page, *_page([(t, rgb or grey) for t, rgb in zip(some, pictures)], min(columns, len(some)),
                                    cell, wide, high))
        yield Page(page, some[0], some[-1], pictures.count(None))


__all__ = ["BAR", "GAP", "MAX_PICTURES", "PAGE_HIGH", "PAGE_WIDE", "WIDE", "Page", "clock", "label", "older_pages",
           "write_pages"]
