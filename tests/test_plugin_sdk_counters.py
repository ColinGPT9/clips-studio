"""clipskitty_sdk.counters: reading a game's score off the screen, and the
drawn scoreboard to test it with (testing.counter_video).

The videos are drawn while the tests run: made-up lettering, no game's
picture. Like every tests/test_plugin_sdk_*.py file, this needs only pytest
and PyYAML and imports nothing from Clips Kitty's engine. What reads a video
skips without FFmpeg.
"""

import os
import shutil
import subprocess
import sys
import time
import tracemalloc
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SDK = ROOT / "sdk" / "python"
if str(SDK) not in sys.path:
    sys.path.insert(0, str(SDK))

from clipskitty_sdk import counters, host, media, read_job, testing  # noqa: E402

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
    assert board.value("kills", 75) is None and board.value("gold", 20) is None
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


def test_a_seven_is_no_slash(tmp_path):
    board = _read(tmp_path, [(8, "kills", 6), (20, "kills"), (28, "deaths", 7), (36, "assists", 17), (44, "kills")], size=(1280, 720))
    assert _changes(board) == [(8, "kills", 0, 6), (20, "kills", 6, 7), (28, "deaths", 0, 7), (36, "assists", 0, 17),
                               (44, "kills", 7, 8)]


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
    assert board.found and board.why == "There was only time to read the first 0 h 0 min of the video"
    assert 35 <= board.until <= 41 and _changes(board) == SHORT_READ[:6]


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


def test_a_score_that_is_hard_to_read_says_so():
    looks = {"n": [(1, 1.0)] * 400}
    assert counters._board([i // 2 for i in range(400)], looks, 2.0).why == ""
    board = counters._board([None if i % 5 == 0 else i // 2 for i in range(400)], looks, 2.0)
    assert board.found and board.why == counters.HARD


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


def test_a_digit_misread_for_a_while_is_not_a_new_game():
    clock = [600 + i // 2 for i in range(1000)]
    for i in range(300, 420):  # a minute as "18:" for "12:", and one as "03:" for "13:"
        clock[i] += 360
    for i in range(500, 620):
        clock[i] -= 600
    board = counters._board(clock, {"n": [(1 + (i > 290) + (i > 305), 1.0) for i in range(1000)]}, 2.0)
    assert board.games == [(0.0, 499.5)]
    assert [run.count for run in board.runs("n", gap=10)] == [2]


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
    (tmp_path / "plugin").mkdir()
    (tmp_path / "plugin" / "clipskitty.yaml").write_text("id: a/b\n", encoding="utf-8")
    with pytest.raises(ValueError, match="inside a plugin's folder"):
        testing.counter_video(tmp_path / "plugin", [])
    assert os.listdir(tmp_path) == ["plugin"]
