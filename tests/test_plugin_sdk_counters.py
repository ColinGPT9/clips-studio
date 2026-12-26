"""clipskitty_sdk.counters: reading a game's score off the screen, and the
drawn scoreboard to test it with (testing.counter_video).

The videos are drawn while the tests run: made-up lettering, no game's
picture. Like every tests/test_plugin_sdk_*.py file, this needs only pytest
and PyYAML and imports nothing from Clips Kitty's engine. What reads a video
skips without FFmpeg.
"""

import os
import random
import shutil
import subprocess
import sys
import time
import tracemalloc
from dataclasses import replace
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SDK = ROOT / "sdk" / "python"
if str(SDK) not in sys.path:
    sys.path.insert(0, str(SDK))

from clipskitty_sdk import _digits, _scoreboard, counters, host, media, read_job, testing  # noqa: E402

FFMPEG, FFPROBE = shutil.which("ffmpeg"), shutil.which("ffprobe")
# One minute: a double kill, a death while the board is covered for a while, and an assist.
SHORT = [(10, "kills"), (10, "left"), (17.5, "kills"), (17.5, "left"), (30, "deaths"), (30, "right", 2), (44, "assists")]
SHORT_READ = [(10, "kills", 0, 1), (10, "left", 0, 1), (17.5, "kills", 1, 2), (17.5, "left", 1, 2),
              (30, "deaths", 0, 1), (30, "right", 0, 2), (44, "assists", 0, 1)]


def _job(tmp_path, video, name="job"):
    """A job as Clips Kitty hands it over, for a plugin that may read the video."""
    manifest = {"id": "example-dev/score", "version": "1.0.0", "permissions": ["video.read", "ffmpeg"]}
    data, said = host.build_job(manifest, video={"path": str(video)}, ffmpeg=FFMPEG, ffprobe=FFPROBE,
                                output_dir=tmp_path / name / "out")
    host.write_job(tmp_path / name, data, said)
    return read_job(tmp_path / name)


def _read(tmp_path, script=SHORT, *, seconds=60, layouts=testing.COUNTER_LAYOUT, **drawn):
    video = testing.counter_video(tmp_path, script, seconds=seconds, **{"fps": 4, **drawn})
    return counters.read(_job(tmp_path, video), layouts)


def _changes(board):
    return sorted((c.t, c.name, c.before, c.after) for c in board.changes)


def _ffmpeg(*args):
    done = subprocess.run([FFMPEG, "-v", "error", "-y", *map(str, args)], capture_output=True, text=True, timeout=120)
    if done.returncode != 0:
        pytest.skip(f"this FFmpeg can't do that: {done.stderr.strip()[-200:]}")


# ---- the drawn board ----------------------------------------------------------------


@pytest.mark.parametrize("drawn", [
    {}, {"size": (1280, 720)}, {"bright": True}, {"size": (1280, 720), "bright": True}, {"clock": 725},
], ids=["1080p", "720p", "bright", "bright-720p", "minute-12"])
def test_every_change_is_found_at_its_time(tmp_path, drawn):
    board = _read(tmp_path, **drawn)
    assert (board.found, board.layout, board.why, board.until) == (True, "the test scoreboard", "", 60.0)
    assert _changes(board) == SHORT_READ
    assert not any(c.hidden for c in board.changes)
    assert board.games == board.seen == [(0.0, 59.5)]
    # The questions a plugin asks.
    assert [(r.start, r.end, r.count, r.hidden, r.times) for r in board.runs("kills", gap=10)] == [
        (10.0, 17.5, 2, False, (10.0, 17.5))]
    assert [r.count for r in board.runs("kills", gap=7)] == [1, 1]
    assert [r.times for r in board.runs("right", gap=5)] == [(30.0, 30.0)]
    assert [board.value("kills", t) for t in (5, 9.9, 10, 17.4, 17.5, 59)] == [0, 0, 1, 1, 2, 2]
    assert board.value("kills", 75) is None
    assert board.clock(20) == drawn.get("clock", 60) + 20 and board.clock(75) is None


@pytest.mark.parametrize("drawn", [
    {"place": (0.2, 0.6), "scale": 0.8, "decoys": True},
    {"size": (1080, 1920), "place": (0.1, 0.7), "scale": 2},
], ids=["smaller-beside-other-clocks", "vertical"])
def test_a_board_somewhere_else_is_found(tmp_path, drawn):
    """A co-stream, black bars or a vertical video: the score is elsewhere and
    another size. The clock beside a countdown and the time of day is the game's."""
    board = _read(tmp_path, **drawn)
    assert board.found, board.why
    assert _changes(board) == SHORT_READ
    assert board.clock(20) == 80


def test_a_place_that_shows_a_part_of_a_number_counts_for_nothing():
    """A box that begins between the digits of 12 reads a clear 2 in every look. The places beside it show the 12."""
    def read(*values):
        return (0.0 if None in values else 1.0, [None if v is None else ((v,), 1.0) for v in values])

    assert counters._whole([read(2, 3, 4, 4), read(12, 13, 14, 14), read(1, 1, 1, 1)]) == [0.0, 1.0, 0.0]
    assert counters._whole([read(9, 9, 9, 9), read(9, 9, 19, 19)]) == [0.0, 1.0]  # cut off only from the tenth on
    assert counters._whole([read(2, 3, 4, 4), read(2, 3, 4, 4), read(None, None, None, None)]) == [1.0, 1.0, 0.0]
    assert counters._whole([read(12, 12, 12), read(5, 5, 5)]) == [1.0, 1.0]  # another number is no part


def test_the_numbers_of_a_board_have_one_size():
    """The word beside a score reads as a digit at one size, where another number can't be read at all."""
    kda = [0, 0, 1, 1, 0, 1, 1, 1, 0.2, 1, 1]
    left = [0, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0]
    right = [0, 0, 0.9, 0, 0, 0, 1, 0, 0, 0, 0]  # the word, four sizes away
    assert counters._together({"kda": kda, "left": left, "right": right}) == {"kda": 2, "left": 2, "right": 2}
    # A number that isn't clear at that size, but is just beside it. Further away it is not looked for.
    assert counters._together({"kda": [0, 0, 0, 0, 1, 0, 0, 1, 1, 0, 0], "left": left, "gold": left})["kda"] == 4
    assert counters._together({"kda": [0] * 7 + [1, 1, 0, 0], "left": left, "gold": left})["kda"] < 7


@pytest.mark.parametrize("at, rows, reads", [
    (2, (13, 27), lambda real: 5),  # the small "s" of "vs" is always there and always a 5
    (6, (9, 31), lambda real: real % 10),  # the box begins between the two digits
], ids=["a word beside it", "half of the number"])
def test_what_reads_best_at_a_moved_place_can_be_the_wrong_thing(monkeypatch, at, rows, reads):
    """The score, 11 to 14, reads in 19 of 20 looks at its own place, and something else reads in all of them at another."""
    layout = counters.Layout("two scores", clock="0.5,0,0.05,0.05", numbers={"left": "0.4,0,0.05,0.05", "right": "0.6,0,0.05,0.05"})
    places = [{name: _digits.Box(place, 0, 40, 20) for name in layout.numbers} for place in range(15)]
    looks = [[(name, i) for _ in places for name in layout.numbers] for i in range(80)]

    def settle(box, name, looks, digits):
        fits = {("left", 7): ((9, 31), 0.95), ("right", 7): ((9, 31), 0.95), ("right", at): (rows, 1.0)}.get((name, box.x))
        return (replace(box, rows=fits[0]), fits[1]) if fits else (box, 0.0)

    def read_number(look, box, parts):
        name, i = look
        real = 11 + i // 20
        return ((reads(real) if (name, box.x) == ("right", at) else real,), 1.0)

    monkeypatch.setattr(counters, "settle", settle)
    monkeypatch.setattr(counters, "read_number", read_number)
    clock = _digits.Teacher(_digits.Box(0, 0, 40, 20, rows=(9, 31)), 5, 80, [[i // 2 for i in range(80)]])
    watch = counters._Watch(None, (0.0, 0.8))
    monkeypatch.setattr(watch, "check", lambda: None)
    sight = counters._numbers(layout, places, [clock], [looks], 0, watch)
    assert {name: box.x for name, box in sight.boxes.items()} == {"left": 7, "right": 7}


def test_a_seven_is_no_slash(tmp_path):
    board = _read(tmp_path, [(8, "kills", 6), (20, "kills"), (28, "deaths", 7), (36, "assists", 17), (44, "kills")], size=(1280, 720))
    assert _changes(board) == [(8, "kills", 0, 6), (20, "kills", 6, 7), (28, "deaths", 0, 7), (36, "assists", 0, 17),
                               (44, "kills", 7, 8)]


def test_a_score_over_99_is_read_whole(tmp_path):
    """The hundredth point is a third digit: 95, 99, 101, 112, 120 are no 9 and no 10, 11 and 12."""
    script = [(1, "left", 95), (12, "left", 4), (20, "left", 2), (28, "left"), (36, "left", 10), (44, "left", 8), (30, "right", 125)]
    board = _read(tmp_path, script, layouts=testing.COUNTER_LAYOUT)
    assert board.why == "" and [(c.t, c.after) for c in board.changes if c.name == "left" and c.t > 5] == [
        (12, 99), (20, 101), (28, 102), (36, 112), (44, 120)]
    assert board.value("right", 40) == 125


def test_a_covered_board_and_a_second_game(tmp_path):
    script = [(20, "kills"), (26, "hide"), (34, "kills", 3), (46, "show"), (62, "new game"), (70, "kills"), (74, "kills")]
    board = _read(tmp_path, script, seconds=90)
    assert _changes(board) == [(20, "kills", 0, 1), (46, "kills", 1, 4), (70, "kills", 0, 1), (74, "kills", 1, 2)]
    assert [c.hidden for c in board.changes] == [False, True, False, False]
    assert board.games == [(0.0, 61.5), (62.0, 89.5)]
    assert board.seen == [(0.0, 25.5), (46.0, 89.5)]
    # Three kills nobody saw are never a triple somebody could call one.
    assert [(r.count, r.hidden) for r in board.runs("kills", gap=30)] == [(4, True), (2, False)]
    assert board.clock(35) is None and board.value("kills", 35) == 1  # what it was before
    assert board.value("kills", 61) == 4 and board.value("kills", 63) == 0


def test_the_layout_that_fits_is_taken(tmp_path):
    empty = counters.Layout("another view", clock="0.05,0.8,0.05,0.03", numbers={"score": "0.12,0.8,0.05,0.03"})
    board = _read(tmp_path, layouts=[empty, testing.COUNTER_LAYOUT])
    assert board.layout == "the test scoreboard" and _changes(board) == SHORT_READ
    # A number that isn't where the layout says is named, and the others are read.
    known = testing.COUNTER_LAYOUT
    half = counters.Layout("half", clock=known.clock, numbers={"left": known.numbers["left"], "gold": "0.05,0.8,0.05,0.03"})
    board = _read(tmp_path, layouts=half)
    assert board.found and board.why == "These numbers couldn't be read: gold"
    assert [c.after for c in board.changes] == [1, 2] and board.value("gold", 30) is None


def test_a_wrong_name_is_an_error_and_not_an_empty_answer(tmp_path):
    other = counters.Layout("another view", clock="0.05,0.8,0.05,0.03", numbers={"gold": "0.12,0.8,0.05,0.03"})
    for drawn in ({}, {"seconds": 40}):  # a board that was read, and one that wasn't
        board = _read(tmp_path, layouts=[testing.COUNTER_LAYOUT, other], **drawn)
        for ask, more in ((board.runs, 10), (board.value, 20)):
            with pytest.raises(ValueError, match=r'no number "kill" in your layouts, only .*kills.*gold'):
                ask("kill", more)
        # A number of the layout that wasn't the one on the screen is no mistake.
        assert board.runs("gold", gap=10) == [] and board.value("gold", 20) is None


def test_the_example_at_the_top_of_the_module(tmp_path):
    """Run as printed, but for where the score is. Kills in the first seconds, a real double, and three nobody saw."""
    lines = counters.__doc__.split("def main(job):")[1].split("\nA Layout says")[0]
    names = {"counters": counters, "signals": __import__("clipskitty_sdk.signals", fromlist=["signals"]),
             "MY_GAME": testing.COUNTER_LAYOUT}
    exec("def main(job):" + lines.replace("\n    ", "\n"), names)
    script = [(4, "kills"), (7, "kills"), (30, "hide"), (40, "kills", 3), (45, "show")]
    job = _job(tmp_path, testing.counter_video(tmp_path, script, seconds=120, fps=4))
    names["main"](job)
    assert [(m["start"], m["end"], m["reason"]) for m in job.ranges] == [(0.0, 12.0, "2 kills")]


def test_the_example_that_compares_two_numbers():
    lines = counters.__doc__.split("for you to compare:\n")[1].split("\nTheir times")[0]
    clock = [600 + i // 2 for i in range(200)]
    looks = {"kills": [(1 + (i >= 40) + (i >= 100), 1.0) for i in range(200)], "deaths": [(0 + (i >= 108), 1.0) for i in range(200)]}
    names = {"board": counters._board(clock, looks, 2.0), "trades": []}
    exec("if True:" + lines.replace("...  ", "trades.append(kill.t)  "), names)
    assert names["trades"] == [50.0]


# ---- videos that were cut, and clocks that count down -------------------------------------


def _cut(video, start, end):
    """The same video without what is between `start` and `end` seconds."""
    out = video.with_name("cut.mp4")
    _ffmpeg("-i", video, "-vf", f"select='lt(t,{start})+gte(t,{end})',setpts=N/4/TB", "-r", "4", "-c:v", "mpeg4", "-q:v", "3", out)
    return out


def test_kills_that_were_cut_out_are_no_multikill(tmp_path):
    script = [(20, "kills"), (70, "kills"), (80, "kills"), (90, "kills"), (125, "kills"), (131, "kills")]
    video = _cut(testing.counter_video(tmp_path, script, seconds=170, fps=4), 60, 120)
    board = counters.read(_job(tmp_path, video), testing.COUNTER_LAYOUT)
    assert [(c.t, c.before, c.after, c.hidden) for c in board.changes] == [
        (20, 0, 1, False), (60, 1, 4, True), (65, 4, 5, False), (71, 5, 6, False)]
    # The double kill right after the cut was seen, and stays one.
    assert [(r.start, r.count, r.hidden) for r in board.runs("kills", gap=10)] == [(20, 1, False), (60, 3, True), (65, 2, False)]


def test_a_kill_on_each_side_of_a_cut_is_no_double(tmp_path):
    video = testing.counter_video(tmp_path, [(57, "kills"), (123, "kills")], seconds=170, fps=4)
    board = counters.read(_job(tmp_path, _cut(video, 60, 120)), testing.COUNTER_LAYOUT)
    assert [(c.t, c.hidden) for c in board.changes] == [(57, False), (63, False)]
    assert [r.count for r in board.runs("kills", gap=10)] == [1, 1]


def test_a_kill_right_before_a_cut_does_not_take_the_next_ones_with_it(tmp_path):
    """The fifth kill is on the screen for a quarter of a second, the sixth and seventh are cut out."""
    script = [(1, "kills", 4), (40, "kills"), (60, "kills"), (70, "kills"), (100, "kills")]
    video = _cut(testing.counter_video(tmp_path, script, seconds=150, fps=4), 40.25, 80)
    board = counters.read(_job(tmp_path, video), testing.COUNTER_LAYOUT)
    assert [run for run in board.runs("kills", gap=10) if run.count > 1 and run.start > 5 and not run.hidden] == []
    assert board.value("kills", 39) == 4 and board.value("kills", 45) == 7


def _pieces(tmp_path, *, length, every, count):
    """A drawn game of which `length` seconds are kept every `every` seconds, from second 1 on."""
    script = [(t, "kills") for t in range(5, every * count, 31)]
    video = testing.counter_video(tmp_path, script, seconds=1 + every * count, fps=4)
    _ffmpeg("-i", video, "-vf", f"select='gte(t,1)*lt(mod(t-1,{every}),{length})',setpts=N/4/TB", "-r", "4", "-c:v", "mpeg4",
            "-q:v", "3", tmp_path / "pieces.mp4")
    return counters.read(_job(tmp_path, tmp_path / "pieces.mp4"), testing.COUNTER_LAYOUT)


def test_pieces_too_short_to_learn_from_teach_nothing_wrong(tmp_path):
    """Nine and a half seconds from 1 to 0, again and again: the tens change
    ten seconds apart, but what stands between them isn't 0 to 9."""
    board = _pieces(tmp_path, length=9.5, every=40, count=10)
    assert (board.found, board.why, board.changes) == (False, counters.UNCLEAR, [])


def test_pieces_long_enough_are_read(tmp_path):
    board = _pieces(tmp_path, length=20, every=43, count=7)
    assert board.found and board.why == "" and [board.clock(t) for t in (0, 19, 20, 40)] == [61, 80, 104, 147]


@pytest.mark.parametrize("time", [lambda s: 1500 - s, lambda s: 100 - s % 100], ids=["one-countdown", "rounds"])
@pytest.mark.parametrize("drawn", [{}, {"place": (0.2, 0.6), "scale": 0.8}], ids=["in-place", "elsewhere"])
def test_a_clock_that_counts_down_says_so(tmp_path, monkeypatch, time, drawn):
    monkeypatch.setattr(_scoreboard, "_time", lambda s, real=_scoreboard._time: real(time(s)))
    board = _read(tmp_path, [(t, "kills") for t in range(15, 300, 20)], seconds=300, clock=0, **drawn)
    assert (board.found, board.why, board.changes) == (False, counters.COUNTS_DOWN, [])


def test_short_rounds_are_games_of_their_own(tmp_path):
    script = [(10, "kills"), (16, "kills"), (40, "new game"), (55, "kills"), (61, "kills"), (100, "new game"), (112, "kills")]
    board = _read(tmp_path, script, seconds=130)
    assert _changes(board) == [(10, "kills", 0, 1), (16, "kills", 1, 2), (55, "kills", 0, 1), (61, "kills", 1, 2), (112, "kills", 0, 1)]
    assert [start for start, _ in board.games] == [0, 40, 100]


# ---- other videos ---------------------------------------------------------------------


@pytest.mark.parametrize("drawn, why", [
    ({"clock": None}, counters.NO_CLOCK),
    ({"size": (854, 480)}, "The video is too small to read (480p; 720p or more works)"),
    ({"seconds": 40}, "The video is too short: reading its score needs about a minute"),
], ids=["no-clock", "480p", "40-seconds"])
def test_nothing_found_is_an_answer(tmp_path, drawn, why):
    board = _read(tmp_path, **drawn)
    assert (board.found, board.layout, board.why) == (False, "", why)
    assert board.changes == board.games == board.seen == board.runs("kills", gap=10) == []
    assert board.value("kills", 10) is None and board.clock(10) is None


def test_a_video_ffmpeg_cannot_read_is_an_error(tmp_path):
    if not FFMPEG:
        pytest.skip("needs FFmpeg")
    (tmp_path / "broken.mp4").write_bytes(b"not a video" * 100)
    with pytest.raises(media.MediaError):
        counters.read(_job(tmp_path, tmp_path / "broken.mp4"), testing.COUNTER_LAYOUT)


@pytest.mark.parametrize("fps", ["30", "60", "30000/1001"])
def test_times_hold_at_every_frame_rate(tmp_path, fps):
    """The same board with 30, 60 or 29.97 pictures a second, packed the way recordings are."""
    video = testing.counter_video(tmp_path, SHORT, seconds=60, fps=4, size=(1280, 720))
    _ffmpeg("-i", video, "-r", fps, "-c:v", "libx264", "-preset", "ultrafast", "-bf", "3", "-crf", "20", tmp_path / "packed.mp4")
    board = counters.read(_job(tmp_path, tmp_path / "packed.mp4"), testing.COUNTER_LAYOUT)
    assert [c[1:] for c in _changes(board)] == [c[1:] for c in SHORT_READ]
    assert all(abs(got[0] - drawn[0]) <= 0.5 for got, drawn in zip(_changes(board), SHORT_READ))


def test_a_turned_video(tmp_path):
    """A phone's upright video is stored lying down with "turn me": regions are of the upright picture."""
    video = testing.counter_video(tmp_path, SHORT, seconds=60, fps=4)
    _ffmpeg("-i", video, "-vf", "transpose=1", "-c:v", "mpeg4", "-q:v", "3", tmp_path / "lying.mp4")
    _ffmpeg("-display_rotation", "90", "-i", tmp_path / "lying.mp4", "-c", "copy", tmp_path / "turned.mp4")
    job = _job(tmp_path, tmp_path / "turned.mp4")
    info = media.probe(job)
    assert (info.width, info.height) == (1920, 1080)
    assert _changes(counters.read(job, testing.COUNTER_LAYOUT)) == SHORT_READ


def test_a_video_that_ends_before_it_says(tmp_path):
    """A download that broke off: what is there is read."""
    video = testing.counter_video(tmp_path, SHORT, seconds=90, fps=4)
    _ffmpeg("-i", video, "-c", "copy", tmp_path / "whole.mkv")
    data = (tmp_path / "whole.mkv").read_bytes()
    (tmp_path / "cut.mkv").write_bytes(data[:len(data) * 2 // 3])
    job = _job(tmp_path, tmp_path / "cut.mkv")
    assert media.probe(job).duration == pytest.approx(90, abs=1)
    board = counters.read(job, testing.COUNTER_LAYOUT)
    assert board.found and 50 < board.until < 70
    assert _changes(board) == SHORT_READ


# ---- time, progress and memory --------------------------------------------------------------


def test_it_stops_before_the_app_would_stop_it(tmp_path, monkeypatch):
    video = testing.counter_video(tmp_path, SHORT, seconds=60, fps=4)
    job = _job(tmp_path, video)
    # No time at all: an answer, at once.
    monkeypatch.setenv(counters.DEADLINE, str(time.monotonic() - 1))
    board = counters.read(job, testing.COUNTER_LAYOUT)
    assert not board.found and board.why == "There was no time to find the score"
    # The time is over in the middle of the reading: what there is by then, and how far that is.
    looks = []
    monkeypatch.setenv(counters.DEADLINE, str(time.monotonic() + 100_000))
    monkeypatch.setattr(counters, "read_clock", lambda rgb, box, real=counters.read_clock: looks.append(1) or real(rgb, box))
    monkeypatch.setattr(counters._Watch, "late", lambda self: len(looks) > 70)
    board = counters.read(job, testing.COUNTER_LAYOUT)
    assert board.found and board.why == f"There was only time to read the first {int(board.until)} seconds of the video"
    assert 35 <= board.until <= 41 and _changes(board) == SHORT_READ[:6]


@pytest.mark.parametrize("looks", [0, 5, 30, 100])
def test_the_time_is_looked_at_while_the_score_is_searched(tmp_path, monkeypatch, looks):
    """However far the search is: once the time is over, nothing more is read."""
    job, asked, read = _job(tmp_path, testing.counter_video(tmp_path, SHORT, seconds=60, fps=4)), [], []
    monkeypatch.setattr(counters._Watch, "late", lambda self: asked.append(1) or len(asked) > looks)
    monkeypatch.setattr(counters, "_read_all", lambda *_: read.append(1))
    board = counters.read(job, testing.COUNTER_LAYOUT)
    assert board.why == "There was no time to find the score" and not read and len(asked) == looks + 1


def test_a_length_of_time_in_words():
    assert [counters._length(s) for s in (37.5, 60, 754, 3600, 3905)] == ["37 seconds", "1 min", "12 min", "1 h 0 min", "1 h 5 min"]


def test_two_minutes_are_kept_for_the_plugin(monkeypatch):
    for left, kept in ((3600, 120), (100, 25)):  # and a quarter of a short time
        monkeypatch.setenv(counters.DEADLINE, str(time.monotonic() + left))
        assert counters._Watch(None, (0, 1)).stop - time.monotonic() == pytest.approx(left - kept, abs=1)
    monkeypatch.delenv(counters.DEADLINE)  # run by hand: no limit
    assert not counters._Watch(None, (0, 1)).late()


def test_progress_stays_in_the_range_asked(tmp_path, monkeypatch):
    video = testing.counter_video(tmp_path, SHORT, seconds=60, fps=4)
    job, said = _job(tmp_path, video), []
    monkeypatch.setattr(job, "progress", lambda share, message="": said.append((share, message)))
    counters.read(job, testing.COUNTER_LAYOUT, progress=(0.2, 0.6))
    shares = [share for share, _ in said]
    assert shares == sorted(shares) and 0.2 <= shares[0] < 0.25 and 0.55 < shares[-1] <= 0.6
    assert {message for _, message in said} == {"Looking for the score", "Reading the score"}


def test_ten_hours_fit_in_memory(monkeypatch):
    """Two looks a second for ten hours, without a video: 72,000 looks at three numbers."""
    region, info = media.Region(0, 0, 0.1, 0.1), media.VideoInfo(1920, 1080, 60.0, 36000.0)
    layout = counters.Layout("long", clock=region, numbers={"kills/deaths/assists": region})
    box = counters._box(info, region)
    sight = counters._Sight(layout, counters.Teacher(box, 9, 99, []), {"kills/deaths/assists": box}, [], 1.0)
    pixels = bytes(box.wide * box.tall * 3)
    monkeypatch.setattr(counters, "_looks", lambda *_: ([(i, pixels[:]), (i, pixels[:])] for i in range(72000)))
    # Games of 40 minutes; a kill every 100 seconds.
    monkeypatch.setattr(counters, "read_clock", lambda look, box: look[0] // 2 % 2400)
    monkeypatch.setattr(counters, "read_number", lambda look, box, parts: ((look[0] // 2 % 2400 // 100, 3, 12), 0.9))
    watch = counters._Watch(type("Job", (), {"progress": lambda *_: None})(), (0, 1))
    tracemalloc.start()
    try:
        board = counters._read_all(None, info, sight, 2.0, watch)
        most = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert len(board.games) == 15 and len(board.changes) == 15 * 23
    assert most < 100e6, f"{most / 1e6:.0f} MB"


# ---- the numbers behind it, without a video ----------------------------------------------


def _numbers_of(values):
    """The changes read from these values, one a half second, beside a clock that runs from 0:00."""
    board = counters._board([i // 2 for i in range(len(values))], {"n": [v if v is None else (v, 1.0) for v in values]}, 2.0)
    return [(c.t, c.before, c.after, c.hidden) for c in board.changes]


def test_a_number_only_goes_up():
    assert _numbers_of([3] * 10 + [4] * 10) == [(5.0, 3, 4, False)]
    assert _numbers_of([3] * 10 + [8, 8] + [3] * 10 + [4] * 10) == [(11.0, 3, 4, False)]  # misread twice
    assert _numbers_of([3] * 10 + [4] + [3] * 10) == []  # misread once
    assert _numbers_of([3] * 10 + [None] * 4 + [4] * 10) == [(7.0, 3, 4, False)]  # unread for a moment
    assert _numbers_of([3] * 10 + [None] * 20 + [4] * 10) == [(15.0, 3, 4, True)]  # and for ten seconds
    assert _numbers_of([None] * 30) == []


@pytest.mark.parametrize("count", [2, 3, 4, 40])
def test_a_scoreboard_with_few_places_left_at_the_edge_of_the_picture(count):
    clear = {"left": [0.1] * count, "right": [0.1] * count}
    clear["left"][count // 2] = clear["right"][count // 2] = 0.9
    assert counters._together(clear) == {"left": count // 2, "right": count // 2}
    first = {"left": [0.9] + [0.1] * (count - 1)}
    assert (counters._together(first)["left"] == 0) == (count == 2)  # the first only when nothing lies between


def test_a_score_that_is_hard_to_read_says_so():
    looks = {"n": [(1, 1.0)] * 400}
    assert counters._board([i // 2 for i in range(400)], looks, 2.0).why == ""
    board = counters._board([None if i % 5 == 0 else i // 2 for i in range(400)], looks, 2.0)
    assert board.found and board.why == counters.HARD
    # The clock is clear, and one of the numbers is not.
    looks["m"] = [None if i % 5 == 0 else (1, 1.0) for i in range(400)]
    assert counters._board([i // 2 for i in range(400)], looks, 2.0).why == counters.HARD


def test_a_score_that_leaves_its_place_for_good_says_from_when_on():
    """The streamer changes the scene, and the score is somewhere else from then on."""
    def why(looks, gone):
        return counters._board([i // 2 for i in range(looks)] + [None] * gone, {"n": [(1, 1.0)] * (looks + gone)}, 2.0).why

    assert why(1500, 240) == "The score was not at this place any more after 12 min, so nothing was read from there on"
    assert why(1500, 100) == ""  # the last words of a stream, after the game
    hard = counters._board([i // 2 for i in range(400)] + [None] * 200, {"n": [None if i % 5 == 0 else (1, 1.0) for i in range(600)]}, 2.0)
    assert hard.why.startswith(counters.HARD + ". The score was not at this place any more after 3 min")


def test_points_all_the_time_for_ten_hours():
    """A point every second: read as they are, soon, and in little memory."""
    looks = {name: [(i // 2, 1.0) for i in range(72000)] for name in ("home", "guests")}
    clock = [i // 2 for i in range(72000)]
    tracemalloc.start()
    try:
        began = time.monotonic()
        board = counters._board(clock, looks, 2.0)
        took, most = time.monotonic() - began, tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert len(board.changes) == 2 * 35999 and board.why == ""
    assert took < 60 and most < 100e6, f"{took:.0f} s, {most / 1e6:.0f} MB"


def test_a_number_whose_readings_do_not_go_up_is_not_told():
    """Too fast to be seen twice, or misread: more than a few readings that can't be true, and `why` says it."""
    clock, right = [600 + i // 2 for i in range(400)], [(i // 100, 1.0) for i in range(400)]
    assert counters._board(clock, {"n": [(i // 2, 1.0) for i in range(400)]}, 2.0).why == ""  # one a second is slow enough
    fast = counters._board(clock, {"n": [(i, 1.0) for i in range(400)], "m": right}, 2.0)  # two a second: none is seen twice
    assert fast.why == "These numbers couldn't be read: n" and fast.value("n", 50) is None
    assert {change.name for change in fast.changes} == {"m"}
    alone = counters._board(clock, {"n": [(i, 1.0) for i in range(400)]}, 2.0)
    assert (alone.found, alone.why, alone.changes) == (False, counters.NO_NUMBERS, [])
    some = counters._board(clock, {"n": [(7 if i % 5 == 0 else i // 100, 1.0) for i in range(400)]}, 2.0)
    assert some.why == counters.FAST and [c.after for c in some.changes] == [1, 2, 3]


def test_a_clock_that_is_no_game_clock_counts_for_nothing():
    looks = {"n": [(1, 1.0)] * 40}
    assert not counters._board([None] * 40, looks, 2.0).found
    assert not counters._board([(i * 37) % 900 for i in range(40)], looks, 2.0).found


def test_a_replay_is_not_a_new_game_and_a_new_game_is():
    def games(*clocks):
        clock = [t for start, looks in clocks for t in (start + i // 2 for i in range(looks))]
        return counters._board(clock, {"n": [(1, 1.0)] * len(clock)}, 2.0).games

    assert games((600, 200), (640, 40), (700, 100)) == [(0.0, 169.5)]  # a minute back
    assert games((1500, 200), (5, 100)) == [(0.0, 99.5), (100.0, 149.5)]
    assert games((0, 180), (0, 200)) == [(0.0, 89.5), (90.0, 189.5)]  # a round of a minute and a half, and the next
    assert games((60, 80), (0, 200)) == [(0.0, 39.5), (40.0, 139.5)]


def _joined(*parts, gap=10):
    """The runs of a number that goes up at the start of each part but the first: (what the clock shows, looks)."""
    clock = [start + i // 2 for start, looks in parts for i in range(looks)]
    values = [(n, 1.0) for n, (_, looks) in enumerate(parts) for _ in range(looks)]
    board = counters._board(clock, {"n": values}, 2.0)
    return [(run.count, run.hidden) for run in board.runs("n", gap=gap)]


def test_seconds_that_were_cut_out_count():
    assert _joined((600, 20), (610, 10), (615, 20)) == [(2, False)]  # five seconds apart, no cut
    assert _joined((600, 20), (610, 10), (618, 20)) == [(2, False)]  # three seconds cut out between them: eight apart
    assert _joined((600, 20), (610, 10), (618, 20), gap=7) == [(1, False), (1, False)]
    assert _joined((600, 20), (610, 10), (660, 20)) == [(1, False), (1, True)]
    assert _joined((900, 20), (910, 10), (840, 20)) == [(1, False), (1, True)]  # and a clock that falls back


def _two_teams(clock, blue, red):
    """A board on which each team's number goes up at the given looks."""
    looks = {name: [(sum(i >= up for up in ups), 1.0) for i in range(len(clock))] for name, ups in (("blue", blue), ("red", red))}
    return counters._board(clock, looks, 2.0)


def test_the_kills_of_both_teams_make_one_fight():
    board = _two_teams([600 + i // 2 for i in range(200)], blue=(40, 48), red=(44, 48, 120))
    assert [(r.start, r.end, r.count, r.times) for r in board.runs(("blue", "red"), gap=5)] == [
        (20.0, 24.0, 4, (20.0, 22.0, 24.0, 24.0)), (60.0, 60.0, 1, (60.0,))]
    assert board.runs(["red"], gap=5) == board.runs("red", gap=5)
    board._names = ("blue", "red")  # as read() leaves it
    with pytest.raises(ValueError, match='no number "green" in your layouts, only blue, red'):
        board.runs(("blue", "green"), gap=5)


def test_a_cut_keeps_two_fights_apart_whoever_made_the_kills():
    clock = [600 + i // 2 for i in range(60)] + [700 + i // 2 for i in range(60)]  # 70 seconds are cut out after half a minute
    board = _two_teams(clock, blue=(50, 72), red=(54, 76))
    assert [(r.start, r.end, r.count, r.hidden) for r in board.runs(("blue", "red"), gap=13)] == [(25.0, 27.0, 2, False), (36.0, 38.0, 2, False)]
    assert board.apart(25.0, 27.0) == board.apart(27.0, 25.0) == 2.0
    assert board.apart(27.0, 36.0) == board.apart(36.0, 27.0) == pytest.approx(9 + 70, abs=1)  # the clock shows whole seconds


def test_two_numbers_that_go_up_in_one_look_are_no_time_apart_even_beside_a_cut():
    clock = [600 + i // 2 for i in range(60)] + [700 + i // 2 for i in range(60)]
    board = _two_teams(clock, blue=(60,), red=(60,))
    assert board.apart(30.0, 30.0) == 0.0
    assert [(r.count, r.hidden) for r in board.runs(("blue", "red"), gap=5)] == [(2, True)]


def _seen_as(clock, values, name="n"):
    board = counters._board(clock, {name: [v if v is None else (v, 1.0) for v in values]}, 2.0)
    return [(c.t, c.before, c.after, c.hidden) for c in board.changes], [(r.count, r.hidden) for r in board.runs(name, gap=10)]


def test_a_change_seen_once_before_a_cut_is_not_joined_with_what_was_cut_out():
    clock = [600 + i // 2 for i in range(21)] + [700 + i // 2 for i in range(20)]
    # The five is there in one look; the six was made in the part that is missing, or while the score was covered.
    assert _seen_as(clock, [4] * 20 + [5] + [6] * 20) == ([(10.5, 4, 6, True)], [(2, True)])
    covered = [600 + i // 2 if i < 21 or i > 40 else None for i in range(60)]
    assert _seen_as(covered, [4] * 20 + [5] + [None] * 20 + [6] * 19) == ([(20.5, 4, 6, True)], [(2, True)])
    # The clock can't be read yet in the first looks after the cut, but the score can.
    clock[21:23] = [None, None]
    assert _seen_as(clock, [4] * 21 + [6] * 20) == ([(10.5, 4, 6, True)], [(2, True)])
    assert _seen_as(clock, [4] * 15 + [5] * 6 + [6] * 20)[1] == [(1, False), (1, True)]


def test_a_real_double_beside_a_cut_stays_one():
    clock = [600 + i // 2 for i in range(30)] + [700 + i // 2 for i in range(30)]
    assert _seen_as(clock, [4] * 10 + [5] * 8 + [6] * 42)[1] == [(2, False)]
    assert _seen_as(clock, [4] * 35 + [5] * 8 + [6] * 17)[1] == [(2, False)]


def test_games_cut_at_random_never_give_a_run_that_was_not_seen():
    """Two hundred made-up games, cut anywhere. What is said to be in view was in view."""
    runs = 0
    for seed in range(200):
        rng = random.Random(seed)
        kills = sorted(rng.randrange(20, 1100) / 2 for _ in range(60))
        kept, t = [], 0.0
        while t < 560:
            end = t + rng.randrange(8, 80) / 2
            kept += [t + i / 2 for i in range(int((end - t) * 2))]
            t = end + rng.randrange(14, 160) / 2
        values = [sum(k <= t for k in kills) for t in kept]
        clock = [None if rng.random() < 0.1 else 300 + int(t) for t in kept]
        board = counters._board(clock, {"n": [(v, 1.0) for v in values]}, 2.0)
        for run in board.runs("n", gap=10):
            if run.count > 1 and not run.hidden:
                first, last = max(1, round(run.start * 2) - 12), round(run.end * 2)
                seen = sum(values[i] - values[i - 1] for i in range(first, last + 1) if kept[i] - kept[i - 1] < 1)
                assert seen >= run.count, (seed, run)
                runs += 1
    assert runs > 500


def test_a_part_shown_faster_counts_as_the_seconds_of_the_game():
    """Three times as fast: six looks a second apart in the video's time are nine seconds of the game."""
    clock = [600 + i // 2 for i in range(20)] + [610 + 3 * i // 2 for i in range(60)] + [700 + i // 2 for i in range(20)]
    values = [1 + (i >= 30) + (i >= 48) for i in range(100)]  # 9 seconds apart in the video, 27 in the game
    assert _seen_as(clock, values)[1] == [(1, False), (1, False)]
    # A game that is paused, or shown slower, isn't cut.
    paused = [600 + i // 2 for i in range(20)] + [610] * 40 + [610 + i // 2 for i in range(40)]
    assert _seen_as(paused, [1 + (i >= 18) + (i >= 64) for i in range(100)])[0] == [(9.0, 1, 2, False), (32.0, 2, 3, False)]
    assert counters._board(paused, {"n": [(1, 1.0)] * 100}, 2.0)._cuts == []


def test_digits_learned_wrong_do_not_count_up():
    clock = [600 + i // 2 for i in range(400)]
    assert _digits._counts_up([clock])
    assert _digits._counts_up([[600 + 47 * n + i // 2 for i in range(12)] for n in range(40)])  # pieces of six seconds
    one_less = [int(str(now)[:-2] + "".join(str((int(d) - 1) % 10) for d in str(now)[-2:])) for now in clock]
    assert not _digits._counts_up([one_less])
    assert not _digits._counts_up([[now + 2 if now % 10 == 7 else now for now in clock]])  # a 7 taken for a 9
    # Half of the video eight times as fast is no fault of the digits.
    assert _digits._counts_up([clock[:200], [700 + 4 * i for i in range(200)]])


def test_a_clock_whose_first_digit_is_unclear_is_not_read():
    """"?2:34" is no 2:34."""
    ten = {d: [float(n == d) for n in range(10)] + [0.6] for d in range(10)}
    digits, unclear = _digits._Digits(ten), [0.3] * 10 + [0.6]

    def read(*shapes):
        marks = [_digits._Mark(n * 8, n * 8 + 6, None if s == ":" else ten.get(s, unclear), s == ":") for n, s in enumerate(shapes)]
        return digits.clock(marks, 10)

    assert read(1, 2, ":", 3, 4) == 754 and read(2, ":", 3, 4) == 154
    assert read("?", 2, ":", 3, 4) is None and read(1, 2, ":", 3, "?") is None


def test_a_digit_misread_for_a_while_is_not_a_new_game():
    clock = [600 + i // 2 for i in range(1000)]
    for i in range(300, 420):  # a minute as "18:" for "12:", and one as "03:" for "13:"
        clock[i] += 360
    for i in range(500, 620):
        clock[i] -= 600
    board = counters._board(clock, {"n": [(1 + (i > 290) + (i > 305), 1.0) for i in range(1000)]}, 2.0)
    assert board.games == [(0.0, 499.5)]
    assert [(run.count, run.hidden) for run in board.runs("n", gap=10)] == [(2, False)]


def test_a_layout_says_what_is_wrong_with_it():
    layout = counters.Layout("mine", clock="0.9,0,0.1,0.1", numbers={"kills / deaths": (0.1, 0.1, 0.1, 0.1), "gold": "0,0,0.1,0.1"})
    assert layout.names == ["kills", "deaths", "gold"]
    assert layout.clock == media.Region(0.9, 0, 0.1, 0.1) and layout.numbers["gold"] == media.Region(0, 0, 0.1, 0.1)
    with pytest.raises(ValueError, match="needs at least one number"):
        counters.Layout("mine", clock="0,0,0.1,0.1", numbers={})
    with pytest.raises(ValueError, match="names of their own, not kills, kills"):
        counters.Layout("mine", clock="0,0,0.1,0.1", numbers={"kills/kills": "0,0,0.1,0.1"})
    with pytest.raises(ValueError, match="past the edge"):
        counters.Layout("mine", clock="0.95,0,0.1,0.1", numbers={"score": "0,0,0.1,0.1"})
    with pytest.raises(ValueError, match="at least one Layout"):
        counters.read(None, [])
    with pytest.raises(ValueError, match="fps must be 1 or more"):
        counters.read(None, [layout], fps=0.5)


def test_counter_video_says_what_a_script_may_hold(tmp_path):
    if not FFMPEG:
        pytest.skip("needs FFmpeg")
    for line in ((5, "gold"), (5,), (5, "kills", 1, 2)):
        with pytest.raises(ValueError, match="a line of the script is"):
            testing.counter_video(tmp_path, [line], seconds=5)
    for what, most in (("left", 999), ("kills", 99)):  # what the board has no room for is not drawn cut off
        with pytest.raises(ValueError, match=f'"{what}" is {most + 1} at 2 seconds, and the test scoreboard has room for {most} at most'):
            testing.counter_video(tmp_path, [(1, what, most), (2, what)], seconds=5)
    (tmp_path / "plugin").mkdir()
    (tmp_path / "plugin" / "clipskitty.yaml").write_text("id: a/b\n", encoding="utf-8")
    with pytest.raises(ValueError, match="inside a plugin's folder"):
        testing.counter_video(tmp_path / "plugin", [])
    assert os.listdir(tmp_path) == ["plugin"]
