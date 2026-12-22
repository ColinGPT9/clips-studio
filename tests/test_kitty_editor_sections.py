"""Editor suite step KG: a gaming clip's layout, Letterbox and Center as the
editor's own picture lanes (kitty_editor/sections.py).

A1: every lane, rebuilt by the editor's own placement rule (crop, then
contain-fit, then scale, stretch and offset: concat stage.rs footprint),
lands on the auto render's Plan (gaming.layout.plan) within a pixel, for
all 11 layouts. A2: placing the lanes on a saved project keeps the cuts,
speed, captions, music and language tabs, and puts the section lanes
directly above the main lane."""

import copy
import json

import pytest

from gaming import layout
from kitty_editor import languages, saved, sections

CAM = [0.02, 0.05, 0.25, 0.30]
CAM2 = [0.73, 0.05, 0.25, 0.30]
UI = [0.40, 0.0, 0.20, 0.06]        # under the editor's 10% crop floor on its height


def _settings(preset: str, **more) -> dict:
    return {"cam": CAM, "cam2": CAM2, "ui_box": UI, "preset": preset, "panels": [], **more}


def _heads(w: int, h: int) -> dict:
    return {"cam": (w * 0.14, h * 0.06, h * 0.2), "cam2": (w * 0.86, h * 0.07, h * 0.22)}


def _target(e, role: str) -> tuple:
    """Where the auto render shows a lane's picture (compose.py)."""
    dx, dy, dw, dh = e.dest
    if role.endswith("_fill"):
        return e.dest
    if e.fit == "contain":
        sw, sh = e.src[2], e.src[3]
        k = min(dw / sw, dh / sh)
        rw, rh = sw * k, sh * k
        ry = {"top": dy, "bottom": dy + dh - rh}.get(e.anchor, dy + (dh - rh) / 2)
        return dx + (dw - rw) / 2, ry, rw, rh
    if e.shift:
        return dx, dy + e.shift, dw, dh - e.shift
    return e.dest


CASES = [(p, None) for p in layout.PRESETS] + [("split", "fit"), ("half", "fit"), ("game_ui", "fit")]


@pytest.mark.parametrize("size", [(1920, 1080), (2560, 1440)])
@pytest.mark.parametrize("preset, fit", CASES)
def test_every_lane_lands_where_the_auto_render_puts_it(preset, fit, size):
    w, h = size
    settings = _settings(preset, **({"game_fit": fit} if fit else {}))
    plan = layout.plan(w, h, settings, _heads(w, h))
    lanes = sections.gaming_specs(settings, w, h, _heads(w, h))
    assert lanes[0]["role"] == "game" and lanes[0]["main"] and not any(spec["main"] for spec in lanes[1:])
    roles = [spec["role"] for spec in lanes]
    assert sorted(r for r in roles if not r.endswith("_fill")) == sorted(
        e.role for e in plan.elements if e.role != "bg")
    for spec in lanes:
        e = plan.element(spec["role"].removesuffix("_fill"))
        want = _target(e, spec["role"])
        got = sections.shown_box(spec, w, h)
        assert all(abs(a - b) <= 1.0 for a, b in zip(got, want)), (spec["role"], got, want)
        # The crop is the source box itself, unless it is under the floor.
        crop = spec["crop"] or {"left": 0, "top": 0, "right": 0, "bottom": 0}
        if not spec["masks"] or spec["masks"][0]["source"]["shape"] == "circle":
            src = e.src
            assert abs(crop["left"] - src[0] / w) < 0.001 and abs(crop["top"] - src[1] / h) < 0.001
            assert abs(1 - crop["right"] - (src[0] + src[2]) / w) < 0.001
        assert crop["left"] + crop["right"] <= 0.9 and crop["top"] + crop["bottom"] <= 0.9
        assert 0.05 <= spec["scale"] <= 8 and abs(spec["offsetX"]) <= 1 and abs(spec["offsetY"]) <= 1
        assert spec["background"] is None or spec["role"] == "game"
    # The blur backdrop only where the game is shown whole (Blurred, a stack set to fit).
    whole = plan.element("game").fit == "contain"
    assert (lanes[0]["background"] == {"kind": "blur", "amount": 1.0}) == whole


def _drawn(spec, w, h):
    """The box as the editor draws it, in pixels of its decoder's picture and
    of the canvas (concat-export fitted_size, concat-render Geometry::of)."""
    crop = spec["crop"] or {"left": 0, "top": 0, "right": 0, "bottom": 0}
    fit = min(1080 / round(w * (1 - crop["left"] - crop["right"])), 1920 / round(h * (1 - crop["top"] - crop["bottom"])))
    made = [int(side * fit + 0.5) // 2 * 2 for side in (w, h)]
    out = []
    for side, a, b, offset, edge, stretch in ((made[0], "left", "right", "offsetX", 1080, 1.0),
                                              (made[1], "top", "bottom", "offsetY", 1920, spec["stretchY"])):
        size = side * (1 - crop[a] - crop[b])
        fitted = round(size)
        long = fitted * spec["scale"] * stretch
        out.append((side * crop[a], size, (edge - fitted) // 2 + fitted / 2 + spec[offset] * edge - long / 2, long))
    return out


@pytest.mark.parametrize("size", [(1920, 1080), (2560, 1440), (1280, 720)])
def test_a_section_sits_on_whole_pixels_at_the_size_the_editor_decodes(size):
    """Placed at a fraction of a pixel the picture comes out softer than the source."""
    w, h = size
    for src, rect in (((0.279167, 0, 0.509375, 1), (0, 728, 1080, 1192)),       # split's game
                      ((0.279167, 0, 0.632292, 1), (0, 960, 1080, 960))):       # half's
        src = (src[0] * w, src[1] * h, src[2] * w, src[3] * h)
        for start, long, at, shown in _drawn(sections.place_box(src, rect, w, h), w, h):
            assert start == pytest.approx(round(start), abs=0.01) and at == pytest.approx(round(at), abs=0.01)
            assert long == pytest.approx(shown, abs=0.01) and long == pytest.approx(round(long), abs=0.01)


def test_a_side_too_far_off_keeps_its_stretch_and_the_other_side_still_sits_whole():
    x, y = _drawn(sections.place_box((38, 648, 480, 304.3), (0, 40, 1080, 688), 1920, 1080), 1920, 1080)
    assert x == pytest.approx((86, 1080, 0, 1080), abs=0.01)
    assert y[2:] == pytest.approx((40, 688), abs=0.01)
    # A box that does not fill the canvas keeps the numbers it always had.
    small = sections.place_box((38, 650, 480, 298), (314, 218, 452, 282), 1920, 1080)
    assert small["scale"] == pytest.approx(452 / 1080, abs=1e-6)
    assert small["crop"]["left"] == round(38 / 1920, 6)


def test_circle_facecams_are_circle_masks_and_square_boxes():
    for preset, roles in (("circle_cam", ["cam"]), ("dual_cam", ["cam", "cam2"])):
        lanes = {s["role"]: s for s in sections.gaming_specs(_settings(preset), 1920, 1080, _heads(1920, 1080))}
        for role in roles:
            mask = lanes[role]["masks"][0]
            assert mask["source"]["shape"] == "circle" and mask["feather"] == 0 and mask["mode"] == "add"
            assert mask["source"]["width"] == pytest.approx(1.0) and mask["source"]["height"] == pytest.approx(1.0)
            assert mask["x"] == pytest.approx(0) and mask["y"] == pytest.approx(0)


def test_a_webcam_moved_down_for_the_top_bar_has_a_blur_of_itself_under_it():
    settings = _settings("split")
    heads = {"cam": (1920 * 0.14, 1080 * 0.052, 1080 * 0.2)}         # high in the webcam
    plan = layout.plan(1920, 1080, settings, heads)
    assert plan.element("cam").shift > 0
    lanes = sections.gaming_specs(settings, 1920, 1080, heads)
    roles = [s["role"] for s in lanes]
    assert roles.index("cam_fill") == roles.index("cam") - 1       # under it
    fill = lanes[roles.index("cam_fill")]
    assert fill["videoEffects"] == [{"id": "concat.gaussian-blur", "params": {"radius": 50.0}, "enabled": True}]
    assert fill["name"] == "Webcam blur"


def test_a_box_under_the_crop_floor_gets_a_grown_crop_and_a_box_mask():
    lanes = {s["role"]: s for s in sections.gaming_specs(_settings("game_ui"), 1920, 1080)}
    ui = lanes["ui"]
    crop = ui["crop"]
    assert 1 - crop["top"] - crop["bottom"] == pytest.approx(sections.CROP_FLOOR, abs=1e-4)
    assert ui["masks"][0]["source"]["shape"] == "rectangle"


def test_letterbox_and_center_are_one_lane_from_the_source():
    letterbox = sections.framing_specs("letterbox", 1920, 1080)
    assert len(letterbox) == 1 and letterbox[0]["scale"] == 1.0 and letterbox[0]["background"]["kind"] == "blur"
    assert sections.shown_box(letterbox[0], 1920, 1080) == pytest.approx((0, 960 - 303.75, 1080, 607.5))
    center = sections.framing_specs("center", 1920, 1080)
    assert center[0]["background"] is None
    x, y, w, h = sections.shown_box(center[0], 1920, 1080)
    assert h == pytest.approx(1920) and x == pytest.approx(540 - w / 2) and w > 1080


def test_the_mode_and_the_layout_the_picker_shows():
    config = {"clips": {"vertical": True}}
    g = {"cam": [0.1, 0.1, 0.2, 0.2], "preset": "split", "by": "video", "layout": "split",
         "used_preset": "circle_cam", "used_cam": [0.11, 0.1, 0.2, 0.2]}
    shown = sections.layout_of({"gaming": g}, None, config)
    assert shown == {"kind": "gaming", "gaming": {"cam": [0.11, 0.1, 0.2, 0.2], "preset": "circle_cam"}}
    assert sections.mode({"gaming": g}, None, config) == "gaming"
    assert sections.mode({"gaming": g}, None, config, source_ok=False) == "base"
    assert sections.mode({"crop": "letterbox"}, None, config) == "letterbox"
    assert sections.mode({"crop": "center"}, None, config) == "center"
    assert sections.mode({}, None, config) == "base"
    assert sections.mode({"gaming": g}, {"layout": {"kind": "framing", "crop": "center"}}, config) == "center"
    assert sections.layout_of({}, {"layout": {"kind": "framing", "crop": "letterbox"}}, config)["crop"] == "letterbox"
    for opts, cfg in (({"profile": "longform"}, config), ({"vertical_live": True}, config),
                      ({"podcast": True}, config), ({"sport": "basketball"}, config),
                      ({}, {"clips": {"vertical": False}})):
        assert sections.layout_of(opts, None, cfg) is None, opts
        assert sections.mode(opts, None, cfg) == "base"


def test_the_layout_keys_are_the_gaming_renders():
    run = pytest.importorskip("gaming.run", exc_type=ImportError)
    assert sections.LAYOUT_KEYS == run.LAYOUT_KEYS


def test_a_layout_the_app_picked_opens_as_it_was_drawn():
    # No preset stored (the app chose Half itself): the render drew the game
    # whole with the webcam on top (gaming.layout.resolve), so the editor does too.
    auto = sections.gaming_of({"gaming": {"cam": [0.1, 0.1, 0.2, 0.2], "used_preset": "half"}})
    assert auto["preset"] == "half" and auto["game_fit"] == "fit" and auto["order"] == "cam_top"
    below = sections.gaming_of({"gaming": {"cam": [0.1, 0.1, 0.2, 0.2], "cam_position": "bottom",
                                           "game_fit": "fill", "used_preset": "half"}})
    assert below["order"] == "game_top" and below["game_fit"] == "fill"
    chosen = sections.gaming_of({"gaming": {"cam": [0.1, 0.1, 0.2, 0.2], "preset": "half", "used_preset": "half"}})
    assert "game_fit" not in chosen and "order" not in chosen
    layout = pytest.importorskip("gaming.layout", exc_type=ImportError)
    g = {"cam": [0.1, 0.1, 0.2, 0.2]}
    drawn = layout.resolve(g)
    assert {k: drawn[k] for k in ("preset", "game_fit", "order")} == {k: auto[k] for k in ("preset", "game_fit", "order")}


def test_heads_come_from_the_render_or_the_cache_else_they_are_looked_for():
    g = {"cam": [0.1, 0.1, 0.2, 0.2], "used_cam": [0.1, 0.1, 0.2, 0.2], "heads_norm": {"cam": [0.2, 0.15, 0.25]}}
    settings = sections.gaming_of({"gaming": g})
    assert sections.heads_from({"gaming": g}, settings, 1920, 1080) == {"cam": (384.0, 162.0, 270.0)}
    moved = {**settings, "cam": [0.5, 0.1, 0.2, 0.2]}
    assert sections.heads_from({"gaming": g}, moved, 1920, 1080) is None
    cached = {"cam": {"box": [0.5, 0.1, 0.2, 0.2], "head": [0.6, 0.12, 0.2]}}
    assert sections.heads_from({"gaming": g}, moved, 1920, 1080, cached)["cam"] == pytest.approx((1152, 129.6, 216))
    nobody = {"cam": {"box": [0.5, 0.1, 0.2, 0.2], "head": None}}
    assert sections.heads_from({"gaming": g}, moved, 1920, 1080, nobody) == {}


# ---- A2: the lanes on a saved project -------------------------------------------------------------

def _video(cid, track, start, dur, source_start, **more):
    return {"id": cid, "trackId": track, "mediaId": "m1", "kind": "video", "name": "source.mp4", "start": start,
            "duration": dur, "sourceStart": source_start, "speed": 1.25, "volume": 0.8, "scale": 1.0,
            "offsetX": 0.0, "offsetY": 0.0, "rotation": 0.0, "opacity": 1.0, "fadeIn": 0.2, "fadeOut": 0.0,
            "videoEffects": [], "filters": [], "preservePitch": True, **more}


def _text(cid, track, start, dur, words):
    return {"id": cid, "trackId": track, "mediaId": "", "kind": "text", "name": words, "start": start,
            "duration": dur, "text": {"content": words}}


def _project() -> dict:
    def tab(tid, prefix):
        clips = [_video(f"{prefix}2", f"{prefix}T4", 0.0, 2.4, 104.0), _video(f"{prefix}3", f"{prefix}T4", 2.4, 4.0, 110.0)]
        clips += [_text(f"{prefix}10", f"{prefix}t6", 0.0, 2.0, "hello"), _text(f"{prefix}11", f"{prefix}t6", 2.0, 2.0, "there")]
        clips.append({"id": f"{prefix}20", "trackId": f"{prefix}t9", "mediaId": "m3", "kind": "audio", "start": 0.0,
                      "duration": 6.4, "volume": 0.2})
        tracks = [{"id": t, "muted": False, "visible": True}
                  for t in (f"{prefix}t9", f"{prefix}T1", f"{prefix}T4", f"{prefix}t6")]
        return {"id": tid, "name": tid, "tracks": tracks, "clips": clips,
                "video": {"width": 1080, "height": 1920, "rateNum": 60, "rateDen": 1}}

    tabs = [tab("TL1", "a"), tab("tl30", "b")]
    return {"name": "Clip", "media": [{"id": "m1", "path": "D:/v/source.mp4"}, {"id": "m3", "path": "D:/p/music.mp3"}],
            "timelines": tabs, "activeTimelineId": "TL1", "tracks": tabs[0]["tracks"], "clips": tabs[0]["clips"]}


def _mint_for(project):
    counter = [languages._highest(project)]

    def mint(prefix):
        counter[0] += 1
        return f"{prefix}{counter[0]}"
    return mint, counter[0]


def test_placing_keeps_the_cuts_and_puts_the_sections_right_above_the_main_lane():
    project = _project()
    untouched = {t["id"]: [copy.deepcopy(c) for c in t["clips"] if c["kind"] != "video"] for t in project["timelines"]}
    mint, highest = _mint_for(project)
    lanes = sections.gaming_specs(_settings("game_ui"), 1920, 1080, _heads(1920, 1080))
    sections.place(project, lanes, ["m1"], mint)
    for timeline in project["timelines"]:
        ids = [t["id"] for t in timeline["tracks"]]
        main = next(t for t in timeline["tracks"] if t.get("kittyRole") == "game")
        at = ids.index(main["id"])
        above = timeline["tracks"][at + 1: at + len(lanes)]
        assert [t["kittyRole"] for t in above] == [s["role"] for s in lanes[1:]]     # bottom first, as stored
        assert ids[-1].endswith("t6")                                               # captions stay on top
        by_lane = {}
        for c in timeline["clips"]:
            if c["kind"] == "video":
                by_lane.setdefault(c["trackId"], []).append(c)
        timing = {lane: [(c["start"], c["duration"], c["sourceStart"], c["speed"]) for c in sorted(cs, key=lambda c: c["start"])]
                  for lane, cs in by_lane.items()}
        assert len(timing) == len(lanes) and len({tuple(v) for v in timing.values()}) == 1
        for c in timeline["clips"]:
            if c["kind"] != "video":
                continue
            if c["trackId"] == main["id"]:
                assert not c.get("muted") and c["kittyRole"] == "game" and c["volume"] == 0.8
            else:
                assert c["muted"] is True and "background" not in c and int(c["id"][1:]) > highest
                assert c["name"] in ("Webcam", "Game UI", "Webcam blur")
        assert [c for c in timeline["clips"] if c["kind"] != "video"] == untouched[timeline["id"]]


def test_placing_again_takes_the_earlier_sections_off_first():
    project = _project()
    mint, _ = _mint_for(project)
    sections.place(project, sections.gaming_specs(_settings("duo_split"), 1920, 1080), ["m1"], mint)
    sections.place(project, sections.framing_specs("letterbox", 1920, 1080), ["m1"], mint)
    timeline = project["timelines"][0]
    assert len(timeline["tracks"]) == 4
    main = [c for c in timeline["clips"] if c["kind"] == "video"]
    assert [c["id"] for c in main] == ["a2", "a3"]
    assert all(c["kittyRole"] == "picture" and "crop" not in c and c["background"]["kind"] == "blur" for c in main)
    json.dumps(project)


# ---- KG-link: a column's pieces share a time link, the captions a look link ---------------------

def _columns(timeline: dict) -> dict:
    """Every video piece by its time link."""
    out: dict = {}
    for c in timeline["clips"]:
        if c["kind"] == "video":
            out.setdefault(c.get(sections.TIME_LINK), []).append(c)
    return out


def _record(*lines) -> dict:
    return {"follow": {"lines": [{"start": a, "end": b, "text": t} for a, b, t in lines]}}


def test_each_columns_pieces_share_one_time_link_the_main_pieces_id():
    project = _project()
    mint, _ = _mint_for(project)
    lanes = sections.gaming_specs(_settings("game_ui"), 1920, 1080, _heads(1920, 1080))
    sections.place(project, lanes, ["m1"], mint)
    for timeline in project["timelines"]:
        main = next(t["id"] for t in timeline["tracks"] if t.get("kittyRole") == "game")
        columns = _columns(timeline)
        mains = [c for c in timeline["clips"] if c["kind"] == "video" and c["trackId"] == main]
        assert sorted(columns) == sorted(c["id"] for c in mains)
        for piece in mains:
            column = columns[piece["id"]]
            assert len(column) == len(lanes) and len({c["trackId"] for c in column}) == len(lanes)
            assert {(c["start"], c["duration"]) for c in column} == {(piece["start"], piece["duration"])}
        assert all(sections.LOOK_LINK not in c for c in timeline["clips"])     # no record: no look link
    json.dumps(project)


def test_a_layout_change_keeps_the_links_and_an_existing_link_is_kept():
    project = _project()
    mint, _ = _mint_for(project)
    sections.place(project, sections.gaming_specs(_settings("duo_split"), 1920, 1080), ["m1"], mint)
    first = {c["id"]: c[sections.TIME_LINK] for c in project["timelines"][0]["clips"]
             if c["kind"] == "video" and c.get("kittyRole") == "game"}
    # A piece split in the editor: its tail keeps the column it was given there.
    project["timelines"][0]["clips"].append(
        _video("a40", "aT4", 6.4, 1.0, 120.0, **{sections.TIME_LINK: "a41"}))
    sections.place(project, sections.gaming_specs(_settings("game_ui"), 1920, 1080, _heads(1920, 1080)), ["m1"], mint)
    timeline = project["timelines"][0]
    columns = _columns(timeline)
    assert first == {"a2": "a2", "a3": "a3"}
    assert sorted(columns) == ["a2", "a3", "a41"]
    assert all(len(v) == len(sections.gaming_specs(_settings("game_ui"), 1920, 1080, _heads(1920, 1080)))
               for v in columns.values())
    sections.place(project, sections.framing_specs("letterbox", 1920, 1080), ["m1"], mint)
    columns = _columns(project["timelines"][0])
    assert sorted(columns) == ["a2", "a3", "a41"] and all(len(v) == 1 for v in columns.values())


def test_with_a_caption_record_every_caption_title_shares_the_look_link():
    project = _project()
    for timeline in project["timelines"]:     # a hook and a watermark: titles on lanes of their own
        p = "a" if timeline["id"] == "TL1" else "b"
        timeline["tracks"] += [{"id": f"{p}t7", "muted": False, "visible": True},
                               {"id": f"{p}t8", "muted": False, "visible": True}]
        timeline["clips"] += [_text(f"{p}12", f"{p}t7", 0.0, 3.0, "WATCH THIS"),
                              _text(f"{p}13", f"{p}t8", 0.0, 6.4, "@me")]
    mint, _ = _mint_for(project)
    sections.place(project, sections.framing_specs("center", 1920, 1080), ["m1"], mint,
                   captions=_record((0.0, 2.0, "hello"), (2.0, 4.0, "there")))
    for timeline in project["timelines"]:
        looks = {c["text"]["content"]: c.get(sections.LOOK_LINK) for c in timeline["clips"] if c["kind"] == "text"}
        assert looks == {"hello": "captions", "there": "captions", "WATCH THIS": None, "@me": None}


def test_finish_clip_links_every_tab_and_keeps_the_rest():
    project = _project()
    assert sections.finish_clip(None)(copy.deepcopy(project)) == project      # no captions: nothing changes
    saved = sections.finish_clip({"follow": None})(copy.deepcopy(project))      # no record: the lane with the most titles
    for timeline in saved["timelines"]:
        assert [c.get(sections.LOOK_LINK) for c in timeline["clips"] if c["kind"] == "text"] == ["captions"] * 2
        assert all(sections.LOOK_LINK not in c for c in timeline["clips"] if c["kind"] != "text")
    assert sections.finish_clip(None, app="reels")(copy.deepcopy(project))["kittyPhonePreview"] == "reels"


# ---- A6: the real editor draws the lanes where the auto render does ------------------------------

@pytest.mark.skipif(not __import__("os").environ.get("CLIPS_KITTY_EDITOR_DIR"),
                    reason="needs Clips Kitty Editor named by CLIPS_KITTY_EDITOR_DIR (no window is opened)")
@pytest.mark.parametrize("preset", list(layout.PRESETS))
def test_the_real_editor_draws_each_section_where_the_auto_render_does(tmp_path, monkeypatch, preset):
    """A synthetic 1920x1080 60 fps source with a webcam and a UI strip of
    their own, built headless and drawn with the editor's preview_frame; the
    same window rendered by gaming/compose.py. Each section matches (SSIM)
    and sits within about a pixel (phase correlation)."""
    import subprocess

    cv2 = pytest.importorskip("cv2")
    np = pytest.importorskip("numpy")
    from core import binaries
    from gaming import compose
    from kitty_editor import automation, build

    exe = binaries.editor_exe()
    if exe is None:
        pytest.skip("no editor in CLIPS_KITTY_EDITOR_DIR")
    # The headless editor's own settings and logs stay in the test's folder.
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "localappdata"))
    ffmpeg = binaries.ffmpeg()
    source = tmp_path / "source.mp4"
    graph = ("[0:v]scale=1920:1080,setsar=1[bg];[1:v]scale=480:324[cam];[2:v]scale=384:64[ui];"
             "[3:v]scale=480:324[cam2];[bg][cam]overlay=38:54[a];[a][ui]overlay=768:0[b];[b][cam2]overlay=1402:54[v]")
    subprocess.run([ffmpeg, "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=1920x1080:rate=60:duration=8",
                    "-f", "lavfi", "-i", "mandelbrot=size=480x324:rate=60", "-f", "lavfi",
                    "-i", "rgbtestsrc=size=384x64:rate=60", "-f", "lavfi",
                    "-i", "testsrc=size=480x324:rate=60", "-filter_complex", graph, "-map", "[v]", "-t", "8",
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "12", "-pix_fmt", "yuv420p", str(source)],
                   check=True)
    start, length, w, h = 2.0, 4.0, 1920, 1080
    settings = {"cam": CAM, "cam2": CAM2, "ui_box": UI, "preset": preset, "panels": []}
    heads = {"cam": (w * 0.14, h * 0.07, h * 0.25), "cam2": (w * 0.86, h * 0.07, h * 0.25)}
    lanes = sections.gaming_specs(settings, w, h, heads)
    home = tmp_path / "home"
    home.mkdir()
    plan = build.plan_clip(opts={}, window=length, base_seconds=length, lines=[], canvas=(1080, 1920), captions=False)
    canvas = {"width": 1080, "height": 1920, "fps_num": 60, "fps_den": 1}
    with automation.Session(exe, [home, tmp_path], home / "build.log") as s:
        project_dir = build.apply_clip_plan(s, home, "Clip", canvas, source, plan, window=(start, length), frame=False)
    with automation.Session(exe, [home, tmp_path], home / "place.log") as s:
        s.tool("project_open", path=project_dir)
        saved.patch_open(s, project_dir, sections.finish_source(lanes, source), kind="layout", roots=[tmp_path])
        s.tool("project_save", path=project_dir)
        s.tool("project_close", path=project_dir, save=True)
    at = 1.5 + 0.5 / 60
    drawn = tmp_path / "editor.png"
    with automation.Session(exe, [home, tmp_path], home / "check.log") as s:
        s.tool("project_open", path=project_dir)
        s.tool("preview_frame", path=project_dir, time=at, width=1080, height=1920, output=str(drawn))
        s.tool("project_close", path=project_dir, save=False)
    cut, auto, auto_png = tmp_path / "cut.mp4", tmp_path / "auto.mp4", tmp_path / "auto.png"
    subprocess.run([ffmpeg, "-y", "-v", "error", "-ss", str(start), "-i", str(source), "-t", str(length),
                    "-c:v", "libx264", "-crf", "10", str(cut)], check=True)
    from gaming import layout as gl

    compose.render(cut, auto, gl.plan(w, h, settings, heads), normalize=False)
    subprocess.run([ffmpeg, "-y", "-v", "error", "-ss", f"{at:.4f}", "-i", str(auto), "-frames:v", "1",
                    str(auto_png)], check=True)
    ed = cv2.cvtColor(cv2.imread(str(drawn)), cv2.COLOR_BGR2GRAY).astype(np.float32)
    au = cv2.cvtColor(cv2.imread(str(auto_png)), cv2.COLOR_BGR2GRAY).astype(np.float32)
    for spec in lanes:
        if spec["role"].endswith("_fill"):
            continue
        x, y, bw, bh = (int(round(v)) for v in sections.shown_box(spec, w, h))
        x0, y0, x1, y1 = max(0, x + 4), max(0, y + 4), min(1080, x + bw - 4), min(1920, y + bh - 4)
        if spec["masks"] and spec["masks"][0]["source"]["shape"] == "circle":
            cx, cy, r = (x0 + x1) / 2, (y0 + y1) / 2, (x1 - x0) * 0.35
            x0, x1, y0, y1 = int(cx - r), int(cx + r), int(cy - r), int(cy + r)
        a, b = ed[y0:y1, x0:x1], au[y0:y1, x0:x1]
        (dx, dy), _ = cv2.phaseCorrelate(a, b)
        assert abs(dx) <= 1.5 and abs(dy) <= 1.5, (spec["role"], dx, dy)
        ma, mb = cv2.GaussianBlur(a, (11, 11), 1.5), cv2.GaussianBlur(b, (11, 11), 1.5)
        va = cv2.GaussianBlur(a * a, (11, 11), 1.5) - ma * ma
        vb = cv2.GaussianBlur(b * b, (11, 11), 1.5) - mb * mb
        cov = cv2.GaussianBlur(a * b, (11, 11), 1.5) - ma * mb
        c1, c2 = (0.01 * 255) ** 2, (0.03 * 255) ** 2
        score = float((((2 * ma * mb + c1) * (2 * cov + c2)) / ((ma * ma + mb * mb + c1) * (va + vb + c2))).mean())
        print(f"A6 {preset} {spec['role']}: shift {dx:+.2f},{dy:+.2f} px, SSIM {score:.3f}")
        assert score >= 0.9, (spec["role"], score)


@pytest.mark.parametrize("input_i, input_tp, expected", [
    ("-25.0", "-20.0", 3.5481),     # quiet: brought up to -14 LUFS, peak stays under -1.5 dBTP
    ("-25.0", "-6.0", 1.6788),      # quiet with loud moments: held at -1.5 dBTP (no limiter in the export)
    ("-15.0", "0.03", 0.8385),      # already peaking: brought down to -1.5 dBTP
])
def test_the_sound_gain_never_takes_a_peak_past_the_target(monkeypatch, input_i, input_tp, expected):
    import subprocess

    stats = f'{{\n "input_i" : "{input_i}",\n "input_tp" : "{input_tp}",\n "input_lra" : "5.0"\n}}'
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, "", stats))
    assert sections.loudness_gain("clip.mp4", 0.0, 10.0) == pytest.approx(expected, abs=1e-3)


def test_a_clip_from_the_source_is_levelled_by_one_gain_on_every_piece():
    """eng:save-loudness, fix:voice-fix-1: the render's levelling as the
    editor's Even Loudness, first on each main lane piece of every tab with
    one gain for the whole clip (not a Normalize Loudness, which levels each
    piece on its own and jumps at every cut), before the piece's own volume;
    the picture copies, the music and the captions get none. Taken off
    again (a levelled base video under the pieces) only where it is ours."""
    lanes = sections.framing_specs("two_boxes", 1920, 1080)
    placed = sections.finish_source(lanes, "D:/v/source.mp4", level=6.5)(_project())
    assert sections.level_effect(6.5) == {"id": "concat.clip-loudness", "params": {"gain": 6.5}, "enabled": True}
    for tab in placed["timelines"]:
        main = [c for c in tab["clips"] if c.get("kittyRole") == "picture"]
        assert len(main) == 2 and all(c["filters"] == [sections.level_effect(6.5)] for c in main)
        assert all(c["volume"] == 0.8 for c in main)          # the piece's own volume, after it
        others = [c for c in tab["clips"] if c.get("kittyRole") != "picture"]
        assert others and not any(c.get("filters") for c in others)
    # Not without a gain (a clip made with the levelling off, or not measured).
    plain = sections.finish_source(lanes, "D:/v/source.mp4")(_project())
    assert not any(c.get("filters") for t in plain["timelines"] for c in t["clips"])

    # Twice is once; the person's own effects stay after it.
    project = _project()
    project["timelines"][0]["clips"][0]["filters"] = [{"id": "concat.echo", "params": {}, "enabled": True}]
    assert sections.level_main_lane(project, ["m1"], 4.0) == 4
    assert sections.level_main_lane(project, ["m1"], 4.0) == 0
    assert [e["id"] for e in project["timelines"][0]["clips"][0]["filters"]] == ["concat.clip-loudness", "concat.echo"]
    # A new gain is the same on every piece again.
    assert sections.level_main_lane(project, ["m1"], 5.5) == 4
    gains = {e["params"]["gain"] for t in project["timelines"] for c in t["clips"]
             for e in c.get("filters") or () if e["id"] == "concat.clip-loudness"}
    assert gains == {5.5}
    # Off: ours goes, the echo and a Normalize Loudness set by hand stay.
    theirs = {"id": "concat.loudness", "params": {"target": -18.0}, "enabled": True}
    project["timelines"][1]["clips"][0]["filters"] = [theirs]
    assert sections.level_main_lane(project, ["m1"], None) == 3
    assert project["timelines"][0]["clips"][0]["filters"] == [{"id": "concat.echo", "params": {}, "enabled": True}]
    assert project["timelines"][1]["clips"][0]["filters"] == [theirs]
    assert not any(c.get("filters") for c in project["timelines"][0]["clips"][1:])
    # A piece with the person's own Normalize Loudness is never given ours on top.
    assert sections.level_main_lane(project, ["m1"], 4.0) == 3
    assert project["timelines"][1]["clips"][0]["filters"] == [theirs]


def test_the_level_gain_is_measured_through_the_editors_own_chain(monkeypatch):
    """The window measured once plain, then through the Even Loudness chain
    (the limiter takes some back), and the gain to the half dB; None for a
    window that can't be measured or is silent."""
    from video.encoding import LOUDNESS_LUFS

    asked = []

    def measure(source, start=0.0, length=None, chain=""):
        asked.append((start, length, chain))
        if not chain:
            return -24.0, -3.0
        gain = float(chain.split("volume=")[1].split("dB")[0])
        return -24.0 + gain - (2.0 if gain > 9 else 0.0), -1.5     # the limiter takes 2 LU of a big gain
    monkeypatch.setattr(sections, "_measure", measure)
    gain = sections.level_gain("D:/v/source.mp4", 30.0, 20.0)
    assert gain == 12.0
    assert all(a[:2] == (30.0, 20.0) for a in asked)
    assert asked[1][2] == sections.LEVEL_CHAIN.format(gain=LOUDNESS_LUFS + 24.0)
    monkeypatch.setattr(sections, "_measure", lambda *a, **k: (None, float("-inf")))
    assert sections.level_gain("D:/v/source.mp4", 0.0, 5.0) is None
    monkeypatch.setattr(sections, "_measure", lambda *a, **k: (-80.0, -60.0))
    assert sections.level_gain("D:/v/source.mp4", 0.0, 5.0) is None


def test_the_level_chain_is_the_editor_packages_chain():
    """LEVEL_CHAIN is what the fork's concat.clip-loudness runs, to the
    letter (its fixtures), so the gain measured is the gain heard."""
    assert sections.LEVEL_CHAIN.format(gain=-24.0) == (
        "aresample=192000,volume=-24.00dB,alimiter=limit=0.8414:attack=5:release=50:level=disabled:latency=1,"
        "asoftclip=type=hard:threshold=0.8414")


def test_a_cut_lane_with_one_gain_holds_its_peaks_and_level_at_the_cuts(tmp_path):
    """fix:voice-fix-1 on real sound: the window cut into 2.5 s pieces, each
    run through the Even Loudness chain at the one gain, joined again, lands
    within 1 LU of the target and under -1 dBTP; and each piece's 0.4 s
    loudness right after a cut is within 1 LU of the uncut sound's there (a
    per-piece loudnorm was up to 6.5 LU off)."""
    _ffmpeg_or_skip()
    import subprocess

    from core.binaries import ffmpeg
    from video.encoding import LOUDNESS_LUFS

    source = _speech_like(tmp_path / "source.wav", seconds=10.0)
    gain = sections.level_gain(source, 0.0, 10.0)
    assert gain is not None and gain > 3
    chain = sections.LEVEL_CHAIN.format(gain=gain)
    pieces = []
    for n in range(4):
        piece = tmp_path / f"p{n}.wav"
        subprocess.run([ffmpeg(), "-hide_banner", "-v", "error", "-y", "-ss", f"{n * 2.5}", "-t", "2.5", "-i", str(source),
                        "-af", f"{chain},aresample=48000", "-c:a", "pcm_s16le", str(piece)], check=True, timeout=60)
        pieces.append(piece)
    joined = tmp_path / "joined.wav"
    listing = tmp_path / "list.txt"
    listing.write_text("".join(f"file '{p.as_posix()}'\n" for p in pieces), encoding="utf-8")
    subprocess.run([ffmpeg(), "-hide_banner", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(listing),
                    "-c", "copy", str(joined)], check=True, timeout=60)
    whole = tmp_path / "whole.wav"
    subprocess.run([ffmpeg(), "-hide_banner", "-v", "error", "-y", "-i", str(source),
                    "-af", f"{chain},aresample=48000", "-c:a", "pcm_s16le", str(whole)], check=True, timeout=60)
    measured, peak = sections._measure(joined)
    assert abs(measured - LOUDNESS_LUFS) <= 1.0, measured
    assert peak <= -1.0, peak
    for cut in (2.5, 5.0, 7.5):
        a, _ = sections._measure(joined, cut, 0.4)
        b, _ = sections._measure(whole, cut, 0.4)
        assert a is not None and b is not None and abs(a - b) <= 1.0, (cut, a, b)


# ---- step RF ----------------------------------------------------------------------------------

def test_two_boxes_are_two_lanes_and_finish_source_cuts_places_and_tags(tmp_path):
    from kitty_editor import reframe

    boxes = sections.framing_specs("two_boxes", 1920, 1080)
    assert [(s["role"], s["main"]) for s in boxes] == [("picture", True), ("picture2", False)]
    assert sections.NAMES["picture2"] == "Bottom box" and "two_boxes" in sections.FRAMINGS
    keys = [[f, 300.0 if f < 300 else 1000.0] for f in sorted(set(range(0, 600, 8)) | {299, 300})]
    framing = {"v": 1, "layout": "full", "crop_w": 606, "src": [1920, 1080], "fps": "60/1", "start": 100.0,
               "seconds": 10.0, "frames": 600, "keys": keys, "shots": [[0, 300], [300, 600]]}
    lanes = reframe.lane_specs(framing)
    placed = sections.finish_source(lanes, "D:/v/source.mp4", reframe=framing)(_project())
    for tab in placed["timelines"]:
        main = sorted((c for c in tab["clips"] if c.get("kittyRole") == "picture"), key=lambda c: c["start"])
        # The first piece (source 104 to 107) is cut at the shot's start, 105.0, on every tab.
        assert [c["kittyReframe"]["shot"] for c in main] == ["picture-0", "picture-1", "picture-1"]
        assert [c["sourceStart"] for c in main] == pytest.approx([104.0, 105.0, 110.0])
    # Without a framing (a gaming clip, Letterbox, Center) nothing is cut.
    placed = sections.finish_source(sections.framing_specs("letterbox", 1920, 1080), "D:/v/source.mp4")(_project())
    assert len([c for c in placed["timelines"][0]["clips"] if c["kind"] == "video"]) == 2
    assert not any("kittyReframe" in c for c in placed["timelines"][0]["clips"])


# ---- a spoken take levelled in its own file (ux:voice-2) ----------------------------------------

def _speech_like(path, seconds=2.0, rate=24000):
    """A quiet take with speech's shape: a tone in bursts, its peaks far
    over its loudness (as a voice's are), well under the renders' target."""
    import math
    import wave

    frames = bytearray()
    for n in range(int(rate * seconds)):
        t = n / rate
        burst = 0.5 if (t * 4) % 1 < 0.03 else 0.03
        value = int(burst * 32767 * math.sin(2 * math.pi * 220 * t))
        frames += value.to_bytes(2, "little", signed=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(bytes(frames))
    return path


def _ffmpeg_or_skip():
    import shutil
    import subprocess

    from core import binaries

    try:
        exe = binaries.ffmpeg()
        subprocess.run([exe, "-hide_banner", "-version"], capture_output=True, check=True, timeout=30)
    except Exception:
        pytest.skip("FFmpeg is not here")
    if not shutil.which(exe) and not __import__("os").path.exists(exe):
        pytest.skip("FFmpeg is not here")


def test_a_spoken_take_is_levelled_to_the_target_without_going_over_its_peak(tmp_path):
    """A plain volume stopped at the peaks about 6 LU under the clip's
    speech; the take is brought to -14 LUFS with a limiter, its true peak
    at or under the renders' -1.5 dBTP, and keeps its length to the sample."""
    _ffmpeg_or_skip()
    from video.encoding import LOUDNESS_LUFS, LOUDNESS_PEAK
    from voice import wav

    take = _speech_like(tmp_path / "take.wav")
    before = wav.info(take)
    measured, peak = sections._measure(take)
    assert measured < LOUDNESS_LUFS - 6
    # The old way: the most a plain volume can give stops at the peak.
    plain = sections.loudness_gain(take, 0.0, before[1])
    assert 20 * __import__("math").log10(plain) < LOUDNESS_LUFS - measured - 3
    assert sections.level_speech(take) is True
    measured, peak = sections._measure(take)
    assert abs(measured - LOUDNESS_LUFS) <= 1.0, measured
    assert peak <= LOUDNESS_PEAK + 0.2, peak
    assert wav.info(take) == before


def test_a_nearly_silent_take_is_not_raised_to_full_loudness(tmp_path):
    """fix:voice-fix-1: hiss at about -60 LUFS (a broken take) is left as it
    came, not raised by up to 24 dB or more over the passes."""
    _ffmpeg_or_skip()
    import subprocess

    from core.binaries import ffmpeg

    take = tmp_path / "hiss.wav"
    subprocess.run([ffmpeg(), "-hide_banner", "-v", "error", "-y", "-f", "lavfi", "-i",
                    "anoisesrc=d=2:a=0.0006:c=white:r=24000", "-c:a", "pcm_s16le", str(take)], check=True, timeout=60)
    measured, _ = sections._measure(take)
    assert measured < sections.SPEECH_QUIETEST_LUFS, measured
    data = take.read_bytes()
    assert sections.level_speech(take) is False
    assert take.read_bytes() == data


def test_silence_is_left_as_it_is(tmp_path):
    _ffmpeg_or_skip()
    import wave

    take = tmp_path / "quiet.wav"
    with wave.open(str(take), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(24000)
        w.writeframes(b"\x00\x00" * 24000)
    data = take.read_bytes()
    assert sections.level_speech(take) is False
    assert take.read_bytes() == data
