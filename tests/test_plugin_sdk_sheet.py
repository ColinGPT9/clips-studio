"""The SDK's `sheet`: pages of small pictures of a recording, each with its
time, from clipskitty_sdk.sheet.

Like every tests/test_plugin_sdk_*.py file, this needs only pytest and
PyYAML and imports nothing from Clips Kitty's engine. Tests that read video
skip without FFmpeg.
"""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SDK = ROOT / "sdk" / "python"
if str(SDK) not in sys.path:
    sys.path.insert(0, str(SDK))

from clipskitty_sdk import __main__ as cli  # noqa: E402
from clipskitty_sdk import samples, sheet  # noqa: E402

FFMPEG, FFPROBE = shutil.which("ffmpeg"), shutil.which("ffprobe")
needs_ffmpeg = pytest.mark.skipif(not (FFMPEG and FFPROBE), reason="needs FFmpeg and FFprobe")


@pytest.fixture(scope="module")
def video(tmp_path_factory):
    return samples.make_sample(tmp_path_factory.mktemp("sheet") / "sample.mp4", FFMPEG)[0]


def size(page):
    said = subprocess.run([FFPROBE, "-v", "error", "-of", "json", "-show_entries", "stream=width,height", str(page)],
                          capture_output=True, text=True, check=True).stdout
    stream = json.loads(said)["streams"][0]
    return stream["width"], stream["height"]


def dots(page):
    """dot(x, y): one pixel of a page."""
    wide, _ = size(page)
    rgb = subprocess.run([FFMPEG, "-v", "error", "-i", str(page), "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                         capture_output=True, check=True).stdout
    return lambda x, y: tuple(rgb[(y * wide + x) * 3:(y * wide + x) * 3 + 3])


def test_a_time_reads_as_a_player_shows_it():
    assert [sheet.clock(t) for t in (0, 831, 3723, 97.5, 59.96)] == ["0:00", "13:51", "1:02:03", "1:37.5", "1:00"]
    bar = sheet.label("1:0", 60)
    assert len(bar) == 60 * sheet.BAR * 3 and bar.count(b"\xff\xff\x00") > 50
    assert len(sheet.label("10:00:00.5", 12)) == 12 * sheet.BAR * 3  # too narrow for the time: cut off, no error


@needs_ffmpeg
def test_the_whole_video_fits_on_one_page(video, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert cli.main(["sheet", str(video), "--every", "5"]) == 0
    assert capsys.readouterr().out == "wrote sheet-01.jpg: 0:00 to 0:35\n"
    high = round(sheet.WIDE * 9 / 16)
    assert size(tmp_path / "sheet-01.jpg") == (5 * (sheet.WIDE + sheet.GAP), 2 * (sheet.BAR + high))


@needs_ffmpeg
def test_a_part_of_the_screen_at_the_right_second(video, tmp_path, capsys):
    out = tmp_path / "my game" / "top"
    assert cli.main(["sheet", str(video), "--from", "14", "--to", "26", "--every", "12", "--region",
                     "0.30", "0.10", "0.40", "0.10", "--wide", "200", "--out", str(out) + ".jpg"]) == 0
    assert "0:14 to 0:26" in capsys.readouterr().out
    page, high = out.with_name("top-01.jpg"), round(200 * 36 / 256)
    assert size(page) == (2 * (200 + sheet.GAP), sheet.BAR + high)
    # Two pictures of the banner's place: without the banner at 14 s, with it at 26 s.
    dot = dots(page)
    assert min(dot(100, sheet.BAR + high // 2)) > 150  # the sample's light grey
    red = dot(200 + sheet.GAP + 100, sheet.BAR + high // 2)
    assert red[0] > 180 and max(red[1:]) < 100, red


@needs_ffmpeg
def test_more_pictures_go_on_more_pages(video, tmp_path):
    pages = list(sheet.write_pages(FFMPEG, FFPROBE, video, tmp_path / "all", every=1, wide=500))
    each = 3 * (sheet.PAGE_HIGH // (sheet.BAR + round(500 * 9 / 16)))
    assert [page.name for page, _, _ in pages] == [f"all-{n:02d}.jpg" for n in range(1, len(pages) + 1)]
    assert [first for _, first, _ in pages] == list(range(0, 40, each)) and pages[-1][2] == 39


@needs_ffmpeg
def test_it_says_why_there_is_nothing(video, tmp_path, capsys):
    out = ["--out", str(tmp_path / "all")]
    assert cli.main(["sheet", str(video), "--from", "90", *out]) == 1
    assert "there is nothing to show: the video is 0:40 long" in capsys.readouterr().err
    assert cli.main(["sheet", str(video), "--every", "0.01", *out]) == 1
    assert "4000 pictures, and 2000 is the most" in capsys.readouterr().err
    text = tmp_path / "notes.txt"
    text.write_text("no video", encoding="utf-8")
    assert cli.main(["sheet", str(text), *out]) == 1
    assert "FFprobe" in capsys.readouterr().err
    assert not list(tmp_path.glob("*.jpg"))


@pytest.mark.parametrize("words, said", [
    (["--every", "0"], "--every must be"), (["--from", "-1"], "--from and --to must be"),
    (["--to", "nan"], "--from and --to must be"), (["--wide", "20"], "--wide must be"),
    (["--region", "0,0,1"], "--region: a region is four numbers"), ([], "no such video"),
])
def test_wrong_options_are_said_before_anything_is_read(tmp_path, monkeypatch, capsys, words, said):
    monkeypatch.chdir(tmp_path)
    assert cli.main(["sheet", "none.mp4", *words]) == 2
    assert said in capsys.readouterr().err


def test_it_never_writes_into_a_plugins_folder(tmp_path, monkeypatch, capsys):
    plugin = tmp_path / "my-plugin"
    plugin.mkdir()
    (plugin / "clipskitty.yaml").write_text("id: a/b\n", encoding="utf-8")
    monkeypatch.chdir(plugin)
    assert cli.main(["sheet", "a.mp4"]) == 2
    assert "inside a plugin's folder" in capsys.readouterr().err


def test_without_ffmpeg_it_says_how_to_get_it(tmp_path, monkeypatch, capsys):
    (tmp_path / "a.mp4").write_bytes(b"")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli.shutil, "which", lambda name: None)
    assert cli.main(["sheet", "a.mp4"]) == 2
    assert "sheet needs FFmpeg and FFprobe" in capsys.readouterr().err
