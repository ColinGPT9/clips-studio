"""Editor suite step KL: what the app may ask the editor to do to the shown
project (kitty_editor/ops.py): the allow-list (batches nested in batches
too), kittyPatch only for the engine's own changes, the path check (`..`,
another drive, a junction followed), and diff() between two documents."""

import copy
import os
import subprocess
from pathlib import Path

import pytest

from kitty_editor import ops


def test_the_allow_list_and_nested_batches(tmp_path):
    ops.check({"op": "addTextClip", "trackId": "t1", "start": 0, "duration": 2, "text": "hi"})
    ops.check({"op": "batch", "commands": [{"op": "batch", "commands": [{"op": "setClipSpeed"}]}]})
    for bad in ({"op": "removeTimeline"}, {"op": "consolidateClips"}, {"op": "setClipVoice"},
                {"op": "batch", "commands": [{"op": "addClip"}, {"op": "batch", "commands": [{"op": "removeMedia"}]}]},
                {"op": "batch", "commands": []}, {"nope": 1}, "addClip", None):
        with pytest.raises(ops.NotAllowed):
            ops.check(bad)
    deep = {"op": "addClip"}
    for _ in range(ops.MAX_DEPTH + 2):
        deep = {"op": "batch", "commands": [deep]}
    with pytest.raises(ops.NotAllowed):
        ops.check(deep)


def test_add_media_only_by_probe(tmp_path):
    f = tmp_path / "a.mp4"
    f.write_bytes(b"x")
    ops.check({"op": "addMedia", "item": {"$probe": str(f)}}, roots=[tmp_path])
    with pytest.raises(ops.NotAllowed):
        ops.check({"op": "addMedia", "item": {"path": str(f), "kind": "video"}}, roots=[tmp_path])


def test_kitty_patch_only_for_layout_and_animations():
    patch = {"op": "kittyPatch", "media": [], "timelines": []}
    ops.check(patch, kind="layout")
    ops.check(patch, kind="animations")
    for kind in ("", "panel", "chat"):
        with pytest.raises(ops.NotAllowed):
            ops.check(patch, kind=kind)
    with pytest.raises(ops.NotAllowed):
        ops.check({"op": "batch", "commands": [patch]}, kind="panel")
    with pytest.raises(ops.NotAllowed):       # a lane carries only its role
        ops.check({"op": "kittyPatch", "timelines": [{"id": "TL1", "tracks": {"put": [
            {"id": "new:t1", "index": 0, "kittyRole": "cam", "kittyTimeLink": "x"}]}}]}, kind="layout")


def test_paths_must_stay_inside_the_roots(tmp_path):
    home = tmp_path / "home"
    (home / "media").mkdir(parents=True)
    ok = home / "media" / "v.mp4"
    ok.write_bytes(b"x")
    outside = tmp_path / "elsewhere.mp4"
    outside.write_bytes(b"x")
    ops.check({"op": "addFont", "family": "F", "path": str(ok)}, roots=[home])
    for path in (str(outside), str(home / ".." / "elsewhere.mp4"), "media/v.mp4", "", "Z:/v.mp4"):
        with pytest.raises(ops.BadPath):
            ops.check({"op": "addFont", "family": "F", "path": path}, roots=[home])
    # Inside a batch and a kittyPatch's media too.
    with pytest.raises(ops.BadPath):
        ops.check({"op": "batch", "commands": [{"op": "replaceClipMedia", "clipId": "c1",
                                                "item": {"$probe": str(outside)}, "index": 0}]}, roots=[home])
    with pytest.raises(ops.BadPath):
        ops.check({"op": "kittyPatch", "media": [{"ref": "new:m1", "item": {"$probe": str(outside)}}],
                   "timelines": []}, kind="layout", roots=[home])


@pytest.mark.skipif(os.name != "nt", reason="junctions are Windows'")
def test_a_junction_is_followed(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    away = tmp_path / "away"
    away.mkdir()
    (away / "v.mp4").write_bytes(b"x")
    made = subprocess.run(["cmd", "/c", "mklink", "/J", str(home / "link"), str(away)], capture_output=True)
    if made.returncode != 0:
        pytest.skip("no junction made here")
    assert not ops.inside(str(home / "link" / "v.mp4"), [home])


def test_paths_finds_every_file():
    command = {"op": "batch", "commands": [{"op": "addFont", "family": "F", "path": "A"},
                                           {"op": "addMedia", "item": {"$probe": "B"}},
                                           {"op": "kittyPatch", "media": [{"ref": "new:m1", "item": {"$probe": "C"}}]}]}
    assert ops.paths(command) == ["A", "B", "C"]


def _doc():
    tracks = [{"id": "T1", "muted": False, "visible": True},
              {"id": "T4", "muted": False, "visible": True, "kittyRole": "main"},
              {"id": "t7", "muted": False, "visible": True, "kittyRole": "cam"},
              {"id": "t6", "muted": False, "visible": True}]
    clips = [{"id": "c2", "trackId": "T4", "mediaId": "m1", "start": 0.0, "duration": 2.0, "kittyTimeLink": "c2"},
             {"id": "c8", "trackId": "t7", "mediaId": "m1", "start": 0.0, "duration": 2.0, "kittyTimeLink": "c2"},
             {"id": "c10", "trackId": "t6", "mediaId": "", "kind": "text", "start": 0.0, "duration": 2.0}]
    tl = {"id": "TL1", "name": "Timeline 1", "tracks": tracks, "clips": clips, "video": {"width": 1080}}
    tl2 = copy.deepcopy(tl)
    tl2["id"], tl2["name"] = "TL2", "Spanish"
    return {"media": [{"id": "m1", "path": "D:/s.mp4"}], "timelines": [tl, tl2], "activeTimelineId": "TL1"}


def test_diff_of_a_document_with_itself_is_empty():
    doc = _doc()
    patch = ops.diff(doc, copy.deepcopy(doc))
    assert ops.empty(patch) and patch["op"] == "kittyPatch"


def test_diff_puts_and_removes_with_refs_on_several_timelines():
    old = _doc()
    new = copy.deepcopy(old)
    new["media"].append({"id": "new:m1", "path": "D:/b.mp4", "$probe": "D:/b.mp4"})
    for tl in new["timelines"]:
        tl["tracks"] = [t for t in tl["tracks"] if t["id"] != "t7"]
        tl["tracks"].insert(2, {"id": "new:t1", "muted": False, "visible": True, "kittyRole": "game"})
        tl["tracks"][1]["kittyRole"] = "cam_main"
        tl["clips"] = [c for c in tl["clips"] if c["id"] != "c8"]
        tl["clips"][0]["mediaId"] = "new:m1"
        tl["clips"].append({"id": "new:c2", "trackId": "new:t1", "mediaId": "new:m1", "start": 0.0, "duration": 2.0,
                            "kittyTimeLink": "c2"})
    patch = ops.diff(old, new)
    assert patch["media"] == [{"ref": "new:m1", "item": {"$probe": "D:/b.mp4"}}]
    assert [t["id"] for t in patch["timelines"]] == ["TL1", "TL2"]
    one = patch["timelines"][0]
    assert one["tracks"]["remove"] == ["t7"]
    assert [(t["id"], t["index"]) for t in one["tracks"]["put"]] == [("T4", 1), ("new:t1", 2)]
    assert one["clips"]["remove"] == ["c8"]
    assert {c["id"] for c in one["clips"]["put"]} == {"c2", "new:c2"}
    # Applying it by hand (media, removes, puts by index) gives `new` exactly.
    rebuilt = copy.deepcopy(old)
    for entry in patch["timelines"]:
        tl = next(t for t in rebuilt["timelines"] if t["id"] == entry["id"])
        tl["tracks"] = [t for t in tl["tracks"] if t["id"] not in entry["tracks"]["remove"]]
        for put in entry["tracks"]["put"]:
            body = {k: v for k, v in put.items() if k != "index"}
            at = next((i for i, t in enumerate(tl["tracks"]) if t["id"] == put["id"]), None)
            if at is not None:
                tl["tracks"][at] = body
            else:
                tl["tracks"].insert(put["index"], body)
        tl["clips"] = [c for c in tl["clips"] if c["id"] not in entry["clips"]["remove"]]
        for put in entry["clips"]["put"]:
            at = next((i for i, c in enumerate(tl["clips"]) if c["id"] == put["id"]), None)
            if at is not None:
                tl["clips"][at] = put
            else:
                tl["clips"].append(put)
    for a, b in zip(rebuilt["timelines"], new["timelines"]):
        assert a["tracks"] == b["tracks"]
        assert sorted(a["clips"], key=lambda c: c["id"]) == sorted(b["clips"], key=lambda c: c["id"])


def test_diff_refuses_what_a_patch_cannot_carry():
    old = _doc()
    for change in (lambda d: d["timelines"].pop(),
                   lambda d: d["timelines"][0]["video"].update(width=720),
                   lambda d: d["media"].clear(),
                   lambda d: d["media"].append({"id": "m9", "path": "D:/c.mp4"}),
                   lambda d: d["timelines"][0]["tracks"].reverse()):
        new = copy.deepcopy(old)
        change(new)
        with pytest.raises(ops.NotExpressible):
            ops.diff(old, new)


def test_settle_links_renames_new_link_values_consistently():
    doc = {"timelines": [{"clips": [{"id": "new:c1", "kittyTimeLink": "new:c1"},
                                    {"id": "new:c2", "kittyTimeLink": "new:c1", "trackId": "new:t1"},
                                    {"id": "c3", "kittyTimeLink": "c3"}]}]}
    ops.settle_links(doc, salt="ab")
    clips = doc["timelines"][0]["clips"]
    assert clips[0]["kittyTimeLink"] == clips[1]["kittyTimeLink"] == "klabc1"
    assert clips[0]["id"] == "new:c1" and clips[1]["trackId"] == "new:t1" and clips[2]["kittyTimeLink"] == "c3"


def test_inside_counts_the_root_itself_and_not_a_sibling_prefix(tmp_path):
    (tmp_path / "home").mkdir()
    (tmp_path / "homeward").mkdir()
    assert ops.inside(str(tmp_path / "home"), [tmp_path / "home"])
    assert not ops.inside(str(tmp_path / "homeward" / "x"), [tmp_path / "home"])
    assert not ops.inside(str(Path("relative")), [tmp_path])
