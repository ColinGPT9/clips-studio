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
    # Each box is the editor's own crop, as large as it goes.
    _cx, cy, *_ = two_people._people(samples[0])[3]
    assert top == two_people.box_crop(W, H, (0.25 * W, cy * H))


def test_two_near_each_other_get_smaller_boxes_that_keep_the_other_out():
    def crops(a, b, height=0.6):
        return _record(_samples(8, lambda _t: {1: _person(a, height=height), 2: _person(b, height=height)}), 8)
    far, near = crops(0.25, 0.75)["boxes"][0], crops(0.1, 0.32)["boxes"][0]

    def width(c):
        return 1 - c["left"] - c["right"]
    assert width(near["picture"]) < 0.75 * width(far["picture"])
    assert 1 - near["picture"]["right"] < 0.32 and near["picture2"]["left"] > 0.1        # no face of the other
    # With room at the side a box slides away first, and stays as large as it was.
    slid = crops(0.4, 0.62)["boxes"][0]["picture"]
    assert width(slid) == pytest.approx(width(far["picture"]), abs=0.001) and 1 - slid["right"] < 0.62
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


def _twice(made, samples) -> int:
    """Samples of the two-box shots where somebody's face is in both boxes."""
    half, count = two_people.HEAD_WIDE / 2 * H / W, 0
    for (a, b), boxes in zip(made["shots"], made["boxes"]):
        for s in samples:
            if boxes and a <= s["frame"] < b:
                count += not two_people._nobody_twice(two_people._people(s), boxes, half)
    return count


def test_nobody_is_in_both_boxes_while_the_camera_moves():
    """A handheld camera: both people drift across the picture together."""
    def who(t):
        sway = 0.12 * (1 if int(t) % 8 < 4 else -1) * (t % 4) / 4
        return {1: _person(0.42 + sway, height=0.5), 2: _person(0.66 + sway, height=0.5)}
    samples = _samples(24, who)
    made = _record(samples, 24)
    assert any(made["boxes"]) and _twice(made, samples) == 0
    # A third person between the two counts too.
    samples = _samples(8, lambda _t: {1: _person(0.3), 2: _person(0.5, height=0.5), 3: _person(0.7)})
    assert _twice(_record(samples, 8) or {"shots": [], "boxes": []}, samples) == 0


def test_auto_never_comes_in_for_a_moment_and_never_gives_way_to_a_double():
    # Side by side for a second in the middle: no boxes hold there.
    samples = _samples(14, lambda t: {1: _person(0.2 if not 6 < t < 7 else 0.5), 2: _person(0.75 if not 6 < t < 7 else 0.51)})
    made = _record(samples, 14)
    assert [b is not None for b in made["boxes"]] == [True, False, True] and _twice(made, samples) == 0
    alone = made["shots"][1]
    assert alone[1] - alone[0] >= two_people.SHORT_GAP * FPS


def test_a_tall_video_stays_auto_which_shows_both():
    samples = _samples(8, lambda _t: {1: _person(0.2), 2: _person(0.8)})
    assert two_people.record({"mode": "track", "path": [(0.0, 0.5)], "face_y": 0.1}, samples, frames=256, fps=FPS,
                             src_w=1080, src_h=1920) is None


def test_the_same_person_keeps_the_box_inside_a_shot():
    """They walk past each other: each shot of the stretch still has person 1 on top."""
    samples = _samples(16, lambda t: {1: _person(0.2 + 0.6 * t / 16), 2: _person(0.8 - 0.6 * t / 16)})
    made = two_people.pairs(samples, 512, FPS)
    assert len(made) >= 2 and all(s["ids"] == (1, 2) for s in made)
    assert made[0]["boxes"]["picture"]["left"] < made[0]["boxes"]["picture2"]["left"]
    assert made[-1]["boxes"]["picture"]["left"] > made[-1]["boxes"]["picture2"]["left"]


def test_someone_who_moves_too_far_gets_a_new_box_and_a_glance_away_does_not_end_it():
    moving = _samples(12, lambda t: {1: _person(0.05 if t < 6 else 0.65), 2: _person(0.9)})
    made = two_people.pairs(moving, 384, FPS)
    assert made[0]["start"] == 0 and len(made) == 2 and made[0]["end"] == made[1]["start"] and made[1]["end"] == 384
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
    people = two_people._people(_samples(1, lambda _t: {1: _person(0.2), 2: _person(0.8)})[0])
    top, bottom = made["boxes"][0]["picture"], made["boxes"][0]["picture2"]

    def on(y, crop):
        return 960 * (y - crop["top"]) / (1 - crop["top"] - crop["bottom"])
    assert on(people[1][3], top) < made["captions_y"] * 1920 - 60
    assert 960 + on(people[2][2], bottom) > made["captions_y"] * 1920 + 60


def test_captions_stay_at_their_usual_place_where_one_person_is_alone(tmp_path):
    from core.models import ClipCandidate
    from video import caption_presets
    from video.captions import build_captions

    made = _record(_samples(8, lambda t: {1: _person(0.2), 2: _person(0.8)} if t < 4 else {}, cuts=(4,)), 8)
    early = 0.5 / FPS                       # with the picture, not a frame after it
    assert two_people.usual_spans(made) == [(4.0 - early, 8.0 - early)] and two_people.usual_spans({"v": 1}) == []
    lines = [{"start": 1.0, "end": 2.0, "text": "both"}, {"start": 5.0, "end": 6.0, "text": "alone"}]

    def places(**more):
        path = build_captions([], ClipCandidate(start=0, end=8, score=0), tmp_path / "c.ass", lines=lines, **more)
        return [line.split("\\pos(")[1].split(")")[0] for line in path.read_text(encoding="utf-8").splitlines()
                if line.startswith("Dialogue")]
    plain = places(style={"position": "bottom"})
    assert places(style={"position": "bottom", "y": 0.5}, usual=[(4.0, 8.0)]) == ["540,960", plain[1]]
    # One that runs over the change moves with the picture.
    lines = [{"start": 3.5, "end": 4.5, "text": "over"}]
    assert places(style={"position": "bottom", "y": 0.5}, usual=[(4.0, 8.0)]) == ["540,960", plain[1]]
    assert "0:00:03.50,0:00:04.00" in (tmp_path / "c.ass").read_text(encoding="utf-8")
    # The app's place, not a person's.
    style = {"position": "bottom", "y": 0.47}
    assert caption_presets.placed_by_app({"captions_placed": 0.47, "caption_style": style})
    assert not caption_presets.placed_by_app({"captions_placed": 0.47, "caption_style": {**style, "y": 0.9}})
    assert not caption_presets.placed_by_app({"caption_style": style})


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
    assert {**ran[0]["two_people"], "start": 10.0} == saved["two_people"] and saved["two_people"]["shots"] == [[0, 192]]
    assert "podcast" not in saved and "crop" not in saved
    assert saved["caption_style"]["y"] == saved["captions_placed"] == saved["two_people"]["captions_y"]
    assert modes.shows_two_people(saved)
    # Not a clip a person edited: a re-run decides again.
    assert not pipeline_mod._edited(saved) and "two_people" in pipeline_mod._JOB_DECIDES


def test_a_clip_with_one_person_is_autos_captions_and_all(pipeline, tmp_path):
    pipeline_mod, ran, who = pipeline
    who["now"] = lambda _t: {1: _person(0.5)}
    saved = _render(pipeline_mod, tmp_path, two_people=True)
    assert "two_people" not in ran[0] and saved == {"two_people": {"v": 1}}
    assert not modes.shows_two_people(saved) and modes.two_people(saved)


def test_the_apps_caption_place_is_never_kept_as_a_persons(pipeline, tmp_path):
    """Made again without the layout that wanted it, or after an edit: the
    usual place, or this render's."""
    pipeline_mod, _ran, who = pipeline
    saved = _render(pipeline_mod, tmp_path, two_people=True)
    choice = {k: v for k, v in {**saved, "adjust": {"brightness": 0.05}}.items() if k not in pipeline_mod._JOB_DECIDES}
    off = _render(pipeline_mod, tmp_path, choice)
    assert off["caption_style"].get("y") is None and "captions_placed" not in off
    on = _render(pipeline_mod, tmp_path, choice, two_people=True)
    assert on["caption_style"]["y"] == on["captions_placed"] == saved["captions_placed"]
    who["now"] = lambda _t: {1: _person(0.5)}
    alone = _render(pipeline_mod, tmp_path, saved)
    assert alone["two_people"] == {"v": 1} and alone["caption_style"].get("y") is None


def test_a_persons_own_choices_win(pipeline, tmp_path):
    pipeline_mod, ran, _who = pipeline
    _render(pipeline_mod, tmp_path, {"crop": "center"}, two_people=True)
    assert ran[-1] == {"mode": "track", "path": [(0.0, 0.5)]}
    for style in ({"position": "top"}, {"position": "bottom", "y": 0.8}):
        saved = _render(pipeline_mod, tmp_path, two_people=True, caption_style=style)
        assert saved["caption_style"]["position"] == style["position"]
        assert saved["caption_style"].get("y") == style.get("y")
    # Bottom, picked on the clip itself after it was made: it stays there.
    saved = _render(pipeline_mod, tmp_path, {"two_people": {"v": 1}, "captions_placed": 0.47,
                                             "caption_style": {"position": "bottom"}})
    assert saved["caption_style"].get("y") is None and saved["two_people"]["shots"]
    # Only restyled while one person was in it, then trimmed to where both are: between them.
    saved = _render(pipeline_mod, tmp_path, {"two_people": {"v": 1}, "caption_style": {"size": "large"}})
    assert saved["caption_style"]["y"] == saved["captions_placed"]


def test_a_clip_made_again_another_way_keeps_none_of_the_old_shots(pipeline, tmp_path, monkeypatch):
    pipeline_mod, ran, _who = pipeline
    saved = _render(pipeline_mod, tmp_path, two_people=True)
    for crop in ("center", "letterbox"):
        again = _render(pipeline_mod, tmp_path, {**saved, "crop": crop})
        assert "two_people" not in ran[-1] and "two_people" not in again and again["crop"] == crop
    # Nor does a clip put in a gaming layout (Dual blur), whose captions the app places too.
    monkeypatch.setattr(pipeline_mod, "_try_gaming_render", lambda _i, out, opts, *_a: Path(out).write_bytes(b"clip") and opts["gaming"])
    dual = _render(pipeline_mod, tmp_path, {**saved, "gaming": {"layout": "dual_blur"}})
    assert dual["gaming"] == {"layout": "dual_blur"} and "two_people" not in dual


def test_white_captions_are_drawn_white(monkeypatch, tmp_path):
    """FFmpeg draws them on the frames it is given: on RGB ones white came
    out as 233 of 255, so the composed frames are made YUV first, as Auto's
    scale step does."""
    np = pytest.importorskip("numpy")
    cv2 = pytest.importorskip("cv2")
    from video import cropper
    from video.colours import FROM_RGB

    clip = tmp_path / "s.mp4"
    out = cv2.VideoWriter(str(clip), cv2.VideoWriter_fourcc(*"mp4v"), 10, (640, 360))
    for _ in range(5):
        out.write(np.zeros((360, 640, 3), np.uint8))
    out.release()
    ran = []
    monkeypatch.setattr(cropper, "_run_ffmpeg_piped", lambda cmd, *_a: ran.append(cmd))
    record = _record(_samples(6, lambda _t: {1: _person(0.2), 2: _person(0.8)}), 6)
    for extra in ("", "eq=saturation=1.1"):
        cropper.render_vertical(clip, {"mode": "track", "path": [(0.0, 0.5)], "two_people": record},
                                tmp_path / "o.mp4", ass_path=tmp_path / "subs.ass", vf_extra=extra)
        steps = ran[-1][ran[-1].index("-vf") + 1].split(",")
        assert steps == [*FROM_RGB.split(","), "setsar=1", *([extra] if extra else []), "subtitles=subs.ass"]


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
    opts = {"two_people": record, "captions_placed": record["captions_y"],
            "caption_style": {"position": "bottom", "y": record["captions_y"]}}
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
    rows = reframe.caption_rows(opts, config, framing=framing)
    assert rows["usual"] > 0.2 and rows["row"] == rows["ours"][0] <= 0.0
    timeline["clips"] += [{"id": f"w{n}", "trackId": "w", "kind": "text", "text": {"content": "hi"}, "start": at,
                           "duration": 1.0, "offsetY": row}
                          for n, (at, row) in enumerate(((1.0, rows["row"]), (6.0, rows["row"]), (2.5, 0.1)))]
    monkeypatch.setattr("kitty_editor.languages.caption_items",
                        lambda tl, _m: [c for c in tl["clips"] if c["kind"] == "text"])

    def places():
        return [c["offsetY"] for c in timeline["clips"] if c["kind"] == "text"]
    assert reframe.place_captions(timeline, rows, framing, None, ["m1"]) == 1
    assert places() == [rows["row"], rows["usual"], 0.1]                    # one a person moved stays
    # Center: all at the usual place; and Dual blur, in its band.
    assert reframe.place_captions(timeline, reframe.caption_rows(opts, config), None, None, ["m1"]) == 1
    assert places() == [rows["usual"], rows["usual"], 0.1]
    dual = reframe.caption_rows(opts, config, gaming={"preset": "dual_blur", "cam": [0, 0.7, 0.3, 0.3]}, size=(W, H))
    assert reframe.place_captions(timeline, dual, None, None, ["m1"]) == 2 and places()[0] == dual["row"] < 0
    # A place of the person's own, or back at the bottom by them: never moved.
    assert reframe.caption_rows({"caption_style": {"position": "top"}}, config) is None
    assert reframe.caption_rows({"captions_placed": 0.4, "caption_style": {"position": "bottom"}}, config) is None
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
    moved = {"two_people": {**record, "start": 47.5}}           # as long, from another moment
    for opts, times in ((kept, 0), ({"two_people": {**record, "start": 50.0}}, 0), (moved, 1),
                        ({**kept, "edit": {"keep": [[0, 5]]}}, 1)):
        asked.clear()
        reframe.prepare("two_boxes", {"path": None}, opts, {}, tmp_path / "s.mp4", tmp_path, size=(W, H),
                        start=50.0, length=12.0, fps="32/1")
        assert len(asked) == times


# ---- a clip made again with a new start or end -------------------------------------------------------

def test_a_trimmed_clip_keeps_this_renders_shots_and_caption_place(tmp_path, monkeypatch):
    pytest.importorskip("cv2")
    from types import SimpleNamespace

    from core import pipeline
    from core.state import StateDB
    from server import jobs

    db = StateDB(tmp_path / "state.db")
    db.conn.execute("INSERT INTO videos (video_id, title, status, created_at, updated_at) "
                    "VALUES ('v1', 't', 'done', '2026-01-01', '2026-01-01')")
    placed = {"captions_placed": 0.46, "caption_style": {"position": "bottom", "y": 0.46}}
    clip_id = db.add_clip("v1", 1.0, 7.0, 90, "hook", status="queued", render_opts=json.dumps(
        {"two_people": {"v": 1, "shots": [[0, 9]], "boxes": [None]}, **placed}))
    for name, words in (("downloads/v1.mp4", "source"), ("transcripts/v1.json", '{"segments": []}')):
        (tmp_path / name).parent.mkdir()
        (tmp_path / name).write_text(words, encoding="utf-8")
    now: dict = {}

    def render(_s, _c, _w, clip_dir, *_a):
        clip_dir.mkdir(parents=True, exist_ok=True)
        (clip_dir / "clip.mp4").write_bytes(b"clip")
        return clip_dir / "clip.mp4", json.dumps(now)
    monkeypatch.setattr(pipeline, "_render_files", render)
    monkeypatch.setattr(jobs.broadcaster, "publish", lambda _e: None)
    job = SimpleNamespace(config={"paths": {"data_dir": str(tmp_path)}, "clips": {"outro": False}})

    def saved(made, **window):
        now.clear()
        now.update(made)
        row = db.conn.execute("SELECT id FROM clips").fetchone()
        jobs.Worker._rerender_clip(job, db, {"clip_id": row["id"], **window})
        return json.loads(db.conn.execute("SELECT render_opts FROM clips").fetchone()["render_opts"])
    assert clip_id
    both = {"two_people": {"v": 1, "shots": [[0, 17], [17, 122]], "boxes": [None, {}], "start": 3.0},
            "captions_placed": 0.47, "caption_style": {"position": "bottom", "y": 0.47}}
    assert saved(both, start=3.0, end=9.0) == both
    # One person now: neither the old shots nor the old place are left.
    alone = saved({"two_people": {"v": 1}, "caption_style": {"position": "bottom"}}, end=5.0)
    assert alone == {"two_people": {"v": 1}, "caption_style": {"position": "bottom"}}
    db.close()


def test_auto_in_the_editor_comes_from_the_clips_own_record(tmp_path, monkeypatch):
    """Layout... > Auto on a Two people clip: the whole clip as Auto shows it,
    from the source, with no render of it."""
    from kitty_editor import reframe, sections

    monkeypatch.setattr(reframe, "lead", lambda _s: 0.0)
    samples = _samples(12, lambda t: {1: _person(0.2), 2: _person(0.8)} if t < 4 else {1: _person(0.2)}, cuts=(4,))
    record = _record(samples, 12, {"mode": "track", "path": [(0.0, 0.7), (3.97, 0.7), (4.0, 0.3), (12.0, 0.3)],
                                   "face_y": 0.4})
    assert record["auto"]["shots"] == [[0, 128], [128, 384]]
    opts = {"two_people": record, "captions_placed": record["captions_y"]}
    lanes, framing = reframe.prepare("track", {"path": None}, opts, {}, tmp_path / "s.mp4", tmp_path, size=(W, H),
                                     start=100.0, length=12.0, fps="32/1")
    assert framing["boxes"] == [None, None] and "captions_y" not in framing and len(lanes) == 1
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
    assert [(c["sourceStart"], c["kittyRole"]) for c in clips] == [(100.0, "picture"), (104.0, "picture")]
    crop_w = record["crop_w"]
    assert [c["offsetX"] for c in clips] == [
        pytest.approx(reframe.offset_x(x * W - crop_w / 2, "full", W, H), abs=2e-3) for x in (0.7, 0.3)]
    assert not any("crop" in c for c in clips)
    # A colour look the editor can't make: rendered as a base, as any clip with one.
    with pytest.raises(reframe.NotReframed):
        reframe.prepare("track", {"path": None}, {**opts, "filter": "vibrant"}, {}, tmp_path / "s.mp4", tmp_path,
                        size=(W, H), start=100.0, length=12.0, fps="32/1")


# ---- processed again ------------------------------------------------------------------------------

def test_processed_again_the_clip_says_how_its_new_file_is_framed(tmp_path):
    pytest.importorskip("numpy")
    from analysis.metadata import ClipMetadata
    from core.models import ClipCandidate
    from core.pipeline import _register_clip
    from core.state import StateDB

    db = StateDB(tmp_path / "state.db")
    db.conn.execute("INSERT INTO videos (video_id, title, status, created_at, updated_at) "
                    "VALUES ('v1', 't', 'done', '2026-01-01', '2026-01-01')")
    meta = ClipMetadata(title="Kept", description="", hashtags=[])

    def run(made):
        _register_clip(db, "v1", ClipCandidate(start=1.0, end=7.0, score=80), tmp_path / "clip.mp4", meta,
                       json.dumps(made) if made else "")
        return json.loads(db.conn.execute("SELECT render_opts FROM clips").fetchone()["render_opts"] or "{}")
    both = {"two_people": {"v": 1, "shots": [[0, 9]], "boxes": [{}]}, "captions_placed": 0.47,
            "caption_style": {"position": "bottom", "y": 0.47}}
    gaming = {"gaming": {"preset": "dual_blur"}}
    for made in ({}, both, {}, gaming, both, {"podcast": True}, both, {"vertical_live": True}, {"sport": "soccer"}, both):
        assert run(made) == made
    db.close()


def test_two_clips_in_the_same_seconds_have_a_file_each(tmp_path):
    pytest.importorskip("numpy")
    from core.models import ClipCandidate
    from core.pipeline import _name_files
    from core.state import StateDB

    db = StateDB(tmp_path / "state.db")
    db.conn.execute("INSERT INTO videos (video_id, title, status, created_at, updated_at) "
                    "VALUES ('v1', 't', 'done', '2026-01-01', '2026-01-01')")
    folder = tmp_path / "Video [v1]"
    first = db.add_clip("v1", 179.96, 199.98, 80, "a", path=str(folder / "clip_00179-00199.mp4"))

    def named(*windows, own=None):
        clips = [ClipCandidate(start=a, end=b, score=80) for a, b in windows]
        _name_files(db, "v1", clips, folder, own=own)
        return [c.file_stem for c in clips]
    assert named((179.96, 199.98), (10.2, 30.9)) == ["clip_00179-00199", "clip_00010-00030"]     # as always
    assert named((179.96, 199.04)) == ["clip_00179-00199-2"]
    assert named((179.96, 199.04), (179.5, 199.5)) == ["clip_00179-00199-2", "clip_00179-00199-3"]
    assert named((179.96, 199.04), own=first) == ["clip_00179-00199"]                              # that clip, trimmed
    db.add_clip("v1", 179.96, 199.04, 80, "b", path=str(folder / "clip_00179-00199-2.mp4"))
    assert named((179.96, 199.04), (179.96, 199.98)) == ["clip_00179-00199-2", "clip_00179-00199"]    # each its own
    db.close()
