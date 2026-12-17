"""The text watermark uses Clips Kitty Editor's own fonts.

The font picker (components/WatermarkControls.tsx, on Settings > Branding and
the Creators page) lists the families GET /fonts serves (video/fonts.py), the
same ones the captions use, and no stock Windows list is left. A family is
burned in its heaviest upright file (video/fonts.py watermark_face), by the
name libass knows that file by, and the burn stages its files the way it does
for captions (video/fonts.py subtitles_filter), with or without captions. A
watermark saved with a Windows font, or with no font, burns exactly as before.
A clip opened in Clips Kitty Editor keeps the watermark's family.

CI light: reads files and imports standard-library modules only.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from kitty_editor import build
from video import fonts
from video_editor import watermark

ROOT = Path(__file__).resolve().parent.parent
UI = ROOT / "ui" / "src" / "renderer" / "src"
CONTROLS = (UI / "components" / "WatermarkControls.tsx").read_text(encoding="utf-8")
WINDOWS = ("Arial", "Arial Black", "Impact", "Verdana", "Tahoma", "Trebuchet MS", "Segoe UI", "Georgia",
           "Comic Sans MS", "Courier New")


# ---- the picker ---------------------------------------------------------------------------------


def test_the_picker_lists_the_editors_fonts_and_no_stock_list():
    assert "useBundledFonts()" in CONTROLS
    assert re.search(r"\{fonts\.map\(\(f\) => \(\s*<option key=\{f\.family\} value=\{f\.family\}", CONTROLS)
    # Each option draws in its own face.
    assert "style={fontCss(f.family, fonts)}" in CONTROLS
    for name in WINDOWS[1:]:
        assert f"'{name}'" not in CONTROLS, name
    for path in UI.rglob("*.ts*"):
        assert "CAPTION_FONTS" not in path.read_text(encoding="utf-8"), path.name


def test_new_watermarks_start_in_the_editors_default_caption_font():
    presets = json.loads((ROOT / "config" / "caption_presets.json").read_text(encoding="utf-8"))["presets"]
    bold = next(p for p in presets if p["id"] == "concat.bold-caption")
    family = next(v for k, v in _walk(bold) if k == "fontFamily")
    assert re.search(rf"export const DEFAULT_WATERMARK_FONT = '{re.escape(family)}'", CONTROLS)
    assert "font: DEFAULT_WATERMARK_FONT," in CONTROLS
    assert fonts.watermark_face(family) is not None


def _walk(node):
    if isinstance(node, dict):
        for k, v in node.items():
            yield k, v
            yield from _walk(v)
    elif isinstance(node, list):
        for v in node:
            yield from _walk(v)


def test_an_older_font_stays_chosen_and_is_marked():
    assert "t('(older font)')" in CONTROLS
    assert "value={current}" in CONTROLS
    # A watermark with no font burns in Arial, so that is what it shows.
    assert "const NO_FONT = 'Arial'" in CONTROLS


def test_the_picker_preview_weight_is_the_burns():
    # The UI's heaviest upright face equals the engine's, for every family.
    assert "(font.faces ?? []).filter((f) => !f.italic)" in CONTROLS
    for entry in fonts.listing():
        upright = [f["weight"] for f in entry["faces"] if not f["italic"]]
        assert fonts.watermark_face(entry["family"])["weight"] == max(upright), entry["family"]


# ---- the burn -----------------------------------------------------------------------------------

CANVAS = (1080, 1920)


def _legacy(font: str) -> str:
    return (f"Style: Watermark,{font},42,&H26FFFFFF,&H26FFFFFF,&H00000000,&H7F000000,"
            "0,0,0,0,100,100,0,-0.0,1,2,2,3,43,43,43,1")


def test_a_windows_font_or_none_burns_as_before():
    assert watermark._text_style({}, CANVAS) == _legacy("Arial")
    for name in WINDOWS:
        assert watermark._text_style({"font": name}, CANVAS) == _legacy(name)


def test_every_editor_family_is_named_as_libass_knows_its_file():
    for family in fonts.typographic_families():
        face = fonts.watermark_face(family)
        style = watermark._text_style({"font": family, "font_size": 42}, CANVAS)
        fields = style.split(":", 1)[1].split(",")
        assert fields[1] == face["family"] and fonts.is_bundled(fields[1]), family
        assert int(fields[2]) == max(12, round(42 * float(face.get("ass_scale") or 1.0))), family
        assert fields[7] == ("-1" if fonts.needs_bold(face) else "0"), family


def test_heavy_cuts_are_reached_by_name_or_by_weight():
    assert fonts.watermark_face("Montserrat")["family"] == "Montserrat Black"
    assert not fonts.needs_bold(fonts.watermark_face("Montserrat"))
    hanken = fonts.watermark_face("hanken grotesk")
    assert hanken["family"] == "Hanken Grotesk" and hanken["weight"] == 700 and fonts.needs_bold(hanken)
    assert fonts.watermark_face("Anton")["family"] == "Anton" and not fonts.needs_bold(fonts.watermark_face("Anton"))
    assert fonts.watermark_face("Arial") is None and fonts.watermark_face("") is None


def test_a_watermark_only_file_stages_its_font(tmp_path):
    ass = watermark.ensure_text(None, tmp_path / "wm.ass", {"type": "text", "text": "@me", "font": "Anton"},
                                CANVAS, 5.0)
    assert fonts.fonts_in_ass(ass.read_text(encoding="utf-8")) == ["Anton"]
    assert fonts.subtitles_filter(ass) == "subtitles=wm.ass:fontsdir=fonts"
    assert (tmp_path / "fonts" / "Anton-Regular.ttf").is_file()


def test_a_watermark_with_captions_stages_both_fonts(tmp_path):
    clip = tmp_path / "clip.ass"
    clip.write_text(watermark._minimal_ass(_legacy("Arial").replace("Watermark", "Default"),
                                           "Dialogue: 0,0:00:00.00,0:00:01.00,Default,,0,0,0,,hi", CANVAS),
                    encoding="utf-8")
    watermark.ensure_text(clip, tmp_path / "unused.ass", {"type": "text", "text": "@me", "font": "Montserrat"},
                          CANVAS, 5.0)
    assert fonts.fonts_in_ass(clip.read_text(encoding="utf-8")) == ["Arial", "Montserrat Black"]
    assert fonts.subtitles_filter(clip) == "subtitles=clip.ass:fontsdir=fonts"
    assert (tmp_path / "fonts" / "Montserrat-Black.ttf").is_file()


def test_an_arial_watermark_stages_nothing(tmp_path):
    ass = watermark.ensure_text(None, tmp_path / "wm.ass", {"type": "text", "text": "@me", "font": "Arial"},
                                CANVAS, 5.0)
    assert fonts.subtitles_filter(ass) == "subtitles=wm.ass"
    assert not (tmp_path / "fonts").exists()


def test_a_damaged_family_burns_in_arial(monkeypatch, capsys):
    monkeypatch.setattr(fonts, "usable", lambda family: False)
    assert watermark._text_style({"font": "Anton"}, CANVAS) == _legacy("Arial")
    assert "Anton" in capsys.readouterr().out


# ---- Clips Kitty Editor -------------------------------------------------------------------------


def _plan(mark: dict) -> dict:
    return build.plan_clip(opts={}, window=10.0, base_seconds=10.0, lines=[], canvas=CANVAS, captions=False,
                           watermark={"type": "text", "text": "@me", **mark})


def test_the_editor_title_keeps_the_watermarks_family():
    style = _plan({"font": "Montserrat"})["watermark_text"]["style"]
    assert style["fontFamily"] == "Montserrat" and style["fontWeight"] == 900
    assert _plan({"font": "Anton"})["watermark_text"]["style"]["fontWeight"] == 400
    # A Windows font is not one the editor has: the title keeps the editor's own.
    for mark in ({"font": "Arial Black"}, {}):
        style = _plan(mark)["watermark_text"]["style"]
        assert "fontFamily" not in style and "fontWeight" not in style
