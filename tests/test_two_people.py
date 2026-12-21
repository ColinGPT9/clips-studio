"""Two people (video/two_people.py): both people on screen, one above the
other, for regular videos. Which shots show both, where their crops are,
that a shot with one person or none is Auto's, and that the editor opens the
clip with the same crops.

The people are made up here as the tracker hands them over; no model runs."""

import json
from pathlib import Path

import pytest

from core import modes
from video import two_people

W, H, FPS, STEP = 1920, 1080, 32.0, 4          # 8 samples a second


def _person(cx: float, cy: float = 0.4, height: float = 0.6, head: bool = True) -> tuple:
    """A detection as the tracker keeps it: a person whose head is at cx, cy."""
    w, h = 0.35 * height * W * 0.6, height * H
    x, y, hw = cx * W, cy * H, 0.12 * h
    return (x - w / 2, y - hw, x + w / 2, y - hw + h, 0.9, (x, y, hw) if head else None)


def _samples(seconds: float, who, cuts=()) -> list:
    """who(t) -> {track id: detection}; cuts: seconds a new shot opens at."""
    pytest.importorskip("cv2")          # gaming.detect's head rule
    pytest.importorskip("torch")
    out, marks = [], sorted(round(c * FPS) for c in cuts)
    for frame in range(0, round(seconds * FPS), STEP):
        cut = next((c for c in marks if frame - STEP < c <= frame), None)
        out.append({"frame": frame, "size": (W, H), "cut": cut, "seen": who(frame / FPS)})
    return out


def _record(samples, seconds, tracking=None):
    return two_people.record(tracking or {"mode": "track", "path": [(0.0, 0.5)], "face_y": 0.4}, samples,
                             frames=round(seconds * FPS), fps=FPS, src_w=W, src_h=H)


def test_two_people_get_a_box_each_the_left_one_on_top():
    samples = _samples(10, lambda _t: {7: _person(0.75), 3: _person(0.25)})
    made = _record(samples, 10)
    assert made["shots"] == [[0, 320]] and len(made["boxes"]) == 1
    top, bottom = made["boxes"][0]["picture"], made["boxes"][0]["picture2"]
    assert top["left"] < 0.02 and bottom["right"] < 0.02
    # Each box is the editor's own crop, centred on that person.
    _cx, cy, *_ = two_people._people(samples[0])[3]
    assert top == two_people.box_crop(W, H, (0.25 * W, round(cy, 5) * H))


def test_two_near_each_other_get_smaller_boxes_that_keep_the_other_out():
    def crops(a, b, height=0.6):
        return _record(_samples(8, lambda _t: {1: _person(a, height=height), 2: _person(b, height=height)}), 8)
    far, near = crops(0.25, 0.75)["boxes"][0], crops(0.4, 0.62)["boxes"][0]

    def width(c):
        return 1 - c["left"] - c["right"]
    assert width(near["picture"]) < 0.75 * width(far["picture"])
    assert 1 - near["picture"]["right"] < 0.62 and near["picture2"]["left"] > 0.4        # no face of the other
    for c in near.values():                                                             # the box's shape, to the pixel
        assert width(c) * W * 960 == pytest.approx((1 - c["top"] - c["bottom"]) * H * 1080, abs=1.5)
    # Two faces so near the edge and so big that both boxes would show the same: Auto.
    assert _record(_samples(8, lambda _t: {1: _person(0.05, height=1.6), 2: _person(0.27, height=1.6)}), 8) is None


def test_one_person_or_none_or_two_side_by_side_is_auto():
    for who in (lambda _t: {1: _person(0.5)}, lambda _t: {},
                lambda _t: {1: _person(0.45), 2: _person(0.55)},                   # the same pair of shoulders
                lambda _t: {1: _person(0.2), 2: _person(0.8, head=False)},         # somebody's legs
                lambda _t: {1: _person(0.2), 2: _person(0.8, height=0.12)}):       # a bystander far behind
        assert _record(_samples(8, who), 8) is None


def test_each_camera_shot_decides_for_itself():
    both = {1: _person(0.25), 2: _person(0.75)}
    # Both, then the second one alone, then both again from the other side.
    samples = _samples(12, lambda t: both if t < 4 else {2: _person(0.5)} if t < 8 else
                       {5: _person(0.3), 6: _person(0.7)}, cuts=(4, 8))
    made = _record(samples, 12)
    assert made["shots"] == [[0, 128], [128, 256], [256, 384]]
    assert [b is not None for b in made["boxes"]] == [True, False, True]


def test_the_same_person_keeps_the_box_inside_a_shot():
    """They walk past each other: each shot of the stretch still has person 1 on top."""
    samples = _samples(16, lambda t: {1: _person(0.2 + 0.6 * t / 16), 2: _person(0.8 - 0.6 * t / 16)})
    made = two_people.pairs(samples, 512, FPS)
    assert len(made) >= 2 and all(s["ids"] == (1, 2) for s in made)
    assert made[0]["top"][0] < made[0]["bottom"][0] and made[-1]["top"][0] > made[-1]["bottom"][0]


def test_someone_who_moves_too_far_gets_a_new_box_and_a_glance_away_does_not_end_it():
    moving = _samples(12, lambda t: {1: _person(0.15 if t < 6 else 0.5), 2: _person(0.85)})
    made = two_people.pairs(moving, 384, FPS)
    assert made[0]["start"] == 0 and len(made) == 2 and made[0]["end"] == made[1]["start"]
    away = _samples(10, lambda t: {1: _person(0.2), **({} if 4 < t < 4.6 else {2: _person(0.8)})})
    assert [(s["start"], s["end"]) for s in two_people.pairs(away, 320, FPS)] == [(0, 320)]
    # In the picture for a moment only: no flicker.
    passing = _samples(10, lambda t: {1: _person(0.2), **({2: _person(0.8)} if 4 < t < 5 else {})})
    assert two_people.pairs(passing, 320, FPS) == []


def test_the_shots_cover_the_clip_once_and_auto_keeps_its_own_jumps():
    samples = _samples(12, lambda t: {1: _person(0.2), 2: _person(0.8)} if t < 4 else {1: _person(0.2)}, cuts=(4,))
    path = [(0.0, 0.3), (7.99, 0.3), (8.0, 0.7), (11.9, 0.7)]
    made = _record(samples, 12, {"mode": "track", "path": path, "face_y": 0.4})
    assert [a[1] for a in made["shots"][:-1]] == [b[0] for b in made["shots"][1:]]
    assert made["shots"][0][0] == 0 and made["shots"][-1][1] == 384
    assert made["shots"] == [[0, 128], [128, 256], [256, 384]] and made["boxes"][1] is made["boxes"][2] is None
    assert made["layout"] == "full" and made["crop_w"] == 606
    assert made["keys"][0] == [128, round(0.3 * W - 303, 2)] and made["keys"][-1][0] == 383


def test_what_auto_shows_between_them_follows_its_own_layout():
    samples = _samples(8, lambda t: {1: _person(0.2), 2: _person(0.8)} if t < 4 else {}, cuts=(4,))
    face = _record(samples, 8, {"mode": "track", "path": [(0.0, 0.5)], "face_y": 0.1})
    assert (face["layout"], face["crop_w"]) == ("face", 864)
    wide = _record(samples, 8, {"mode": "fit_blur", "region": (0.1, 0.2, 0.9, 0.8)})
    assert wide["layout"] == "region" and wide["region"] == [0.1, 0.2, 0.9, 0.8]
    webcam = _record(samples, 8, {"mode": "split", "webcam_box": (0, 0, 0.2, 0.2)})
    assert webcam["region"] == [0.0, 0.0, 1.0, 1.0]


def test_captions_go_between_the_chin_above_and_the_head_below():
    made = _record(_samples(8, lambda _t: {1: _person(0.2), 2: _person(0.8)}), 8)
    pair = two_people.pairs(_samples(8, lambda _t: {1: _person(0.2), 2: _person(0.8)}), 256, FPS)[0]
    top, bottom = made["boxes"][0]["picture"], made["boxes"][0]["picture2"]

    def on(y, crop):
        return 960 * (y - crop["top"]) / (1 - crop["top"] - crop["bottom"])
    assert on(pair["top"][3], top) < made["captions_y"] * 1920 - 60
    assert 960 + on(pair["bottom"][2], bottom) > made["captions_y"] * 1920 + 60


def test_captions_stay_at_their_usual_place_where_one_person_is_alone(tmp_path):
    from core.models import ClipCandidate
    from video.captions import build_captions

    made = _record(_samples(8, lambda t: {1: _person(0.2), 2: _person(0.8)} if t < 4 else {}, cuts=(4,)), 8)
    assert two_people.usual_spans(made) == [(4.0, 8.0)] and two_people.usual_spans({"v": 1}) == []
    lines = [{"start": 1.0, "end": 2.0, "text": "both"}, {"start": 5.0, "end": 6.0, "text": "alone"}]

    def places(**more):
        path = build_captions([], ClipCandidate(start=0, end=8, score=0), tmp_path / "c.ass", lines=lines, **more)
        return [line.split("\\pos(")[1].split(")")[0] for line in path.read_text(encoding="utf-8").splitlines()
                if line.startswith("Dialogue")]
    plain = places(style={"position": "bottom"})
    assert places(style={"position": "bottom", "y": 0.5}, usual=[(4.0, 8.0)]) == ["540,960", plain[1]]
    # The app's place, not a person's.
    style = {"position": "bottom", "y": made["captions_y"]}
    assert two_people.placed_by_app({"two_people": made, "caption_style": style})
    assert not two_people.placed_by_app({"two_people": made, "caption_style": {**style, "y": 0.9}})


# ---- the picture ------------------------------------------------------------------------------

def test_a_frame_shows_the_two_crops_or_what_auto_shows():
    np = pytest.importorskip("numpy")
    pytest.importorskip("cv2")
    from video import cropper

    source = np.zeros((H, W, 3), np.uint8)
    source[:, :W // 2] = (200, 0, 0)
    source[:, W // 2:] = (0, 0, 200)
    made = _record(_samples(8, lambda t: {1: _person(0.2), 2: _person(0.8)} if t < 4 else {}, cuts=(4,)), 8)
    composer = cropper._TwoPeopleComposer(made)

    def shown(index, centre):
        return np.frombuffer(composer.frame(source, index, centre, 0.0), np.uint8).reshape(1920, 1080, 3)
    both = shown(127, 0.2)
    assert tuple(both[480, 300]) == (200, 0, 0) and tuple(both[1440, 800]) == (0, 0, 200)
    alone = shown(128, 0.2)
    assert (alone == (200, 0, 0)).all()                       # the 9:16 crop on the left, the whole screen


# ---- a clip's render ------------------------------------------------------------------------------

@pytest.fixture
def pipeline(monkeypatch):
    pytest.importorskip("cv2")
    pytest.importorskip("torch")
    from core import pipeline as pipeline_mod
    from video import cropper, podcast, tracker

    ran = []
    who = {"now": lambda t: {1: _person(0.2), 2: _person(0.8)}}

    def track(_path, people=None, **_k):
        if people is not None:
            people += _samples(6, who["now"])
        return {"mode": "track", "path": [(0.0, 0.5)], "face_y": 0.4}

    class Cap:
        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def get(self, prop):
            import cv2

            return {cv2.CAP_PROP_FPS: FPS, cv2.CAP_PROP_FRAME_WIDTH: W, cv2.CAP_PROP_FRAME_HEIGHT: H,
                    cv2.CAP_PROP_FRAME_COUNT: 6 * FPS}[prop]
    monkeypatch.setattr("video.capture.video_capture", lambda *_a, **_k: Cap())
    monkeypatch.setattr(pipeline_mod, "cut_clip", lambda _s, _c, out, **_k: Path(out).write_bytes(b"cut"))
    monkeypatch.setattr(tracker, "compute_tracking", track)
    monkeypatch.setattr(podcast, "analyze", lambda *_a, **_k: pytest.fail("podcast framed it"))
    monkeypatch.setattr(cropper, "render_vertical",
                        lambda _i, tracking, out, **_k: ran.append(tracking) or Path(out).write_bytes(b"clip"))
    return pipeline_mod, ran, who


def _render(pipeline_mod, tmp_path, opts=None, **clips):
    from core.models import ClipCandidate

    config = {"clips": {"captions": True, "outro": False, "vertical": True, **clips},
              "paths": {"data_dir": str(tmp_path)}, "tracking": {"detector": "x.pt", "sample_fps": 8.0}}
    from core.models import Segment

    words = [Segment(10.0, 12.0, "hello there", [{"start": 10.0, "end": 11.0, "word": "hello"},
                                                 {"start": 11.0, "end": 12.0, "word": " there"}])]
    _final, saved = pipeline_mod._render_files(tmp_path / "s.mp4", ClipCandidate(start=10, end=15.6, score=80),
                                               words, tmp_path / "clips", config, opts)
    return json.loads(saved) if saved else {}


def test_off_nothing_changes(pipeline, tmp_path):
    pipeline_mod, ran, _who = pipeline
    assert _render(pipeline_mod, tmp_path) == {}
    assert "two_people" not in ran[0]


def test_on_the_shots_are_saved_and_the_captions_move_between_them(pipeline, tmp_path):
    pipeline_mod, ran, _who = pipeline
    saved = _render(pipeline_mod, tmp_path, two_people=True, podcast=True)       # and it wins over Podcast
    assert ran[0]["two_people"] == saved["two_people"] and saved["two_people"]["shots"] == [[0, 192]]
    assert "podcast" not in saved and "crop" not in saved
    assert saved["caption_style"]["y"] == saved["two_people"]["captions_y"]
    assert modes.shows_two_people(saved)
    # Not a clip a person edited: a re-run decides again.
    assert not pipeline_mod._edited(saved) and "two_people" in pipeline_mod._JOB_DECIDES


def test_a_clip_with_one_person_is_autos_captions_and_all(pipeline, tmp_path):
    pipeline_mod, ran, who = pipeline
    who["now"] = lambda _t: {1: _person(0.5)}
    saved = _render(pipeline_mod, tmp_path, two_people=True)
    assert "two_people" not in ran[0] and saved == {"two_people": {"v": 1}}
    assert not modes.shows_two_people(saved) and modes.two_people(saved)


def test_a_persons_own_choices_win(pipeline, tmp_path):
    pipeline_mod, ran, _who = pipeline
    _render(pipeline_mod, tmp_path, {"crop": "center"}, two_people=True)
    assert ran[-1] == {"mode": "track", "path": [(0.0, 0.5)]}
    for style in ({"position": "top"}, {"position": "bottom", "y": 0.8}):
        saved = _render(pipeline_mod, tmp_path, two_people=True, caption_style=style)
        assert saved["caption_style"]["position"] == style["position"]
        assert saved["caption_style"].get("y") == style.get("y")
    # Bottom, picked on the clip itself after it was made: it stays there.
    saved = _render(pipeline_mod, tmp_path, {"two_people": {"v": 1}, "caption_style": {"position": "bottom"}})
    assert saved["caption_style"].get("y") is None and saved["two_people"]["shots"]


# ---- the job ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("other", [{"gaming": True}, {"sport": {"name": "soccer"}}, {"vertical_live": True},
                                   {"longform": {"mode": "short_clips"}}, {"whole": True}])
def test_the_api_refuses_it_with_another_layout(other):
    pytest.importorskip("fastapi")
    from fastapi import HTTPException

    from server.api import JobIn, _process_options

    with pytest.raises(HTTPException) as refused:
        _process_options(JobIn(url="https://youtu.be/x", two_people=True, **other))
    assert refused.value.status_code == 400
    assert _process_options(JobIn(url="https://youtu.be/x", two_people=True, podcast=True)) == {
        "two_people": True, "podcast": True}


def test_a_watched_channel_keeps_the_other_layout():
    pytest.importorskip("fastapi")
    from server import automation

    def payload(options):
        return automation.job_payload({"options": json.dumps(options)}, "https://youtu.be/x")
    assert payload({"two_people": True})["two_people"] is True
    for other in ({"gaming": True}, {"vertical_live": True}, {"longform": {"mode": "short_clips"}}):
        assert "two_people" not in payload({"two_people": True, **other})


# ---- the editor -------------------------------------------------------------------------------------

def test_the_editor_opens_it_as_two_boxes_with_the_clips_own_crops(tmp_path, monkeypatch):
    from kitty_editor import fastbase, reframe, sections

    monkeypatch.setattr(reframe, "lead", lambda _s: 0.0)
    samples = _samples(12, lambda t: {1: _person(0.2), 2: _person(0.8)} if t < 4 else {1: _person(0.2)}, cuts=(4,))
    record = _record(samples, 12, {"mode": "track", "path": [(0.0, 0.3), (12.0, 0.3)], "face_y": 0.1})
    opts = {"two_people": record, "caption_style": {"position": "bottom", "y": record["captions_y"]}}
    config = {"clips": {"vertical": True}}
    assert sections.layout_of(opts, None, config) == {"kind": "framing", "crop": "two_boxes"}
    assert sections.mode(opts, None, config) == "two_boxes"
    assert not fastbase.plain_layout(opts, config)
    # One person all along, or another layout picked since: Auto, or that one.
    assert sections.layout_of({"two_people": {"v": 1}}, None, config)["crop"] == "track"
    assert fastbase.plain_layout({"two_people": {"v": 1}}, config)
    assert sections.layout_of({**opts, "crop": "center"}, None, config)["crop"] == "center"

    lanes, framing = reframe.prepare("two_boxes", {"path": None}, opts, config, tmp_path / "s.mp4", tmp_path,
                                     size=(W, H), start=100.0, length=12.0, fps="32/1")
    assert framing["boxes"] == record["boxes"] and framing["start"] == 100.0
    project = {"media": [{"id": "m1", "path": "s"}], "timelines": [{
        "id": "t", "tracks": [{"id": "v"}],
        "clips": [{"id": "c1", "trackId": "v", "kind": "video", "mediaId": "m1", "start": 0.0, "duration": 12.0,
                   "sourceStart": 100.0}]}]}
    count = iter(range(1, 99))

    def mint(prefix):
        return f"new:{prefix}{next(count)}"
    reframe.split(project, framing, mint, ["m1"])
    sections.place(project, lanes, ["m1"], mint)
    reframe.tag(project, lanes, framing)
    clips = project["timelines"][0]["clips"]
    top = [c for c in clips if c["kittyRole"] == "picture"]
    below = [c for c in clips if c["kittyRole"] == "picture2"]
    assert [(c["sourceStart"], c["duration"]) for c in top] == [(100.0, 4.0), (104.0, 8.0)]
    assert len(below) == 1 and below[0]["sourceStart"] == 100.0           # nobody twice: no piece below the other
    assert top[0]["crop"] == record["boxes"][0]["picture"] and below[0]["crop"] == record["boxes"][0]["picture2"]
    alone, auto = top[1], reframe.placement("face", W, H)
    assert "crop" not in alone and alone["background"] == sections.BLUR
    assert (alone["scale"], alone["offsetY"]) == (auto["scale"], auto["offsetY"])
    assert alone["offsetX"] == pytest.approx(reframe.offset_x(0.3 * W - 432, "face", W, H), abs=2e-3)
    # Captions: between the boxes, and at their usual place where one person is alone.
    timeline = project["timelines"][0]
    timeline["tracks"].append({"id": "w", "kittyCaptions": True})
    timeline["clips"] += [{"id": f"w{n}", "trackId": "w", "kind": "text", "text": {"content": "hi"}, "start": at,
                           "duration": 1.0, "offsetY": 0.0} for n, at in enumerate((1.0, 6.0))]
    monkeypatch.setattr("kitty_editor.languages.caption_items",
                        lambda tl, _m: [c for c in tl["clips"] if c["kind"] == "text"])
    assert reframe.usual_captions(timeline, framing, None, ["m1"]) == 1
    assert [c["offsetY"] for c in timeline["clips"] if c["kind"] == "text"] == [0.0, framing["usual_row"]]
    assert framing["usual_row"] > 0.2
    # Another layout after it, and back: the same again.
    sections.place(project, lanes, ["m1"], mint)
    reframe.tag(project, lanes, framing)
    again = [c for c in project["timelines"][0]["clips"] if c.get("kittyRole") == "picture2"]
    assert len(again) == 1 and again[0]["crop"] == below[0]["crop"]


def test_the_editors_crop_keeps_moving_to_the_end_of_a_shot():
    """The clip slides on to the next shot's first key; Auto's framing is
    left as it was."""
    from kitty_editor import reframe

    framing = {"src": [1920, 1080], "layout": "full", "crop_w": 606, "fps": "30/1", "start": 0.0, "lead": 0.0,
               "shots": [[0, 24], [24, 60]], "keys": [[0, 600], [8, 500], [16, 400], [24, 300]]}
    auto, _value = reframe._auto_keys(framing, 0)
    kept, _value = reframe._auto_keys({**framing, "boxes": [None, None]}, 0)
    assert auto[-1]["t"] == pytest.approx(16 / 30, abs=1e-5)
    assert kept[-1] == {"t": pytest.approx(23 / 30, abs=1e-5), "v": reframe.offset_x(312.5, "full", 1920, 1080)}


def test_a_cut_clip_is_looked_at_again_on_the_sources_clock(tmp_path, monkeypatch):
    from kitty_editor import reframe

    monkeypatch.setattr(reframe, "lead", lambda _s: 0.0)
    samples = _samples(12, lambda _t: {1: _person(0.2), 2: _person(0.8)})
    record = _record(samples, 12)
    asked = []
    monkeypatch.setattr(reframe, "_look_again", lambda _s, _c, _h, start, length: asked.append((start, length)) or record)
    kept = {"two_people": record}
    for opts, times in ((kept, 0), ({**kept, "edit": {"keep": [[0, 5]]}}, 1)):
        asked.clear()
        reframe.prepare("two_boxes", {"path": None}, opts, {}, tmp_path / "s.mp4", tmp_path, size=(W, H),
                        start=50.0, length=12.0, fps="32/1")
        assert len(asked) == times
