"""What a paid campaign's clips have over others (video_editor/ad_label.py,
server/clipto.py for_job): "Ad" on the first seconds, no logo where the
campaign takes none, in every later render and in the editor too. And the
background browser's rests after a robot check."""

import json
import re

import pytest
from test_kitty_editor_engine import fake_editor, saved  # noqa: F401

from kitty_editor import build
from server.clipto_bridge import NEAR_S, REST_S, Bridge, BrowserError
from video_editor import ad_label

CANVAS = (1080, 1920)


def tops(ass: str) -> list[int]:
    return [int(y) - 9 for y in re.findall(r"^Dialogue: 2,.*,Ad,.*\\pos\(\d+,(\d+)\)}Ad$", ass, re.M)]


# ---- where it stands --------------------------------------------------------------------------


@pytest.mark.parametrize("style", [None, {"position": "top"}, {"position": "center"}, {"position": "bottom"}, {"y": 0.31, "x": 0.5}])
@pytest.mark.parametrize("cams", [[], [(0, 0, 1080, 640)], [(0, 1280, 1080, 640)], [(40, 420, 400, 300)], [(700, 420, 340, 300)],
                                  [(0, 0, 1080, 960)], [(0, 960, 1080, 960)]])
def test_it_covers_no_caption_hook_or_webcam(style, cams):
    busy = ad_label.busy_rows(style, CANVAS)
    top = ad_label.place(busy, cams, CANVAS)
    foot = top + ad_label.HEIGHT
    assert all(foot <= a or top >= b for a, b in busy)
    for x, y, w, h in cams:
        beside = x >= ad_label.LEFT + ad_label.WIDTH or x + w <= ad_label.LEFT
        assert beside or foot <= y or top >= y + h
    assert 0 <= top and foot <= 1920 - 60


def test_the_same_place_on_every_size_of_frame(tmp_path):
    for canvas in ((1080, 1920), (720, 1280), (2160, 3840)):
        made = ad_label.ensure_ad(None, tmp_path / f"{canvas[0]}.ass", canvas, ad_label.busy_rows(None, canvas))
        assert ad_label.placed(made, canvas) == pytest.approx(ad_label.PLACES[0], abs=2)


def test_it_goes_into_the_captions_file_and_moves_for_a_webcam(tmp_path):
    from video_editor.watermark import _minimal_ass

    ass = tmp_path / "c.ass"
    ass.write_text(_minimal_ass("Style: Mine,Arial,40", "Dialogue: 0,0:00:01.00,0:00:02.00,Mine,,0,0,0,,hello", CANVAS), encoding="utf-8")
    assert ad_label.ensure_ad(ass, tmp_path / "other.ass", CANVAS, [ad_label.HOOK]) == ass
    text = ass.read_text(encoding="utf-8")
    assert "hello" in text and tops(text) == [560] and "0:00:05.00,Ad" in text
    ad_label.keep_clear(ass, [(0, 400, 1080, 500)], CANVAS)
    moved = ass.read_text(encoding="utf-8")
    assert tops(moved) == [924] and moved.count(",Ad,,") == 2       # the label, and the note of what is in the way


# ---- the render -----------------------------------------------------------------------------------


def _render(tmp_path, monkeypatch, clips, opts):
    """One clip through the pipeline with FFmpeg faked; its captions, end card and saved options."""
    pytest.importorskip("cv2")
    pytest.importorskip("numpy")
    pytest.importorskip("PIL")
    import test_render_argv_snapshots as snap
    from render_harness import RenderHarness

    from core import pipeline
    from video import tracker

    spec = snap._case("plain")
    h = RenderHarness(monkeypatch, tmp_path, "cpu", tuple(spec["canvas"]))
    source = h.source(**spec["source"])
    config = snap._here(spec["config"], h.root)
    config["paths"] = {"data_dir": str(h.root / "data")}
    config["clips"].update(clips)
    h.fake(tracker, "compute_tracking", snap._tracking(spec["tracking"]))
    _final, saved = pipeline._render_files(source, snap.ClipCandidate(**spec["candidate"]),
                                           [snap.Segment(**s) for s in spec["segments"]], h.root / "clips", config, opts, spec["language"])
    return json.dumps(h.result(), default=str), json.loads(saved)


def test_ad_and_no_logo_stay_with_the_clip(tmp_path, monkeypatch):
    mark = {"type": "text", "text": "@mybrand", "position": "top-left"}
    with monkeypatch.context() as mp:
        first, saved = _render(tmp_path / "1", mp, {"ad_label": True, "no_logo": True, "watermark": None, "outro": True}, {})
    assert ",Ad,,0,0,0,," in first and saved["ad_label"] == 560 and saved["no_logo"] is True
    # Made again later, with the channel's own logo and end card on: as before.
    with monkeypatch.context() as mp:
        again, saved = _render(tmp_path / "2", mp, {"watermark": mark, "outro": True}, saved)
    assert ",Ad,,0,0,0,," in again and "@mybrand" not in again and saved["no_logo"] is True


def test_a_campaign_that_allows_logos_keeps_them(tmp_path, monkeypatch):
    mark = {"type": "text", "text": "@mybrand", "position": "top-left"}
    out, saved = _render(tmp_path, monkeypatch, {"ad_label": True, "watermark": mark}, {})
    assert "@mybrand" in out and ",Ad,,0,0,0,," in out and "no_logo" not in saved


def test_any_other_clip_has_none_of_it(tmp_path, monkeypatch):
    out, saved = _render(tmp_path, monkeypatch, {}, {})
    assert ",Ad,," not in out and "ad_label" not in saved and "no_logo" not in saved


def test_the_job_asks_for_what_the_campaign_wants():
    pytest.importorskip("fastapi")
    from server import clipto

    cfg = {"clips": {"min_duration": 20, "max_duration": 90, "watermark": {"text": "@me"}}}
    clipto.for_job(cfg, {"campaign_id": 1, "no_logo": True, "min_s": 15, "max_s": 60})
    assert cfg["clips"] == {"min_duration": 20, "max_duration": 59, "watermark": None, "no_logo": True, "outro": False, "ad_label": True}
    cfg = {"clips": {"min_duration": 20, "max_duration": 90, "watermark": {"text": "@me"}}}
    clipto.for_job(cfg, {"campaign_id": 1, "no_logo": False, "min_s": 0, "max_s": 0})
    assert cfg["clips"]["watermark"] == {"text": "@me"} and cfg["clips"]["max_duration"] == 90
    cfg = {"clips": {"min_duration": 30, "max_duration": 90}}
    clipto.for_job(cfg, {"campaign_id": 1, "min_s": 0, "max_s": 15})        # both at once can't be: the channel's own stay
    assert (cfg["clips"]["min_duration"], cfg["clips"]["max_duration"]) == (30, 90)


def test_the_long_video_says_it_too(tmp_path, monkeypatch):
    pytest.importorskip("numpy")
    from longform import assemble

    seen = []

    class Done:
        returncode, stderr, stdout = 0, "", ""

    def run(cmd, **kw):
        seen.append((cmd, kw))
        raise RuntimeError("far enough")

    monkeypatch.setattr(assemble, "video_encoder_args", list)
    monkeypatch.setattr(assemble.subprocess, "run", run)
    for clips, there in (({"ad_label": True}, True), ({}, False)):
        seen.clear()
        with pytest.raises(RuntimeError):
            assemble.assemble(tmp_path / "s.mp4", [(0.0, 5.0), (9.0, 12.0)], tmp_path / "out" / "long.mp4", "v1", config={"clips": clips})
        cmd, kw = seen[0]
        assert ("subtitles=ad.ass" in " ".join(cmd)) is there and ("cwd" in kw) is there


def test_it_renders_on_this_pc():
    from remote_render import dispatch

    assert dispatch._needs_this_pc({}, {"clips": {"ad_label": True}}) and dispatch._needs_this_pc({"ad_label": 560})
    assert dispatch._needs_this_pc({"no_logo": True}) and not dispatch._needs_this_pc({}, {"clips": {}})


# ---- the editor -------------------------------------------------------------------------------------------


def _plan(opts, **more):
    return build.plan_clip(opts=opts, window=45.0, base_seconds=45.4, lines=[], canvas=CANVAS, **more)


def test_the_editor_has_it_where_the_clip_had_it():
    made = _plan({"ad_label": 924, "no_logo": True})
    ad = made["ad"]
    assert (ad["text"], ad["seconds"]) == ("Ad", 5.0)
    assert ad["offsetY"] == pytest.approx((924 + 30) / 1920 - 0.5, abs=1e-4) and ad["offsetX"] < -0.4
    assert "ad" not in _plan({})


def test_a_clip_edited_from_the_editor_still_says_it(tmp_path, fake_editor, monkeypatch):  # noqa: F811
    monkeypatch.setenv("FAKE_KITTY_EDITOR_SECONDS", "45.4")
    home = tmp_path / "project"
    (home / "media").mkdir(parents=True)
    base = home / "media" / "base.mp4"
    base.write_bytes(b"x")
    with build.open_session(fake_editor, home, [base.parent]) as session:
        folder = build.apply_clip_plan(session, home, "Clip", {"width": 1080, "height": 1920, "fps_num": 30, "fps_den": 1},
                                       base, _plan({"ad_label": 560}))
    (ad,) = [c for c in saved(folder)["clips"] if c["kind"] == "text"]
    assert (ad["text"], ad["start"], ad["duration"]) == ("Ad", 0.0, 5.0) and ad["offsetX"] < -0.4


# ---- the background browser rests --------------------------------------------------------------------------------


class Checked(Bridge):
    """Every job in `robots` meets a robot check."""

    def __init__(self):
        self.now, self.robots, self.ran = 1000.0, set(), []
        super().__init__(clock=lambda: self.now)

    def _run(self, name, browser, args):
        self.ran.append((name, args.get("uuid", "")))
        if args.get("uuid") in self.robots:
            raise BrowserError("robot_check")
        return {}

    def ask(self, uuid, name="read"):
        try:
            self.call(name, "chrome", **({"uuid": uuid} if uuid else {}))
        except BrowserError as e:
            return e.reason
        return "ok"


def test_a_campaign_with_a_robot_check_is_left_alone():
    b = Checked()
    b.robots = {"a"}
    assert b.ask("a") == "robot_check" and b.ask("a") == "resting" and b.ask("b") == "ok"
    b.now += REST_S + 1
    b.robots = set()
    assert b.ask("a") == "ok" and [u for _n, u in b.ran] == ["a", "b", "a"]


def test_two_within_the_hour_rest_the_whole_browser():
    b = Checked()
    b.robots = {"a", "b"}
    assert b.ask("a") == "robot_check"
    b.now += NEAR_S / 2
    assert b.ask("b") == "robot_check" and b.ask("c") == "resting"
    assert b.ask("", "sign_in") == "ok" and b.ask("c") == "ok"      # a person was there


def test_two_far_apart_do_not():
    b = Checked()
    b.robots = {"a", "b"}
    b.ask("a")
    b.now += NEAR_S + 60
    assert b.ask("b") == "robot_check" and b.ask("c") == "ok"
