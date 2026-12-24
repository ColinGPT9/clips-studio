# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ColinGPT9. The Clips Kitty SDK; see sdk/python/LICENSE.
"""From pixels to digits, for clipskitty_sdk.counters: learning what the ten
digits look like from a clock that counts up, and reading numbers with them.

A plugin uses counters; nothing here is meant for it. Standard library only.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass, replace
from functools import cache

LESSONS = 3  # how often the clock must have shown 0 to 9 before its digits are trusted
WIDE, HIGH = 7, 12  # the cells a digit is compared in
MOVED = 0.12  # two looks at a digit that are further apart than this show two different ones


@dataclass
class Box:
    """A part of the picture, in pixels, and how its text is read: `way` is
    how colours become grey, `rows` the first and last row of its digits."""

    x: int
    y: int
    w: int
    h: int
    tall: int = 40  # it is handed over this high, so that digits have pixels enough to compare
    calm: bool = True  # three looks averaged: the picture behind a number moves, the number doesn't
    way: int = 0
    rows: tuple = (0, 0)
    digits: _Digits | None = None
    slash: list | None = None

    @property
    def wide(self) -> int:
        return max(8, round(self.w * self.tall / self.h))


def _grey(rgb: bytes, way: int) -> bytes:
    """Text as light on dark: 0 for white text, 1 for coloured text on a dark ground, 2 for dark text on a light one."""
    if way == 0:
        return bytes(map(min, rgb[0::3], rgb[1::3], rgb[2::3]))
    # Its brightness alone: video keeps colour at half the size, which smears small coloured digits.
    red, green, blue = (rgb[n::3].translate(share) for n, share in enumerate(_BRIGHTNESS))
    light = bytes([r + g + b for r, g, b in zip(red, green, blue)])
    return light if way == 1 else light.translate(_INVERTED)


_BRIGHTNESS = [bytes(int(share * level) for level in range(256)) for share in (0.299, 0.587, 0.114)]
_INVERTED = bytes(range(255, -1, -1))


# ---- from pixels to characters -----------------------------------------------------------


def _lit(rows: bytes, wide: int, high: int) -> bytes:
    """1 for each pixel of text, else 0. What counts as light is decided
    piece by piece, so a bright spot beside a number doesn't hide it."""
    step = max(4, int(1.2 * high))
    out = [bytearray() for _ in range(high)]
    for left in range(0, wide, step):
        a, b = max(0, left - 2 * step), min(wide, left + 3 * step)
        levels = sorted(b"".join(rows[y * wide + a:y * wide + b] for y in range(high))[::5])
        dark, light = levels[len(levels) // 3], levels[-max(1, len(levels) // 60)]
        table = _table((dark + light) // 2 + 1 if light - dark >= 40 else 256)
        for y in range(high):
            out[y] += rows[y * wide + left:min(y * wide + left + step, (y + 1) * wide)].translate(table)
    return b"".join(out)


def _table(level: int) -> bytes:
    return bytes(level) + b"\x01" * (256 - level)


def _columns(lit: bytes, wide: int, high: int) -> list[tuple[int, int]]:
    """(first, last + 1) of each run of columns with text in them."""
    any_row = 0
    for y in range(high):
        any_row |= int.from_bytes(lit[y * wide:(y + 1) * wide], "big")
    return [m.span() for m in re.finditer(b"\x01+", any_row.to_bytes(wide, "big"))]


def _shape(grey: bytes, wide: int, x0: int, x1: int, high: int) -> list[float]:
    """A character as WIDE x HIGH cells with its brightness taken out, and
    how wide it is for its height. Each cell reaches into its neighbours, so
    a character that sits half a pixel further along still looks the same."""
    across = [(x0 + a, x0 + b) for a, b in _cells(x1 - x0, WIDE)]
    rows = [[sum(grey[y * wide + a:y * wide + b]) / (b - a) for a, b in across] for y in range(high)]
    cells = [sum(column) / (b - a) for a, b in _cells(high, HIGH) for column in zip(*rows[a:b])]
    return [*_even(cells), (x1 - x0) / high]


@cache
def _cells(length: int, count: int) -> list[tuple[int, int]]:
    """`count` stretches of `length` pixels, each a bit longer than its share."""
    out = []
    for n in range(count):
        a = max(0, round((n - 0.5) * length / count))
        out.append((a, max(a + 1, min(length, round((n + 1.5) * length / count)))))
    return out


def _even(cells: list[float]) -> list[float]:
    middle = sum(cells) / len(cells)
    cells = [c - middle for c in cells]
    size = math.sqrt(sum(c * c for c in cells)) or 1.0
    return [c / size for c in cells]


def _apart(a: list[float], b: list[float]) -> float:
    """How different two shapes are: 0 is the same."""
    return 1 - sum(map(float.__mul__, a[:-1], b[:-1])) + 1.2 * abs(a[-1] - b[-1])


def _average(shapes: list[list[float]]) -> list[float]:
    """The shape most of them agree on: the ones furthest from the middle are left out."""
    for _ in range(3):
        *cells, width = (sum(column) / len(shapes) for column in zip(*shapes))
        middle = [*_even(cells), width]
        shapes = sorted(shapes, key=lambda s: _apart(s, middle))[:max(2, len(shapes) * 2 // 3)]
    return middle


@dataclass
class _Mark:
    """One character: where it starts and ends, and its shape (None for a dot, a speck or a cut-off one)."""

    x0: int
    x1: int
    shape: list | None
    colon: bool = False


def _marks(grey: bytes, wide: int, rows: tuple, widest: float = 0.85) -> list[_Mark]:
    """The characters in one look at a region. `widest` is the widest a digit can be, in heights of a digit."""
    first, last = rows
    high = last - first
    grey = grey[first * wide:last * wide]
    lit = _lit(grey, wide, high)
    out, light = [], None
    for a, b in _columns(lit, wide, high):
        parts = [(a, b)]
        if widest * high < b - a < 3.4 * high:  # digits that touch: cut where there is least light
            light = light or [sum(grey[x::wide]) for x in range(wide)]
            count = max(2, round((b - a) / ((0.6 if widest == 0.85 else widest / 1.35) * high)))
            cuts = [a]
            for n in range(1, count):
                near = a + (b - a) * n / count
                cuts.append(min(range(int(near - 0.2 * high), int(near + 0.2 * high) + 1), key=light.__getitem__))
            parts = [(p, q) for p, q in zip(cuts, [*cuts[1:], b]) if q - p > 2]
        elif b - a >= 3.4 * high:
            parts = []
            out.append(_Mark(a, b, None))
        for p, q in parts:
            text = [y for y in range(high) if 1 in lit[y * wide + p:y * wide + q]]
            tall = text[-1] - text[0] + 1 if text else 0
            colon = q - p < 0.4 * high and len(text) < tall
            whole = tall >= 0.6 * high and not colon and p > 0 and q < wide
            out.append(_Mark(p, q, _shape(grey, wide, p, q, high) if whole else None, colon))
    return out


def _groups(marks: list[_Mark], high: int) -> list[list[_Mark]]:
    """The characters that stand together, as those of one number do."""
    out: list[list[_Mark]] = []
    for mark in marks:
        if out and mark.x0 - out[-1][-1].x1 <= 0.52 * high:
            out[-1].append(mark)
        else:
            out.append([mark])
    return out


def _rows(greys: list[bytes], wide: int, high: int) -> list[tuple[int, int]]:
    """The likeliest first and last rows of the text in these looks, best first."""
    seen: Counter = Counter()
    for grey in greys:
        lit = _lit(grey, wide, high)
        for a, b in _columns(lit, wide, high):
            text = [y for y in range(high) if 1 in lit[y * wide + a:y * wide + b]] if b - a < high else []
            if text and text[-1] - text[0] >= 0.25 * high and b - a < 1.2 * (text[-1] - text[0]):
                seen[text[0], text[-1] + 1] += 1
    near = {rows: sum(seen[rows[0] + i, rows[1] + j] for i in (-1, 0, 1) for j in (-1, 0, 1)) for rows in list(seen)}
    out: list[tuple[int, int]] = []
    for rows in sorted(near, key=lambda r: (-near[r], -seen[r])):
        if all(abs(rows[0] - r[0]) + abs(rows[1] - r[1]) > 3 for r in out):
            out.append(rows)
    return out[:3]


# ---- the digits, as the clock teaches them ---------------------------------------------------


class _Digits:
    """What the ten digits look like in this video."""

    def __init__(self, shapes: dict[int, list]):
        self.shapes = shapes
        self.widest = min(0.85, 1.2 * max(shape[-1] for shape in shapes.values()))

    def read(self, shape, most: float = 0.55) -> tuple[int | None, float]:
        """The digit this shape is, and how sure that is (0 to 1); None when
        it isn't clearly nearer to one, or further than `most` from all."""
        (near, digit), (second, _) = sorted((_apart(shape, known), d) for d, known in self.shapes.items())[:2]
        lead = second - near
        return (digit, min(1.0, lead / 0.2)) if lead > (0.06 if near < 0.35 else 0.15) and near < most else (None, 0.0)

    def fitted(self, looks: list, slash: list | None) -> _Digits:
        """The same digits as a number shows them: a score is often a little
        bolder or smaller than the clock. A digit it hasn't shown stays as it is,
        and a slash is no 7."""
        seen: dict[int, list] = {}
        for mark in (m for marks in looks for m in marks if m.shape):
            digit, sure = self.read(mark.shape)
            if sure > 0.8 and not (slash and _apart(mark.shape, slash) < _apart(mark.shape, self.shapes[digit])):
                seen.setdefault(digit, []).append(mark.shape)
        return _Digits({**self.shapes, **{d: _average(shapes) for d, shapes in seen.items() if len(shapes) >= 4}})

    def clock(self, marks: list[_Mark], high: int) -> int | None:
        """The clock's time in seconds from its characters, such as 12:34 or
        1:02:33, or None."""
        found = self.time(marks, high)
        return found[0] * 60 + found[1] if found and found[1] < 60 else None

    def time(self, marks: list[_Mark], high: int) -> tuple[int, int] | None:
        """The minutes and the two digits after them, which can be 60 or more
        when these are no clock's digits. It taught the digits itself, so
        they have to fit it well."""
        for group in reversed(_groups(marks, high)):
            text = "".join(":" if m.colon else "?" if m.shape is None or (d := self.read(m.shape, 0.4)[0]) is None else str(d)
                           for m in group)
            found = _CLOCK.search(text)
            if found:
                hours, minutes, seconds = (int(part or 0) for part in found.groups())
                return hours * 60 + minutes, seconds
        return None


_CLOCK = re.compile(r"(?<![\d?])(?:(\d{1,2})[:?])?(\d{1,2})[:?]?(\d\d)$")


def _lessons(pieces: list[list[list[_Mark]]]) -> tuple[int, dict[int, list], list[int]]:
    """How often the clock went from 0 to 9 in these pieces (two looks a
    second), the shapes it showed for each digit, and how often in each piece
    its last digit changed four times just a second apart, as a clock's does.

    The tens change just as the last digit becomes 0. Two such changes ten
    seconds apart: what stood between them was 0, 1, 2 ... 9. A pause or
    something that isn't a clock fails that test. A cut changes the tens
    too, at any digit, so now and then a lesson is wrong: see _counts_up."""
    count, shown, ticks = 0, {d: [] for d in range(10)}, []
    for piece in pieces:
        tens, last = [], []
        for marks in piece:
            shapes = [m.shape for m in marks if m.shape]
            tens.append(shapes[-2] if len(shapes) >= 3 else None)
            last.append(shapes[-1] if len(shapes) >= 3 else None)
        turns = [i for i in range(1, len(tens) - 1) if tens[i - 1] and tens[i] and tens[i + 1]
                 and _apart(tens[i], tens[i - 1]) > 0.15 and _apart(tens[i], tens[i + 1]) < 0.1]
        for a, b in zip(turns, turns[1:]):
            if abs(b - a - 20) <= 1 and all(last[a:b]):
                count += 1
                for i in range(a, b):
                    shown[int((i - a + 0.5) / (b - a) * 10)].append(last[i])
        moved = "".join("?" if not a or not b else "01"[_apart(a, b) > MOVED] for a, b in zip(last, last[1:]))
        ticks.append(moved.count("1010101"))
    return count, shown, ticks


def _counts_up(clocks: list[list]) -> bool:
    """Whether these readings, two a second, go up as a clock's do: whatever
    digit one ends in, the next is one more. Digits that were learned wrong
    fail that: some of them are never read, or the tens go up at another
    digit than the 9. A step that is wrong between two others that are wrong
    too is a part shown faster, and one of a minute or more is a cut."""
    right, wrong = Counter(), Counter()
    for clock in clocks:
        steps = [(now % 10, then - now) for now, then in zip(clock, clock[1:]) if None not in (now, then) and now != then]
        for n, (digit, step) in enumerate(steps):
            if step == 1:
                right[digit] += 1
            elif abs(step) < 60 and any(near == 1 for _, near in steps[max(0, n - 1):n + 2]):
                wrong[digit] += 1
    return all(right[digit] >= max(LESSONS, 3 * wrong[digit]) for digit in range(10))


def running(clock: list, fps: float, reach: float = 3.0) -> list[bool]:
    """Which readings of a clock run on with the video: one a few seconds away agrees."""
    span = max(1, round(reach * fps))
    out = []
    for i, now in enumerate(clock):
        near = range(max(0, i - span), min(len(clock), i + span + 1)) if now is not None else ()
        out.append(any(j != i and clock[j] is not None and abs(clock[j] - now - (j - i) / fps) <= 1 for j in near))
    return out


DOWN = "down"  # it counts down, so what it taught is wrong
UNLEARNED = "unlearned"  # a clock runs, but not for long enough without a cut, or not clearly enough, to teach its digits


@dataclass
class Teacher:
    """A clock that taught its digits: where it is, and what it showed in the pieces it was learned from."""

    box: Box
    lessons: int
    right: int  # how many of its readings run on with the video
    clocks: list  # one list of readings per piece
    text: tuple = ()  # the middle and the width of "12:34" in the picture: (x, y, width)
    fault: str = ""  # why its digits can't be used: DOWN or UNLEARNED

    @property
    def high(self) -> float:
        return (self.box.rows[1] - self.box.rows[0]) * self.box.h / self.box.tall  # of a digit, in the video's pixels


def learn(box: Box, pieces: list[list[bytes]], idle: set[int] | None = None) -> list[Teacher]:
    """Learn the digits from one box in these pieces. Gives the ways of
    reading it that worked about equally well, the best first, for the
    numbers to choose from, or one with a `fault` when the clock in it can't
    teach; none when no clock is in it. The pieces whose numbers are in
    `idle` are left out, and those where nothing ticked are added to it."""
    found: list[Teacher] = []
    if idle:
        pieces = [[] if n in idle else piece for n, piece in enumerate(pieces)]
    ticked: set[int] = set()
    for way in range(3):
        greys = [[_grey(rgb, way) for rgb in piece] for piece in pieces]
        for rows in _rows([g for piece in greys for g in piece[::6]], box.wide, box.tall):
            found += [taught for taught in [_taught(replace(box, way=way, rows=rows), greys, ticked)] if taught]
        if any(taught.lessons >= 2 * LESSONS and taught.fault != UNLEARNED for taught in found):
            break
    if idle is not None:
        idle.update(set(range(len(pieces))) - ticked)
    if found and all(taught.fault for taught in found):
        return sorted(found, key=lambda taught: taught.fault != DOWN)[:1]
    found = [taught for taught in found if not taught.fault]
    found.sort(key=lambda taught: -taught.right)
    return [t for t in found if t.right >= max(10 * LESSONS, 0.95 * found[0].right)][:4]


def _taught(box: Box, greys: list[list[bytes]], ticked: set[int]) -> Teacher | None:
    """What a clock teaches when it is read this way. The numbers of the pieces where it ticks go into `ticked`."""
    lessons, shown, ticks = _lessons([[_marks(g, box.wide, box.rows) for g in piece] for piece in greys])
    ticked.update(n for n, count in enumerate(ticks) if count)
    if lessons < LESSONS or not all(shown.values()):
        return Teacher(box, 0, 0, [], fault=UNLEARNED) if sum(ticks) >= LESSONS else None
    digits = _Digits({d: _average(shapes) for d, shapes in shown.items()})
    high, clocks, spots, right_way, wrong_way = box.rows[1] - box.rows[0], [], [], 0, 0
    for piece in greys:
        clocks.append([])
        for grey in piece:
            marks = _marks(grey, box.wide, box.rows, digits.widest)
            time = digits.time(marks, high)
            clocks[-1].append(time[0] * 60 + time[1] if time and time[1] < 60 else None)
            right_way += clocks[-1][-1] is not None
            wrong_way += time is not None and time[1] >= 60
            last = [m for m in marks if m.shape][-4:]
            if clocks[-1][-1] is not None and len(last) == 4 and all(digits.read(m.shape)[0] is not None for m in last):
                spots.append((last[0].x0, last[-1].x1))
    # A clock that counts down teaches its digits back to front, 9 for 0. Its seconds from 39 down then read as 60 or more.
    right = sum(sum(running(clock, 2)) for clock in clocks)
    scale, text = box.h / box.tall, ()
    if spots:  # a 1 is narrower than the other digits: from the widest text, but for a few looks that went wrong
        left, end = sorted(spot[0] for spot in spots)[len(spots) // 10], sorted(spot[1] for spot in spots)[-1 - len(spots) // 10]
        text = (box.x + (left + end) / 2 * scale, box.y + sum(box.rows) / 2 * scale, (end - left) * scale)
    fault = DOWN if wrong_way > right_way else "" if _counts_up(clocks) else UNLEARNED
    return Teacher(replace(box, digits=digits), lessons, right, clocks, text, fault)


# ---- reading a number -----------------------------------------------------------------------


def _number(marks: list[_Mark], box: Box, parts: int) -> tuple[tuple, float] | None:
    """The numbers in one look at a region and how sure they are, or None.
    With slashes: one group with the right number of them, where a part that
    isn't clear is None. Without: the only group that is all digits."""
    found, digits = [], box.digits
    for group in _groups(marks, box.rows[1] - box.rows[0]):
        text, sure = "", 1.0
        for mark in group:
            digit, certain = digits.read(mark.shape) if mark.shape else (None, 0.0)
            if parts > 1 and mark.shape and _apart(mark.shape, box.slash) < 0.3 and _apart(mark.shape, box.slash) < min(
                    _apart(mark.shape, known) for known in digits.shapes.values()):
                text += "/"
                continue
            text += "?" if digit is None else str(digit)
            sure = min(sure, certain) if digit is not None else sure
        values = [None if "?" in part else int(part) if part else -1 for part in text.split("/")]
        if len(values) == parts and -1 not in values and any(v is not None for v in values) and len(text) < 7 + parts * 4:
            found.append((tuple(values), sure))
    return found[0] if len(found) == 1 else None


def _slash(looks: list[list[_Mark]], high: int, digits: _Digits, parts: int) -> list | None:
    """What stands between the numbers of "7/2/9": the same unknown shape each time, with digits around it."""
    seen = []
    for marks in looks:
        for group in _groups(marks, high):
            shapes = [m.shape for m in group]
            if None in shapes or len(shapes) < 2 * parts - 1:
                continue
            odd = [i for i, shape in enumerate(shapes) if digits.read(shape)[0] is None]
            edges = [-1, *odd, len(shapes)]
            if len(odd) == parts - 1 and all(b - a > 1 for a, b in zip(edges, edges[1:])) and all(
                    _apart(shapes[i], shapes[odd[0]]) < 0.3 for i in odd):
                seen += [shapes[i] for i in odd]
    return _average(seen) if len(seen) >= 4 else None


def settle(box: Box, name: str, looks: list[bytes], digits: _Digits) -> tuple[Box, float]:
    """The way of reading this box that reads most of these looks, and the share it reads."""
    parts, options = name.count("/") + 1, []
    greys = [[_grey(rgb, way) for rgb in looks] for way in range(3)]
    few = [some[::max(1, len(some) // 24)] for some in greys]  # enough to compare ways of reading by
    for way in range(3) if looks else ():
        options += [(_unlike(few[way], box.wide, rows, digits), way, rows) for rows in _rows(few[way], box.wide, box.tall)]
    best = (box, 0.0)
    for unlike, way, rows in sorted(options)[:3]:
        if unlike < 1:
            rows = _fitted_rows(few[way], box, rows, digits)
            best = max(best, _tried(box, way, rows, greys[way], digits, parts), key=lambda tried: tried[1])
    return best


def _unlike(greys: list[bytes], wide: int, rows: tuple, digits: _Digits) -> float:
    """How far the characters in these rows are from the clock's digits, on average; 1 when there are hardly any."""
    near = [min(_apart(m.shape, known) for known in digits.shapes.values())
            for grey in greys for m in _marks(grey, wide, rows, digits.widest) if m.shape]
    near = [distance for distance in near if distance < 0.7]
    return sum(near) / len(near) if len(near) >= len(greys) / 2 else 1.0


def _fitted_rows(greys: list[bytes], box: Box, rows: tuple, digits: _Digits) -> tuple[int, int]:
    """The rows moved, a pixel at a time, to where the digits look most like the clock's."""
    best, moved = _unlike(greys, box.wide, rows, digits), True
    while moved:
        moved = False
        for top, bottom in ((1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (-1, -1)):
            tried = (max(0, rows[0] + top), min(box.tall, rows[1] + bottom))
            unlike = _unlike(greys, box.wide, tried, digits) if tried[1] - tried[0] > 8 else 1.0
            if unlike < best - 0.002:
                best, rows, moved = unlike, tried, True
    return rows


def _tried(box: Box, way: int, rows: tuple, greys: list[bytes], digits: _Digits, parts: int) -> tuple[Box, float]:
    """The box read this way, and the share of these looks that gives."""
    marks = [_marks(grey, box.wide, rows, digits.widest) for grey in greys]
    slash = _slash(marks, rows[1] - rows[0], digits, parts) if parts > 1 else None
    if parts > 1 and slash is None:
        return box, 0.0
    box = replace(box, way=way, rows=rows, digits=digits.fitted(marks, slash), slash=slash)
    read = [_number(m, box, parts) for m in marks]
    return box, sum(got[1] for got in read if got and None not in got[0]) / len(greys)


def read_clock(rgb: bytes, box: Box) -> int | None:
    """The clock in one look at its box, in seconds."""
    return box.digits.clock(_marks(_grey(rgb, box.way), box.wide, box.rows, box.digits.widest), box.rows[1] - box.rows[0])


def read_number(rgb: bytes, box: Box, parts: int) -> tuple[tuple, float] | None:
    """The `parts` numbers in one look at their box, and how sure they are."""
    return _number(_marks(_grey(rgb, box.way), box.wide, box.rows, box.digits.widest), box, parts)
