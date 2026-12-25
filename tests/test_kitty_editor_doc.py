"""The Concat update of Clips Kitty Editor: the editor's project file
(kitty_editor/doc.py) and the saved project read and changed through the
editor (kitty_editor/saved.py).

The fixtures in tests/fixtures/editor_projects are REAL projects: each
concat.earlier.json was made by Clips Kitty 3.0 (the 3.0 editor and the app
at 3.0), and each project.concat is what Concat's own importer (Concat
0.2.13, before the fork's import hook) made of it. G1 a gaming Split with a
blur fill, R2 a reframed clip with keys and linked captions, P4 a language
tab, P5 an animation layer, X1 a circle mask, keys with easing, a colour
background and fades."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
from fakes.doc_editor import DocEditor, apply_patch, import_earlier, view_of, write_project

from kitty_editor import doc, live, ops, registry, saved

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "editor_projects"
TAGS = ("G1", "R2", "P4", "P5", "X1")
NUMBERS = ("start", "duration", "sourceStart", "speed", "offsetX", "offsetY", "scale", "rotation", "stretchX",
           "stretchY", "opacity", "volume", "fadeIn", "fadeOut")
DEFAULTS = {"speed": 1.0, "scale": 1.0, "stretchX": 1.0, "stretchY": 1.0, "opacity": 1.0, "volume": 1.0}


def earlier(tag) -> dict:
    return json.loads((FIXTURES / tag / "concat.earlier.json").read_text(encoding="utf-8"))


def converted(tag) -> dict:
    return doc.parse((FIXTURES / tag / "project.concat").read_text(encoding="utf-8"))


def _number(clip, key):
    value = clip.get(key)
    return float(DEFAULTS.get(key, 0.0) if value is None else value)


# ---- reading: the view is what 3.0 had ----------------------------------------------------------

@pytest.mark.parametrize("tag", TAGS)
def test_the_view_of_a_converted_project_is_the_3_0_project(tag):
    old, view = earlier(tag), doc.view(converted(tag))
    assert len(view["timelines"]) == len(old["timelines"])
    for ot, nt in zip(old["timelines"], view["timelines"]):
        assert nt["name"] == ot["name"]
        lanes = {o["id"]: n["id"] for o, n in zip(ot["tracks"], nt["tracks"])}
        for o, n in zip(ot["tracks"], nt["tracks"]):
            assert {k: v for k, v in o.items() if k.startswith("kitty")} == \
                {k: v for k, v in n.items() if k.startswith("kitty")}
        order = list(lanes)
        mine = sorted(ot["clips"], key=lambda c: (order.index(c["trackId"]), c["start"]))
        assert len(mine) == len(nt["clips"])
        for o, n in zip(mine, nt["clips"]):
            assert n["trackId"] == lanes[o["trackId"]] and n["kind"] == o["kind"]
            for key in NUMBERS:
                assert abs(_number(o, key) - _number(n, key)) < 2e-6, (tag, o["id"], key)
            assert {k: v for k, v in o.items() if k.startswith("kitty")} == \
                {k: v for k, v in n.items() if k.startswith("kitty")}, (tag, o["id"])
            keys = sorted((k["property"], round(k["at"], 4), k["value"]) for k in o.get("keys") or ())
            assert keys == sorted((k["property"], round(k["at"], 4), k["value"]) for k in n.get("keys") or ())
            if o["kind"] == "text":
                assert n["text"]["content"] == o["text"]["content"]
                for key in ("fontFamily", "fontSize", "fontWeight", "strokeWidth", "maxWidth"):
                    assert n["text"][key] == o["text"][key], (tag, o["id"], key)
                assert n["text"]["color"].lower() == o["text"]["color"].lower()
            if o.get("crop"):
                assert n["crop"] == pytest.approx(o["crop"])
            if o.get("background"):
                assert n["background"] == o["background"]
            assert [(e["id"], e["params"]) for e in n["videoEffects"]] == \
                [(e["id"], e["params"]) for e in o.get("videoEffects") or ()]
            for a, b in zip(o.get("masks") or (), n.get("masks") or ()):
                assert (b["source"]["shape"], b["x"], b["y"]) == (a["source"]["shape"], a["x"], a["y"])


@pytest.mark.parametrize("tag", TAGS)
def test_each_3_0_clip_becomes_the_record_concat_makes_of_it(tag):
    """doc.record_item (what the app puts) against Concat's own importer."""
    old, d = earlier(tag), converted(tag)
    media = {m["id"]: mid for m, mid in zip(old["media"], d["media"])}
    for ot, sid in zip(old["timelines"], doc.tabs(d)):
        lanes = {o["id"]: lid for o, (lid, _l) in zip(ot["tracks"], doc.lanes_of(d, sid))}
        for o in ot["clips"]:
            clip = {**o, "trackId": lanes[o["trackId"]]}
            if clip.get("mediaId"):
                clip["mediaId"] = media[clip["mediaId"]]
            mine = doc.record_item(clip, None, None, {}, lambda prefix: prefix)
            theirs = min((it for _i, it in doc.items_on(d, clip["trackId"])),
                         key=lambda it: abs(it["start"] - doc.ticks(o["start"])))

            def plain(record):
                record = json.loads(json.dumps(record))
                record.update(record.pop("imported", None) or {})
                record.pop("name", None)
                for part in ("masks", "effects"):
                    for entry in record.get(part) or ():
                        entry.pop("id", None)
                return record

            assert plain(mine) == plain(theirs), (tag, o["id"])


def test_kitty_keys_are_read_at_the_top_or_under_imported():
    assert doc.kitty({"kittyRole": "cam"}, "kittyRole") == "cam"
    assert doc.kitty({"imported": {"kittyRole": "game"}}, "kittyRole") == "game"
    assert doc.kitty({"kittyRole": "cam", "imported": {"kittyRole": "game"}}, "kittyRole") == "cam"
    assert doc.kitty({}, "kittyRole", "x") == "x"


def test_order_keys_are_the_editors():
    assert doc.order_between(None, None) == "i"
    assert doc.order_between("1", "2") == "1i"
    keys = [doc.order_between(None, None)]
    for _ in range(40):
        keys.append(doc.order_between(keys[-1], None))
    keys.insert(1, doc.order_between(keys[0], keys[1]))
    assert keys == sorted(keys) and len(set(keys)) == len(keys) and not any(k.endswith("0") for k in keys)
    with pytest.raises(ValueError):
        doc.order_between("m", "d")


def test_ticks_round_trip():
    for s in (0.0, 1 / 60, 2.5, 114.529987, 602.076):
        assert abs(doc.seconds(doc.ticks(s)) - s) < 1e-6
    assert doc.ratio(1.25) == {"num": 5, "den": 4}


# ---- writing: one kittyPatch, nothing lost ------------------------------------------------------

def _apply(d, before, after):
    command = doc.patch(d, before, after)
    ops.check(command, kind="layout")
    n = iter(range(5000, 9000))
    return apply_patch(d, command, lambda prefix: f"{prefix}{next(n)}"), command


@pytest.mark.parametrize("tag", TAGS)
def test_no_change_is_an_empty_patch(tag):
    d = converted(tag)
    view = doc.view(d)
    assert doc.empty(doc.patch(d, view, copy.deepcopy(view)))


def test_a_changed_clip_keeps_what_clips_kitty_does_not_know():
    d = converted("R2")
    item_id, item = next((i, it) for i, it in d["items"].items() if "title" in it["content"])
    item["content"]["title"]["word_looks"] = {"spoken": {"color": "#ff0000"}}       # a 0.2.14 caption look
    item["heard"] = {"clip": "c3", "from": 0, "to": 100}
    item["later_field"] = {"kept": True}
    before = doc.view(d)
    after = copy.deepcopy(before)
    clip = next(c for c in after["timelines"][0]["clips"] if c["id"] == item_id)
    clip["offsetY"] = 0.1
    clip["kittyLookLink"] = "captions"
    new, command = _apply(d, before, after)
    assert list(command["items"]["put"]) == [item_id]
    put = new["items"][item_id]
    assert put["picture"]["offset_y"] == 0.1 and put["kittyLookLink"] == "captions"
    assert put["content"]["title"]["word_looks"] == {"spoken": {"color": "#ff0000"}}
    assert put["heard"] == {"clip": "c3", "from": 0, "to": 100} and put["later_field"] == {"kept": True}
    assert "kittyLookLink" not in (put.get("imported") or {})        # lifted, never twice


def test_a_main_lane_piece_keeps_its_id_and_its_heard_captions():
    """Design review C1: a layout change puts the main lane's pieces on their
    own ids, so the captions heard in them stay."""
    d = converted("G1")
    main = next(i for i, it in d["items"].items() if doc.kitty(it, "kittyRole") == "game")
    lane = next(lid for lid, lane in d["lanes"].items() if doc.kitty(lane, "kittyRole") == "cam")
    d["items"]["c90"] = {"lane": lane, "start": 0, "len": doc.TPS, "content": {"title": {"content": "hi"}},
                         "heard": {"clip": main, "from": 0, "to": doc.TPS}}
    before = doc.view(d)
    after = copy.deepcopy(before)
    piece = next(c for c in after["timelines"][0]["clips"] if c["id"] == main)
    piece["mediaId"], piece["sourceStart"] = piece["mediaId"], piece["sourceStart"] + 1.0
    new, command = _apply(d, before, after)
    assert main in command["items"]["put"] and not command["items"].get("remove")
    assert new["items"]["c90"]["heard"]["clip"] == main


def test_a_caption_heard_in_a_removed_piece_is_kept_unheard():
    d = converted("G1")
    main = next(i for i, it in d["items"].items() if doc.kitty(it, "kittyRole") == "game")
    lane = next(lid for lid, lane in d["lanes"].items() if doc.kitty(lane, "kittyRole") == "cam")
    d["items"]["c90"] = {"lane": lane, "start": 0, "len": doc.TPS, "content": {"title": {"content": "hi"}},
                         "heard": {"clip": main, "from": 0, "to": doc.TPS}}
    before = doc.view(d)
    after = copy.deepcopy(before)
    after["timelines"][0]["clips"] = [c for c in after["timelines"][0]["clips"] if c["id"] != main]
    new, command = _apply(d, before, after)
    assert command["items"]["remove"] == [main]
    assert "c90" in new["items"] and "heard" not in new["items"]["c90"]      # the editor would have deleted it


def test_new_lanes_go_between_their_neighbours_and_kept_lanes_keep_their_keys():
    d = converted("G1")
    before = doc.view(d)
    after = copy.deepcopy(before)
    tracks = after["timelines"][0]["tracks"]
    tracks.insert(2, {"id": "new:t1", "kittyRole": "ui"})
    new, command = _apply(d, before, after)
    assert list(command["lanes"]["put"]) == ["new:t1"]
    order = [t["id"] for t in doc.view(new)["timelines"][0]["tracks"]]
    assert order[:2] == [t["id"] for t in before["timelines"][0]["tracks"][:2]] and order[2].startswith("t5")
    with pytest.raises(doc.NotExpressible):
        reordered = copy.deepcopy(before)
        reordered["timelines"][0]["tracks"].reverse()
        doc.patch(d, before, reordered)


def test_a_new_tab_copies_its_source_records():
    """A language tab (languages._tab_for): copies remember their records, so
    word looks and effects' keys come along; heard and links do not."""
    d = converted("P4")
    source_id = doc.tabs(d)[0]
    first = next(i for i, it in d["items"].items() if "title" in it["content"]
                 and d["lanes"][it["lane"]]["sequence"] == source_id)
    d["items"][first]["content"]["title"]["word_looks"] = {"said": {"opacity": 0.5}}
    before = doc.view(d)
    after = copy.deepcopy(before)
    tab = copy.deepcopy(after["timelines"][0])
    tab[doc.SOURCE] = tab["id"]
    tab["id"], tab["name"] = "new:tl1", "French (Français)"
    lanes = {}
    for n, track in enumerate(tab["tracks"]):
        lanes[track["id"]] = track["id"] = f"new:t{n}"
    for n, clip in enumerate(tab["clips"]):
        clip[doc.SOURCE] = clip["id"]
        clip["id"], clip["trackId"] = f"new:c{n}", lanes[clip["trackId"]]
        if clip["kind"] == "text":
            clip["text"]["content"] = "FR " + clip["text"]["content"]
    after["timelines"].append(tab)
    after["activeTimelineId"] = "new:tl1"
    new, command = _apply(d, before, after)
    assert command["sequences"]["tabs"][-1] == "new:tl1" and command["sequences"]["showing"] == "new:tl1"
    view = doc.view(new)
    assert [t["name"] for t in view["timelines"]][-1] == "French (Français)"
    fr = view["timelines"][-1]
    assert all(c["text"]["content"].startswith("FR ") for c in fr["clips"] if c["kind"] == "text")
    looks = [it["content"]["title"].get("word_looks") for it in new["items"].values()
             if "title" in it["content"] and new["lanes"][it["lane"]]["sequence"] == doc.showing(new)]
    assert {"said": {"opacity": 0.5}} in looks
    assert new["sequences"][doc.showing(new)]["frame"] == d["sequences"][source_id]["frame"]


def test_a_copied_tab_has_ids_of_its_own_for_what_it_holds():
    """The editor holds the id of an effect, a mask or a marker once: a copy
    with its source's was refused, so no clip with the sound levelling on
    its pieces got a language tab."""
    from kitty_editor import languages

    d = _heard_project()
    d["sequences"][doc.tabs(d)[0]]["markers"] = [{"id": "mr7.2", "at": 0}]
    d["items"]["c2"].update(
        filters=[{"id": "fx7.1", "package": "concat.clip-loudness", "params": {"gain": 4.5}}],
        effects=[{"id": "fx7.4", "package": "blur", "mask": "mk7.3"}],
        masks=[{"id": "mk7.3", "source": {"shape": {"shape": "circle"}}}], markers=[{"id": "mr7.9", "at": 5}],
        cut_in={"effect": {"id": "fx3", "package": "concat.fade"}, "len": 10})
    before = doc.view(d)
    after = copy.deepcopy(before)
    n = iter(range(1, 99))
    after["timelines"].append(languages._tab_for(after["timelines"][0], "es", {}, lambda p: f"new:{p}{next(n)}",
                                                 set(), False))
    new, _command = _apply(d, before, after)            # refused when an id is there twice
    copied = next(it for it in new["items"].values() if it.get("cut_in") and it is not new["items"]["c2"])
    assert new["items"]["c2"] == d["items"]["c2"]
    assert copied["effects"][0]["mask"] == copied["masks"][0]["id"] != "mk7.3"
    assert copied["filters"][0]["params"] == {"gain": 4.5} and copied["cut_in"]["len"] == 10
    assert new["sequences"][doc.tabs(new)[-1]]["markers"][0]["at"] == 0


def test_a_copied_transition_piece_has_an_id_of_its_own():
    """A transition added from the editor's Transitions page is a piece whose
    content is the effect, with an id: every language tab was refused while
    one was in the clip."""
    from kitty_editor import languages

    d = _heard_project()
    effect = {"id": "fx7.6", "package": "concat.dissolve", "params": {}}
    d["items"]["c9"] = {"lane": d["items"]["c3"]["lane"], "start": doc.ticks(4.5), "len": doc.ticks(0.5),
                        "name": "Dissolve", "content": {"transition": effect}}
    n = iter(range(1, 99))
    for code in ("fr", "es"):
        before = doc.view(d)
        after = copy.deepcopy(before)
        after["timelines"].append(languages._tab_for(after["timelines"][0], code, {}, lambda p: f"new:{p}{next(n)}",
                                                     set(), False))
        d, _command = _apply(d, before, after)          # refused when an id is there twice
    made = [it["content"]["transition"] for it in d["items"].values() if "transition" in it["content"]]
    assert d["items"]["c9"]["content"]["transition"] == effect
    assert len(made) == len({m["id"] for m in made}) == 3
    assert {m["package"] for m in made} == {"concat.dissolve"}


def test_the_phone_hint_is_the_documents_own():
    d = converted("G1")
    before = doc.view(d)
    after = copy.deepcopy(before)
    assert before["kittyPhonePreview"] == "reels"          # kept by Concat's import under `imported`
    after["kittyPhonePreview"] = "tiktok"
    new, command = _apply(d, before, after)
    assert command["document"] == {"kittyPhonePreview": "tiktok"} and new["kittyPhonePreview"] == "tiktok"
    again = doc.view(new)
    gone = copy.deepcopy(again)
    gone.pop("kittyPhonePreview")
    assert doc.patch(new, again, gone)["document"] == {"kittyPhonePreview": None}


def test_the_patch_check_allows_only_clips_kittys_keys():
    ops.check({"op": "kittyPatch"}, kind="languages")
    for bad in ({"op": "kittyPatch", "v": 1},
                {"op": "kittyPatch", "timelines": []},
                {"op": "kittyPatch", "lanes": {"put": {"new:t1": {"kittyTimeLink": "x"}}}},
                {"op": "kittyPatch", "items": {"put": {"c1": {"kittyOther": 1}}}},
                {"op": "kittyPatch", "media": {"put": {"m1": {"path": "x"}}}},
                {"op": "kittyPatch", "document": {"name": "x"}}):
        with pytest.raises(ops.NotAllowed):
            ops.check(bad, kind="layout")
    with pytest.raises(ops.NotAllowed):
        ops.check({"op": "kittyPatch"}, kind="panel")


# ---- the earlier project's ids ------------------------------------------------------------------

def test_earlier_ids_come_from_the_stamp_or_the_tabs_order_and_names():
    d = converted("P4")
    old = earlier("P4")
    by_name = doc.earlier_ids(d, old)               # 0.2.13 made it: no stamp, tabs' order and names
    assert by_name == {t["id"]: s for t, s in zip(old["timelines"], doc.tabs(d))}
    stamped = import_earlier(old)                    # the fork's hook: every sequence stamped
    assert doc.earlier_ids(stamped) == {t["id"]: s for t, s in zip(old["timelines"], doc.tabs(stamped))}
    renamed = copy.deepcopy(old)
    renamed["timelines"][1]["name"] = "Another"
    assert len(doc.earlier_ids(d, renamed)) == 1


def test_remap_moves_the_manifests_tab_ids_and_drops_the_live_history():
    m = {"source_timeline": "TL1", "languages": {"tl15": "es"}, "live": {"rev": 4, "applied": [{"job": "x"}]}}
    out = saved.remap(m, {"TL1": "tl2", "tl15": "tl9"})
    assert out["source_timeline"] == "tl2" and out["languages"] == {"tl9": "es"}
    assert out["live"] == {"rev": 4, "applied": []} and out["doc"] == 1


def _project(tmp_path, tag) -> tuple[Path, dict]:
    data = tmp_path / "data"
    pid = registry.new_id()
    home = registry.folder(data, pid)
    project_dir = home / "p" / "Clip"
    project_dir.mkdir(parents=True)
    old = earlier(tag)
    (project_dir / "concat.json").write_text(json.dumps(old), encoding="utf-8")
    manifest = registry.save(data, {"schema": registry.SCHEMA, "id": pid, "name": "Clip", "kind": "clip",
                                    "state": "ready", "project_dir": str(project_dir),
                                    "source_timeline": old["timelines"][0]["id"],
                                    "languages": {t["id"]: "es" for t in old["timelines"][1:]},
                                    "live": {"rev": 2, "applied": [{"job": "old"}]}})
    return data, manifest


def test_ensure_converts_a_3_0_project_once_and_moves_its_ids(tmp_path):
    data, manifest = _project(tmp_path, "P4")
    editor = DocEditor()
    out = saved.ensure(data, manifest["id"], exe="x", open_session=editor)
    project_dir = Path(manifest["project_dir"])
    assert (project_dir / "project.concat").is_file() and (project_dir / "concat.earlier.json").is_file()
    d = doc.load(project_dir)
    assert out["doc"] == 1 and out["source_timeline"] == doc.tabs(d)[0]
    assert out["languages"] == {doc.tabs(d)[1]: "es"} and out["live"]["applied"] == []
    assert editor.calls == ["project_open", "project_close"]
    again = DocEditor()
    assert saved.ensure(data, manifest["id"], exe="x", open_session=again) == out and again.calls == []


def test_ensure_moves_the_ids_when_the_window_converted_it_first(tmp_path):
    """Design review C4: converted by the editor's window (or a crash after
    its save): no conversion here, but the ids are moved all the same."""
    data, manifest = _project(tmp_path, "P4")
    project_dir = Path(manifest["project_dir"])
    DocEditor().load(project_dir)                      # the window's open converted it
    assert not doc.needs_conversion(project_dir)
    editor = DocEditor()
    out = saved.ensure(data, manifest["id"], exe="x", open_session=editor)
    assert editor.calls == [] and out["doc"] == 1
    assert out["source_timeline"] == doc.tabs(doc.load(project_dir))[0]


def test_ensure_is_held_while_the_editor_has_it_open(tmp_path):
    data, manifest = _project(tmp_path, "G1")
    (Path(manifest["project_dir"]) / "concat.lock").write_text("window")
    with pytest.raises(saved.Held):
        saved.ensure(data, manifest["id"], exe="x", open_session=DocEditor())
    assert "doc" not in registry.load(data, manifest["id"])


@pytest.mark.parametrize("tag", TAGS)
def test_a_change_through_a_headless_editor_is_one_patch(tmp_path, tag):
    data, manifest = _project(tmp_path, tag)
    editor = DocEditor()

    def nudge(view):
        for tl in view["timelines"]:
            for clip in tl["clips"]:
                if clip["kind"] == "text":
                    clip["offsetY"] = 0.25
        return view

    sent = saved.change(data, manifest["id"], nudge, exe="x", kind="layout", open_session=editor)
    view = view_of(registry.load(data, manifest["id"])["project_dir"])
    texts = [c for tl in view["timelines"] for c in tl["clips"] if c["kind"] == "text"]
    assert all(c["offsetY"] == 0.25 for c in texts)
    assert [c["op"] for c in editor.commands] == (["kittyPatch"] if texts else [])
    assert (sent is None) == (not texts)
    # Everything else as Concat's import made it.
    before = view_of(Path(manifest["project_dir"]))
    assert saved.change(data, manifest["id"], lambda v: v, exe="x", kind="layout", open_session=DocEditor()) is None
    assert view_of(Path(manifest["project_dir"])) == before


def test_a_change_the_check_refuses_changes_nothing(tmp_path):
    data, manifest = _project(tmp_path, "G1")
    saved.ensure(data, manifest["id"], exe="x", open_session=DocEditor())
    before = (Path(manifest["project_dir"]) / "project.concat").read_bytes()

    def outside(view):
        view["media"].append({"id": "new:m1", "path": "Z:/elsewhere.mp4", "$probe": "Z:/elsewhere.mp4"})
        return view

    with pytest.raises(live.Refused):
        saved.change(data, manifest["id"], outside, exe="x", kind="layout", open_session=DocEditor())
    assert (Path(manifest["project_dir"]) / "project.concat").read_bytes() == before
    assert not (Path(manifest["project_dir"]) / "concat.lock").exists()


def test_write_project_keeps_the_tests_own_ids(tmp_path):
    write_project(tmp_path, earlier("G1"))
    view = view_of(tmp_path)
    assert [t["id"] for t in view["timelines"][0]["tracks"]] == [t["id"] for t in earlier("G1")["timelines"][0]["tracks"]]


def _heard_project():
    """A main lane piece (2-10 s of the program, source 100-108) and two
    captions heard in it."""
    old = {"media": [{"id": "m1", "path": "C:/media/v.mp4", "kind": "video", "duration": 600.0,
                      "width": 1920, "height": 1080}],
           "activeTimelineId": "TL1",
           "timelines": [{"id": "TL1", "name": "Timeline 1", "tracks": [{"id": "T4", "kittyRole": "game"},
                                                                         {"id": "t6"}],
                          "clips": [{"id": "c2", "kind": "video", "mediaId": "m1", "trackId": "T4", "start": 2.0,
                                     "duration": 8.0, "sourceStart": 100.0, "speed": 1.0, "kittyRole": "game"},
                                    {"id": "c3", "kind": "text", "trackId": "t6", "start": 3.0, "duration": 1.0,
                                     "text": {"content": "early"}},
                                    {"id": "c4", "kind": "text", "trackId": "t6", "start": 7.0, "duration": 1.0,
                                     "text": {"content": "late"}}]}]}
    d = import_earlier(old, keep_ids=True)
    view = doc.view(d)
    pieces = [c for c in view["timelines"][0]["clips"] if c["kind"] == "video"]
    for cid in ("c3", "c4"):
        d["items"][cid]["heard"] = doc.hear(next(c for c in view["timelines"][0]["clips"] if c["id"] == cid), pieces)
    return d


def test_a_caption_is_heard_in_the_piece_that_plays_all_of_it():
    d = _heard_project()
    assert d["items"]["c3"]["heard"] == {"clip": "c2", "from": doc.ticks(101.0), "to": doc.ticks(102.0)}
    across = {"start": 9.5, "duration": 1.0}                              # past the piece's end
    assert doc.hear(across, [doc.view(d)["timelines"][0]["clips"][0]]) is None


def test_a_piece_cut_in_two_keeps_each_caption_heard_in_the_half_that_plays_it():
    """reframe.split cuts the main lane at a shot: the first half keeps its
    id, the second is new; the late caption is heard in the new half."""
    d = _heard_project()
    before = doc.view(d)
    after = copy.deepcopy(before)
    tl = after["timelines"][0]
    piece = next(c for c in tl["clips"] if c["id"] == "c2")
    tail = doc.copy_of(piece, "new:c1")
    piece["duration"] = 4.0
    tail.update(start=6.0, duration=4.0, sourceStart=104.0)
    tl["clips"].append(tail)
    new, command = _apply(d, before, after)
    tail_id = next(i for i in new["items"] if i not in d["items"])
    assert new["items"]["c3"]["heard"]["clip"] == "c2"
    assert new["items"]["c4"]["heard"] == {"clip": tail_id, "from": doc.ticks(105.0), "to": doc.ticks(106.0)}
    assert command["items"]["put"]["c4"]["heard"]["clip"] == "new:c1"


def test_a_layout_on_the_other_clock_hears_the_captions_at_the_new_source_ticks():
    d = _heard_project()
    before = doc.view(d)
    after = copy.deepcopy(before)
    next(c for c in after["timelines"][0]["clips"] if c["id"] == "c2")["sourceStart"] = 0.0       # the base video
    new, _command = _apply(d, before, after)
    assert new["items"]["c3"]["heard"] == {"clip": "c2", "from": doc.ticks(1.0), "to": doc.ticks(2.0)}


def test_a_language_tab_hears_its_captions_in_its_own_pieces():
    from kitty_editor import languages

    d = _heard_project()
    before = doc.view(d)
    after = copy.deepcopy(before)
    n = iter(range(1, 99))
    tab = languages._tab_for(after["timelines"][0], "es", {"c3": "temprano"}, lambda p: f"new:{p}{next(n)}",
                             set(), False)
    after["timelines"].append(tab)
    new, _command = _apply(d, before, after)
    fr = doc.tabs(new)[-1]
    mine = {iid: it for iid, it in new["items"].items() if new["lanes"][it["lane"]]["sequence"] == fr}
    piece = next(i for i, it in mine.items() if "media" in it["content"])
    heard = [it["heard"] for it in mine.values() if "title" in it["content"]]
    assert len(heard) == 2 and all(h["clip"] == piece for h in heard)


def _offset_project():
    """The editor's own cut: a piece showing its content from 15 s on (offset),
    at 1.25x, whose src_in is -3.75 s, so it starts on source 15.0 s."""
    d = _heard_project()
    piece = d["items"]["c2"]
    piece["offset"] = doc.ticks(15.0)
    piece["content"]["media"]["time"] = {"linear": {"src_in": doc.ticks(-3.75), "speed": {"num": 5, "den": 4}}}
    return d


def test_a_piece_with_an_offset_is_viewed_at_the_source_it_plays():
    d = _offset_project()
    piece = next(c for c in doc.view(d)["timelines"][0]["clips"] if c["id"] == "c2")
    assert piece["sourceStart"] == pytest.approx(15.0) and piece["speed"] == pytest.approx(1.25)
    # A caption 1 s into the piece is heard 1.25 s past source 15.
    heard = doc.hear({"start": 3.0, "duration": 1.0}, [piece])
    assert heard == {"clip": "c2", "from": doc.ticks(16.25), "to": doc.ticks(17.5)}


def test_a_piece_with_an_offset_round_trips_and_a_new_start_is_written_through_it():
    d = _offset_project()
    before = doc.view(d)
    after = copy.deepcopy(before)
    piece = next(c for c in after["timelines"][0]["clips"] if c["id"] == "c2")
    piece["offsetY"] = 0.2                                              # a layout look, the time untouched
    new, _command = _apply(d, before, after)
    assert new["items"]["c2"]["offset"] == doc.ticks(15.0)
    assert new["items"]["c2"]["content"]["media"]["time"]["linear"]["src_in"] == doc.ticks(-3.75)
    again = copy.deepcopy(doc.view(new))
    piece = next(c for c in again["timelines"][0]["clips"] if c["id"] == "c2")
    assert piece["sourceStart"] == pytest.approx(15.0)
    piece["sourceStart"] = 16.0                                         # moved on by a second of source
    newer, _command = _apply(new, doc.view(new), again)
    assert newer["items"]["c2"]["content"]["media"]["time"]["linear"]["src_in"] == doc.ticks(-2.75)
    viewed = next(c for c in doc.view(newer)["timelines"][0]["clips"] if c["id"] == "c2")
    assert viewed["sourceStart"] == pytest.approx(16.0)


def test_a_keyed_piece_with_an_offset_is_viewed_at_its_map_there():
    keys = [{"at": 0, "source": doc.ticks(10.0)}, {"at": doc.ticks(4.0), "source": doc.ticks(18.0)}]
    assert doc._keyed_source(keys, doc.ticks(1.0)) == doc.ticks(12.0)
    assert doc._keyed_source(keys, doc.ticks(9.0)) == doc.ticks(18.0)
    assert doc._keyed_source(keys, 0) == doc.ticks(10.0)
