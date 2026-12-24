"""The animation fixes (N1, N2): the catalog, catalog-first picks, the 9:16
fit, the output gate and the burn blend. Pure functions; the MOV checks
make small transparent MOVs with ffmpeg and skip without it."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from video import hyperframes as hf

# ---- the catalog -------------------------------------------------------------------

def test_their_0_9_94_answer_shape_gives_items():
    # `catalog --type block --json rain` in 0.9.94 answers {query, tier, shown, total, results}.
    answer = {"query": "rain", "tier": "x", "shown": 1, "total": 1, "results": [{"name": "snow"}, "junk"]}
    assert hf._listing(answer) == [{"name": "snow"}]
    assert hf._listing({"items": [{"name": "a"}]}) == [{"name": "a"}]
    assert hf._listing([{"name": "b"}]) == [{"name": "b"}]
    assert hf._listing(None) == []


def _items():
    raw = [
        ({"name": "snow", "title": "Snow", "tags": ["particles", "weather"], "duration": 8}, "block"),
        ({"name": "lt-neon-border", "title": "Neon lower third", "tags": ["lower-third"], "duration": 4.8,
          "variables": [{"id": "name", "type": "string"}]}, "block"),
        ({"name": "cosmic-orb", "title": "Orb", "tags": ["webgl", "background"], "duration": 10}, "block"),
        ({"name": "light-leak", "title": "Light leak", "tags": ["transition", "shader"], "duration": 2}, "block"),
        ({"name": "grain-overlay", "title": "Grain", "tags": ["texture"], "duration": 5}, "component"),
        ({"name": "confetti", "title": "Confetti burst", "tags": ["celebration"], "duration": 3}, "block"),
    ]
    return hf.templates() + [hf._item(r, kind, {}) for r, kind in raw]


def test_rain_hitting_the_camera_lens_finds_lens_rain_first():
    found = hf.search("rain hitting the camera lens through the whole video", _items())
    assert found[0]["name"] == "lens-rain"
    assert found[1]["name"] == "rain"


def test_unrelated_asks_never_reach_lens_rain():
    # review:anim finding 8: "screen" and "camera" are not rain on glass.
    for ask in ("confetti across the screen", "camera shake", "screen flash"):
        assert "lens-rain" not in [i["name"] for i in hf.search(ask, _items())]


def test_all_and_empty_give_the_default_listing_without_transitions_or_snippets():
    for ask in ("all", "everything", "", "*"):
        names = [i["name"] for i in hf.search(ask, _items())]
        assert names[:2] == ["lens-rain", "rain"]
        assert "light-leak" not in names and "grain-overlay" not in names and "cosmic-orb" not in names


def test_a_transition_and_a_component_are_not_addable_with_a_reason():
    items = {i["name"]: i for i in _items()}
    assert items["light-leak"]["addable"] is False and "transition" in items["light-leak"]["reason"]
    assert items["grain-overlay"]["addable"] is False
    assert items["snow"]["full_frame"] and items["snow"]["default_length"] == "whole"
    assert not items["lt-neon-border"]["full_frame"] and items["lt-neon-border"]["default_length"] == 4.8


def test_pages_stay_under_the_tool_cap():
    many = [hf._item({"name": f"block-{n}", "title": "T" * 40, "description": "D" * 200, "tags": ["overlay"],
                      "duration": 4}, "block", {}) for n in range(120)]
    lines, pages = hf.page_lines(many, 1)
    assert pages > 1
    for page in range(1, pages + 1):
        text = "\n".join(hf.page_lines(many, page)[0])
        assert len(text) <= hf.PAGE_CHARS
        assert all(len(line) <= 110 for line in hf.page_lines(many, page)[0])
    # A page past the end gives the last one, never an error.
    assert hf.page_lines(many, 999)[0] == hf.page_lines(many, pages)[0]


def test_a_template_line_says_whole_clip():
    lines = hf.page_lines(hf.templates(), 1)[0]
    assert lines[1].startswith("lens-rain [template, whole clip]: Rain on the lens")
    # The GG pop is a card with its own length, listed first (Animations by hand).
    assert lines[0].startswith("gg-pop [template, 1.6 s, text: text]: GG pop")


def test_a_cli_failure_blames_the_network_only_when_it_was_the_network():
    bad = subprocess.CompletedProcess([], 1, "", "Error: unknown option all")
    assert "internet" not in str(hf._cli_failed(bad, "read its catalog"))
    net = subprocess.CompletedProcess([], 1, "", "getaddrinfo ENOTFOUND registry")
    assert "internet" in str(hf._cli_failed(net, "read its catalog"))


def test_typed_variables_come_from_the_registry_cache(tmp_path):
    reg = tmp_path / "cache" / "registry"
    reg.mkdir(parents=True)
    (reg / "x__blocks__snow.json").write_text(json.dumps({"data": {
        "name": "snow", "variables": [{"id": "count", "type": "number", "min": 10, "max": 400, "default": 120}]}}))
    (reg / "x__registry.json").write_text(json.dumps({"data": {"catalogArtifact": {"revision": "r1"}}}))
    original = hf.cache_dir
    try:
        hf.cache_dir = lambda root: Path(root) / "cache"
        assert hf.known_variables("snow", tmp_path)[0]["id"] == "count"
        assert hf._registry_revision(tmp_path) == "r1"
        assert hf.registry_item("../evil", tmp_path) == {}
    finally:
        hf.cache_dir = original


def test_the_templates_declare_typed_variables():
    names = {t["name"]: t for t in hf.templates()}
    assert set(names) == {"gg-pop", "lens-rain", "rain"}
    lens = {v["id"]: v for v in names["lens-rain"]["variables"]}
    assert {"amount", "size", "streaks", "tint"} <= set(lens)
    assert lens["amount"]["type"] == "enum"
    for name in names:
        html = hf.template_file(name).read_text(encoding="utf-8")
        # Seeded, never Math.random; only the root timeline is paused.
        script = "".join(re.findall(r"<script[^>]*>(.*?)</script>", html, re.S))
        code = re.sub(r"//[^\n]*|/\*.*?\*/", "", script, flags=re.S)
        assert "Math.random(" not in code
        assert len(re.findall(r"paused\s*:\s*true", code)) <= 1


# ---- catalog-first picks -------------------------------------------------------------

DECLARED = [
    {"id": "amount", "type": "enum", "default": "medium",
     "options": [{"value": "light", "label": "Light"}, {"value": "heavy", "label": "Heavy rain"}]},
    {"id": "tint", "type": "color", "default": "#cfe6ff"},
    {"id": "angle", "type": "number", "min": -30, "max": 30, "default": 10},
    {"id": "streaks", "type": "boolean", "default": True},
    {"id": "name", "type": "string", "default": "x"},
]


def test_check_pick_cleans_a_small_models_values():
    out = hf.check_pick("rain", {"amount": "Heavy Rain", "tint": "Light Blue", "angle": "95", "streaks": "no",
                                 "name": "  a   b " + "z" * 200}, DECLARED)
    assert out["amount"] == "heavy"
    assert out["tint"] == "#90caf9"
    assert out["angle"] == 30
    assert out["streaks"] is False
    assert out["name"].startswith("a b") and len(out["name"]) == 120


def test_check_pick_fills_defaults_and_refuses_unknowns_and_bad_values():
    assert hf.check_pick("rain", {"name": "GG"}, DECLARED)["amount"] == "medium"
    with pytest.raises(hf.HyperFramesError):
        hf.check_pick("rain", {"speed": 3}, DECLARED)
    with pytest.raises(hf.HyperFramesError, match="amount is one of: light, heavy"):
        hf.check_pick("rain", {"amount": "torrential"}, DECLARED)
    with pytest.raises(hf.HyperFramesError, match="colour"):
        hf.check_pick("rain", {"tint": "sky"}, DECLARED)


def test_a_too_faint_template_gets_one_step_heavier():
    assert hf._heavier("lens-rain", {"amount": "medium", "size": "large"}) == {"amount": "heavy", "size": "large"}
    assert hf._heavier("lens-rain", {"amount": "heavy", "size": "large"}) == {"amount": "heavy", "size": "large"}


# ---- 9:16 fit ----------------------------------------------------------------------------

def test_fit_modes_by_what_the_effect_draws():
    snow = hf._item({"name": "snow", "tags": ["particles"]}, "block", {})
    hud = hf._item({"name": "camcorder-hud", "tags": ["media-treatment-overlay"]}, "block", {})
    card = hf._item({"name": "lt", "tags": ["lower-third"]}, "block", {})
    tall, wide = (1080, 1920), (1920, 1080)
    assert hf.fit_mode(snow, "<div class='flake'></div>", tall, wide) == "cover"
    # review:anim finding 9: a HUD with words gets the card fit, not cover.
    assert hf.fit_mode(hud, "<div>REC</div>", tall, wide) == "box"
    assert hf.fit_mode(card, "<div>Name</div>", tall, wide) == "box"
    assert hf.fit_mode(card, "<div>Name</div>", tall, tall) == "fit"
    assert hf.fit_mode(hf.templates()[0], "", tall, tall) == "fit"


def test_cover_and_box_maths():
    scale, left, top = hf.placement("cover", (1080, 1920), (1920, 1080))
    assert round(scale, 3) == 1.778 and top == 0 and left < 0
    # A 900x200 lower third near the bottom of a 1920x1080 card: 768/900 = 0.853.
    scale, left, top = hf.placement("box", (1080, 1920), (1920, 1080), (510, 820, 900, 200))
    assert round(scale, 3) == 0.853
    assert round(48 * scale) == 41  # 48 px text stays over their 28 px floor
    # Placed inside the safe band, low in it, centred across.
    assert 288 <= top + 820 * scale and top + (820 + 200) * scale <= 288 + 960 + 1
    assert abs((left + (510 + 450) * scale) - 540) <= 1
    # Never larger than the block's own size.
    assert hf.placement("box", (1080, 1920), (1920, 1080), (900, 500, 100, 40))[0] == 1.0


# ---- the quality gate ----------------------------------------------------------------------

def test_warn_codes_count_only_when_asked():
    report = {"runtime": {"findings": [
        {"code": "sweep_static", "severity": "warning", "message": "Nothing on screen moved"},
        {"code": "first_frame_empty", "severity": "warning", "message": "empty"},
        {"code": "bad", "severity": "error", "message": "broken"}]}}
    assert [e.split(":")[0] for e in hf._errors_in(report)] == ["bad"]
    assert [e.split(":")[0] for e in hf._errors_in(report, (hf.WARN_STILL,))] == ["sweep_static", "bad"]


def test_gate_message_by_kind():
    assert hf.gate_message({"frames": 9, "shown": 0, "moved": False}, False) == hf.INVISIBLE
    assert hf.gate_message({"frames": 10, "shown": 4, "moved": True}, True) == hf.TOO_FAINT
    assert hf.gate_message({"frames": 10, "shown": 4, "moved": True}, False) == ""
    assert hf.gate_message({"frames": 10, "shown": 10, "moved": False}, True) == hf.STILL
    # A card that holds still is fine.
    assert hf.gate_message({"frames": 10, "shown": 10, "moved": False}, False) == ""


def test_frame_stats_counts_clear_pixels():
    data = bytes([0] * 9990 + [200] * 10)
    stats = hf.frame_stats(data, (100, 100))
    assert stats["share"] == 0.001 and stats["mean"] < 0.01


def _ffmpeg():
    try:
        from core.binaries import ffmpeg
        path = ffmpeg()
    except Exception:
        return None
    return path if path and (Path(path).exists() or shutil.which(path)) else None


def _mov(tmp_path, name, src):
    ff = _ffmpeg()
    if not ff:
        pytest.skip("no ffmpeg")
    out = tmp_path / name
    r = subprocess.run([ff, "-v", "error", "-y", "-f", "lavfi", "-i", src, "-t", "2",
                        "-c:v", "prores_ks", "-profile:v", "4444", "-pix_fmt", "yuva444p12le", str(out)],
                       capture_output=True, text=True)
    if r.returncode != 0:
        pytest.skip("ffmpeg can't make ProRes 4444 here: " + r.stderr[-200:])
    return out


EMPTY = "color=c=black@0.0:s=216x384:r=10,format=rgba"
# A moving opaque square: clearly visible, and it moves.
MOVING = ("color=c=white:s=216x384:r=10,format=rgba,"
          "geq=r=255:g=255:b=255:a='255*between(X,mod(T*80,180),mod(T*80,180)+30)*between(Y,100,130)'")
# Two pixels at alpha 0.3: nothing a person would see.
TINY_FAINT = ("color=c=white:s=216x384:r=10,format=rgba,"
              "geq=r=255:g=255:b=255:a='77*between(X,10,11)*between(Y,10,11)'")


def test_an_empty_12_bit_mov_reads_zero(tmp_path):
    mov = _mov(tmp_path, "empty.mov", EMPTY)
    assert hf.alpha_cover(mov, 1.0) == 0.0
    gate = hf.visibility(mov, 2.0)
    assert gate["shown"] == 0 and hf.gate_message(gate, True) == hf.INVISIBLE


def test_a_moving_mov_passes_and_a_faint_one_fails(tmp_path):
    gate = hf.visibility(_mov(tmp_path, "moving.mov", MOVING), 2.0)
    assert gate["shown"] == gate["frames"] and gate["moved"]
    assert hf.gate_message(gate, True) == ""
    faint = hf.visibility(_mov(tmp_path, "faint.mov", TINY_FAINT), 2.0)
    assert hf.gate_message(faint, True) == hf.INVISIBLE


# ---- blend ---------------------------------------------------------------------------------

def test_blend_from_css_then_tags():
    assert hf.blend_of("<style>.leak{mix-blend-mode: screen}</style>", {}) == "screen"
    assert hf.blend_of("<style>.x{mix-blend-mode:plus-lighter}</style>", {}) == "add"
    assert hf.blend_of("<!-- mix-blend-mode: screen -->", {"tags": []}) == "normal"
    assert hf.blend_of("", {"tags": ["flash"]}) == "screen"
    assert hf.blend_of("", {"tags": ["lower-third"]}) == "normal"


def test_the_normal_burn_graph_is_todays_exactly():
    # A plain start and a normal dict give the graph a plain clipping run always gave.
    today = ("[1:v]setpts=PTS-STARTPTS+1.500/TB[a1];[0:v][a1]overlay=0:0:eof_action=pass:format=auto,format=yuv420p[v1];"
             "[2:v]setpts=PTS-STARTPTS+4.000/TB[a2];[v1][a2]overlay=0:0:eof_action=pass:format=auto,format=yuv420p[vout]")
    assert hf.overlay_graph([1.5, 4]) == today
    assert hf.overlay_graph([{"start": 1.5, "blend": "normal"}, 4]) == today


@pytest.mark.parametrize("blend,mode", [("screen", "screen"), ("add", "addition"), ("lighten", "lighten"),
                                        ("multiply", "multiply")])
def test_a_blended_burn_entry_mixes_with_ffmpegs_blend(blend, mode):
    graph = hf.overlay_graph([{"start": 2, "blend": blend}])
    assert f"blend=all_mode={mode}" in graph and graph.endswith("[vout]")
    assert ("drawbox=c=white" in graph) == (blend == "multiply")


def test_screen_burn_brightens_and_never_darkens(tmp_path):
    ff = _ffmpeg()
    if not ff:
        pytest.skip("no ffmpeg")
    base = tmp_path / "base.mp4"
    subprocess.run([ff, "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=0x404040:s=64x64:r=10", "-t", "1",
                    "-pix_fmt", "yuv420p", str(base)], check=True)
    leak = _mov(tmp_path, "leak.mov", "color=c=0x808080@0.6:s=64x64:r=10,format=rgba")
    out = tmp_path / "out.raw"
    graph = hf.overlay_graph([{"start": 0, "blend": "screen"}])
    subprocess.run([ff, "-v", "error", "-y", "-i", str(base), "-i", str(leak), "-filter_complex", graph,
                    "-map", "[vout]", "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "gray", str(out)], check=True)
    data = out.read_bytes()
    assert min(data) >= 0x40 - 2 and sum(data) / len(data) > 0x40 + 8


def test_rain_on_lens_doesnt_bring_a_glass_phone_block():
    items = [*_items(), hf._item({"name": "ios26-liquid-glass", "title": "iOS 26 Liquid Glass Home Screen", "tags": ["mockup"], "duration": 15}, "block", {})]
    names = [i["name"] for i in hf.search("rain on lens", items)]
    assert names[0] == "lens-rain" and "ios26-liquid-glass" not in names
    assert hf.search("rain on glass", items)[0]["name"] == "lens-rain"


def test_leak_and_flash_overlays_are_addable_but_the_shader_transition_is_not():
    leak = hf._item({"name": "organic-light-leak-overlay", "tags": ["light-leak", "film", "memory", "transition",
                                                                     "overlay", "media-treatment-overlay"]},
                    "block", {})
    flash = hf._item({"name": "editorial-flash-overlay", "tags": ["flash", "editorial", "social", "light",
                                                                  "transition", "overlay", "media-treatment-overlay"]},
                     "block", {})
    shader = hf._item({"name": "light-leak", "tags": ["transition", "shader"]}, "block", {})
    # The flash overlay comes out empty over a transparent page (check:anim S2).
    assert leak["addable"] and not flash["addable"] and not shader["addable"]
    assert "empty" in flash["reason"]
    assert leak["blend"] == flash["blend"] == "screen"
    # A one-shot leak covers the frame but keeps its own length: stretched to
    # a whole clip it was empty for its first and last 4 s (review:anim R7).
    assert leak["full_frame"] and leak["default_length"] != "whole"


def test_a_listing_saved_in_an_older_shape_is_fetched_again(tmp_path, monkeypatch):
    folder = tmp_path / "animations"
    folder.mkdir()
    old = {"revision": "", "items": [{"name": "organic-light-leak-overlay", "addable": False}]}
    (folder / "catalog.json").write_text(json.dumps(old), encoding="utf-8")
    calls = []

    def fake_cli(args, cwd, root=None, timeout=600):
        calls.append(args)
        listing = [{"name": "organic-light-leak-overlay", "tags": ["transition", "overlay", "light-leak"]}]
        return subprocess.CompletedProcess(args, 0, json.dumps(listing if args[2] == "block" else []), "")

    monkeypatch.setattr(hf, "run_cli", fake_cli)
    monkeypatch.setattr(hf, "_registry_revision", lambda root=None: "")
    monkeypatch.setattr(hf, "registry_item", lambda name, root=None: {})
    hf._catalog_cache.clear()
    try:
        items = {i["name"]: i for i in hf.catalog_all(data_dir=tmp_path)}
        assert calls and items["organic-light-leak-overlay"]["addable"] is True
        assert json.loads((folder / "catalog.json").read_text(encoding="utf-8"))["format"] == hf.CATALOG_FORMAT
    finally:
        hf._catalog_cache.clear()


def test_find_effect_never_trusts_an_older_saved_listing(tmp_path, monkeypatch):
    folder = tmp_path / "animations"
    folder.mkdir()
    (folder / "catalog.json").write_text(json.dumps({"items": [{"name": "x-leak", "addable": False}]}),
                                         encoding="utf-8")
    monkeypatch.setattr(hf, "registry_item", lambda name, root=None: {})
    hf._catalog_cache.clear()
    assert hf.find_effect("x-leak", data_dir=tmp_path) is None
    (folder / "catalog.json").write_text(json.dumps({"format": hf.CATALOG_FORMAT,
                                                     "items": [{"name": "x-leak", "addable": True}]}),
                                         encoding="utf-8")
    assert hf.find_effect("x-leak", data_dir=tmp_path)["addable"] is True


# ---- fix:anim round 1 (check:anim S1-S6, M6-M7; review:anim R1, R5, R7) ------------------

def _real_items():
    snow = hf._item({"name": "snow", "title": "Snow", "tags": ["snow", "weather", "overlay", "particles",
                                                              "media-treatment-overlay", "loopable"],
                     "variables": [{"id": "density", "type": "enum", "default": "sparse",
                                    "options": [{"value": "sparse"}, {"value": "dense"}]}],
                     "dimensions": {"width": 1920, "height": 1080}, "duration": 6}, "block", {})
    leak = hf._item({"name": "organic-light-leak-overlay", "title": "Organic Light Leak Overlay",
                     "description": "Finite CSS light-leak overlay for memory beats",
                     "tags": ["light-leak", "film", "transition", "overlay", "media-treatment-overlay"],
                     "duration": 4}, "block", {})
    stars = hf._item({"name": "starfield", "title": "Starfield", "tags": ["stars", "overlay", "particles"]},
                     "block", {})
    yt = hf._item({"name": "yt-lower-third", "title": "YouTube Lower Third", "tags": ["social", "overlay"],
                   "duration": 4.5}, "block", {})
    clean = hf._item({"name": "lt-clean-bar", "title": "Lower Third — Clean Bar",
                      "tags": ["lower-third", "overlay"], "duration": 4.8}, "block", {})
    neon = hf._item({"name": "lt-neon-border", "title": "Neon Border", "tags": ["lower-third", "glow"],
                     "variables": [{"id": "name", "type": "string", "default": "Dr. Maya Chen"},
                                   {"id": "role", "type": "string", "default": "Host"}], "duration": 4.8},
                    "block", {})
    flare = hf._item({"name": "lens-flare", "title": "Lens Flare", "tags": ["webgpu", "background", "flare"],
                      "description": "A camera lens flare on black"}, "block", {})
    lines = hf._item({"name": "falling-lines", "title": "Falling Lines",
                      "tags": ["webgpu", "background", "texture", "lines", "rain"]}, "block", {})
    hud = hf._item({"name": "camcorder-hud", "title": "Camcorder HUD",
                    "description": "Responsive REC, battery, editable date placeholder",
                    "tags": ["camcorder", "hud", "overlay", "media-treatment-overlay"], "duration": 4}, "block", {})
    scene = hf._item({"name": "glass-hero", "title": "Glass Hero", "tags": ["3d-object", "hero"]}, "block", {})
    return [*hf.templates(), snow, leak, stars, yt, clean, neon, flare, lines, hud, scene]


@pytest.mark.parametrize("given,want", [("Snow", "snow"), ("SNOW", "snow"), ("Rain on the lens", "lens-rain"),
                                        ("organic light leak", "organic-light-leak-overlay"),
                                        ("Falling rain", "rain"), ("Camcorder HUD", "camcorder-hud")])
def test_a_title_or_loose_name_finds_the_effect_meant(given, want):
    assert hf.by_title(given, _real_items())["name"] == want


def test_an_unclear_name_finds_nothing():
    assert hf.by_title("something nice", _real_items()) is None
    assert hf.by_title("", _real_items()) is None
    # Two lower thirds named alike: which one is unclear.
    one, two = (hf._item({"name": f"lower-third-{x}", "title": x, "tags": ["lower-third"],
                          "variables": [{"id": "text", "type": "string"}]}, "block", {}) for x in ("bild", "news"))
    assert hf.by_title("lower third", [*_real_items(), one, two]) is None


def test_backgrounds_fixed_words_and_measured_misfits_are_not_addable():
    items = {i["name"]: i for i in _real_items()}
    for name in ("lens-flare", "falling-lines"):
        assert not items[name]["addable"] and "hide the clip" in items[name]["reason"]
    assert not items["starfield"]["addable"] and "faint" in items["starfield"]["reason"]
    # HeyGen's name on the user's clip (S4), a sample name in a lower third (S3).
    assert not items["yt-lower-third"]["addable"] and not items["lt-clean-bar"]["addable"]
    assert items["lt-neon-border"]["addable"] and items["lt-neon-border"]["text"] == ["name", "role"]
    assert items["camcorder-hud"]["addable"] and items["snow"]["addable"]


def test_search_offers_only_effects_made_to_go_over_a_video():
    names = [i["name"] for i in hf.search("rain on the camera lens", _real_items())]
    assert names[0] == "lens-rain" and "lens-flare" not in names and "falling-lines" not in names
    assert "glass-hero" not in [i["name"] for i in hf.search("glass hero", _real_items())]


def test_the_listing_marks_the_effects_that_take_words():
    lines, _ = hf.page_lines([i for i in _real_items() if i["name"] == "lt-neon-border"])
    assert "text: name, role" in lines[0]


def test_a_word_effect_needs_the_words_and_never_shows_a_sample_name():
    declared = [{"id": "name", "type": "string", "default": "Dr. Maya Chen"},
                {"id": "role", "type": "string", "default": "Host"}]
    with pytest.raises(hf.HyperFramesError, match="shows words: set name and role"):
        hf.check_pick("lt-neon-border", {}, declared)
    # One line of their words ("a lower third that says GG WP", his
    # click-through of 2026-12-03): the other line is blank, never empty (an
    # empty one showed lower-third-bild's sample "Sonderbericht").
    assert hf.check_pick("lt-neon-border", {"name": "GG WP"}, declared) == {"name": "GG WP",
                                                                          "role": hf.BLANK_LINE}
    assert hf.check_pick("lt-neon-border", {"name": "GG WP", "role": "Raid"}, declared) == {"name": "GG WP",
                                                                                          "role": "Raid"}


def test_a_wordless_effect_refusal_names_the_ones_that_take_words():
    with pytest.raises(hf.HyperFramesError, match="lt-neon-border"):
        hf.check_pick("lt-soft-pill", {"text": "GG WP"}, [], others=lambda: "lt-neon-border (Neon Border)")


def test_a_one_shot_leak_keeps_its_length_and_snow_covers_the_clip():
    items = {i["name"]: i for i in _real_items()}
    assert items["organic-light-leak-overlay"]["default_length"] == 4
    assert items["snow"]["default_length"] == "whole"
    # review:anim-r2 A6: a freeze-frame dressing is one beat too.
    if "freeze-frame-dressing" in items:
        assert items["freeze-frame-dressing"]["default_length"] != "whole"
    assert hf.one_shot({"kind": "block", "tags": ["overlay"],
                        "description": "Timeline-driven paper, tape, and flash dressing for a freeze-frame"})
    assert not hf.one_shot({"kind": "block", "tags": ["weather"], "description": "Snow with a flash of wind"})


def test_an_unset_amount_starts_heaviest_and_a_faint_one_goes_one_step_heavier():
    declared = [{"id": "density", "type": "enum", "options": [{"value": "sparse"}, {"value": "dense"}]},
                {"id": "speed", "type": "enum", "options": [{"value": "calm"}, {"value": "gust"}]}]
    assert hf.heaviest_start(declared, {}) == {"density": "dense"}
    assert hf.heaviest_start(declared, {"density": "sparse"}) == {"density": "sparse"}
    assert hf.heavier_values(declared, {"density": "sparse", "speed": "calm"}) == {"density": "dense",
                                                                                 "speed": "calm"}


def test_a_responsive_hud_is_hosted_at_the_clips_own_size():
    hud = {i["name"]: i for i in _real_items()}["camcorder-hud"]
    assert hf.fit_mode(hud, "<div>REC</div>", (1080, 1920), (1920, 1080)) == "native"
    html = hf.block_root("camcorder-hud", {"width": 1920, "height": 1080}, (1080, 1920), 4, {}, mode="native")
    assert 'data-width="1080" data-height="1920"' in html.split('id="anim"')[1]
    assert "scale(1.000000)" in html


def test_layers_after_a_held_change_list_what_will_be():
    pytest.importorskip("fastapi")
    from server.animations_api import layers_after

    found = [{"name": "Animation: lens rain", "file": "a.mov", "start": 0.0, "duration": 21.5}]
    add = {"file": "b.mov", "start": 0, "duration": 4, "kind": "block", "label": "snow"}
    assert [x["file"] for x in layers_after(found, {"add": add})] == ["a.mov", "b.mov"]
    assert [x["file"] for x in layers_after(found, {"replace": {"file": "a.mov", "add": add}})] == ["b.mov"]
    retimed = layers_after(found, {"retime": {"file": "a.mov", "start": 1, "duration": 5}})
    assert retimed[0]["start"] == 1 and retimed[0]["duration"] == 5


def test_a_60_fps_project_gets_30_fps_animations():
    pytest.importorskip("fastapi")
    from server.animations_api import overlay_fps

    assert overlay_fps(60) == 30 and overlay_fps(30) == 30 and overlay_fps(25) == 25
    assert abs(overlay_fps(59.94) - 29.97) < 0.01 and overlay_fps(120) == 30
