# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ColinGPT9. The Clips Kitty SDK; see sdk/python/LICENSE.
"""Reading a game's score off the screen: when each number changed.

    from clipskitty_sdk import counters, signals

    MY_GAME = counters.Layout("your own view", clock="0.969,0.008,0.020,0.011",
                              numbers={"kills/deaths/assists": "0.860,0.004,0.055,0.018"})

    def main(job):
        board = counters.read(job, [MY_GAME])
        if not board.found:
            job.log(board.why)
        for run in board.runs("kills", gap=10):        # kills no more than 10 seconds apart
            if run.count >= 2 and not run.hidden:      # hidden: nobody saw when they were made
                start, end = signals.around(job, run.start, run.end, lead=8, tail=5, keep="end")
                job.add_range(start, end, label="multikill", reason=f"{run.count} kills")

A Layout says where the game's clock and its numbers are; measure them with
`python -m clipskitty_sdk frame VIDEO --at SECONDS --region "..."`. Draw the
clock's exactly around its text ("12:34"), and a number's with room for one
more digit, but nothing else beside it.

The clock is the teacher. It counts up once a second, so its last digit
shows 0 to 9 in order, and that is how the ten digits of this video are
learned: no font, no model, no download. So the game needs a clock that
counts up (12:34) in the same lettering as its numbers. A round timer that
counts down can't be read, and `why` says so. The numbers are those of a
score: within one game they only go up. A look that isn't clear is left
out, never guessed. When there are many of those, as in a small picture of
a game with narrow digits, `why` says so.

For that the clock has to run from 0 to 9 without a cut, a few times. Parts
of 20 seconds or more are long enough. In a video made of pieces under about
10 seconds mostly nothing can be read, and `why` says so.

The clock also shows where a video was cut. A number that went up in a part
that was cut out is `hidden`, like one that went up while it was covered:
you know that it happened, not when, so don't call it a multikill. A change
seen only in the last half second before a cut is `hidden` too.

Two different numbers, such as a kill and a death, are for you to compare:

    for kill in (c for c in board.changes if c.name == "kills" and not c.hidden):
        if any(c.name == "deaths" and not c.hidden and abs(c.t - kill.t) <= 6 for c in board.changes):
            ...                                        # a kill, and a death within 6 seconds of it

Their times are the video's. runs() also counts the seconds of the game that
were cut out between two changes. To do the same, compare board.clock(t) of
both, where it isn't None.

A new game begins where the clock falls back by two minutes or more, or to
its first half minute. A replay from that far back looks the same.

It needs `video.read` and `ffmpeg` in the plugin's permissions. Standard
library only.
"""

from __future__ import annotations

import math
import os
import time
from bisect import bisect_right
from collections import Counter
from collections.abc import Iterator
from contextlib import closing
from dataclasses import dataclass, field

from . import media
from ._digits import DOWN, LESSONS, UNLEARNED, Box, Teacher, learn, read_clock, read_number, running, settle

DEADLINE = "CLIPS_KITTY_PLUGIN_DEADLINE_MONOTONIC"  # when Clips Kitty stops the plugin, on time.monotonic()'s clock
SPARE = 120.0  # seconds left for the plugin's own work before that
SMALLEST = 6.0  # pixels: digits lower than this in the video can't be told apart
HIDDEN = 6.0  # a change after this many seconds of the game without a reading happened out of sight
CUT = 2.0  # seconds: where the clock moves this much more than the video, or less, the video was cut
NO_CLOCK = "No clock that counts up was found on the screen, so the score couldn't be read"
UNCLEAR = ("A clock was found, but its digits couldn't be learned: the video is cut into parts that are too short "
           "(20 seconds or more work), or the clock isn't clear enough")
COUNTS_DOWN = "The game's clock counts down, and the score can only be read beside one that counts up"
HARD = "The score was hard to read, so some changes may be missing or late"
NO_NUMBERS = "The game's clock was found, but not the score that goes with it"


@dataclass(frozen=True)
class Layout:
    """Where one view of a game shows its clock and its numbers.

    `name` is yours ("your own view", "a broadcast"). `clock` and each of
    `numbers` is a media.Region or its text, "left,top,width,height", as
    measured on a 16:9 picture. The clock's fits its text exactly: from it
    follows where the numbers are when the score is somewhere else or
    smaller. The numbers' names are yours too: {"score": "..."} is one
    number, and {"kills/deaths/assists": "..."} is three with slashes between
    them, read as "kills", "deaths" and "assists"."""

    name: str
    clock: media.Region
    numbers: dict

    def __post_init__(self):
        object.__setattr__(self, "clock", _region(self.clock))
        if not isinstance(self.numbers, dict) or not self.numbers:
            raise ValueError(f'layout "{self.name}" needs at least one number, such as numbers={{"score": "0.1,0.1,0.1,0.1"}}')
        object.__setattr__(self, "numbers", {str(name): _region(where) for name, where in self.numbers.items()})
        names = self.names
        if not all(names) or len(set(names)) < len(names):
            raise ValueError(f'the numbers of layout "{self.name}" need names of their own, not {", ".join(names)}')

    @property
    def names(self) -> list[str]:
        """The name of each single number: "a/b" gives "a" and "b"."""
        return [name.strip() for names in self.numbers for name in names.split("/")]


@dataclass(frozen=True)
class Change:
    """A number went up: at `t` seconds `name` went from `before` to `after`.
    `hidden` means nobody saw when: the number was out of sight for more
    than 6 seconds of the game, because it was covered or because the video
    was cut, and `t` is when it was seen again. From `t` on, board.value()
    gives `after`. After a shorter time out of
    sight `t` is that too, up to 6 seconds late, and `hidden` stays False."""

    t: float
    name: str
    before: int
    after: int
    hidden: bool


@dataclass(frozen=True)
class Run:
    """Changes of one number close together: `count` is how much it went up
    from `start` to `end`, `times` when (a time twice for +2), and `hidden`
    whether part of it happened out of sight."""

    start: float
    end: float
    count: int
    hidden: bool
    times: tuple


@dataclass
class Board:
    """What read() found.

    `found` says whether a layout was read, `layout` which one (its name),
    and `why` says for the creator what is missing, else it is "". It can say
    something when `found` is True too: that one of the numbers couldn't be
    read, that changes may be missing, or that the time was over before the
    video was. `until` is how far into the video it read, in seconds.
    `changes` are all the changes in order, `games` the (start, end) of each
    game (a new one begins where the clock falls back by two minutes or more,
    or to its first half minute), and `seen` the (start, end) of each stretch the clock was in view."""

    found: bool = False
    layout: str = ""
    why: str = ""
    until: float = 0.0
    changes: list = field(default_factory=list)
    games: list = field(default_factory=list)
    seen: list = field(default_factory=list)
    _steps: dict = field(default_factory=dict, repr=False)  # name -> [(t, value from then on)]
    _clock: list = field(default_factory=list, repr=False)  # the clock at each look, in seconds, or None
    _fps: float = field(default=2.0, repr=False)
    _cuts: list = field(default_factory=list, repr=False)  # as _cuts() gives them, but in seconds
    _names: tuple = field(default=(), repr=False)  # every number of every layout that was asked for

    def runs(self, name: str, gap: float) -> list[Run]:
        """The changes of `name` joined into runs, each no more than `gap`
        seconds after the one before, and never across two games. The
        seconds are the game's: those that were cut out between two changes
        count too, and so does a part that is shown faster. A name that is
        in none of the layouts is a ValueError."""
        self._check(name)
        out: list[list[Change]] = []
        for change in self.changes:
            if change.name != name:
                continue
            near = out and self._apart(out[-1][-1].t, change.t) <= gap + 1e-9 and self._game(change.t) == self._game(out[-1][-1].t)
            if near:
                out[-1].append(change)
            else:
                out.append([change])
        return [Run(run[0].t, run[-1].t, sum(c.after - c.before for c in run), any(c.hidden for c in run),
                    tuple(c.t for c in run for _ in range(c.after - c.before))) for run in out]

    def value(self, name: str, t: float) -> int | None:
        """What `name` stood at `t` seconds, or None outside the games and
        before it was first read. At the time of a change that is the new
        value already. While it is covered, what it was before. A name that is in none of the layouts is a ValueError."""
        self._check(name)
        game = self._game(t)
        if game is None:
            return None
        steps = self._steps.get(name) or []
        at = bisect_right(steps, t + 1e-9, key=lambda step: step[0])
        return steps[at - 1][1] if at and steps[at - 1][0] >= self.games[game][0] else None

    def clock(self, t: float) -> int | None:
        """The game's clock at `t` seconds, in seconds, or None when it wasn't readable."""
        at = int(t * self._fps + 1e-6)
        return self._clock[at] if 0 <= at < len(self._clock) else None

    def _check(self, name: str) -> None:
        if self._names and name not in self._names:
            raise ValueError(f'there is no number "{name}" in your layouts, only {", ".join(self._names)}')

    def _apart(self, a: float, b: float) -> float:
        """Seconds of the game between two changes. One that shows up right at a cut may have been made on either side of it."""
        return b - a + sum(abs(jump) for before, after, jump in self._cuts if a - 1 / self._fps <= after and before <= b)

    def _game(self, t: float) -> int | None:
        return next((n for n, (start, end) in enumerate(self.games) if start - 1e-9 <= t <= end + 1e-9), None)


def read(job, layouts, fps: float = 2, progress: tuple[float, float] = (0.0, 0.8)) -> Board:
    """Find one of `layouts` in the video and read its numbers, `fps` times a
    second, in one pass. Returns a Board.

    First it looks at short pieces of the video, where each layout says the
    clock is, then anywhere on the screen: a score that is moved or smaller
    is read at its new place. Then it reads the video once. That part moves
    the job's progress from progress[0] to progress[1].

    Finding nothing is an answer (`found` False, and `why`), not an error;
    media.MediaError is for a video FFmpeg can't read. It stops two minutes
    before Clips Kitty would stop the plugin, with what it has by then."""
    layouts = [layouts] if isinstance(layouts, Layout) else list(layouts)
    if not layouts:
        raise ValueError("read() needs at least one Layout")
    if not fps >= 1:
        raise ValueError("fps must be 1 or more: the clock changes once a second")
    watch = _Watch(job, progress)
    info = media.probe(job)
    names = tuple(dict.fromkeys(name for layout in layouts for name in layout.names))
    try:
        sight, why = _find(job, info, layouts, watch)
    except _Late:
        sight, why = None, watch.LATE
    if sight is None:
        if why not in (watch.LATE, COUNTS_DOWN) and min(info.width, info.height) < 720:
            why = f"The video is too small to read ({min(info.width, info.height)}p; 720p or more works)"
        return Board(why=why, _names=names)
    board = _read_all(job, info, sight, float(fps), watch)
    board._names = names
    return board


# ---- time and progress ---------------------------------------------------------------


class _Late(Exception):
    """The time was over before the score was found."""


class _Watch:
    """How much time is left, and how far along the creator sees it."""

    LATE = "There was no time to find the score"

    def __init__(self, job, progress):
        self.job, (self.first, self.last) = job, progress
        self.said = -1.0
        try:
            left = float(os.environ[DEADLINE]) - time.monotonic()
        except (KeyError, ValueError):
            left = math.inf
        self.stop = time.monotonic() + left - min(SPARE, left / 4)

    def late(self) -> bool:
        return time.monotonic() >= self.stop

    def check(self) -> None:
        if self.late():
            raise _Late

    def say(self, share: float, message: str) -> None:
        if share - self.said >= 0.01:
            self.said = share
            self.job.progress(self.first + (self.last - self.first) * min(1.0, share), message)


# ---- cutting the regions out of the video ----------------------------------------------


def _region(value) -> media.Region:
    if isinstance(value, media.Region):
        return value
    return media.Region.parse(value) if isinstance(value, str) else media.Region(*value)


def _opened(job, info, start: float = 0.0, length: float | None = None) -> list[str]:
    """The start of an FFmpeg command that reads the video, or a piece of it."""
    command = [media._tool(job, "ffmpeg"), "-hide_banner", "-loglevel", "error", "-nostdin"]
    if info.fps >= 20:  # leave out pictures no other is built from: a third less work, and times off by a picture or two
        command += ["-skip_frame", "noref"]
    command += ["-ss", f"{start:g}"] if start else []
    command += ["-t", f"{length:g}"] if length else []
    return [*command, "-i", media._video(job), "-an"]


def _looks(job, info, boxes: list[Box], fps: float, start: float = 0.0, length: float | None = None) -> Iterator[list[bytes]]:
    """Each box's pixels (RGB) at each look, in one reading of the video, or of a piece of it."""
    wide = max(box.wide for box in boxes)
    chains = [f"[0:v:0]fps={fps:g}:round=up,format=rgb24,split={len(boxes)}" + "".join(f"[i{n}]" for n in range(len(boxes)))]
    for n, box in enumerate(boxes):
        calm = "tmix=frames=3," if box.calm else ""
        chains.append(f"[i{n}]crop={box.w}:{box.h}:{box.x}:{box.y},scale={box.wide}:{box.tall}:flags=bicubic,{calm}"
                      f"format=rgb24,pad={wide}:{box.tall}[o{n}]")
    stack = "".join(f"[o{n}]" for n in range(len(boxes)))
    chains.append(f"{stack}vstack=inputs={len(boxes)}[out]" if len(boxes) > 1 else "[o0]null[out]")
    command = [*_opened(job, info, start, length), "-filter_complex", ";".join(chains), "-map", "[out]",
               "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
    line = wide * 3
    with closing(media._read_frames(command, fps, wide, sum(box.tall for box in boxes))) as frames:
        for frame in frames:
            out, top = [], 0
            for box in boxes:
                out.append(b"".join(frame.rgb[y * line:y * line + box.wide * 3] for y in range(top, top + box.tall)))
                top += box.tall
            yield out


# ---- finding the score in the video -------------------------------------------------------------


@dataclass
class _Sight:
    """A layout as it was found in this video: its clock and the box of each number that can be read."""

    layout: Layout
    teacher: Teacher
    boxes: dict
    unread: list
    good: float


ENOUGH = 0.3  # the share of looks in which a number must be readable to count as found


def _find(job, info, layouts, watch) -> tuple[_Sight | None, str]:
    """The layout that reads best and where it is, or None and why not. Raises _Late when the time is over."""
    length = info.duration or 3600.0
    if length < 10 * LESSONS + 15:
        return None, "The video is too short: reading its score needs about a minute"
    # Where the layouts say everything is. A place is a layout and where each of its numbers would be.
    clocks = [_clock_box(info, layout.clock) for layout in layouts]
    places = [{name: _box(info, region) for name, region in layout.numbers.items()} for layout in layouts]
    pieces, teachers, looks, faults = _taught_by(job, info, clocks, [box for place in places for box in place.values()],
                                               length, watch, 0.0, 0.08)
    best: _Sight | None = None
    at = len(layouts)
    for layout, place, taught in zip(layouts, places, teachers):
        best = _better(best, _numbers(layout, [place], taught, looks, at, watch))
        at += len(place)
    if best and not best.unread:
        return best, ""
    if not any(teachers) and UNLEARNED not in faults:  # somewhere else on the screen
        clocks = _ticking(job, info, length, watch)
        if clocks:
            pieces, teachers, _, more = _taught_by(job, info, clocks, [], length, watch, 0.1, 0.13, seen=True)
            faults |= more
    learned = sorted((taught for taught in teachers if taught), key=lambda taught: -taught[0].right)[:3]
    for taught in learned:  # the numbers, at other places and sizes
        if taught[0].text and taught[0].high >= SMALLEST and not (best and not best.unread):
            for layout in layouts:
                clock, places = _moved(info, layout, taught[0])
                looks = _sample(job, info, [clock, *(box for place in places for box in place.values())], pieces, watch)
                closer = _useful(learn(clock, [[look[0] for look in piece] for piece in looks]))  # with nothing else beside it
                best = _better(best, _numbers(layout, places, closer, looks, 1, watch))
    watch.check()
    if best:
        return best, ""
    return None, NO_NUMBERS if learned else COUNTS_DOWN if DOWN in faults else UNCLEAR if UNLEARNED in faults else NO_CLOCK


def _useful(taught: list[Teacher]) -> list[Teacher]:
    return [teacher for teacher in taught if not teacher.fault]


def _taught_by(job, info, clocks: list[Box], numbers: list[Box], length: float, watch, first: float, last: float,
               seen: bool = False) -> tuple:
    """Look at short pieces of the video until one of these clocks has taught
    its digits. Returns the pieces, the Teachers of each clock, the looks
    (the clocks' first, then the numbers'), and why clocks couldn't teach.
    `seen` is for places where _ticking() saw something: it looks at the same
    parts of the video as the first eight pieces do, so when no clock is
    there in those, there is none."""
    if length <= 12 * 24:  # a short video is looked at from start to end
        rounds = [[(0.0, length)]]
    else:  # eight pieces, then eight others for a video that shows its clock less often, and eight more
        rounds = [[(max(0.0, (n + part) * length / 8 - 12), 24.0) for n in range(8)] for part in (0.5, 0.2, 0.8)]
    pieces, looks, teachers, faults = [], [], [], set()
    idle: list[set] = [set() for _ in clocks]  # the pieces where a clock's place shows no clock
    for more in rounds:
        looks += _sample(job, info, [*clocks, *numbers], more, watch, first, last)
        pieces += more
        teachers = []
        for n, box in enumerate(clocks):
            watch.check()
            taught = learn(box, [[look[n] for look in piece] for piece in looks], idle[n])
            teachers.append(_useful(taught))
            faults |= {teacher.fault for teacher in taught if teacher.fault}
        if seen and not faults and not any(teachers):
            break
        if any(t.lessons >= 2 * LESSONS for taught in teachers for t in taught):
            break
    return pieces, teachers, looks, faults


def _better(a: _Sight | None, b: _Sight | None) -> _Sight | None:
    return b if a is None or (b is not None and b.good > a.good * 1.05) else a


def _box(info, region: media.Region, calm: bool = True) -> Box:
    x, y, w, h = region.pixels(info.width, info.height)
    return Box(x, y, w, h, calm=calm)


def _clock_box(info, region: media.Region) -> Box:
    """Around a clock's text: some room, and more on the left, for the hour of "1:02:33"."""
    x, y, w, h = region.pixels(info.width, info.height)
    a, b = max(0, x - w // 3), max(0, y - h // 3)
    return Box(a, b, min(info.width, x + w + w // 10 + 1) - a, min(info.height, y + h + h // 3) - b, tall=48, calm=False)


def _sample(job, info, boxes: list[Box], pieces, watch, first: float = 0.0, last: float = 0.0) -> list[list[list]]:
    """Every box at two looks a second, for each piece. A number is kept in
    every fourth look only (None in the others): it hardly changes."""
    out, failed = [], None
    for n, (start, length) in enumerate(pieces):
        watch.say(first + (last - first) * n / len(pieces), "Looking for the score")
        try:
            piece = []
            with closing(_looks(job, info, boxes, 2, start, length)) as frames:
                for i, look in enumerate(frames):
                    watch.check()
                    piece.append([rgb if i % 4 == 0 or not box.calm else None for box, rgb in zip(boxes, look)])
            out.append(piece)
        except media.MediaError as e:  # a video that is shorter than it says has nothing at its end
            failed = e
            out.append([])
    if failed and not any(out):
        raise failed
    return out


def _moved(info, layout: Layout, teacher: Teacher) -> tuple[Box, list[dict]]:
    """The box of a clock found elsewhere or smaller, and where the numbers
    would be then, at seven sizes around the clock's own. The layout is taken as measured on a
    16:9 picture."""
    x, y, width = teacher.text
    middle_x, middle_y = layout.clock.x + layout.clock.w / 2, layout.clock.y + layout.clock.h / 2
    out = []
    for size in (1.0, 0.985, 1.015, 0.97, 1.03, 0.955, 1.045):
        full_w = width / layout.clock.w * size  # how wide a whole picture at this size would be
        full_h = full_w * 9 / 16
        boxes = {}
        for name, r in layout.numbers.items():
            left, top = x + (r.x - 0.03 * r.w - middle_x) * full_w, y + (r.y - 0.08 * r.h - middle_y) * full_h
            a, b = max(0, round(left)), max(0, round(top))
            c = min(info.width, round(left + 1.06 * r.w * full_w))
            d = min(info.height, round(top + 1.16 * r.h * full_h))
            if c - a >= 4 and d - b >= 4:
                boxes[name] = Box(a, b, c - a, d - b)
        if len(boxes) == len(layout.numbers):
            out.append(boxes)
    high = 1.1 * teacher.high
    text = media.Region((x - width / 2) / info.width, (y - high / 2) / info.height, width / info.width, high / info.height)
    return _clock_box(info, text), out


def _numbers(layout: Layout, places: list[dict], taught: list[Teacher], looks, at: int, watch) -> _Sight | None:
    """The layout's numbers, each at the best of `places`, or None when none
    can be read. `at` is where the first number of the first place is in a look."""
    if not taught or not places or taught[0].high < SMALLEST:
        return None
    # Only where the clock runs. A number is averaged over the look it is in and the two before it.
    seen = [piece[i] for piece, clock in zip(looks, taught[0].clocks) if clock
            for runs in [running(clock, 2)] for i in range(4, len(piece), 4) if runs[i - 1]]
    few = seen[::max(1, len(seen) // 12)]
    names = list(layout.numbers)

    def read_at(place: int, name: str, teacher: Teacher, some: list) -> tuple[Box, float]:
        """The number at this place, read with this teacher's digits, and the share of `some` looks that gives."""
        watch.check()
        n = at + place * len(names) + names.index(name)
        return settle(places[place][name], name, [look[n] for look in some], teacher.box.digits)

    # A quick look at each place, then with each teacher, then all looks at the best.
    best, teacher = dict.fromkeys(names, 0), taught[0]
    if len(places) > 1:
        best = {name: max(range(len(places)), key=lambda place: read_at(place, name, teacher, few)[1]) for name in names}
    if len(taught) > 1:
        teacher = max(taught, key=lambda teacher: sum(read_at(best[name], name, teacher, few)[1] for name in names))
    found = {name: read_at(best[name], name, teacher, seen) for name in names}
    boxes = {name: box for name, (box, share) in found.items() if share >= ENOUGH}
    good = sum(share for _, share in found.values()) * teacher.right / len(names)
    return _Sight(layout, teacher, boxes, [name for name in names if name not in boxes], good) if boxes else None


def _ticking(job, info, length: float, watch) -> list[Box]:
    """Places on the screen that change once a second, always in the same
    quarter of the second, as the last digit of a clock does: a box around
    where the whole clock would be, for the best five."""
    wide = 480 if info.width > info.height else 360
    high = max(2, round(info.height * wide / info.width / 2) * 2)
    size, total, tried = wide * high, None, 0
    count = 8 if length > 600 else max(1, min(4, int(length // 17)))
    for n in range(count):
        watch.check()
        watch.say(0.08 + 0.02 * n / count, "Looking for the score")
        command = [*_opened(job, info, (n + 0.5) * length / count - 8.5, 17), "-vf",
                   f"fps=4:round=up,scale={wide}:{high}:flags=area,format=gray,tblend=all_mode=difference,format=rgb24",
                   "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
        try:
            moved = [frame.rgb[::3] for frame in media._read_frames(command, 4, wide, high)][:64]
        except media.MediaError:
            continue
        if len(moved) < 64:
            continue
        wins = [[0] * size for _ in range(4)]
        for block in range(0, 64, 16):
            sums = [list(map(sum, zip(*moved[block + quarter:block + 16:4]))) for quarter in range(4)]
            for q in range(4):
                others = list(map(max, *(sums[p] for p in range(4) if p != q)))
                wins[q] = [w + (a > 40 and a > 1.3 * b) for w, a, b in zip(wins[q], sums[q], others)]
        best = list(map(max, *wins))
        total = best if total is None else list(map(int.__add__, total, best))
        tried += 1
    scale = info.width / wide
    for need in (3 * tried, 2 * tried, tried):  # on screen all the time, or in half of the video, or less
        spots = _spots(total, wide, need) if tried else []
        if spots:
            return [_around(info, *(v * scale for v in spot)) for spot in spots]
    return []


def _spots(total: list[int], wide: int, need: int) -> list[tuple]:
    """The five strongest groups of touching cells with at least `need`: (left, top, right, bottom)."""
    hot = {i for i, value in enumerate(total) if value >= need}
    found = []
    while hot:
        group, edge = [], [hot.pop()]
        while edge:
            cell = edge.pop()
            group.append(cell)
            for near in (cell + down * wide + right for down in (-1, 0, 1) for right in (-1, 0, 1)):
                if near in hot:
                    hot.remove(near)
                    edge.append(near)
        if len(group) >= 2:
            xs, ys = [c % wide for c in group], [c // wide for c in group]
            found.append((sum((total[c] - need + 1) ** 2 for c in group), (min(xs), min(ys), max(xs) + 1, max(ys) + 1)))
    return [spot for _, spot in sorted(found, reverse=True)[:5]]


def _around(info, left, top, right, bottom) -> Box:
    """The box of a whole clock, "12:34" with room around it, from about where its last digit is."""
    high = max(bottom - top, 10 * info.width / 1920)
    middle = (top + bottom) / 2
    a, b = max(0, round(right - 5 * high)), max(0, round(middle - 1.2 * high))
    c, d = min(info.width, round(right + 0.8 * high)), min(info.height, round(middle + 1.2 * high))
    return Box(a, b, c - a, d - b, tall=64, calm=False)


# ---- reading the whole video ----------------------------------------------------------------------


def _read_all(job, info, sight: _Sight, fps: float, watch) -> Board:
    boxes = [sight.teacher.box, *sight.boxes.values()]
    for box in boxes[1:]:
        box.calm = fps >= 2
    names = [[part.strip() for part in name.split("/")] for name in sight.boxes]
    clock: list = []
    looks: dict[str, list] = {name: [] for group in names for name in group}  # (value, how sure) or None, per look
    try:
        with closing(_looks(job, info, boxes, fps)) as frames:
            for i, look in enumerate(frames):
                clock.append(read_clock(look[0], boxes[0]))
                for group, box, rgb in zip(names, boxes[1:], look[1:]):
                    values, sure = read_number(rgb, box, len(group)) or ([None] * len(group), 0)
                    for name, value in zip(group, values):
                        looks[name].append(None if value is None else (value, round(sure, 1)))
                if i % 20 == 0:
                    watch.say(0.15 + 0.85 * i / fps / (info.duration or 3600.0), "Reading the score")
                    if watch.late():
                        break
    except media.MediaError:
        if not clock:
            raise
    late = watch.late()
    watch.say(1.0, "Reading the score")
    if boxes[-1].calm:  # an average of three looks says what the middle one showed
        for found in looks.values():
            found[:] = [*found[1:], None]
    board = _board(clock, looks, fps)
    board.layout, board.until = sight.layout.name, round(len(clock) / fps, 2)
    if late and board.until < (info.duration or math.inf) - 2:
        board.why = f"There was only time to read the first {_length(board.until)} of the video"
    elif sight.unread:
        unread = f"These numbers couldn't be read: {', '.join(sight.unread)}"
        board.why = f"{unread}. {board.why}" if board.why else unread
    return board


def _length(seconds: float) -> str:
    """A length of time in words: "40 seconds", "12 min", "1 h 5 min"."""
    minutes = int(seconds // 60)
    if not minutes:
        return f"{int(seconds)} seconds"
    return f"{minutes // 60} h {minutes % 60} min" if minutes >= 60 else f"{minutes} min"


def _board(clock: list, looks: dict, fps: float) -> Board:
    """The answer, from what every look showed."""
    runs = running(clock, fps)
    clock = [now if on else None for now, on in zip(clock, runs)]
    at = [i for i, now in enumerate(clock) if now is not None]
    board = Board(found=bool(at), why="" if at else NO_CLOCK, _clock=clock, _fps=fps, _steps={name: [] for name in looks})
    seen: list[list[int]] = []
    for i in at:
        if seen and i - seen[-1][1] <= 3 * fps:
            seen[-1][1] = i
        else:
            seen.append([i, i])
    board.seen = [(a / fps, b / fps) for a, b in seen]
    inside = bytearray(len(clock))  # a number counts only while the clock is in view
    for a, b in seen:
        inside[a:b + 1] = b"\x01" * (b + 1 - a)
    read = [len(at), *(sum(1 for now, on in zip(found, inside) if on and now) for found in looks.values())]
    if min(read) < 0.9 * sum(inside):
        board.why = HARD
    cuts = _cuts(clock, at, fps)
    board._cuts = [(j / fps, k / fps, jump) for j, k, jump in cuts]
    for first, last in _games(clock, at, fps):
        board.games.append((first / fps, last / fps))
        for name, found in looks.items():
            readings = [(i, *found[i]) for i in range(first, last + 1) if inside[i] and found[i]]
            before = None
            for i, value, since in _rising(readings):
                if before is not None:
                    # A number is averaged over three looks, so the last look before a cut can show what came after it.
                    unseen = (i - since) / fps + sum(abs(jump) for j, k, jump in cuts if since <= k and j <= i)
                    board.changes.append(Change(i / fps, name, before, value, unseen > HIDDEN))
                board._steps[name].append((i / fps, value))
                before = value
    board.changes.sort(key=lambda change: change.t)
    return board


def _cuts(clock: list, at: list[int], fps: float) -> list[tuple[int, int, float]]:
    """Where the video was cut: (the last look before it that shows the
    clock, the first one after it, how many seconds the clock jumped), forward
    or back. In a part that is shown faster the clock gets ahead bit by bit,
    and each time it is more than CUT seconds ahead counts as a cut. A digit
    that is misread for a while is no cut: the clock jumps, by tens or by
    whole minutes, and then back by just as much, before that digit would
    have changed."""
    out: list[tuple[int, int, float]] = []
    ahead = [clock[i] - i / fps for i in at]  # of the video; the same all the time in normal play
    lowest = ahead[0] if at else 0.0
    for n, (j, k) in enumerate(zip(at, at[1:])):
        jump = ahead[n + 1] - ahead[n]
        if abs(jump) <= CUT:
            lowest = min(lowest, ahead[n + 1])  # a pause is no cut
            jump = ahead[n + 1] - lowest
            if jump <= CUT:
                continue
        lowest = ahead[n + 1]
        if out and abs(out[-1][2] + jump) < CUT:
            stayed = (k - out[-1][1]) / fps
            if any(stayed <= most and abs(jump - step * round(jump / step)) < 1 for step, most in ((1, 2), (10, 11), (60, 90))):
                out.pop()
                continue
        out.append((j, k, jump))
    return out


def _games(clock: list, at: list[int], fps: float) -> list[tuple[int, int]]:
    """The first and last look of each game. A new one starts where the clock
    has fallen back by two minutes or more, or to its first half minute, and
    runs on from there. A digit that is misread for a while looks like that
    too, so the minute and a half around it is asked: does the clock soon
    jump back up, or was it here before?"""
    out, first, top, many = [], None, 0, int(90 * fps)
    for n, i in enumerate(at):
        now = clock[i]
        if first is None:
            first, top = i, now
        elif (now < top - 120 or now < min(30, top - 20)) and n + 2 < len(at) and all(
                abs(clock[j] - now - (j - i) / fps) <= 1 for j in at[n + 1:n + 3]):
            before = [j for j in at[max(0, n - many):n] if i - j <= many]
            after = [j for j in at[n:n + many] if j - i <= many]
            back_up = sum(clock[j] > top - 5 and clock[j] - now > (j - i) / fps + CUT for j in after)
            here_before = sum(abs(now - clock[j] - (i - j) / fps) <= 1 for j in before)
            if back_up < 5 and here_before < 5:
                out.append((first, at[n - 1]))
                first = i
            if back_up < 5:
                top = now
        elif now <= top + 120 or n + 2 >= len(at) or abs(clock[at[n + 2]] - now) <= 60:
            top = max(top, now)
    return [*out, (first, at[-1])] if at else []


def _rising(readings: list[tuple]) -> list[tuple[int, int, int]]:
    """What a number of one game really was: the path that only goes up and
    agrees with most of its readings (look, value, how sure). Returns (look,
    value from then on, the last look that read what it was before)."""
    seen = Counter(value for _, value, _ in readings)
    values = sorted(value for value, count in seen.items() if count >= 2)
    if not values:
        return []
    joined: list[list] = []  # [first look, value, weight, last look]: equal readings in a row as one
    for i, value, sure in readings:
        if joined and joined[-1][1] == value:
            joined[-1][2] += sure
            joined[-1][3] = i
        else:
            joined.append([i, value, sure, i])
    score, back = [0.0] * len(values), []
    for _, value, weight, _ in joined:
        new, came = [], []
        for n, mine in enumerate(values):
            best, start = score[n], n
            for m in range(max(0, n - 8), n):  # a step up costs a little, a big one more
                stepped = score[m] - 2 - 0.5 * min(12, mine - values[m])
                if stepped > best:
                    best, start = stepped, m
            new.append(best + (weight if mine == value else -weight))
            came.append(start)
        score = new
        back.append(came)
    n, path = max(range(len(values)), key=score.__getitem__), []
    for came in reversed(back):
        path.append(n)
        n = came[n]
    path.reverse()
    out, before, last = [], None, joined[0][0]
    for (first, value, _, end), n in zip(joined, path):
        if value == values[n] != before:  # from the first look that shows it, not from one that shows something else
            out.append((first, value, last))
            before = value
        if value == before:
            last = end
    return out


__all__ = ["DEADLINE", "Board", "Change", "Layout", "Run", "read"]
