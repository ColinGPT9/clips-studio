"""Editor suite step KG: the Layout picker's rebuild of a clip's editor
project (kitty_editor/relayout.py).

A3: a gaming layout to another, to Letterbox, Letterbox to Center, Center
to Auto (the tracker's base video, on the base's clock) and Auto back to a
gaming layout (on the source's clock): the cuts, speed and captions are the
same before and after, only the picture lanes change. A project held by the
editor is left as it was (409), and a failure puts the file back and keeps
the pending layout for the next try.

The headless editor is a small stand-in session working on the saved file."""

import json
from pathlib import Path

import pytest
from fakes.doc_editor import DocEditor, view_of, write_project

from kitty_editor import build, registry, relayout, sections

START = 100.0
CONFIG = {"clips": {"vertical": True, "whole": False}, "tracking": {"detector": "yolov8n-pose.pt"}}
GAMING = {"cam": [0.02, 0.05, 0.25, 0.3], "preset": "split", "by": "video", "layout": "split", "used_preset": "split",
          "used_cam": [0.02, 0.05, 0.25, 0.3], "panels": [], "heads_norm": {"cam": [0.14, 0.06, 0.2]}}


def FakeSession(exe, home, roots):
    """The headless editor relayout asks (tests/fakes/doc_editor.py)."""
    return DocEditor()(exe, home, roots)


def _video(cid, start, dur, source_start):
    return {"id": cid, "trackId": "T4", "mediaId": "m1", "kind": "video", "name": "source.mp4", "start": start,
            "duration": dur, "sourceStart": source_start, "speed": 1.25, "volume": 1.0, "scale": 1.0,
            "offsetX": 0.0, "offsetY": 0.0, "opacity": 1.0, "videoEffects": [], "filters": []}


def _text(cid, start, dur, words):
    return {"id": cid, "trackId": "t6", "mediaId": "", "kind": "text", "name": words, "start": start,
            "duration": dur, "text": {"content": words}}


@pytest.fixture()
def made(tmp_path, monkeypatch):
    data = tmp_path / "data"
    downloads = data / "downloads"
    downloads.mkdir(parents=True)
    source = downloads / "vid1.mp4"
    source.write_bytes(b"the stream")
    monkeypatch.setattr(build, "probe", lambda path: {"video": True, "read": True, "width": 1920, "height": 1080,
                                                      "fps_num": 60, "fps_den": 1, "seconds": 3600.0})
    manifest = registry.save(data, {"schema": registry.SCHEMA, "id": registry.new_id(), "name": "Clip",
                                    "kind": "clip", "state": "ready", "clip": {"id": 7, "video_id": "vid1"},
                                    "exports": [], "notes": [], "video_file": str(source), "clock": "source"})
    home = registry.folder(data, manifest["id"])
    project_dir = home / "p" / "Clip"
    project_dir.mkdir(parents=True)
    clips = [_video("c2", 0.0, 2.4, START + 0.0), _video("c3", 2.4, 4.0, START + 4.0),
             _text("c10", 0.0, 2.0, "hello"), _text("c11", 2.0, 2.0, "there")]
    tracks = [{"id": t, "muted": False, "visible": True} for t in ("T1", "T4", "t6")]
    timeline = {"id": "TL1", "name": "Timeline 1", "tracks": tracks, "clips": clips,
                "video": {"width": 1080, "height": 1920, "rateNum": 60, "rateDen": 1}}
    project = {"name": "Clip", "media": [{"id": "m1", "path": str(source).replace("\\", "/"), "kind": "video"}],
               "timelines": [timeline], "activeTimelineId": "TL1", "tracks": tracks, "clips": clips}
    counter = [20]

    def mint(prefix):
        counter[0] += 1
        return f"{prefix}{counter[0]}"

    sections.place(project, sections.gaming_specs(GAMING, 1920, 1080), ["m1"], mint)
    write_project(project_dir, project)
    manifest = registry.update(data, manifest["id"], lambda m: m.update(project_dir=str(project_dir)))
    row = {"id": 7, "video_id": "vid1", "start_s": START, "end_s": START + 8.0, "path": None,
           "render_opts": json.dumps({"gaming": GAMING})}

    def render_base(row_, config, data_dir, work_dir, progress=None):
        work_dir.mkdir(parents=True, exist_ok=True)
        out = work_dir / "base.mp4"
        out.write_bytes(b"framed")
        made_bases.append(json.loads(row_["render_opts"]))
        return out

    made_bases: list = []
    monkeypatch.setattr(build, "render_base", render_base)
    return data, manifest, row, project_dir, made_bases


def _read(project_dir) -> dict:
    return view_of(Path(project_dir))


def _cuts(project: dict) -> list:
    tl = project["timelines"][0]
    main = next(t["id"] for t in tl["tracks"] if t.get("kittyRole") in sections.MAIN_ROLES)
    return [(c["start"], c["duration"], c["speed"]) for c in sorted(tl["clips"], key=lambda c: c["start"])
            if c["trackId"] == main]


def _captions(project: dict) -> list:
    return [c for c in project["timelines"][0]["clips"] if c["kind"] == "text"]


def _change(data, manifest, row, body):
    pytest.importorskip("numpy")  # prepare() reaches core.pipeline, which needs numpy
    relayout.prepare(data, manifest["id"], body, row=row, config=CONFIG)
    assert relayout.has_pending(data, manifest["id"])
    out = relayout.apply(data, manifest["id"], exe="editor.exe", open_session=FakeSession)
    assert not relayout.has_pending(data, manifest["id"])
    return out


def test_each_layout_change_keeps_the_cuts_and_captions(made):
    data, manifest, row, project_dir, bases = made
    cuts, words = _cuts(_read(project_dir)), _captions(_read(project_dir))

    _change(data, manifest, row, {"gaming": {**GAMING, "preset": "circle_cam"}})
    project = _read(project_dir)
    roles = [t.get("kittyRole") for t in project["timelines"][0]["tracks"]]
    assert roles == [None, "game", "cam", None]
    cam = next(c for c in project["timelines"][0]["clips"] if c.get("kittyRole") == "cam")
    assert cam["masks"][0]["source"]["shape"] == "circle"
    assert registry.load(data, manifest["id"])["layout"]["gaming"]["preset"] == "circle_cam"

    _change(data, manifest, row, {"crop": "letterbox"})
    project = _read(project_dir)
    assert [t.get("kittyRole") for t in project["timelines"][0]["tracks"]] == [None, "picture", None]
    assert _cuts(project) == cuts and _captions(project) == words

    _change(data, manifest, row, {"crop": "center"})
    main = [c for c in _read(project_dir)["timelines"][0]["clips"] if c["kind"] == "video"]
    assert all(c["scale"] > 3 and "background" not in c for c in main)

    out = _change(data, manifest, row, {"crop": "track"})                      # Auto: a base, on its clock
    assert bases and bases[-1]["crop"] == "track" and bases[-1]["gaming"] is None
    project = _read(project_dir)
    main = sorted((c for c in project["timelines"][0]["clips"] if c["kind"] == "video"), key=lambda c: c["start"])
    assert [c["sourceStart"] for c in main] == [0.0, 4.0]
    assert all(c["scale"] == 1.0 and "crop" not in c and "background" not in c for c in main)
    kept = registry.load(data, manifest["id"])
    assert kept["clock"] == "base" and Path(kept["video_file"]).parent == registry.folder(data, manifest["id"]) / "media"
    assert out["old_video"] == manifest["video_file"] and "framing_baked" in kept["notes"]
    assert _cuts(project) == cuts and _captions(project) == words

    _change(data, manifest, row, {"gaming": GAMING})                            # back on the source's clock
    project = _read(project_dir)
    main = sorted((c for c in project["timelines"][0]["clips"]
                   if c.get("kittyRole") == "game"), key=lambda c: c["start"])
    assert [c["sourceStart"] for c in main] == [START, START + 4.0]
    source_id = next(m["id"] for m in project["media"] if m["path"].endswith("vid1.mp4"))
    assert {c["mediaId"] for c in main} == {source_id}
    assert _cuts(project) == cuts and _captions(project) == words
    assert registry.load(data, manifest["id"])["clock"] == "source"
    # The base the server deletes after this change is out of the bin too:
    # no "can't find these files" box on the next open.
    assert [m["path"] for m in project["media"]] == [m["path"] for m in project["media"] if m["id"] == source_id]


def test_a_video_kept_on_disk_or_still_used_stays_in_the_bin(made):
    data, manifest, row, project_dir, bases = made
    project = _read(project_dir)
    outside = {"id": "m9", "path": "D:/elsewhere/clip.mp4", "kind": "video"}
    relayout._forget_dropped({**project, "media": [*project["media"], outside]}, outside["path"], Path("x.mp4"),
                             registry.folder(data, manifest["id"]) / "media", {"m1"})
    media = registry.folder(data, manifest["id"]) / "media"
    media.mkdir(parents=True, exist_ok=True)
    used = {"id": "m8", "path": str(media / "base.mp4").replace("\\", "/"), "kind": "video"}
    doc = {**project, "media": [*project["media"], used]}
    doc["timelines"][0]["clips"][0]["mediaId"] = "m8"
    relayout._forget_dropped(doc, str(media / "base.mp4"), Path("x.mp4"), media, {"m1"})
    assert used in doc["media"]
    doc["timelines"][0]["clips"][0]["mediaId"] = "m1"
    relayout._forget_dropped(doc, str(media / "base.mp4"), Path("x.mp4"), media, {"m1"})
    assert used not in doc["media"] and doc["media"][0]["id"] == "m1"


def test_the_links_survive_each_layout_change(made):
    data, manifest, row, project_dir, bases = made
    record = {"follow": {"lines": [{"start": 0.0, "end": 2.0, "text": "hello"},
                                   {"start": 2.0, "end": 4.0, "text": "there"}]}}
    registry.update(data, manifest["id"], lambda m: m.update(captions=record))

    def links(project):
        tl = project["timelines"][0]
        columns: dict = {}
        for c in tl["clips"]:
            if c["kind"] == "video":
                columns.setdefault(c.get(sections.TIME_LINK), set()).add(c["trackId"])
        looks = [c.get(sections.LOOK_LINK) for c in tl["clips"] if c["kind"] == "text"]
        return columns, looks

    for body in ({"gaming": {**GAMING, "preset": "circle_cam"}}, {"crop": "letterbox"}, {"crop": "track"},
                 {"gaming": GAMING}):
        _change(data, manifest, row, body)
        project = _read(project_dir)
        columns, looks = links(project)
        lanes = [t for t in project["timelines"][0]["tracks"] if t.get("kittyRole")]
        assert sorted(columns) == ["c2", "c3"], body
        assert all(len(v) == len(lanes) for v in columns.values()), body
        assert looks == ["captions", "captions"], body


def test_a_held_project_is_left_as_it_was(made):
    data, manifest, row, project_dir, _ = made
    before = (project_dir / "project.concat").read_bytes()
    pytest.importorskip("numpy")  # prepare() reaches core.pipeline, which needs numpy
    relayout.prepare(data, manifest["id"], {"crop": "letterbox"}, row=row, config=CONFIG)
    (project_dir / "concat.lock").write_text("the window")
    with pytest.raises(relayout.Held):
        relayout.apply(data, manifest["id"], exe="editor.exe", open_session=FakeSession)
    assert (project_dir / "project.concat").read_bytes() == before and relayout.has_pending(data, manifest["id"])


def test_a_failure_puts_the_file_back_and_keeps_the_pending_layout(made, monkeypatch):
    data, manifest, row, project_dir, _ = made
    before = (project_dir / "project.concat").read_bytes()
    pytest.importorskip("numpy")  # prepare() reaches core.pipeline, which needs numpy
    relayout.prepare(data, manifest["id"], {"crop": "center"}, row=row, config=CONFIG)

    def broken(*a, **k):
        raise RuntimeError("disk full")

    monkeypatch.setattr(sections, "place", broken)
    with pytest.raises(relayout.Failed):
        relayout.apply(data, manifest["id"], exe="editor.exe", open_session=FakeSession)
    assert (project_dir / "project.concat").read_bytes() == before and relayout.has_pending(data, manifest["id"])
    assert "layout" not in registry.load(data, manifest["id"])


def test_a_choice_is_one_layout():
    assert relayout.choice_of({"crop": "letterbox"}) == {"kind": "framing", "crop": "letterbox"}
    assert relayout.choice_of({"gaming": {"preset": "mosaic", "by": "x", "cam": [0, 0, 1, 1]}}) == {
        "kind": "gaming", "gaming": {"preset": "mosaic", "cam": [0, 0, 1, 1]}}
    for bad in ({}, {"crop": "zoom"}, {"crop": "center", "gaming": {}}, {"gaming": {"preset": "nope"}}):
        with pytest.raises(ValueError):
            relayout.choice_of(bad)


# ---- step RF: Auto from the source, Two boxes ------------------------------------------------------

def _rf_framing():
    """A tracked clip's framing as fastbase.framing reads it: still, a pan,
    still, with cuts at source 104.0 and 107.0 (60 fps from START)."""
    def x_of(f):
        return 300.0 if f < 240 else (600 + 200 * (f - 240) / 179 if f < 420 else 1000.0)

    frames = sorted(set(range(0, 600, 8)) | {239, 240, 419, 420})
    return {"layout": "full", "crop_w": 606, "src": [1920, 1080], "fps": "60/1", "start": START, "seconds": 10.0,
            "frames": 600, "keys": [[f, x_of(f)] for f in frames], "vf_extra": ""}


def test_auto_opens_from_the_source_cut_at_its_shots_and_two_boxes_stack_two_crops(made, monkeypatch):
    from kitty_editor import fastbase, reframe

    data, manifest, row, project_dir, bases = made
    clip = project_dir.parent / "clip.mp4"
    clip.write_bytes(b"the clip as the AI made it")
    row = {**row, "path": str(clip), "render_opts": json.dumps({"crop": "track"})}
    read = []
    monkeypatch.setattr(fastbase, "framing", lambda *a, **k: read.append(1) or _rf_framing())
    monkeypatch.setattr(reframe, "_still", lambda *a: False)        # no frames to look at: the default
    words = _captions(_read(project_dir))
    length = sum(c[1] for c in _cuts(_read(project_dir)))

    _change(data, manifest, row, {"crop": "track"})
    assert bases == [] and read == [1]                              # no base render, the framing read once
    project = _read(project_dir)
    main = sorted((c for c in project["timelines"][0]["clips"] if c.get("kittyRole") == "picture"),
                  key=lambda c: c["start"])
    # c3 (source 104-109) is cut at 107.0; c2 (100-103) is in one shot.
    assert [c["sourceStart"] for c in main] == pytest.approx([START, START + 4.0, START + 7.0])
    assert [c["kittyReframe"]["shot"] for c in main] == ["picture-0", "picture-1", "picture-2"]
    assert sum(c["duration"] for c in main) == pytest.approx(length) and _captions(project) == words
    assert [t.get("kittyRole") for t in project["timelines"][0]["tracks"]] == [None, "picture", None]
    kept = registry.load(data, manifest["id"])
    assert kept["clock"] == "source" and "framing_baked" not in kept["notes"]
    assert kept["layout"] == {"kind": "framing", "crop": "track"}

    _change(data, manifest, row, {"crop": "two_boxes"})
    assert read == [1]                                              # the kept framing's shots
    project = _read(project_dir)
    tl = project["timelines"][0]
    assert [t.get("kittyRole") for t in tl["tracks"]] == [None, "picture", "picture2", None]
    top = sorted((c for c in tl["clips"] if c.get("kittyRole") == "picture"), key=lambda c: c["start"])
    bottom = sorted((c for c in tl["clips"] if c.get("kittyRole") == "picture2"), key=lambda c: c["start"])
    assert len(top) == len(bottom) == 3 and all(b["muted"] for b in bottom)
    assert all(a["kittyTimeLink"] == b["kittyTimeLink"] for a, b in zip(top, bottom))
    assert all(c["kittyReframe"]["by"] == "crop" and c["crop"] == c["kittyReframe"]["auto"]["crop"]
               for c in top + bottom)
    assert _captions(project) == words

    _change(data, manifest, row, {"crop": "letterbox"})
    project = _read(project_dir)
    assert not any("kittyReframe" in c or "keys" in c for c in project["timelines"][0]["clips"])
    assert _captions(project) == words

    _change(data, manifest, row, {"gaming": GAMING})                # sections slide in their boxes
    project = _read(project_dir)
    cams = [c for c in project["timelines"][0]["clips"] if c.get("kittyRole") == "cam"]
    assert cams and all(c["kittyReframe"]["shot"] == "cam-0" for c in cams)


def test_auto_whose_framing_cant_be_read_is_made_as_a_base_as_before(made, monkeypatch):
    from kitty_editor import fastbase

    data, manifest, row, project_dir, bases = made
    clip = project_dir.parent / "clip.mp4"
    clip.write_bytes(b"x")
    monkeypatch.setattr(fastbase, "framing", lambda *a, **k: None)
    _change(data, manifest, {**row, "path": str(clip), "render_opts": json.dumps({})}, {"crop": "track"})
    assert len(bases) == 1 and registry.load(data, manifest["id"])["clock"] == "base"
    assert not any("kittyReframe" in c for c in _read(project_dir)["timelines"][0]["clips"])


def test_a_piece_the_editor_cut_keeps_its_source_through_each_layout_change(made):
    """A piece with an offset (the editor's own cut or trim) plays from
    src_in + speed * offset: a layout change keeps the source it plays."""
    from kitty_editor import doc

    data, manifest, row, project_dir, _bases = made
    document = doc.load(project_dir)
    piece = next(it for iid, it in document["items"].items() if iid == "c3")
    linear = piece["content"]["media"]["time"]["linear"]
    piece["offset"] = doc.ticks(2.0)
    linear["src_in"] = doc.ticks(START + 4.0 - 2.5)                  # still source START + 4 at its start
    doc.path_of(project_dir).write_text(doc.dump(document), encoding="utf-8")
    cuts, words = _cuts(_read(project_dir)), _captions(_read(project_dir))

    def starts(project):
        tl = project["timelines"][0]
        main = next(t["id"] for t in tl["tracks"] if t.get("kittyRole") in sections.MAIN_ROLES)
        return sorted(c["sourceStart"] for c in tl["clips"] if c["trackId"] == main)

    assert starts(_read(project_dir)) == pytest.approx([START, START + 4.0])
    _change(data, manifest, row, {"crop": "letterbox"})
    project = _read(project_dir)
    assert starts(project) == pytest.approx([START, START + 4.0])
    assert _cuts(project) == cuts and _captions(project) == words
    _change(data, manifest, row, {"gaming": GAMING})
    project = _read(project_dir)
    assert starts(project) == pytest.approx([START, START + 4.0])
    assert _cuts(project) == cuts and _captions(project) == words


def _main_pieces(project: dict) -> list:
    tl = project["timelines"][0]
    main = next(t["id"] for t in tl["tracks"] if t.get("kittyRole") in sections.MAIN_ROLES)
    return sorted((c for c in tl["clips"] if c["trackId"] == main), key=lambda c: c["start"])


def test_a_layout_from_the_source_levels_the_sound_as_the_clips_render_did(made, monkeypatch):
    """eng:save-loudness, fix:voice-fix-1: a layout that puts the clip on the
    source (from a base video, which the render levelled) puts the render's
    levelling on the main lane as the editor's Even Loudness, one gain
    measured once for the clip's window and the same on every piece; back on
    a base video it comes off. A change that stays on the same video leaves
    the sound as the person left it (their volume, or the effect taken off)."""
    data, manifest, row, project_dir, bases = made
    windows = []
    monkeypatch.setattr(sections, "level_gain", lambda source, start, length: windows.append((start, length)) or 7.5)
    loud = sections.level_effect(7.5)
    _change(data, manifest, row, {"crop": "center"})                    # source to source: as it was
    assert all(c["filters"] == [] for c in _main_pieces(_read(project_dir)))
    _change(data, manifest, row, {"crop": "track"})                     # to a base video
    assert all(not c.get("filters") for c in _main_pieces(_read(project_dir)))
    _change(data, manifest, row, {"crop": "letterbox"})                 # back on the source
    pieces = _main_pieces(_read(project_dir))
    assert len(pieces) == 2 and all(c["filters"] == [loud] and c["volume"] == 1.0 for c in pieces)
    assert windows and all(w == windows[0] for w in windows)

    # The person turns the clip down and takes the levelling off one piece.
    def by_hand(document):
        for c in _main_pieces(document):
            c["volume"] = 0.5
        _main_pieces(document)[0]["filters"] = []
        return document
    write_project(project_dir, by_hand(_read(project_dir)))
    _change(data, manifest, row, {"crop": "center"})                    # source to source
    pieces = _main_pieces(_read(project_dir))
    assert [c["volume"] for c in pieces] == [0.5, 0.5]
    assert [c.get("filters") or [] for c in pieces] == [[], [loud]]
    _change(data, manifest, row, {"crop": "track"})                     # a levelled base: ours comes off
    pieces = _main_pieces(_read(project_dir))
    assert [c["volume"] for c in pieces] == [0.5, 0.5] and not any(c.get("filters") for c in pieces)


def test_a_clip_made_without_levelling_stays_as_the_source_is(made, monkeypatch):
    data, manifest, row, project_dir, bases = made
    monkeypatch.setattr(sections, "level_gain", lambda *a: pytest.fail("not measured with the levelling off"))
    row = {**row, "render_opts": json.dumps({"gaming": GAMING, "normalize_audio": False})}
    _change(data, manifest, row, {"crop": "track"})
    _change(data, manifest, row, {"crop": "letterbox"})
    assert all(not c.get("filters") for c in _main_pieces(_read(project_dir)))


def test_captions_nobody_moved_follow_the_layouts_own_place(made):
    """Dual blur's captions sit in its blurred band; a caption a person moved
    stays, and any other layout puts the rest back at the usual place."""
    from kitty_editor import doc, reframe

    data, manifest, row, project_dir, _bases = made
    opts = json.loads(row["render_opts"])
    usual = reframe.caption_rows(opts, CONFIG)["usual"]
    document = doc.load(project_dir)
    project = doc.view(document)
    words = _captions(project)
    words[0]["offsetY"], words[1]["offsetY"] = usual, 0.1
    write_project(project_dir, project)

    def rows():
        return [round(c["offsetY"], 4) for c in _captions(_read(project_dir))]
    dual = {**GAMING, "preset": "dual_blur"}
    _change(data, manifest, row, {"gaming": dual})
    band = reframe.caption_rows(opts, CONFIG, gaming=dual, size=(1920, 1080))["row"]
    assert band < 0 and rows() == [round(band, 4), 0.1]
    _change(data, manifest, row, {"gaming": {**dual, "divider": 0.5}})
    assert band < rows()[0] < usual
    _change(data, manifest, row, {"crop": "center"})
    assert rows() == [round(usual, 4), 0.1]


def test_a_piece_at_the_end_of_the_video_ends_with_the_new_base(made, monkeypatch):
    """A clip that ends where its video ends: its base is a little shorter
    than the source said, and the editor refuses a piece that shows more."""
    data, manifest, row, project_dir, _bases = made
    source = build.probe("")
    monkeypatch.setattr(build, "probe", lambda path: {**source, "seconds": 8.9} if Path(path).name != "vid1.mp4" else source)
    _change(data, manifest, row, {"crop": "track"})
    main = [c for c in _read(project_dir)["timelines"][0]["clips"] if c["kind"] == "video"]
    ends = [c["sourceStart"] + c["duration"] * c["speed"] for c in main]
    assert max(ends) == pytest.approx(8.9, abs=1e-5)
    assert [c["duration"] for c in sorted(main, key=lambda c: c["start"])] == [2.4, pytest.approx(3.92, abs=1e-5)]
