"""Editor suite step RF: a tracked clip opened as the original wide video,
placed shot by shot where the auto clip had it, with the clip key the
editor fork's slide reads (kitty_editor/reframe.py; the contract is
kittyReframe, DESIGN section 1).

Pure JSON: no editor, FFmpeg or numpy. The tracker's framing is made up
here as fastbase.framing returns it (keys at its sample frames, and at each
frame across a jump)."""

import copy
import json

import pytest

from kitty_editor import languages, reframe, sections
from video import two_people

W, H = 1920, 1080
RATE = 60
START = 100.0
CROP_W = 606


def _pan(f: float) -> float:
    """The middle shot's crop: a steady pan from 600 px to 800 px."""
    return 600 + 200 * (f - 240) / 179


def _keys() -> list:
    """Three shots at 60 fps: still at 300 px, a pan 600 to 800 px, still at
    1000 px; samples every 8 frames, and each frame across the two jumps."""
    def x_of(f):
        return 300.0 if f < 240 else (_pan(f) if f < 420 else 1000.0)

    frames = sorted(set(range(0, 600, 8)) | {239, 240, 419, 420})
    return [[f, round(x_of(f), 3)] for f in frames]


def _framing(**more) -> dict:
    keys = _keys()
    out = {"v": 1, "layout": "full", "src": [W, H], "crop_w": CROP_W, "fps": f"{RATE}/1", "start": START,
           "seconds": 10.0, "frames": 600, "keys": keys,
           "shots": reframe.shots_from_keys(keys, 600, W, f"{RATE}/1")}
    out.update(more)
    return out


# ---- the numbers ----------------------------------------------------------------------------

def test_offset_x_centres_the_crop_and_stops_at_the_pictures_edges():
    across = 1080 / CROP_W                      # the clip's 606 px crop scaled to 1080 px
    assert reframe.offset_x((W - CROP_W) / 2, "full", W, H) == pytest.approx(0, abs=1e-6)
    assert reframe.offset_x(0, "full", W, H) == pytest.approx((W * across / 1080 - 1) / 2, abs=1e-5)
    assert reframe.offset_x(W - CROP_W, "full", W, H) == pytest.approx(-(W * across / 1080 - 1) / 2, abs=1e-5)
    assert reframe.offset_x(-50, "full", W, H) == reframe.offset_x(0, "full", W, H)        # held to the edge
    # One source px is 1080/606 screen px: 0.00165 of the frame's width.
    assert reframe.offset_x(600, "full", W, H) - reframe.offset_x(601, "full", W, H) == pytest.approx(
        across / 1080, abs=1e-6)
    # The face-safe layout: the 4:5 crop (864 px) at the Short's width.
    assert reframe.offset_x((W - 864) / 2, "face", W, H) == pytest.approx(0, abs=1e-6)
    assert reframe.offset_x(0, "face", W, H) == pytest.approx((2.222222 - 1) / 2, abs=1e-5)


def test_placement_fills_the_height_or_shows_the_face_safe_picture():
    # The clip's 606x1080 crop at 1080x1920 is a few thousandths wider than tall (stretchX).
    assert reframe.placement("full", W, H) == {"scale": pytest.approx(3.160494, abs=1e-6), "offsetY": 0.0,
                                               "stretchX": pytest.approx(1.002475, abs=1e-6), "background": None}
    face = reframe.placement("face", W, H)
    assert face["scale"] == pytest.approx(2.222222, abs=1e-6) and face["stretchX"] == 1.0
    assert face["offsetY"] == pytest.approx(-0.033854, abs=1e-6)
    assert face["background"] == sections.BLUR
    # The editor's own rule draws the full picture 1920 px tall, centred.
    spec = reframe.lane_specs(_framing())[0]
    x, y, w, h = sections.footprint(spec, W, H)
    assert h == pytest.approx(1920, abs=0.01) and y == pytest.approx(0, abs=0.01)
    assert w == pytest.approx(W * 1080 / CROP_W, abs=0.01)


def test_shots_are_where_the_crop_snaps():
    assert reframe.shots_from_keys(_keys(), 600, W, "60/1") == [[0, 240], [240, 420], [420, 600]]
    # A 0.2 s shot joins the one before it; a short first shot joins the next.
    keys = [[0, 100.0], [100, 100.0], [101, 900.0], [112, 900.0], [113, 100.0], [300, 100.0]]
    assert reframe.shots_from_keys(keys, 400, W, "60/1") == [[0, 113], [113, 400]]
    keys = [[0, 100.0], [10, 100.0], [11, 900.0], [300, 900.0]]
    assert reframe.shots_from_keys(keys, 400, W, "60/1") == [[0, 400]]


def test_a_pan_at_the_trackers_top_speed_is_not_a_cut():
    # 0.30 frame widths a second (tracker.py), sampled 8 times a second at 60 fps.
    step = 0.30 * CROP_W / 8
    keys = [[f, 100 + step * (f / 7.5)] for f in range(0, 600, 8)]
    assert reframe.shots_from_keys(keys, 600, W, "60/1") == [[0, 600]]


def test_simplify_keeps_the_path_within_a_pixel():
    assert len(reframe.simplify([(f, 500 + (f % 3) * 0.3) for f in range(0, 200, 8)])) == 1
    line = [(f, 100 + 2 * f) for f in range(0, 200, 8)]
    assert reframe.simplify(line) == [(0.0, 100.0), (192.0, 484.0)]
    wiggly = [(f, 300 + 40 * ((f // 40) % 2) + 0.2 * f) for f in range(0, 400, 8)]
    kept = reframe.simplify(wiggly)
    assert len(kept) < len(wiggly)
    for f, x in wiggly:
        assert abs(reframe._x_at(kept, f) - x) <= reframe.SIMPLIFY_PX + 1e-9, f


def test_auto_keys_map_onto_a_piece_as_the_fork_maps_them():
    auto = [{"t": 104.0, "v": 0.2}, {"t": 105.0, "v": 0.1}, {"t": 108.0, "v": -0.2}]
    keys = reframe.map_keys(auto, 104.5, 1.25, 2.0)         # source 104.5 to 107
    assert [k["at"] for k in keys] == [0.0, 0.2, 1.0]
    assert keys[0]["value"] == pytest.approx(0.15) and keys[1]["value"] == pytest.approx(0.1)
    assert keys[2]["value"] == pytest.approx(0.1 - 0.3 * 2 / 3)
    assert all(k["property"] == "offsetX" and k["ease"] == [0.0, 0.0, 1.0, 1.0] for k in keys)
    # Keys only on one side of an end: none added there.
    assert [k["at"] for k in reframe.map_keys(auto, 103.0, 1.0, 2.0)] == [0.5, 1.0]
    assert reframe.map_keys([], 0, 1, 1) == []


# ---- a project ------------------------------------------------------------------------------------

def _video(cid, start, dur, source_start, **more):
    return {"id": cid, "trackId": "T4", "mediaId": "m1", "kind": "video", "name": "source.mp4", "start": start,
            "duration": dur, "sourceStart": source_start, "speed": 1.25, "volume": 0.8, "scale": 1.0,
            "offsetX": 0.0, "offsetY": 0.0, "rotation": 0.0, "opacity": 1.0, "fadeIn": 0.2, "fadeOut": 0.3,
            "videoEffects": [], "filters": [], **more}


def _text(cid, start, dur, words):
    return {"id": cid, "trackId": "t6", "mediaId": "", "kind": "text", "name": words, "start": start,
            "duration": dur, "text": {"content": words}}


def _project() -> dict:
    # c2 is source 103-106 (the first cut, 104.0, inside); c3 106-111 (the second, 107.0).
    clips = [_video("c2", 0.0, 2.4, 103.0), _video("c3", 2.4, 4.0, 106.0),
             _text("c10", 0.0, 2.0, "hello"), _text("c11", 2.0, 2.0, "there"),
             {"id": "c20", "trackId": "t9", "mediaId": "m3", "kind": "audio", "start": 0.0, "duration": 6.4}]
    tracks = [{"id": t, "muted": False, "visible": True} for t in ("t9", "T1", "T4", "t6")]
    timeline = {"id": "TL1", "name": "TL1", "tracks": tracks, "clips": clips,
                "video": {"width": 1080, "height": 1920, "rateNum": 60, "rateDen": 1}}
    return {"name": "Clip", "media": [{"id": "m1", "path": "D:/v/source.mp4"}, {"id": "m3", "path": "D:/m.mp3"}],
            "timelines": [timeline], "activeTimelineId": "TL1", "tracks": tracks, "clips": clips}


def _mint_for(project):
    counter = [languages._highest(project)]

    def mint(prefix):
        counter[0] += 1
        return f"{prefix}{counter[0]}"
    return mint, counter[0]


def _build(framing=None, lanes=None):
    framing = framing or _framing()
    project = _project()
    mint, highest = _mint_for(project)
    lanes = lanes or reframe.lane_specs(framing)
    reframe.split(project, framing, mint, ["m1"])
    sections.place(project, lanes, ["m1"], mint)
    reframe.tag(project, lanes, framing)
    return project, highest, lanes


def _pieces(project, role="picture"):
    tl = project["timelines"][0]
    lane = next(t["id"] for t in tl["tracks"] if t.get("kittyRole") == role)
    return sorted((c for c in tl["clips"] if c["trackId"] == lane), key=lambda c: c["start"])


def test_the_main_lane_is_cut_at_each_shot_and_placed_where_the_auto_clip_was():
    before = _project()
    project, highest, _lanes = _build()
    pieces = _pieces(project)
    assert len(pieces) == 4
    assert [c["sourceStart"] for c in pieces] == pytest.approx([103.0, 104.0, 106.0, 107.0])
    assert [c["duration"] for c in pieces] == pytest.approx([0.8, 1.6, 0.8, 3.2])
    assert sum(c["duration"] for c in pieces) == pytest.approx(6.4)
    for a, b in zip(pieces, pieces[1:]):
        assert a["start"] + a["duration"] == pytest.approx(b["start"])
        assert a["sourceStart"] + a["duration"] * 1.25 == pytest.approx(b["sourceStart"])
    # The first piece keeps its fade in, the last its fade out; the cuts have none.
    assert [c["fadeIn"] for c in pieces] == [0.2, 0.0, 0.2, 0.0]
    assert [c["fadeOut"] for c in pieces] == [0.0, 0.3, 0.0, 0.3]
    new = [c["id"] for c in pieces if c["id"] not in ("c2", "c3")]
    assert all(int(i[1:]) > highest for i in new) and len(new) == 2
    tags = [c["kittyReframe"] for c in pieces]
    assert [t["shot"] for t in tags] == ["picture-0", "picture-1", "picture-1", "picture-2"]
    assert all(t["v"] == 1 and t["by"] == "offset" and t["axes"] == "x" for t in tags)
    assert all(c["scale"] == pytest.approx(3.160494) and c["offsetY"] == 0.0 for c in pieces)
    assert all(c["stretchX"] == pytest.approx(1.002475) for c in pieces)
    # Still shots: one offsetX, no keys.
    for piece, x in ((pieces[0], 300.0), (pieces[3], 1000.0)):
        assert "keys" not in piece and piece["kittyReframe"]["auto"]["keys"] == []
        assert piece["offsetX"] == pytest.approx(reframe.offset_x(x, "full", W, H), abs=1e-6)
        assert piece["kittyReframe"]["auto"]["offsetX"] == piece["offsetX"]
    # The pan: keys at the piece's ends (it lies inside the shot), on the
    # auto path to within a source px, and equal to the auto keys mapped.
    px = 1080 / CROP_W / 1080
    for piece in pieces[1:3]:
        keys = piece["keys"]
        auto = piece["kittyReframe"]["auto"]["keys"]
        assert keys == reframe.map_keys(auto, piece["sourceStart"], 1.25, piece["duration"])
        end = piece["sourceStart"] + piece["duration"] * 1.25
        assert keys[0]["at"] == 0.0 and all(0 <= k["at"] <= 1 for k in keys)
        # An end key where the path goes on past the piece; held after the shot's last key.
        assert keys[-1]["at"] == 1.0 if auto[-1]["t"] > end else keys[-1]["at"] < 1.0
        for k in keys:
            t = piece["sourceStart"] + k["at"] * piece["duration"] * 1.25
            want = reframe.offset_x(_pan((t - START) * RATE), "full", W, H)
            assert abs(k["value"] - want) <= 1.01 * px, k
        assert piece["offsetX"] == keys[0]["value"]
    # Nothing else changed.
    tl, was = project["timelines"][0], before["timelines"][0]
    assert [c for c in tl["clips"] if c["kind"] != "video"] == [c for c in was["clips"] if c["kind"] != "video"]
    # Each piece is its own column (the fork's time link).
    assert [c["kittyTimeLink"] for c in pieces] == [c["id"] for c in pieces]


def test_cutting_again_changes_nothing():
    project, _h, lanes = _build()
    once = json.dumps(project, sort_keys=True)
    mint, _ = _mint_for(project)
    reframe.split(project, _framing(), mint, ["m1"])
    assert json.dumps(project, sort_keys=True) == once


def test_a_piece_with_a_speed_curve_is_left_whole_and_keys_are_cut_with_the_piece():
    project = _project()
    project["timelines"][0]["clips"][0]["speedCurve"] = [{"at": 0, "speed": 1.0}]
    project["timelines"][0]["clips"][1]["keys"] = [
        {"property": "opacity", "at": 0.0, "value": 0.0, "ease": [0, 0, 1, 1]},
        {"property": "opacity", "at": 0.5, "value": 1.0, "ease": [0, 0, 1, 1]}]
    mint, _ = _mint_for(project)
    reframe.split(project, _framing(), mint, ["m1"])
    clips = [c for c in project["timelines"][0]["clips"] if c["kind"] == "video"]
    assert [c["sourceStart"] for c in clips] == [103.0, 106.0, 107.0]
    head, tail = clips[1], clips[2]                    # c3 cut 0.8 s into its 4 s
    assert head["keys"] == [{"property": "opacity", "at": 0.0, "value": 0.0, "ease": [0, 0, 1, 1]},
                            {"property": "opacity", "at": 1.0, "value": 0.4, "ease": [0, 0, 1, 1]}]
    assert tail["keys"][0] == {"property": "opacity", "at": 0.0, "value": 0.4, "ease": [0, 0, 1, 1]}
    assert tail["keys"][1]["at"] == pytest.approx(1.2 / 3.2)


def test_the_face_safe_layout_sits_under_the_top_bar_on_a_blur():
    project, _h, _l = _build(_framing(layout="face", crop_w=864))
    pieces = _pieces(project)
    assert all(c["background"] == sections.BLUR and c["offsetY"] == pytest.approx(-0.033854) for c in pieces)
    assert pieces[0]["offsetX"] == pytest.approx(reframe.offset_x(300, "face", W, H), abs=1e-6)


# ---- two boxes ------------------------------------------------------------------------------------

def test_two_boxes_take_the_left_person_on_top_and_slide_on_their_own():
    people = [{"box": [0.6, 0.2, 0.2, 0.6], "head": [0.72, 0.22, 0.4]},
              {"box": [0.1, 0.2, 0.15, 0.5], "head": [0.2, 0.25, 0.42]},
              {"box": [0.45, 0.6, 0.02, 0.05], "head": None}]       # a bystander, too small to count
    boxes = two_people.boxes_for(people, W, H)
    w, h, x, y, _half = two_people.split_geometry(W, H, 1080, 1920, (0.2 * W, 0.335 * H))
    assert (w, h) == (972, 864)
    assert boxes["picture"] == {"left": round(x / W, 6), "top": round(y / H, 6),
                                "right": round(1 - (x + w) / W, 6), "bottom": round(1 - (y + h) / H, 6)}
    w, h, x, y, _half = two_people.split_geometry(W, H, 1080, 1920, (0.72 * W, 0.31 * H))
    assert boxes["picture2"]["left"] == round(x / W, 6)
    # One person: 0.2 of the width either side of them.
    one = two_people.boxes_for(people[:1], W, H)
    assert one["picture"] == two_people.box_crop(W, H, ((0.72 - 0.2) * W, 0.31 * H))
    assert one["picture2"] == two_people.box_crop(W, H, ((0.72 + 0.2) * W, 0.31 * H))
    # Two side by side (closer than 0.2 of the width) are framed as one: the larger.
    close = two_people.boxes_for([people[0], {"box": [0.6, 0.2, 0.1, 0.3], "head": [0.6, 0.22, 0.4]}], W, H)
    assert close == one
    nobody = two_people.boxes_for([], W, H, fallback_x=500.0)
    assert nobody["picture"] == two_people.box_crop(W, H, (500 - 0.2 * W, H / 2))

    framing = _framing(boxes=[boxes, one, nobody])
    lanes = reframe.lane_specs(framing)
    assert [s["role"] for s in lanes] == ["picture", "picture2"]
    assert [s["name"] for s in lanes] == ["Top box", "Bottom box"]
    for spec, rect in zip(lanes, (reframe.TOP_BOX, reframe.BOTTOM_BOX)):
        assert sections.footprint(spec, W, H) == pytest.approx(rect, abs=0.5)
    project, _h, _l = _build(framing, lanes)
    top, bottom = _pieces(project), _pieces(project, "picture2")
    assert len(top) == len(bottom) == 4
    for a, b in zip(top, bottom):
        assert a["kittyTimeLink"] == b["kittyTimeLink"] and b["muted"] is True and not a.get("muted")
        n = int(a["kittyReframe"]["shot"].split("-")[1])
        assert a["crop"] == framing["boxes"][n]["picture"] and b["crop"] == framing["boxes"][n]["picture2"]
        assert b["kittyReframe"] == {"v": 1, "by": "crop", "axes": "x", "shot": f"picture2-{n}",
                                     "auto": {"crop": b["crop"]}}
        assert "keys" not in a and "keys" not in b
        # A crop of the same size keeps the box where it is (the footprint).
        spec = {**lanes[1], "crop": b["crop"]}
        assert sections.footprint(spec, W, H) == pytest.approx(reframe.BOTTOM_BOX, abs=0.5)


def test_the_people_in_each_shot_are_looked_for_on_its_middle_frame(tmp_path, monkeypatch):
    seen = []

    def still(source, at, out):
        seen.append(round(at, 3))
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"jpg")
        return True

    monkeypatch.setattr(reframe, "_still", still)
    import sys
    import types

    fake = types.SimpleNamespace(people_on=lambda path, model: {"people": [
        {"box": [0.1, 0.1, 0.2, 0.5], "head": None}, {"box": [0.6, 0.1, 0.2, 0.5], "head": None}]})
    monkeypatch.setitem(sys.modules, "gaming.detect", fake)
    import gaming

    monkeypatch.setattr(gaming, "detect", fake, raising=False)
    made = reframe.people_per_shot("src.mp4", _framing(), start=START, length=10.0, fps="60/1", size=(W, H),
                                   home=tmp_path)
    assert seen == [START + 2.0, START + 5.5, START + 8.5]
    assert len(made["boxes"]) == 3 and made["boxes"][0] == two_people.boxes_for(
        [{"box": [0.1, 0.1, 0.2, 0.5]}, {"box": [0.6, 0.1, 0.2, 0.5]}], W, H)
    alone = reframe.people_per_shot("src.mp4", None, start=START, length=2.0, fps="30/1", size=(W, H), home=tmp_path)
    assert alone["shots"] == [[0, 60]] and alone["src"] == [W, H] and len(alone["boxes"]) == 1


# ---- gaming sections, Center, Letterbox -----------------------------------------------------------

@pytest.mark.parametrize("preset", ["split", "circle_cam", "fullscreen", "blurred", "game_ui"])
def test_gaming_sections_with_a_crop_slide_inside_their_boxes(preset):
    settings = {"cam": [0.02, 0.05, 0.25, 0.3], "ui_box": [0.4, 0.0, 0.2, 0.06], "preset": preset, "panels": []}
    lanes = sections.gaming_specs(settings, W, H, {"cam": (W * 0.14, H * 0.06, H * 0.2)})
    project = _project()
    mint, _ = _mint_for(project)
    sections.place(project, lanes, ["m1"], mint)
    reframe.tag(project, lanes)
    tl = project["timelines"][0]
    roles = {t["id"]: t.get("kittyRole") for t in tl["tracks"]}
    by_role: dict = {}
    for clip in tl["clips"]:
        if roles.get(clip["trackId"]):
            by_role.setdefault(roles[clip["trackId"]], []).append(clip)
    for spec in lanes:
        clips = by_role[spec["role"]]
        tags = [c.get("kittyReframe") for c in clips]
        crop = spec.get("crop")
        wanted = (spec["role"] in reframe.SECTION_ROLES and crop and not spec.get("background")
                  and reframe._axes(crop))
        if not wanted and spec["role"] in reframe.SECTION_ROLES:
            # Shown whole: held in place, no overhang for the slide to move.
            assert all(t["by"] == "offset" and t["shot"] == f"{spec['role']}-0" and t["auto"]["keys"] == []
                       and t["auto"]["offsetX"] == c.get("offsetX", 0.0) for t, c in zip(tags, clips)), spec["role"]
            continue
        if not wanted:
            assert tags == [None] * len(clips), spec["role"]
            continue
        assert len({t["shot"] for t in tags}) == 1 and tags[0]["shot"] == f"{spec['role']}-0"
        assert all(t["by"] == "crop" and t["auto"]["crop"] == crop and c["crop"] == crop for t, c in zip(tags, clips))
        axes = tags[0]["axes"]
        assert ("x" in axes) == (crop["left"] + crop["right"] > 0.001)
        assert ("y" in axes) == (crop["top"] + crop["bottom"] > 0.001)
    if preset == "blurred":                     # the game shown whole: held where it is
        assert all(c["kittyReframe"]["by"] == "offset" for c in by_role["game"])
    if preset == "split":
        assert by_role["cam"][0]["kittyReframe"]["axes"] == "xy"


def test_center_slides_its_still_crop_and_letterbox_has_nothing_to_slide():
    center = sections.framing_specs("center", W, H)
    project = _project()
    mint, _ = _mint_for(project)
    sections.place(project, center, ["m1"], mint)
    reframe.tag(project, center)
    pieces = _pieces(project)
    assert all(c["kittyReframe"]["shot"] == "picture-0" and c["kittyReframe"]["axes"] == "x" for c in pieces)
    assert pieces[0]["kittyReframe"]["auto"] == {"scale": center[0]["scale"], "offsetX": 0.0, "offsetY": 0.0,
                                                 "keys": []}
    letterbox = sections.framing_specs("letterbox", W, H)
    sections.place(project, letterbox, ["m1"], mint)
    reframe.tag(project, letterbox)
    assert not any("kittyReframe" in c for c in project["timelines"][0]["clips"])
    # A 9:16 source has nothing hidden in Center either.
    assert sections.framing_specs("center", 1080, 1920)[0]["axes"] is None


def test_a_layout_change_away_from_auto_takes_the_keys_and_tags_off():
    project, _h, _l = _build()
    letterbox = sections.framing_specs("letterbox", W, H)
    mint, _ = _mint_for(project)
    sections.place(project, letterbox, ["m1"], mint)
    reframe.tag(project, letterbox)
    assert not any("kittyReframe" in c or "keys" in c for c in project["timelines"][0]["clips"])


# ---- which clips -----------------------------------------------------------------------------------

def test_only_a_tracked_clip_with_no_look_and_its_file_at_hand_is_a_candidate(tmp_path):
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"x")
    config = {"clips": {"vertical": True}}
    assert reframe.candidate({}, config, clip) and reframe.candidate({"crop": "track"}, config, str(clip))
    assert not reframe.candidate({}, config, None) and not reframe.candidate({}, config, tmp_path / "gone.mp4")
    for opts in ({"filter": "vibrant"}, {"edit": {"cuts": []}}, {"vertical_live": True}, {"profile": "longform"},
                 {"podcast": True}, {"crop": "letterbox"},
                 {"gaming": {"cam": [0.1, 0.1, 0.2, 0.2], "preset": "split"}}):
        assert not reframe.candidate(opts, config, clip), opts
    assert not reframe.candidate({}, {"clips": {"vertical": True, "filter": "vibrant"}}, clip)
    assert not reframe.candidate({}, {"clips": {"vertical": False}}, clip)
    # The mode a clip opens in: Auto from the source for a candidate, the base otherwise.
    assert sections.mode({}, None, config, clip_path=clip) == "track"
    assert sections.mode({}, None, config) == "base"
    assert sections.mode({"filter": "vibrant"}, None, config, clip_path=clip) == "base"
    assert sections.mode({}, {"layout": {"kind": "framing", "crop": "two_boxes"}}, config) == "two_boxes"
    assert sections.layout_of({}, {"layout": {"kind": "framing", "crop": "two_boxes"}}, config)["crop"] == "two_boxes"


def test_the_framing_is_read_once_and_kept_while_the_clip_is_the_same(tmp_path, monkeypatch):
    pytest.importorskip("numpy")    # fastbase.window reads core.pipeline's end pad
    from kitty_editor import fastbase

    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"x")
    calls = []

    def framing(row, opts, config, source, clip_file, work_dir, progress=None):
        calls.append(1)
        found = _framing()
        return {k: found[k] for k in ("layout", "crop_w", "src", "fps", "start", "seconds", "frames", "keys")} | {
            "vf_extra": ""}

    monkeypatch.setattr(fastbase, "framing", framing)
    row = {"start_s": 100.0, "end_s": 109.6, "path": str(clip)}
    first = reframe.framing_for(row, {}, {"clips": {}}, "src.mp4", clip, tmp_path)
    again = reframe.framing_for(row, {}, {"clips": {}}, "src.mp4", clip, tmp_path)
    assert calls == [1] and first == again and first["shots"] == [[0, 240], [240, 420], [420, 600]]
    clip.write_bytes(b"made again")
    reframe.framing_for(row, {}, {"clips": {}}, "src.mp4", clip, tmp_path)
    assert calls == [1, 1]
    monkeypatch.setattr(fastbase, "framing", lambda *a, **k: None)
    clip.write_bytes(b"and again")
    with pytest.raises(reframe.NotReframed):
        reframe.framing_for(row, {}, {"clips": {}}, "src.mp4", clip, tmp_path)
    monkeypatch.setattr(fastbase, "framing", lambda *a, **k: {**framing(*a), "vf_extra": "eq=saturation=1.3"})
    with pytest.raises(reframe.NotReframed):
        reframe.framing_for(row, {}, {"clips": {}}, "src.mp4", clip, tmp_path)


def test_the_tag_is_plain_json_the_fork_reads():
    project, _h, _l = _build()
    for clip in _pieces(project):
        tag = json.loads(json.dumps(clip["kittyReframe"]))
        assert set(tag) == {"v", "by", "axes", "shot", "auto"}
        assert set(tag["auto"]) == {"scale", "offsetX", "offsetY", "keys"}
        assert all(set(k) == {"t", "v"} for k in tag["auto"]["keys"])
        assert copy.deepcopy(tag["auto"]["keys"]) == sorted(tag["auto"]["keys"], key=lambda k: k["t"])
