"""The SDK's `sheet`: pages of small pictures of a recording, each with its
time, from clipskitty_sdk.sheet.

Like every tests/test_plugin_sdk_*.py file, this needs only pytest and
PyYAML and imports nothing from Clips Kitty's engine. Tests that read video
skip without FFmpeg.
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
SDK = ROOT / "sdk" / "python"
if str(SDK) not in sys.path:
    sys.path.insert(0, str(SDK))

from clipskitty_sdk import __main__ as cli  # noqa: E402
from clipskitty_sdk import media, samples, sheet  # noqa: E402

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


def time_above(page, left, text, cell):
    """Whether `text` stands in yellow on black in the bar that begins `left` pixels into a page."""
    dot, bar = dots(page), sheet.label(text, cell)
    for y in range(sheet.BAR):
        for x in range(cell):
            red, green, blue = dot(left + x, y)
            lit = bar[(y * cell + x) * 3] == 255
            if (lit and x % sheet.DOT == 0 and min(red, green) < 110) or (not lit and min(red, green) > 150):
                return False  # a JPEG blurs the edges a little
    return True


def is_banner(rgb):
    return rgb[0] > 180 and max(rgb[1:]) < 110


def test_a_time_reads_as_a_player_shows_it():
    assert [sheet.clock(t) for t in (0, 831, 3723, 97.5, 3.25, 63.04, 59.996)] == [
        "0:00", "13:51", "1:02:03", "1:37.5", "0:03.25", "1:03.04", "1:00"]
    wide = 100
    bar = sheet.label("72:.", wide)
    dot = lambda x, y: bar[((2 + y * sheet.DOT + 1) * wide + 2 + x * sheet.DOT + 1) * 3] == 255  # noqa: E731
    assert ["".join(".#"[dot(x, y)] for x in range(15)) for y in range(5)] == [
        "###.###........", "..#...#..#.....", "..#.###........", "..#.#....#.....", "..#.###......#."]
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
    assert [page.path.name for page in pages] == [f"all-{n:02d}.jpg" for n in range(1, len(pages) + 1)]
    assert [page.first for page in pages] == list(range(0, 40, each)) and pages[-1].last == 39
    assert not any(page.grey for page in pages)


@needs_ffmpeg
@pytest.mark.parametrize("kind", ["mp4", "ts", "mpg"])
def test_the_time_above_a_picture_is_the_time_in_it(video, tmp_path, kind):
    """The sample's banner comes at 22 s, here with a whole picture only every 8 s, as recorders write them. A .ts has
    no list of its pictures, and FFmpeg's jump lands on the next whole one there."""
    sample, video = video, tmp_path / f"match.{kind}"
    subprocess.run([FFMPEG, "-v", "error", "-nostdin", "-i", str(sample), "-c:v", "mpeg2video", "-r", "25", "-g", "200",
                    "-sc_threshold", "1000000000", "-q:v", "4", "-an", str(video)], check=True, capture_output=True)
    left, top, w, h = region = samples.parse_region(samples.BANNER_REGION)
    [page] = sheet.write_pages(FFMPEG, FFPROBE, video, tmp_path / "at", every=0.2, start=21.9, end=22.1, region=region,
                               wide=200)
    dot, cell = dots(page.path), 200 + sheet.GAP
    assert [is_banner(dot(n * cell + 100, sheet.BAR + 10)) for n in (0, 1)] == [False, True]
    assert time_above(page.path, 0, "0:21.9", 200) and time_above(page.path, cell, "0:22.1", 200)
    assert not time_above(page.path, cell, "0:22.2", 200)
    # `frame` and media.jpeg take the same way to a second.
    job = SimpleNamespace(tools=SimpleNamespace(ffmpeg=FFMPEG, ffprobe=FFPROBE), video=SimpleNamespace(path=str(video)),
                          data={"tools": {"ffmpeg": FFMPEG}})
    for at, there in ((21.9, False), (22.1, True)):
        wide, high, rgb = samples.grab_frame(FFMPEG, video, at)
        middle = (round((top + h / 2) * high) * wide + round((left + w / 2) * wide)) * 3
        assert is_banner(rgb[middle:middle + 3]) is there
        (tmp_path / "one.jpg").write_bytes(media.jpeg(job, at))
        assert is_banner(dots(tmp_path / "one.jpg")(round((left + w / 2) * wide), round((top + h / 2) * high))) is there
    with pytest.raises(media.MediaError, match="there is no frame at 90 s"):
        media.jpeg(job, 90)


@needs_ffmpeg
def test_a_tall_part_of_the_screen_keeps_its_shape(video, tmp_path):
    [page] = sheet.write_pages(FFMPEG, FFPROBE, video, tmp_path / "side", start=5, end=5, region=(0.8, 0, 0.2, 1), wide=1500)
    high = sheet.PAGE_HIGH - sheet.BAR
    assert size(page.path) == (round(high * 128 / 360) + sheet.GAP, sheet.PAGE_HIGH)  # 128x360 of the sample's 640x360


@needs_ffmpeg
def test_a_narrow_picture_has_its_whole_time_above_it(video, tmp_path):
    [page] = sheet.write_pages(FFMPEG, FFPROBE, video, tmp_path / "narrow", every=0.5, start=10, end=10.5, wide=40)
    cell = 2 + len("0:10.5") * 4 * sheet.DOT
    assert size(page.path)[0] == 2 * (cell + sheet.GAP) and time_above(page.path, cell + sheet.GAP, "0:10.5", cell)


@needs_ffmpeg
def test_it_says_which_pictures_the_video_does_not_have(tmp_path, capsys):
    longer = tmp_path / "sound goes on.mkv"
    subprocess.run([FFMPEG, "-v", "error", "-nostdin", "-f", "lavfi", "-i", "color=red:s=320x180:d=4", "-f", "lavfi", "-i",
                    "sine=d=12", "-c:v", "mpeg4", "-c:a", "pcm_s16le", str(longer)], check=True, capture_output=True)
    assert cli.main(["sheet", str(longer), "--every", "3", "--out", str(tmp_path / "all")]) == 0
    assert "0:00 to 0:09 (2 of them grey: the video has no picture there)" in capsys.readouterr().out


@needs_ffmpeg
def test_pages_of_an_earlier_run_are_named(video, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    for n in (1, 2, 3, 5):
        (tmp_path / f"sheet-{n:02d}.jpg").write_bytes(b"old")
    (tmp_path / "work").mkdir()
    assert cli.main(["sheet", str(video), "--to", "5", "--every", "5"]) == 0
    assert "sheet-02.jpg to sheet-03.jpg are from an earlier run" in capsys.readouterr().out
    assert (tmp_path / "sheet-02.jpg").read_bytes() == b"old"  # nothing is deleted
    for out in ("work", "work/", "new/"):  # a folder: the pages go into it
        assert cli.main(["sheet", str(video), "--to", "5", "--every", "5", "--out", out]) == 0
        assert (tmp_path / out / "sheet-01.jpg").is_file()
    assert "earlier run" not in capsys.readouterr().out


@needs_ffmpeg
def test_a_page_that_cannot_be_written_is_said_in_one_sentence(video, tmp_path, capsys):
    (tmp_path / "all-01.jpg").mkdir()
    assert cli.main(["sheet", str(video), "--to", "5", "--out", str(tmp_path / "all")]) == 1
    said = capsys.readouterr().err
    assert said.startswith("error: ") and "is a folder" in said and said.count("\n") == 1
    (tmp_path / "file").write_bytes(b"")
    assert cli.main(["sheet", str(video), "--to", "5", "--out", str(tmp_path / "file" / "all")]) == 1
    said = capsys.readouterr().err
    assert said.startswith("error: couldn't write ") and said.count("\n") == 1


@needs_ffmpeg
def test_letters_the_pipe_does_not_know_do_not_stop_it(video, tmp_path):
    done = subprocess.run([sys.executable, "-m", "clipskitty_sdk", "sheet", str(video), "--every", "1", "--to", "31", "--out",
                           "\u0438\u0433\u0440\u0430"], cwd=tmp_path, capture_output=True,
                          env={**os.environ, "PYTHONPATH": str(SDK), "PYTHONIOENCODING": "cp1252"})
    assert done.returncode == 0, done.stderr
    assert done.stdout.count(b"wrote ") == 2 and len(list(tmp_path.glob("\u0438\u0433\u0440\u0430-*.jpg"))) == 2


@needs_ffmpeg
def test_it_says_why_there_is_nothing(video, tmp_path, capsys):
    out = ["--out", str(tmp_path / "all")]
    assert cli.main(["sheet", str(video), "--from", "90", *out]) == 1
    assert "there is nothing to show: the video is 0:40 long" in capsys.readouterr().err
    for every in ("0.01", "1e-320"):
        assert cli.main(["sheet", str(video), "--every", every, *out]) == 1
        assert "more than 2000 pictures" in capsys.readouterr().err
    text = tmp_path / "notes.txt"
    text.write_text("no video", encoding="utf-8")
    assert cli.main(["sheet", str(text), *out]) == 1
    assert "FFprobe" in capsys.readouterr().err
    assert not list(tmp_path.glob("*.jpg"))


@pytest.mark.parametrize("words, said", [
    (["--every", "0"], "--every must be"), (["--from", "-1"], "--from and --to must be"),
    (["--to", "nan"], "--from and --to must be"), (["--from", "9", "--to", "8"], "--to has to be after --from"),
    (["--wide", "20"], "--wide must be"),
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
