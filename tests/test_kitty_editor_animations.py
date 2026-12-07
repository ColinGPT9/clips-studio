"""HyperFrames animations as layers in Clips Kitty Editor (step HF-L,
kitty_editor/animations.py).

- Opening a clip: each recorded animation is one clip on a lane of its own on
  top (after the captions and the logo), linked into the project's media
  folder, tagged kittyAnimation and kittyBlend "display", with no kittyRole
  and no time link. A missing file is left out with a note.
- Export: the record follows the layers (moved, trimmed, sped up, resized,
  deleted), keeps the caption words follow_captions saved, and keeps an
  in_picture project's animations.
- Adding or removing from Ask Clips Kitty: queued, applied once under the
  project's lock with the editor's own calls on the clip's tab and copied to
  every language tab; Held and Failed leave everything as it was.
- Which project: the one named (open on the Editor page) or the one the
  clip's file was exported from; otherwise the clip's own re-render.
"""

from __future__ import annotations

import copy
import json
import os
import sys
import threading
from pathlib import Path

import pytest

from kitty_editor import animations, automation, build, registry, sections

FAKE = Path(__file__).resolve().parent / "fakes" / "fake_kitty_editor.py"
NOW = "2026-11-26T12:00:00"


# ---- helpers ---------------------------------------------------------------------------------------


def entry(file="anim-aaaaaaaaaaaa.mov", start=2.0, duration=4.0, **more):
    return {"file": file, "start": start, "duration": duration, "kind": "block", "label": "lower-third", **more}


def tab(tab_id="tl1", extra_clips=(), extra_tracks=()):
    """A real-format tab: the clip on T2 (0-10 s), captions on T3."""
    return {"id": tab_id, "name": "Timeline 1",
            "tracks": [{"id": "T2", "muted": False, "visible": True},
                       {"id": "T3", "muted": False, "visible": True}, *extra_tracks],
            "clips": [{"id": "c1", "kind": "video", "mediaId": "m1", "trackId": "T2", "start": 0.0,
                       "duration": 10.0, "sourceStart": 0.0, "speed": 1.0, "opacity": 1.0},
                      {"id": "c2", "kind": "text", "mediaId": "", "trackId": "T3", "start": 1.0, "duration": 2.0,
                       "text": {"content": "hello"}}, *extra_clips],
            "video": {"width": 1080, "height": 1920, "rateNum": 30, "rateDen": 1}}


def layer(clip_id, lane, file="anim-aaaaaaaaaaaa.mov", **more):
    return {"id": clip_id, "kind": "video", "mediaId": "m9", "trackId": lane, "start": 2.0, "duration": 4.0,
            "sourceStart": 0.0, "speed": 1.0, "scale": 1.0, "offsetX": 0.0, "offsetY": 0.0, "rotation": 0.0,
            "opacity": 1.0, "fadeIn": 0.0, "fadeOut": 0.0, "name": "Animation: lower third",
            animations.KEY: file, animations.BLEND_KEY: "display", **more}


class Data:
    """A data folder with one clip project in the real file format."""

    def __init__(self, root: Path, tabs=None, active=None):
        self.data_dir = root / "data"
        (self.data_dir / "animations").mkdir(parents=True)
        self.project_id = registry.new_id()
        self.home = registry.root(self.data_dir) / self.project_id
        self.project_dir = self.home / "p" / "Clip"
        self.project_dir.mkdir(parents=True)
        (self.home / "media").mkdir()
        tabs = tabs or [tab()]
        doc = {"name": "Clip", "media": [{"id": "m1", "path": str(self.home / "media" / "Clip.mp4"), "kind": "video"}],
               "timelines": tabs, "activeTimelineId": active or tabs[0]["id"], "video": tabs[0]["video"]}
        animations._mirror(doc)
        self.write(doc)
        self.manifest = registry.save(self.data_dir, {
            "schema": 1, "id": self.project_id, "name": "Clip", "kind": "clip", "state": "ready",
            "progress": 1.0, "message": "", "created_at": registry.now(), "last_opened_at": registry.now(),
            "canvas": {"width": 1080, "height": 1920, "fps_num": 30, "fps_den": 1}, "shape": "9:16",
            "project_dir": str(self.project_dir), "export_dir": str(self.home / "out"), "export_name": "Clip",
            "clip": {"id": 7, "video_id": "vid1", "start_s": 10.0, "end_s": 20.0, "file": "", "file_stamp": None},
            "notes": [], "exports": [], "source_timeline": tabs[0]["id"], "clock": "base",
            "animations": {"mode": "layers", "baked": []}})

    def write(self, doc):
        (self.project_dir / "concat.json").write_text(json.dumps(doc), encoding="utf-8")

    def doc(self) -> dict:
        return json.loads((self.project_dir / "concat.json").read_text(encoding="utf-8"))

    def animation(self, name="anim-aaaaaaaaaaaa.mov") -> Path:
        path = self.data_dir / "animations" / name
        path.write_bytes(b"a transparent mov")
        return path


class FakeSession:
    """The editor's headless automation on the real file format: just the
    calls animations.apply makes."""

    def __init__(self, fail=None, held=False):
        self.fail, self.held, self.calls, self.doc, self.counter = fail, held, [], None, 900

    def __call__(self, exe, home, roots):
        self.roots = roots
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def _mint(self, prefix):
        self.counter += 1
        return f"{prefix}{self.counter}"

    def tool(self, name, **args):
        self.calls.append(name)
        if name == self.fail:
            raise automation.EditorError(f"{name} failed")
        if name == "project_open":
            if self.held:
                raise automation.EditorError("That project is open somewhere else.")
            self.path = Path(args["path"]) / "concat.json"
            self.doc = json.loads(self.path.read_text(encoding="utf-8"))
            return {}
        active = next(t for t in self.doc["timelines"] if t["id"] == self.doc["activeTimelineId"])
        if name == "edit_apply":
            assert args["command"]["op"] == "selectTimeline"
            self.doc["activeTimelineId"] = args["command"]["timelineId"]
            return {}
        if name == "media_import":
            known = next((m for m in self.doc["media"] if m["path"] == args["file"]), None)
            if known:
                return {"createdId": known["id"]}
            item = {"id": self._mint("m"), "path": args["file"], "kind": "video", "duration": 4.0}
            self.doc["media"].append(item)
            return {"createdId": item["id"]}
        if name == "track_add":
            lane = {"id": self._mint("t"), "muted": False, "visible": True}
            active["tracks"].append(lane)
            return {"createdId": lane["id"]}
        if name == "clip_add":
            clip = {"id": self._mint("c"), "kind": "video", "mediaId": args["mediaId"], "trackId": args["trackId"],
                    "start": args["start"], "duration": 4.0, "sourceStart": 0.0, "speed": 1.0, "scale": 1.0,
                    "offsetX": 0.0, "offsetY": 0.0, "rotation": 0.0, "opacity": 1.0, "fadeIn": 0.0,
                    "fadeOut": 0.0, "name": "anim.mov"}
            active["clips"].append(clip)
            return {"createdId": clip["id"]}
        if name == "project_save":
            animations._mirror(self.doc)
            self.path.write_text(json.dumps(self.doc), encoding="utf-8")
            return {}
        if name == "project_close":
            if args.get("save"):
                self.path.write_text(json.dumps(self.doc), encoding="utf-8")
            return {}
        raise AssertionError(name)


def on_tab(doc, tab_id):
    return next(t for t in doc["timelines"] if t["id"] == tab_id)


def layers_on(doc, tab_id):
    return [c for c in on_tab(doc, tab_id)["clips"] if c.get(animations.KEY)]


# ---- the record and the layer ------------------------------------------------------------------------


def test_a_layer_is_named_for_people():
    assert animations.layer_name(entry()) == "Animation: lower third"
    assert animations.layer_name({"kind": "request", "label": "a subscribe button pop at the very end of it all"}) \
        == "Animation: a subscribe button pop at the very end o"
    assert animations.layer_name({"kind": "html", "label": "custom"}) == "Animation"


def test_only_plain_file_names_are_animations():
    assert animations.bare_file("anim-1a2b.mov") == "anim-1a2b.mov"
    for bad in ("../x.mov", "a/b.mov", "C:\\x.mov", "x.mp4", "", None):
        assert animations.bare_file(bad) is None, bad


def test_the_recorded_animations_become_layers_to_add(tmp_path):
    data = Data(tmp_path)
    data.animation()
    planned, notes = animations.plan_entries(
        [entry(), entry(file="anim-gone00000000.mov"), entry(start=9.99), {"file": "../x.mov"}],
        data.data_dir, data.home, length=10.0)
    assert notes == [animations.NOTE_MISSING]
    assert len(planned) == 1 and planned[0]["start"] == 2.0
    linked = Path(planned[0]["path"])
    # Linked into the project's own media folder (review M4), never copied.
    assert linked.parent == data.home / "media" and linked.name == "anim-aaaaaaaaaaaa.mov"
    assert os.path.samefile(linked, data.data_dir / "animations" / "anim-aaaaaaaaaaaa.mov")


def test_a_layer_takes_its_trim_speed_and_look_and_carries_no_link():
    clip = {"id": "c5", "start": 2.0, "duration": 4.0, "sourceStart": 0.0, "speed": 1.0, "kittyRole": "cam",
            "kittyTimeLink": "c1", "scale": 1.0}
    animations.shape(clip, entry(duration=1.0, **{"in": 0.5, "speed": 2.0,
                                                   "editor": {"scale": 0.5, "offsetX": 0.25, "opacity": 0.8}}),
                     length=10.0)
    assert (clip["sourceStart"], clip["speed"], clip["duration"]) == (0.5, 2.0, 1.0)
    assert clip["scale"] == 0.5 and clip["offsetX"] == 0.25 and clip["opacity"] == 0.8
    assert clip[animations.KEY] == "anim-aaaaaaaaaaaa.mov" and clip[animations.BLEND_KEY] == "display"
    assert clip["name"] == "Animation: lower third"
    assert "kittyRole" not in clip and "kittyTimeLink" not in clip
    # Never past the program's end.
    late = {"id": "c6", "start": 8.0, "duration": 4.0}
    animations.shape(late, entry(start=8.0), length=10.0)
    assert late["duration"] == 2.0


def test_the_mode_of_older_projects(tmp_path):
    """Review S4: an older project whose picture has no animations (441a8aec's
    note, or made from the source) brings them in as layers; one made from a
    file that shows them keeps them in the picture."""
    assert animations.mode_of({"animations": {"mode": "layers", "baked": []}}) == ("layers", [], False)
    assert animations.mode_of({"notes": ["from_export"]}) == ("in_picture", None, False)
    assert animations.mode_of({"notes": ["source_missing", "animations_left_out"]}) == ("in_picture", None, False)
    assert animations.mode_of({"notes": ["framing_baked", "animations_left_out"]}) == ("layers", [], True)
    assert animations.mode_of({"notes": [], "clock": "source"}) == ("layers", [], True)
    assert animations.mode_of({"notes": ["framing_baked"], "clock": "base"}) == ("in_picture", None, False)


# ---- the build: one lane each, on top -----------------------------------------------------------------


@pytest.fixture
def fake_editor(monkeypatch):
    monkeypatch.setattr(automation, "command", lambda exe: [sys.executable, str(FAKE)])
    monkeypatch.setenv("FAKE_KITTY_EDITOR_SECONDS", "45.4")
    return "the-editor"


def test_the_animations_go_on_top_of_everything_one_lane_each(tmp_path, fake_editor, monkeypatch):
    home = tmp_path / "project"
    (home / "media").mkdir(parents=True)
    base, logo = home / "media" / "base.mp4", home / "media" / "watermark.png"
    for f in (base, logo):
        f.write_bytes(b"x")
    (home / "media" / "anim-aaaaaaaaaaaa.mov").write_bytes(b"x")
    (home / "media" / "anim-bbbbbbbbbbbb.mov").write_bytes(b"x")
    made = build.plan_clip(opts={}, window=45.0, base_seconds=45.4,
                           lines=[{"start": 1.0, "end": 2.0, "text": "a caption"}], canvas=(1080, 1920),
                           watermark={"type": "image", "image_asset": "logo.png"}, watermark_image=logo)
    made["animations"] = [{**entry(), "path": str(home / "media" / "anim-aaaaaaaaaaaa.mov")},
                          {**entry(file="anim-bbbbbbbbbbbb.mov", start=5.0, label="title-card"),
                           "path": str(home / "media" / "anim-bbbbbbbbbbbb.mov")}]
    canvas = {"width": 1080, "height": 1920, "fps_num": 30, "fps_den": 1}
    with build.open_session(fake_editor, home, [home / "media"]) as session:
        project_dir = build.apply_clip_plan(session, home, "My clip", canvas, base, made)
    ids = [clip_id for clip_id, _ in made["animation_ids"]]
    sections.link_captions_file(project_dir, None, made["animation_ids"])
    doc = json.loads((Path(project_dir) / "concat.json").read_text(encoding="utf-8"))
    mark = next(c for c in doc["clips"] if c.get("name") == "watermark.png")
    shown = [next(c for c in doc["clips"] if c["id"] == i) for i in ids]
    # Above the logo, in record order (a later one on top, as the burn lays them).
    assert doc["tracks"][-2:] == [shown[0]["track"], shown[1]["track"]]
    assert doc["tracks"].index(mark["track"]) < doc["tracks"].index(shown[0]["track"])
    assert [c["start"] for c in shown] == [2.0, 5.0] and [c["duration"] for c in shown] == [4.0, 4.0]
    assert [c["name"] for c in shown] == ["Animation: lower third", "Animation: title card"]
    assert all(c[animations.KEY] and c[animations.BLEND_KEY] == "display" and "kittyRole" not in c for c in shown)


def test_a_layout_change_keeps_the_animation_lanes_on_top():
    doc = {"timelines": [tab(extra_tracks=[{"id": "t50", "muted": False, "visible": True}],
                             extra_clips=[layer("c50", "t50")])], "activeTimelineId": "tl1"}
    counter = [100]

    def mint(prefix):
        counter[0] += 1
        return f"{prefix}{counter[0]}"

    lanes = sections.framing_specs("letterbox", 1920, 1080)
    sections.place(doc, lanes, {"m1"}, mint)
    tracks = [t["id"] for t in on_tab(doc, "tl1")["tracks"]]
    assert tracks[-1] == "t50" and len(layers_on(doc, "tl1")) == 1


def test_a_language_tab_copies_the_animation_layer():
    from kitty_editor import languages

    counter = [100]

    def mint(prefix):
        counter[0] += 1
        return f"{prefix}{counter[0]}"

    source = tab(extra_tracks=[{"id": "t50", "muted": False, "visible": True}], extra_clips=[layer("c50", "t50")])
    copied = languages._tab_for(source, "es", {}, mint, set(), ducked=False)
    [made] = [c for c in copied["clips"] if c.get(animations.KEY)]
    assert made["id"] != "c50" and made[animations.BLEND_KEY] == "display"


# ---- export: the record follows the layers -----------------------------------------------------------


def test_the_record_says_what_the_export_shows(tmp_path):
    lanes = [{"id": n, "muted": False, "visible": n != "t52"} for n in ("t50", "t51", "t52", "t53", "t54")]
    clips = [layer("c50", "t50", start=3.0, duration=2.0, sourceStart=0.5, speed=2.0, scale=0.5, offsetX=0.3),
             layer("c51", "t51", file="anim-bbbbbbbbbbbb.mov", start=8.0, duration=4.0),   # runs past the end
             layer("c52", "t52", file="anim-cccccccccccc.mov"),                             # hidden lane
             layer("c53", "t53", file="anim-dddddddddddd.mov", opacity=0.0),                # not seen
             layer("c54", "t54", file="anim-eeeeeeeeeeee.mov", start=10.0)]                 # after the end
    project = {"timelines": [tab(extra_tracks=lanes, extra_clips=clips)], "activeTimelineId": "tl1"}
    got = animations.overlays_from(project, {"source_timeline": "tl1"}, [entry(kind="block", label="lt-neon")])
    assert [o["file"] for o in got] == ["anim-aaaaaaaaaaaa.mov", "anim-bbbbbbbbbbbb.mov"]
    first, second = got
    assert (first["start"], first["duration"], first["in"], first["speed"]) == (3.0, 2.0, 0.5, 2.0)
    assert first["editor"]["scale"] == 0.5 and first["editor"]["offsetX"] == 0.3
    assert first["label"] == "lt-neon" and second["kind"] == "editor"
    assert second["duration"] == 2.0                   # cut at the program's end (10 s)


class FakeDB:
    def __init__(self, opts):
        self.row = {"id": 7, "render_opts": json.dumps(opts), "path": "x"}

    def get_clip(self, clip_id):
        return dict(self.row)

    def set_clip(self, clip_id, **fields):
        self.row.update(fields)

    def opts(self):
        return json.loads(self.row["render_opts"])


def test_an_export_keeps_the_retyped_caption_words_and_follows_the_layers(tmp_path):
    """Review S3: follow_captions saved new words first; the animations'
    follow-up reads the clip again and keeps them."""
    data = Data(tmp_path, tabs=[tab(extra_tracks=[{"id": "t50", "muted": False, "visible": True}],
                                    extra_clips=[layer("c50", "t50", start=4.0)])])
    db = FakeDB({"overlays": [entry()], "caption_lines": [{"start": 1, "end": 2, "text": "old"}]})
    stale = db.get_clip(7)
    db.set_clip(7, render_opts=json.dumps({**json.loads(stale["render_opts"]),
                                            "caption_lines": [{"start": 1, "end": 2, "text": "new words"}]}))
    assert animations.follow_animations(db, 7, data.manifest) == 1
    opts = db.opts()
    assert opts["caption_lines"][0]["text"] == "new words"
    assert [(o["file"], o["start"]) for o in opts["overlays"]] == [("anim-aaaaaaaaaaaa.mov", 4.0)]


def test_a_deleted_layer_leaves_the_record(tmp_path):
    data = Data(tmp_path)
    db = FakeDB({"overlays": [entry()]})
    assert animations.follow_animations(db, 7, data.manifest) == 0
    assert "overlays" not in db.opts()


def test_an_in_picture_project_keeps_what_its_picture_shows(tmp_path):
    data = Data(tmp_path, tabs=[tab(extra_tracks=[{"id": "t50", "muted": False, "visible": True}],
                                    extra_clips=[layer("c50", "t50", file="anim-bbbbbbbbbbbb.mov")])])
    manifest = {**data.manifest, "animations": {"mode": "in_picture", "baked": [entry()]}}
    db = FakeDB({"overlays": [entry()]})
    assert animations.follow_animations(db, 7, manifest) == 1
    assert [o["file"] for o in db.opts()["overlays"]] == ["anim-aaaaaaaaaaaa.mov", "anim-bbbbbbbbbbbb.mov"]
    # An old project with no key that showed them: the record as it is, plus layers.
    old = {k: v for k, v in manifest.items() if k != "animations"}
    old["notes"] = ["from_export"]
    db = FakeDB({"overlays": [entry()]})
    animations.follow_animations(db, 7, old)
    assert [o["file"] for o in db.opts()["overlays"]] == ["anim-aaaaaaaaaaaa.mov", "anim-bbbbbbbbbbbb.mov"]


def test_a_project_file_that_cant_be_read_keeps_the_record(tmp_path):
    data = Data(tmp_path)
    (data.project_dir / "concat.json").write_text("{broken", encoding="utf-8")
    db = FakeDB({"overlays": [entry()]})
    assert animations.follow_animations(db, 7, data.manifest) is None
    assert db.opts()["overlays"] == [entry()]


def test_intake_follows_the_animations_after_the_captions():
    source = (Path(__file__).resolve().parents[1] / "kitty_editor" / "intake.py").read_text(encoding="utf-8")
    assert source.index("follow_captions(db, row, manifest)") < source.index(
        "animations.follow_animations(db, int(row[\"id\"]), manifest)")
    assert "with registry.project_lock(project_id):" in source


# ---- which project ------------------------------------------------------------------------------------


def test_the_project_named_or_the_one_the_file_came_from(tmp_path):
    """Review S5: never just any project of the clip."""
    data = Data(tmp_path)
    row = {"id": 7, "path": str(tmp_path / "clip_00010-00020.mp4")}
    assert animations.project_for(data.data_dir, row) is None                       # not named, not its export
    assert animations.project_for(data.data_dir, row, data.project_id)["id"] == data.project_id
    assert animations.project_for(data.data_dir, {**row, "id": 8}, data.project_id) is None    # another clip's
    exported = registry.exports_folder(data.data_dir) / f"{data.project_id}-1.mp4"
    assert animations.project_for(data.data_dir, {**row, "path": str(exported)})["id"] == data.project_id
    building = {**data.manifest, "state": "building"}
    registry.save(data.data_dir, building)
    assert animations.project_for(data.data_dir, row, data.project_id) is None


# ---- adding and removing: applied once, on every tab ---------------------------------------------------


def two_tabs(tmp_path):
    spanish = copy.deepcopy(tab("tl9"))
    spanish["name"] = "Spanish"
    data = Data(tmp_path, tabs=[tab(), spanish], active="tl9")
    data.manifest = registry.update(data.data_dir, data.project_id, lambda m: m.update(languages={"tl9": "es"}))
    return data


def test_an_add_is_made_with_the_editors_calls_and_copied_to_every_tab(tmp_path):
    data = two_tabs(tmp_path)
    data.animation()
    change = animations.queue(data.data_dir, data.project_id, {"add": entry(duration=3.0)})
    session = FakeSession()
    assert animations.apply(data.data_dir, data.project_id, exe="x", open_session=session) == {
        "added": 1, "removed": 0, "changed": 0}
    assert session.calls[:5] == ["project_open", "edit_apply", "media_import", "track_add", "clip_add"]
    doc = data.doc()
    [mine], [theirs] = layers_on(doc, "tl1"), layers_on(doc, "tl9")
    assert mine["start"] == 2.0 and mine["duration"] == 3.0 and mine[animations.ADD_KEY] == change["id"]
    assert theirs["id"] != mine["id"] and theirs["trackId"] != mine["trackId"]
    for tab_id, clip in (("tl1", mine), ("tl9", theirs)):
        assert on_tab(doc, tab_id)["tracks"][-1]["id"] == clip["trackId"]     # on top
    assert doc["activeTimelineId"] == "tl9" and doc["clips"] == on_tab(doc, "tl9")["clips"]
    media = next(m for m in doc["media"] if m["id"] == mine["mediaId"])
    assert Path(media["path"]).parent == data.home / "media"
    assert not animations.has_pending(data.data_dir, data.project_id)
    assert (data.project_dir / animations.BACKUP).is_file()


def test_a_change_applied_twice_is_made_once(tmp_path):
    """Review S2: a crash after the write and before the queue is cleared,
    or two applies of the same change, never draw it twice."""
    data = Data(tmp_path)
    data.animation()
    change = animations.queue(data.data_dir, data.project_id, {"add": entry()})
    animations.apply(data.data_dir, data.project_id, exe="x", open_session=FakeSession())
    animations._write_json(animations.folder(data.data_dir, data.project_id) / animations.APPLYING, [change])
    assert animations.has_pending(data.data_dir, data.project_id)
    session = FakeSession()
    assert animations.apply(data.data_dir, data.project_id, exe="x", open_session=session)["added"] == 0
    assert session.calls == [] and len(layers_on(data.doc(), "tl1")) == 1


def test_remove_takes_every_layer_off_every_tab(tmp_path):
    data = two_tabs(tmp_path)
    data.animation()
    data.animation("anim-bbbbbbbbbbbb.mov")
    animations.queue(data.data_dir, data.project_id, {"add": entry()})
    animations.queue(data.data_dir, data.project_id, {"add": entry(file="anim-bbbbbbbbbbbb.mov", start=5.0)})
    animations.apply(data.data_dir, data.project_id, exe="x", open_session=FakeSession())
    lanes = len(on_tab(data.doc(), "tl1")["tracks"])
    animations.queue(data.data_dir, data.project_id, {"remove": "all"})
    assert animations.apply(data.data_dir, data.project_id, exe="x", open_session=FakeSession())["removed"] == 2
    doc = data.doc()
    assert layers_on(doc, "tl1") == [] and layers_on(doc, "tl9") == []
    assert len(on_tab(doc, "tl1")["tracks"]) == lanes - 2
    assert [m["id"] for m in doc["media"]] == ["m1"]


def test_only_the_adds_after_the_last_remove_are_made(tmp_path):
    data = Data(tmp_path)
    data.animation()
    data.animation("anim-bbbbbbbbbbbb.mov")
    animations.queue(data.data_dir, data.project_id, {"add": entry()})
    animations.queue(data.data_dir, data.project_id, {"remove": "all"})
    animations.queue(data.data_dir, data.project_id, {"add": entry(file="anim-bbbbbbbbbbbb.mov")})
    animations.apply(data.data_dir, data.project_id, exe="x", open_session=FakeSession())
    assert [c[animations.KEY] for c in layers_on(data.doc(), "tl1")] == ["anim-bbbbbbbbbbbb.mov"]


def test_held_by_the_editors_window_changes_nothing(tmp_path):
    data = Data(tmp_path)
    data.animation()
    animations.queue(data.data_dir, data.project_id, {"add": entry()})
    before = (data.project_dir / "concat.json").read_bytes()
    with pytest.raises(animations.Held):
        animations.apply(data.data_dir, data.project_id, exe="x", open_session=FakeSession(held=True))
    assert (data.project_dir / "concat.json").read_bytes() == before
    assert animations.has_pending(data.data_dir, data.project_id)
    assert not (animations.folder(data.data_dir, data.project_id) / animations.APPLYING).exists()


def test_a_failure_puts_the_project_back_and_keeps_the_change(tmp_path):
    data = Data(tmp_path)
    data.animation()
    animations.queue(data.data_dir, data.project_id, {"add": entry()})
    before = (data.project_dir / "concat.json").read_bytes()
    with pytest.raises(animations.Failed) as e:
        animations.apply(data.data_dir, data.project_id, exe="x", open_session=FakeSession(fail="clip_add"))
    assert str(e.value) == animations.NOT_APPLIED
    assert (data.project_dir / "concat.json").read_bytes() == before
    assert animations.has_pending(data.data_dir, data.project_id)


def test_applies_take_the_projects_lock(tmp_path):
    """Review S2: one writer of the project file at a time."""
    data = Data(tmp_path)
    data.animation()
    animations.queue(data.data_dir, data.project_id, {"add": entry()})
    lock = registry.project_lock(data.project_id)
    done = []
    with lock:
        worker = threading.Thread(target=lambda: done.append(
            animations.apply(data.data_dir, data.project_id, exe="x", open_session=FakeSession())))
        worker.start()
        worker.join(0.5)
        assert not done                     # waits for the lock
    worker.join(10)
    assert done and done[0]["added"] == 1
    for name in ("languages.py", "relayout.py"):
        source = (Path(__file__).resolve().parents[1] / "kitty_editor" / name).read_text(encoding="utf-8")
        assert "with registry.project_lock(project_id):\n        return _apply(" in source, name


def test_an_old_project_brings_its_animations_in_as_layers(tmp_path):
    data = Data(tmp_path)
    data.animation()
    registry.update(data.data_dir, data.project_id, lambda m: (m.pop("animations"), m.update(
        notes=["framing_baked", "animations_left_out"])))
    assert animations.bring_in_old(data.data_dir, data.project_id, [entry()]) == 1
    manifest = registry.load(data.data_dir, data.project_id)
    assert manifest["animations"] == {"mode": "layers", "baked": []} and manifest["notes"] == ["framing_baked"]
    animations.apply(data.data_dir, data.project_id, exe="x", open_session=FakeSession())
    assert len(layers_on(data.doc(), "tl1")) == 1
    # Once only: the manifest now says "layers".
    assert animations.bring_in_old(data.data_dir, data.project_id, [entry()]) == 0


# ---- a missing animation file -------------------------------------------------------------------------


def test_a_missing_file_is_linked_again_or_taken_off_with_a_note(tmp_path):
    data = Data(tmp_path, tabs=[tab(extra_tracks=[{"id": "t50", "muted": False, "visible": True}],
                                    extra_clips=[layer("c50", "t50")])])
    doc = data.doc()
    linked = data.home / "media" / "anim-aaaaaaaaaaaa.mov"
    doc["media"].append({"id": "m9", "path": str(linked), "kind": "video"})
    data.write(doc)
    data.animation()
    assert animations.check_files(data.data_dir, data.project_id) == 0
    assert linked.is_file()                                         # linked again from the animations folder
    linked.unlink()
    (data.data_dir / "animations" / "anim-aaaaaaaaaaaa.mov").unlink()
    assert animations.check_files(data.data_dir, data.project_id) == 1
    doc = data.doc()
    assert layers_on(doc, "tl1") == [] and "t50" not in [t["id"] for t in on_tab(doc, "tl1")["tracks"]]
    assert all(m["id"] != "m9" for m in doc["media"])
    assert animations.NOTE_MISSING in registry.load(data.data_dir, data.project_id)["notes"]


# ---- the routes ---------------------------------------------------------------------------------------


@pytest.fixture
def routes(tmp_path, monkeypatch):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from server import animations_api
    from video import hyperframes as hf

    data = Data(tmp_path)
    clip_file = tmp_path / "clip_00010-00020.mp4"
    clip_file.write_bytes(b"x")
    rows = {7: {"id": 7, "video_id": "vid1", "start_s": 10.0, "end_s": 20.0, "path": str(clip_file),
                "render_opts": json.dumps({"overlays": [entry(file="anim-old000000000.mov")]})}}

    class DB:
        def get_clip(self, clip_id):
            return rows.get(clip_id)

        def close(self):
            pass

    events = []

    class Broadcaster:
        def publish(self, event):
            events.append(event)

    made = []

    def make(spec, **k):
        made.append(spec)
        return {"file": "anim-new000000000.mov", "start": spec.get("start", 0.0), "duration": 4.0,
                "kind": "block", "label": "lower-third", "seconds": {}}

    monkeypatch.setattr(hf, "make", make)
    monkeypatch.setattr(animations_api, "_probe", lambda path: ((1080, 1920), 30.0, 10.0))
    applied = []
    monkeypatch.setattr(animations, "apply", lambda d, pid, exe, bridge=None: applied.append(pid) or {"added": 1})
    from core import binaries

    monkeypatch.setattr(binaries, "editor_exe", lambda: "the-editor")
    app = FastAPI()
    animations_api.install(app, config={}, db=DB, data_dir=data.data_dir, broadcaster=Broadcaster())

    class Env:
        pass

    env = Env()
    env.client, env.data, env.rows, env.made, env.events, env.applied = (
        TestClient(app), data, rows, made, events, applied)
    return env


def test_an_add_without_a_project_is_todays_re_render(routes):
    answer = routes.client.post("/clips/7/animations", json={"block": "lt", "start": 1.0}).json()
    assert answer["editor"] is False and [o["file"] for o in answer["overlays"]] == [
        "anim-old000000000.mov", "anim-new000000000.mov"]
    assert not routes.applied


def test_an_add_to_the_open_project_is_a_layer_and_never_re_renders(routes):
    pid = routes.data.project_id
    answer = routes.client.post("/clips/7/animations", json={"block": "lt", "start": 1.0, "project_id": pid}).json()
    assert answer["editor"] is True and answer["project_id"] == pid and answer["applied"] == "applied"
    assert "overlays" not in answer and routes.applied == [pid]
    assert "project_id" not in routes.made[0]
    queued = animations._read_list(animations.folder(routes.data.data_dir, pid) / animations.PENDING)
    assert [c["add"]["file"] for c in queued] == ["anim-new000000000.mov"]
    assert routes.events[-1] == {"type": "editor_animations", "project_id": pid, "state": "applied"}


def test_an_add_while_the_editor_holds_the_project_says_so(routes, monkeypatch):
    def held(*a, **k):
        raise animations.Held(animations.HELD)

    monkeypatch.setattr(animations, "apply", held)
    pid = routes.data.project_id
    answer = routes.client.post("/clips/7/animations", json={"block": "lt", "project_id": pid}).json()
    assert answer["applied"] == "held"
    assert routes.events[-1] == {"type": "editor_animations", "project_id": pid, "state": "pending"}


def test_an_add_past_the_projects_end_is_refused_before_it_is_made(routes):
    pid = routes.data.project_id
    reply = routes.client.post("/clips/7/animations", json={"block": "lt", "start": 10.5, "project_id": pid})
    assert reply.status_code == 400 and not routes.made


def test_an_export_whose_project_is_gone_is_refused_before_it_is_made(routes):
    exported = registry.exports_folder(routes.data.data_dir) / f"{registry.new_id()}-1.mp4"
    exported.parent.mkdir(parents=True, exist_ok=True)
    exported.write_bytes(b"x")
    routes.rows[7]["path"] = str(exported)
    reply = routes.client.post("/clips/7/animations", json={"block": "lt"})
    assert reply.status_code == 409 and reply.json()["detail"]["reason"] == "project_deleted"
    assert not routes.made


def test_a_project_id_that_names_no_project_is_refused_not_re_rendered(routes):
    """check:anim r4 game_rec: a mistyped id skipped the editor and queued a
    re-render that would burn the animation into the clip's file."""
    pid = routes.data.project_id
    for wrong in (pid[:-1] + ("0" if pid[-1] != "0" else "1"), pid[:20] + pid[16:20] + pid[20:], "nope"):
        for reply in (routes.client.post("/clips/7/animations", json={"block": "lt", "project_id": wrong}),
                      routes.client.patch("/clips/7/animations", json={"which": "last", "project_id": wrong}),
                      routes.client.delete(f"/clips/7/animations?project_id={wrong}")):
            assert reply.status_code == 409, wrong
            assert reply.json()["detail"]["reason"] == "unknown_project"
            assert "No editor project has that id" in reply.json()["detail"]["message"]
    assert not routes.made and not routes.applied


def test_project_exists_tells_a_typo_from_a_real_project(routes):
    pid = routes.data.project_id
    assert animations.project_exists(routes.data.data_dir, pid)
    assert not animations.project_exists(routes.data.data_dir, pid[:-1] + ("0" if pid[-1] != "0" else "1"))
    assert not animations.project_exists(routes.data.data_dir, pid[:20] + pid[16:20] + pid[20:])
    assert not animations.project_exists(routes.data.data_dir, None)


def test_a_clip_open_in_the_editor_never_falls_back_to_a_re_render(routes):
    """The open project can't take the layer (here: it is clip 7's, asked for
    clip 8): a plain refusal before anything is made, for add, change and
    remove."""
    routes.rows[8] = {**routes.rows[7], "id": 8}
    pid = routes.data.project_id
    assert animations.project_for(routes.data.data_dir, routes.rows[8], pid) is None
    for reply in (routes.client.post("/clips/8/animations", json={"block": "lt", "project_id": pid,
                                                                  "in_editor": True}),
                  routes.client.patch("/clips/8/animations", json={"project_id": pid, "in_editor": True}),
                  routes.client.delete(f"/clips/8/animations?project_id={pid}&in_editor=true")):
        assert reply.status_code == 409 and reply.json()["detail"]["reason"] == "not_in_editor"
    assert not routes.made and not routes.applied
    # Without in_editor (an outside MCP client, nothing open) the old re-render stays.
    assert routes.client.post("/clips/8/animations", json={"block": "lt", "project_id": pid}).json()[
        "editor"] is False


def test_get_and_delete_with_the_project(routes):
    pid = routes.data.project_id
    doc = routes.data.doc()
    doc["timelines"][0]["tracks"].append({"id": "t50", "muted": False, "visible": True})
    doc["timelines"][0]["clips"].append(layer("c50", "t50"))
    routes.data.write(doc)
    got = routes.client.get(f"/clips/7/animations?project_id={pid}").json()
    assert got["editor"]["project_id"] == pid and [x["clip_id"] for x in got["editor"]["layers"]] == ["c50"]
    assert "editor" not in routes.client.get("/clips/7/animations").json()
    gone = routes.client.delete(f"/clips/7/animations?project_id={pid}").json()
    assert gone["editor"] is True and gone["count"] == 1 and routes.applied == [pid]
    answer = routes.client.delete("/clips/7/animations")
    assert answer.json()["editor"] is False


def test_the_replies_carry_the_clip_title_the_person_knows(routes):
    """bb:layer finding 1: the tools name the clip (number and title)."""
    pid = routes.data.project_id
    registry.update(routes.data.data_dir, pid, lambda m: m.update(name="Speech  test"))
    answer = routes.client.post("/clips/7/animations", json={"block": "lt", "project_id": pid}).json()
    assert answer["clip_title"] == "Speech test"
    answer = routes.client.delete(f"/clips/7/animations?project_id={pid}")
    assert answer.json()["clip_title"] == "Speech test"
    routes.rows[7]["hook"] = "The big moment"
    assert routes.client.post("/clips/7/animations", json={"block": "lt"}).json()["clip_title"] == "The big moment"
    assert routes.client.get("/clips/7/animations").json()["clip_title"] == "The big moment"


# ---- one layer at a time: remove, replace, retime (N2, N6; DESIGN 7b) -------------------------------


def _two_layers(tmp_path, tabs=False):
    data = two_tabs(tmp_path) if tabs else Data(tmp_path)
    data.animation()
    data.animation("anim-bbbbbbbbbbbb.mov")
    animations.queue(data.data_dir, data.project_id, {"add": entry(label="rain")})
    animations.queue(data.data_dir, data.project_id, {"add": entry(file="anim-bbbbbbbbbbbb.mov", start=5.0,
                                                                   label="gg-wp")})
    animations.apply(data.data_dir, data.project_id, exe="x", open_session=FakeSession())
    return data


def test_removing_one_of_two_layers_keeps_the_other_and_its_lane(tmp_path):
    data = _two_layers(tmp_path, tabs=True)
    lanes = len(on_tab(data.doc(), "tl1")["tracks"])
    animations.queue(data.data_dir, data.project_id, {"remove": {"files": ["anim-aaaaaaaaaaaa.mov"]}})
    out = animations.apply(data.data_dir, data.project_id, exe="x", open_session=FakeSession())
    assert out["removed"] == 1
    doc = data.doc()
    for tab_id in ("tl1", "tl9"):
        assert [c[animations.KEY] for c in layers_on(doc, tab_id)] == ["anim-bbbbbbbbbbbb.mov"]
    assert len(on_tab(doc, "tl1")["tracks"]) == lanes - 1
    assert all("anim-aaaaaaaaaaaa" not in str(m.get("path")) for m in doc["media"])


def test_a_replace_keeps_one_lane_its_start_and_looks_on_every_tab(tmp_path):
    data = _two_layers(tmp_path, tabs=True)
    doc = data.doc()
    for tab_id in ("tl1", "tl9"):
        old = next(c for c in layers_on(doc, tab_id) if c[animations.KEY] == "anim-aaaaaaaaaaaa.mov")
        old.update(scale=1.4, opacity=0.6, start=1.5)
    data.write(doc)
    lanes = {t: len(on_tab(doc, t)["tracks"]) for t in ("tl1", "tl9")}
    old_lane = next(c for c in layers_on(doc, "tl1") if c[animations.KEY] == "anim-aaaaaaaaaaaa.mov")["trackId"]
    data.animation("anim-cccccccccccc.mov")
    animations.queue(data.data_dir, data.project_id, {"replace": {"file": "anim-aaaaaaaaaaaa.mov",
                                                                  "add": entry(file="anim-cccccccccccc.mov")}})
    session = FakeSession()
    session.counter = 950     # the editor never mints an id it already used
    out = animations.apply(data.data_dir, data.project_id, exe="x", open_session=session)
    assert out["added"] == 1 and out["changed"] == 1
    doc = data.doc()
    for tab_id in ("tl1", "tl9"):
        files = [c[animations.KEY] for c in layers_on(doc, tab_id)]
        assert sorted(files) == ["anim-bbbbbbbbbbbb.mov", "anim-cccccccccccc.mov"]
        new = next(c for c in layers_on(doc, tab_id) if c[animations.KEY] == "anim-cccccccccccc.mov")
        assert new["scale"] == 1.4 and new["opacity"] == 0.6 and new["start"] == 1.5
        assert len(on_tab(doc, tab_id)["tracks"]) == lanes[tab_id]
    assert next(c for c in layers_on(doc, "tl1") if c[animations.KEY] == "anim-cccccccccccc.mov")["trackId"] == old_lane
    assert all("anim-aaaaaaaaaaaa" not in str(m.get("path")) for m in doc["media"])


def test_a_retime_is_capped_by_the_file_and_the_programs_end(tmp_path):
    data = _two_layers(tmp_path)
    # The fake media is 4.0 s long; the program ends at 10 s.
    animations.queue(data.data_dir, data.project_id, {"retime": {"file": "anim-aaaaaaaaaaaa.mov", "start": 0.5,
                                                                 "duration": 30}})
    session = FakeSession()
    animations.apply(data.data_dir, data.project_id, exe="x", open_session=session)
    assert session.calls[0] == "project_open"       # the same Held check as an add
    mine = next(c for c in layers_on(data.doc(), "tl1") if c[animations.KEY] == "anim-aaaaaaaaaaaa.mov")
    assert mine["start"] == 0.5 and mine["duration"] == 4.0
    animations.queue(data.data_dir, data.project_id, {"retime": {"file": "anim-bbbbbbbbbbbb.mov", "start": 8.0,
                                                                 "duration": 4}})
    animations.apply(data.data_dir, data.project_id, exe="x", open_session=FakeSession())
    late = next(c for c in layers_on(data.doc(), "tl1") if c[animations.KEY] == "anim-bbbbbbbbbbbb.mov")
    assert late["duration"] == 2.0


def test_a_retime_while_the_window_holds_the_project_stays_queued(tmp_path):
    data = _two_layers(tmp_path)
    before = (data.project_dir / "concat.json").read_bytes()
    animations.queue(data.data_dir, data.project_id, {"retime": {"file": "anim-aaaaaaaaaaaa.mov", "duration": 2}})
    with pytest.raises(animations.Held):
        animations.apply(data.data_dir, data.project_id, exe="x", open_session=FakeSession(held=True))
    assert (data.project_dir / "concat.json").read_bytes() == before
    assert animations.has_pending(data.data_dir, data.project_id)


def test_which_layer_last_a_name_or_two_names():
    found = [{"file": "a.mov", "name": "Animation: Rain on the lens", "start": 0, "duration": 4},
             {"file": "b.mov", "name": "Animation: lt neon border", "start": 0, "duration": 4},
             {"file": "c.mov", "name": "Animation: Falling rain", "start": 0, "duration": 4}]
    assert animations.pick(found, "last") == [found[-1]]
    assert animations.pick(found, "all") == found
    assert animations.pick(found, "neon") == [found[1]]
    assert animations.pick(found, "Rain on the LENS") == [found[0]]
    with pytest.raises(ValueError, match="Two animation layers match 'rain'"):
        animations.pick(found, "rain")
    with pytest.raises(ValueError, match="no animation layer"):
        animations.pick(found, "snow")
    with pytest.raises(ValueError):
        animations.pick([], "last")


def test_a_light_leak_layer_takes_the_clips_own_blend():
    clip = {"start": 0.0, "duration": 4.0}
    animations.shape(clip, {"file": "anim-aaaaaaaaaaaa.mov", "kind": "block", "label": "organic-light-leak-overlay",
                            "blend": "screen"}, 10.0)
    assert clip["blend"] == "screen" and animations.BLEND_KEY not in clip
    plain = {"start": 0.0, "duration": 4.0}
    animations.shape(plain, {"file": "anim-aaaaaaaaaaaa.mov", "kind": "template", "label": "Rain on the lens"}, 10.0)
    assert plain[animations.BLEND_KEY] == "display" and "blend" not in plain
    assert plain["name"] == "Animation: Rain on the lens"


def test_delete_which_and_patch_routes(routes, monkeypatch):
    pid = routes.data.project_id
    doc = routes.data.doc()
    doc["timelines"][0]["tracks"] += [{"id": "t50", "muted": False, "visible": True},
                                      {"id": "t51", "muted": False, "visible": True}]
    doc["timelines"][0]["clips"] += [layer("c50", "t50", name="Animation: Rain on the lens", start=0.0,
                                           duration=4.0),
                                     layer("c51", "t51", file="anim-bbbbbbbbbbbb.mov", name="Animation: lt neon")]
    routes.data.write(doc)
    gone = routes.client.delete(f"/clips/7/animations?project_id={pid}&which=neon").json()
    assert gone["count"] == 1 and gone["names"] == ["Animation: lt neon"]
    queued = animations._read_list(animations.folder(routes.data.data_dir, pid) / animations.PENDING)
    assert queued[-1]["remove"] == {"files": ["anim-bbbbbbbbbbbb.mov"]}
    # A record says the file is 10 s long: a whole-clip retime fits it.
    from video import hyperframes as hf

    folder = hf.animations_dir(routes.data.data_dir)
    hf.save_record(folder, {"file": "anim-aaaaaaaaaaaa.mov", "duration": 10.0, "effect": "lens-rain",
                            "variables": {"amount": "medium"}, "kind": "template"})
    changed = routes.client.patch("/clips/7/animations", json={"which": "rain", "until_end": True,
                                                               "project_id": pid}).json()
    assert changed["mode"] == "retime" and changed["duration"] == 10.0
    queued = animations._read_list(animations.folder(routes.data.data_dir, pid) / animations.PENDING)
    assert queued[-1]["retime"]["file"] == "anim-aaaaaaaaaaaa.mov" and not routes.made
    # New settings make it again from its record and replace it.
    heavy = routes.client.patch("/clips/7/animations", json={"which": "rain", "variables": {"amount": "heavy"},
                                                             "project_id": pid}).json()
    assert heavy["mode"] == "remake" and routes.made[-1]["effect"] == "lens-rain"
    assert routes.made[-1]["variables"] == {"amount": "heavy"}
    queued = animations._read_list(animations.folder(routes.data.data_dir, pid) / animations.PENDING)
    assert queued[-1]["replace"]["file"] == "anim-aaaaaaaaaaaa.mov"


def test_the_page_can_re_make_an_ai_chat_gg_lower_third(routes):
    """AI Chat's "a lower third that says GG" saves its empty second line as
    a no-break space; a page edit sends it back (or an empty field) and the
    re-make keeps it blank instead of asking to fill it in (fix:int-byhand)."""
    from video import hyperframes as hf

    pid = routes.data.project_id
    doc = routes.data.doc()
    doc["timelines"][0]["tracks"].append({"id": "t50", "muted": False, "visible": True})
    doc["timelines"][0]["clips"].append(layer("c50", "t50", name="Animation: lower third", start=0.0, duration=4.0))
    routes.data.write(doc)
    hf.save_record(hf.animations_dir(routes.data.data_dir),
                   {"file": "anim-aaaaaaaaaaaa.mov", "duration": 4.0, "effect": "lower-third-bild", "kind": "block",
                    "variables": {"TXT_MAIN_1_Line": "GG", "TXT_SUB": hf.BLANK_LINE}, "by": "chat"})
    declared = [{"id": "TXT_MAIN_1_Line", "type": "string", "label": "Main line"},
                {"id": "TXT_SUB", "type": "string", "label": "Second line"}]
    for sent in ({"TXT_MAIN_1_Line": "GG WP", "TXT_SUB": hf.BLANK_LINE}, {"TXT_MAIN_1_Line": "GG WP", "TXT_SUB": ""},
                 {"TXT_MAIN_1_Line": "GG WP"}):
        reply = routes.client.patch("/clips/7/animations", json={"which": "lower third", "variables": sent,
                                                                 "source": "page", "project_id": pid})
        assert reply.status_code == 200 and reply.json()["mode"] == "remake"
        spec = routes.made[-1]
        assert spec["source"] == "page"
        values = hf.check_pick(spec["effect"], spec["variables"], declared, page=True)
        assert values == {"TXT_MAIN_1_Line": "GG WP", "TXT_SUB": hf.BLANK_LINE}


def test_an_old_layer_without_a_record_cant_be_remade(routes):
    pid = routes.data.project_id
    doc = routes.data.doc()
    doc["timelines"][0]["tracks"].append({"id": "t50", "muted": False, "visible": True})
    doc["timelines"][0]["clips"].append(layer("c50", "t50"))
    routes.data.write(doc)
    reply = routes.client.patch("/clips/7/animations", json={"variables": {"x": 1}, "project_id": pid})
    assert reply.status_code == 400 and "made before this version" in reply.json()["detail"]


def test_a_request_with_a_local_model_suggests_and_makes_nothing(routes, monkeypatch):
    from video import hyperframes as hf

    monkeypatch.setattr(hf, "catalog_all", lambda root=None, data_dir=None: hf.templates())
    pid = routes.data.project_id
    reply = routes.client.post("/clips/7/animations", json={
        "request": "rain hitting the camera lens through the whole clip", "model": "ollama/gemma4:e4b",
        "project_id": pid}).json()
    assert reply["suggest"][0]["name"] == "lens-rain"
    assert not routes.made


def test_lengths_whole_clip_for_full_frame_own_length_for_cards():
    pytest.importorskip("fastapi")
    from server.animations_api import length_for

    whole = {"default_length": "whole", "duration": 6}
    card = {"default_length": 4.8, "duration": 4.8}
    assert length_for(whole, "effect", 21.52, 0.0, None, None) == (21.52, False)
    assert length_for(card, "effect", 21.52, 0.0, None, None) == (4.8, False)
    assert length_for(card, "effect", 21.52, 20.0, None, None)[0] == pytest.approx(1.52)
    assert length_for(card, "effect", 21.52, 0.0, None, True) == (21.52, False)
    assert length_for(None, "request", 21.52, 1.0, None, None) == (20.52, False)
    assert length_for(whole, "effect", 21.52, 0.0, 30, None) == (21.52, False)
    assert length_for(whole, "effect", 150.0, 0.0, None, None) == (120.0, True)
    assert length_for(None, "html", 21.52, 0.0, None, None) == (None, False)
    # check:anim-r2 M-D: a one-beat full-frame leak keeps its 4 s when the
    # model asks for the clip's end; an asked length still sets it.
    leak = {"default_length": 4, "duration": 4, "full_frame": True}
    assert length_for(leak, "effect", 21.52, 0.0, None, True) == (4.0, False)
    assert length_for(leak, "effect", 21.52, 0.0, 10, True) == (10, False)


def test_a_one_beat_leak_asked_for_the_whole_clip_repeats_its_beat():
    # check:anim-r3 S3-A: until_end on a leak gave 0-4 s and a reply that
    # said "the whole clip". Its 4 s beat is made once and looped to the end.
    pytest.importorskip("fastapi")
    from server.animations_api import loop_for

    leak = {"default_length": 4, "duration": 4, "full_frame": True}
    assert loop_for(leak, 21.52, 0.0, None, True) == (21.52, False)
    assert loop_for(leak, 21.52, 2.0, None, True) == (19.52, False)
    assert loop_for(leak, 150.0, 0.0, None, True) == (120.0, True)
    # Not asked, a length given, a clip no longer than the beat, or not a leak.
    assert loop_for(leak, 21.52, 0.0, None, None) == (None, False)
    assert loop_for(leak, 21.52, 0.0, 10, True) == (None, False)
    assert loop_for(leak, 4.0, 0.0, None, True) == (None, False)
    assert loop_for({"default_length": "whole", "full_frame": True}, 21.52, 0.0, None, True) == (None, False)
    assert loop_for({"default_length": 4.8, "duration": 4.8}, 21.52, 0.0, None, True) == (None, False)


def test_loop_beat_repeats_a_mov_to_the_length(tmp_path):
    import shutil as _sh
    import subprocess as _sp

    from video import hyperframes as hf

    ff = fp = ""
    try:
        from core.binaries import ffmpeg, ffprobe
        ff, fp = ffmpeg(), ffprobe()
    except Exception:
        pytest.skip("no FFmpeg")
    if not (ff and (_sh.which(ff) or Path(ff).exists())):
        pytest.skip("no FFmpeg")
    mov = tmp_path / "anim-beat.mov"
    made = _sp.run([ff, "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=white@0.5:s=64x64:r=10:d=1",
                    "-c:v", "prores_ks", "-profile:v", "4444", "-pix_fmt", "yuva444p10le", str(mov)],
                   capture_output=True)
    if made.returncode != 0:
        pytest.skip("this FFmpeg can't write ProRes 4444")
    assert hf.loop_beat(mov, 1.0, 3.5) == 3.5
    out = _sp.run([fp, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(mov)],
                  capture_output=True, text=True)
    assert float(out.stdout.strip()) == pytest.approx(3.5, abs=0.15)
    assert not list(tmp_path.glob("*-loop.mov"))
    # A file FFmpeg can't read is left as it was.
    bad = tmp_path / "bad.mov"
    bad.write_bytes(b"not a video")
    assert hf.loop_beat(bad, 1.0, 3.5) == 1.0 and bad.read_bytes() == b"not a video"
