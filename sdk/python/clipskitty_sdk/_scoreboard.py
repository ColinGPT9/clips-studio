# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ColinGPT9. The Clips Kitty SDK; see sdk/python/LICENSE.
"""The made-up scoreboard video behind clipskitty_sdk.testing.counter_video.

The digits are the SDK's own, five dots wide and seven high, on a slowly
moving coloured background made by FFmpeg's `gradients` source: no game's
font or art, and no video in anybody's repository. Standard library only.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from . import counters, media
from .samples import SampleError

# Seven rows of five dots each, from the top; the clock's colon and the slash are characters of their own.
_DOTS = {
    "0": "01110 10001 10001 10001 10001 10001 01110", "1": "00100 01100 00100 00100 00100 00100 01110",
    "2": "01110 10001 00001 00110 01000 10000 11111", "3": "11110 00001 00001 01110 00001 00001 11110",
    "4": "00010 00110 01010 10010 11111 00010 00010", "5": "11111 10000 11110 00001 00001 10001 01110",
    "6": "00110 01000 10000 11110 10001 10001 01110", "7": "11111 00001 00010 00010 00100 00100 00100",
    "8": "01110 10001 10001 01110 10001 10001 01110", "9": "01110 10001 10001 01111 00001 00010 01100",
    "/": "00001 00001 00010 00100 01000 10000 10000", ":": "0 1 0 0 0 1 0",
}
# The board in dots: where each text starts, and how wide its region is. A team's score has room for three digits.
_WIDE, _HIGH = 162, 11
_PLACES = {"left": (1, 23), "right": (32, 23), "kills/deaths/assists": (65, 59), "clock": (128, 30)}
_DOT = 1.6 / 1920  # how wide a dot is, as a part of a video's width: digits 12 pixels high at 1080p
_FINE = 3  # pixels a dot, so that strokes can be wider than one dot
PLACE = (0.6, 0.02)  # where the board is, as parts of the picture, when the script doesn't say
NUMBERS = {"kills": 99, "deaths": 99, "assists": 99, "left": 999, "right": 999}  # and the highest the board has room for
_DARK = {"plate": (12, 18, 24, 205), "text": (240, 240, 236, 255), "left": (80, 160, 230, 255), "right": (225, 70, 70, 255),
         "sky": ("0x203a20", "0x46543a")}
_BRIGHT = {"plate": (236, 238, 240, 225), "text": (24, 26, 30, 255), "left": (20, 60, 150, 255), "right": (150, 20, 20, 255),
           "sky": ("0xd8e4ee", "0xf4ecd8")}


def _place(name: str) -> media.Region:
    x, wide = _PLACES[name]
    return media.Region(PLACE[0] + (x - 1) * _DOT, PLACE[1], wide * _DOT, _HIGH * _DOT * 16 / 9)


_CLOCK = media.Region(PLACE[0] + _PLACES["clock"][0] * _DOT, PLACE[1] + 2 * _DOT * 16 / 9, 29.7 * _DOT, 7.3 * _DOT * 16 / 9)
LAYOUT = counters.Layout("the test scoreboard", clock=_CLOCK,
                         numbers={name: _place(name) for name in _PLACES if name != "clock"})


def _picture(texts: list[tuple[int, int, str, tuple]], plate: tuple, rows: int) -> bytes:
    """The board as RGBA, _FINE pixels a dot, with each (left, row, text, colour) on it."""
    lines = [bytearray(bytes(plate if y < _HIGH * _FINE else (0, 0, 0, 0)) * (_WIDE * _FINE)) for y in range(rows * _FINE)]
    for x, row, text, colour in texts:
        for character in text:
            shape = _DOTS[character].split()
            for y, line in enumerate(shape):
                for i, dot in enumerate(line):
                    if dot == "1":  # a stroke is wider than its dot, so that a digit is one piece
                        left, top = (x + i) * _FINE, (row + 2 + y) * _FINE
                        for fine in lines[top:top + _FINE + 1]:
                            fine[left * 4:(left + _FINE + 2) * 4] = bytes(colour) * (_FINE + 2)
            x += len(shape[0]) + 2
    return b"".join(lines)


def _time(seconds: int) -> str:
    return f"{seconds // 60:02d}:{seconds % 60:02d}"


def _pictures(script, seconds: float, clock, colours: dict, decoys: bool):
    """The board twice a second, as the script says."""
    rows = _HIGH * (2 if decoys else 1)
    nothing = bytes(_WIDE * rows * _FINE ** 2 * 4)
    told = sorted(script, key=lambda line: line[0])
    values, start, shown = dict.fromkeys(NUMBERS, 0), clock or 0, True
    for half in range(int(seconds * 2) + 1):
        t = half / 2
        while told and told[0][0] <= t:
            _, what, *more = told.pop(0)
            if what == "new game":
                values, start = dict.fromkeys(NUMBERS, 0), -int(t)
            elif what in ("hide", "show"):
                shown = what == "show"
            else:
                values[what] += int(more[0]) if more else 1
                if values[what] > NUMBERS[what]:
                    raise ValueError(f'"{what}" is {values[what]} at {t:g} seconds, and the test scoreboard has room for {NUMBERS[what]} at most')
        texts = [(_PLACES[name][0], 0, str(values[name]), colours[name]) for name in ("left", "right")]
        kda = "/".join(str(values[name]) for name in ("kills", "deaths", "assists"))
        texts.append((_PLACES["kills/deaths/assists"][0], 0, kda, colours["text"]))
        if clock is not None:
            texts.append((_PLACES["clock"][0], 0, _time(start + int(t)), colours["text"]))
        if decoys:  # a countdown and the time of day, under the board
            day = 14 * 3600 + 58 * 60 + int(t + 0.5)
            texts.append((20, _HIGH, _time(max(0, 1500 - int(t))), colours["text"]))
            texts.append((66, _HIGH, f"{day // 3600}:{_time(day % 3600)}", colours["text"]))
        yield _picture(texts, colours["plate"], rows) if shown else nothing


def draw(out: Path, ffmpeg: str, script, *, seconds: float, clock, size, fps: float, place, scale: float,
         bright: bool, decoys: bool) -> Path:
    """Write the video; see testing.counter_video."""
    for line in script:
        if len(line) not in (2, 3) or line[1] not in (*NUMBERS, "hide", "show", "new game"):
            raise ValueError(f'a line of the script is (seconds, what) or (seconds, what, how many), and what is one of '
                             f'{", ".join(NUMBERS)}, hide, show or new game, not {line!r}')
    colours = _BRIGHT if bright else _DARK
    width, height = size
    rows = _HIGH * (2 if decoys else 1)
    dot = _DOT * width * scale
    filters = (f"[0]scale={width}:{height}[sky];"
               f"[1]scale={round(_WIDE * dot)}:{round(rows * dot)}:flags=bicubic[board];"
               f"[sky][board]overlay={round(place[0] * width)}:{round(place[1] * height)}:eof_action=repeat")
    a, b = colours["sky"]
    command = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
               "-f", "lavfi", "-i", f"gradients=s=320x180:c0={a}:c1={b}:n=2:speed=0.03:seed=1:r={fps:g}:d={seconds:g}",
               "-f", "rawvideo", "-pix_fmt", "rgba", "-s", f"{_WIDE * _FINE}x{rows * _FINE}", "-framerate", "2", "-i", "-",
               "-filter_complex", filters, "-t", f"{seconds:g}", "-c:v", "mpeg4", "-q:v", "3", "-pix_fmt", "yuv420p",
               "-f", "mp4", str(out)]
    done = subprocess.run(command, input=b"".join(_pictures(script, seconds, clock, colours, decoys)), capture_output=True)
    if done.returncode != 0:
        lines = done.stderr.decode("utf-8", "replace").strip().splitlines()
        raise SampleError(f"FFmpeg couldn't draw the scoreboard: {lines[-1] if lines else 'no message'}")
    return out
