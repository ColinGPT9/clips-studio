"""Editor suite step KL: what the app may ask the editor to do to the shown
project (kitty_editor/ops.py): the allow-list (batches nested in batches
too), kittyPatch only for the engine's own changes, the path check (`..`,
another drive, a junction followed). The patch itself: tests/test_kitty_editor_doc.py."""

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


def test_kitty_patch_only_for_layout_animations_and_languages():
    patch = {"op": "kittyPatch"}
    ops.check(patch, kind="layout")
    ops.check(patch, kind="animations")
    ops.check(patch, kind="languages")
    for kind in ("", "panel", "chat"):
        with pytest.raises(ops.NotAllowed):
            ops.check(patch, kind=kind)
    with pytest.raises(ops.NotAllowed):
        ops.check({"op": "batch", "commands": [patch]}, kind="panel")
    with pytest.raises(ops.NotAllowed):       # a lane carries only its role
        ops.check({"op": "kittyPatch", "lanes": {"put": {
            "new:t1": {"sequence": "tl1", "order": "i", "kittyRole": "cam", "kittyTimeLink": "x"}}}}, kind="layout")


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
        ops.check({"op": "kittyPatch", "media": {"put": {"new:m1": {"$probe": str(outside)}}}},
                  kind="layout", roots=[home])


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
                                           {"op": "kittyPatch", "media": {"put": {"new:m1": {"$probe": "C"}}}}]}
    assert ops.paths(command) == ["A", "B", "C"]


# diff() became kitty_editor/doc.py patch() (kittyPatch version 2): tests/test_kitty_editor_doc.py.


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
