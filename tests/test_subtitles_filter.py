"""The captions file name inside FFmpeg's `subtitles=` filter.

Every renderer hands the filter a bare file name (with cwd set to the
captions' folder, to dodge Windows drive-letter escaping), built by
video.fonts.subtitles_filter. The name was put into the filtergraph as it
was, so a clip whose file name carried a comma, a quote, a bracket, a
semicolon or an equals sign broke the graph: a comma reads as the next
filter, and the burn failed with a parse error. Seen on a translated burn,
whose output is named after the clip's title.

FFmpeg needs two levels of escaping (doc: "Notes on filtergraph escaping"):
the option value (\\ ' : =) and then the filtergraph (\\ ' [ ] , ;).
":fontsdir=fonts" stays after the escaped name, unescaped.
"""

import subprocess
from pathlib import Path

import pytest

from core.binaries import ffmpeg
from video import fonts
from video.fonts import subtitles_filter

ASS = """[Script Info]
ScriptType: v4.00+
PlayResX: 320
PlayResY: 240

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, BackColour, Bold, Italic, Alignment, MarginL, MarginR, MarginV
Style: Default,Arial,20,&H00FFFFFF,&H00000000,0,0,2,10,10,10

[Events]
Format: Layer, Start, End, Style, Text
Dialogue: 0,0:00:00.00,0:00:01.00,Default,ola
"""

TRICKY = "Corte, do 'Paulinho' [GTA]; parte 1: final.ass"


def _ass(folder: Path, name: str, text: str = ASS) -> Path:
    path = folder / name
    path.write_text(text, encoding="utf-8")
    return path


def test_escapes_both_filter_levels(tmp_path):
    assert subtitles_filter(_ass(tmp_path, TRICKY)) == \
        r"subtitles=Corte\, do \\\'Paulinho\\\' \[GTA\]\; parte 1\\: final.ass"


def test_escapes_an_equals_sign(tmp_path):
    # "a=b.ass" read as option a, value b.ass ("Option not found").
    assert subtitles_filter(_ass(tmp_path, "GTA=top.ass")) == r"subtitles=GTA\\=top.ass"


def test_plain_name_unchanged(tmp_path):
    assert subtitles_filter(_ass(tmp_path, "clip_12.ass")) == "subtitles=clip_12.ass"


def test_fontsdir_follows_the_escaped_name(tmp_path):
    if not fonts.is_bundled("Anton"):
        pytest.skip("the bundled fonts are not here")
    ass = _ass(tmp_path, "a, b.ass", ASS.replace(",Arial,", ",Anton,"))
    assert subtitles_filter(ass) == r"subtitles=a\, b.ass:fontsdir=fonts"


def test_gaming_compose_keeps_the_escaped_name(tmp_path):
    # gaming/compose.py strips "subtitles=" and puts it back in its own graph.
    from gaming.compose import filter_graph
    from gaming.layout import Plan

    ass = _ass(tmp_path, TRICKY)
    graph = filter_graph(Plan(preset="test"), "", subtitles_filter(ass).removeprefix("subtitles="))
    assert graph.endswith(f";[v]{subtitles_filter(ass)}[v]")


def _burn(folder: Path, ass: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [ffmpeg(), "-v", "error", "-f", "lavfi", "-i", "color=black:s=320x240:d=1",
         "-vf", subtitles_filter(ass), "-f", "null", "-"],
        capture_output=True, text=True, cwd=folder,
    )


@pytest.mark.parametrize("name", [
    "Corte, do 'Paulinho' [GTA]; parte 1.ass",
    "a=b.ass",
    "GTA=top, do 'Paulinho' [x]; parte 1.ass",
])
def test_ffmpeg_burns_a_tricky_title(tmp_path, name):
    if not Path(ffmpeg()).is_file():
        pytest.skip("FFmpeg is not installed here")
    result = _burn(tmp_path, _ass(tmp_path, name))
    assert result.returncode == 0, result.stderr[-500:]


def test_ffmpeg_burns_a_tricky_title_with_bundled_fonts(tmp_path):
    if not Path(ffmpeg()).is_file():
        pytest.skip("FFmpeg is not installed here")
    if not fonts.is_bundled("Anton"):
        pytest.skip("the bundled fonts are not here")
    ass = _ass(tmp_path, "GTA=top, do 'Paulinho' [x]; parte 1.ass", ASS.replace(",Arial,", ",Anton,"))
    assert subtitles_filter(ass).endswith(":fontsdir=fonts")
    result = _burn(tmp_path, ass)
    assert result.returncode == 0, result.stderr[-500:]
