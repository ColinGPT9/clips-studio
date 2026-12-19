"""The voice-over tool's change to an editor project (kitty_editor/voiceover.py):
one kittyPatch that puts a spoken script in as its own voice track with
captions timed to the words, and one line spoken again.

The patch goes through the stand-in editor's patch applier (tests/fakes/
doc_editor.py) and, on top of what it checks, the editor's own rules that
matter here: no two pieces overlap on a lane, timed words inside their
caption's text, a heard caption inside its sound piece."""

from __future__ import annotations

import copy
import json
import wave
from pathlib import Path

import pytest
from fakes.doc_editor import apply_patch, import_earlier

from kitty_editor import doc, languages, ops, voiceover

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "editor_projects"
TPS = doc.TPS
FRAME_60 = TPS // 60


def _wav(folder: Path, name: str, seconds: float) -> Path:
    path = folder / f"{name}.wav"
    folder.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(24000)
        w.writeframes(b"\x00\x10" * int(24000 * seconds))
    return path


def _words(text: str, duration: float) -> list[dict]:
    """Evenly spread word times with their places in the text."""
    from voice import align

    return align.offsets(text, align.snap(text, [], duration))


def _line(folder: Path, n: int, text: str, seconds: float, **extra) -> dict:
    return {"text": text, "path": _wav(folder, f"line{n}-{seconds}", seconds), "duration": seconds,
            "words": _words(text, seconds), "voice": "kokoro:af_heart", "language": "en", "speed": 1.0,
            "engine": "kokoro", **extra}


def _captioned_project() -> dict:
    """A plain 9:16 clip: its picture, its own captions on a tagged caption
    lane (with a caption look), and a hook lane."""
    old = {"media": [{"id": "m1", "path": "C:/media/v.mp4", "kind": "video", "duration": 600.0,
                      "width": 1080, "height": 1920}],
           "activeTimelineId": "TL1",
           "timelines": [{"id": "TL1", "name": "Timeline 1", "video": {"width": 1080, "height": 1920, "fps": 60},
                          "tracks": [{"id": "T1", "kittyRole": "picture"}, {"id": "T2", "kittyCaptions": True},
                                     {"id": "T3"}],
                          "clips": [{"id": "c1", "kind": "video", "mediaId": "m1", "trackId": "T1", "start": 0.0,
                                     "duration": 30.0, "sourceStart": 100.0, "speed": 1.0, "kittyRole": "picture"},
                                    {"id": "c2", "kind": "text", "trackId": "T2", "start": 1.0, "duration": 1.5,
                                     "offsetY": 0.32, "kittyLookLink": "captions",
                                     "text": {"content": "the clip's own words", "fontFamily": "Montserrat",
                                              "fontSize": 0.07, "color": "#ffee00", "strokeWidth": 0.01}},
                                    {"id": "c3", "kind": "text", "trackId": "T2", "start": 3.0, "duration": 1.5,
                                     "offsetY": 0.32, "kittyLookLink": "captions",
                                     "text": {"content": "more of them", "fontFamily": "Montserrat",
                                              "fontSize": 0.07, "color": "#ffee00", "strokeWidth": 0.01}},
                                    {"id": "c4", "kind": "text", "trackId": "T3", "start": 0.0, "duration": 3.0,
                                     "text": {"content": "THE HOOK"}}]}]}
    d = import_earlier(old, keep_ids=True)
    d["lanes"]["T2"]["captions"] = {"title": {"font_family": "Montserrat", "font_size": 0.07, "color": "#ffee00"},
                                    "offset_y": 0.32}
    return d


def _apply(d: dict, transform, kind: str = "voiceover") -> tuple[dict, dict, dict]:
    before = doc.view(d)
    after = ops.settle_links(transform(copy.deepcopy(before)))
    command = doc.patch(d, before, after)
    # Every WAV is in the test's own folder (the routes' roots are tested
    # with the routes).
    ops.check(command, kind=kind, roots=[Path(path).parent for path in ops.paths(command)])
    n = iter(range(5000, 90000))
    refs: dict = {}
    applied = apply_patch(d, command, lambda prefix: f"{prefix}{next(n)}", refs)
    _editor_rules(applied)
    return applied, command, refs


def _editor_rules(d: dict) -> None:
    """The editor's rules the stand-in leaves out: no overlap on a lane;
    timed words inside their text, in order; a heard caption inside its
    piece's source span and on a sound or picture piece."""
    by_lane: dict = {}
    for iid, item in d["items"].items():
        by_lane.setdefault(item["lane"], []).append((int(item["start"]), int(item["start"]) + int(item["len"]), iid))
    for lane, spans in by_lane.items():
        spans.sort()
        for (a0, b0, i0), (a1, _b1, i1) in zip(spans, spans[1:]):
            assert a1 >= b0, f"{i0} and {i1} overlap on lane {lane}"
    for iid, item in d["items"].items():
        title = (item.get("content") or {}).get("title")
        if isinstance(title, dict) and title.get("words"):
            last_to, last_start = 0, 0.0
            for w in title["words"]:
                assert 0 <= w["from"] < w["to"] <= len(title["content"]), (iid, w)
                assert w["from"] >= last_to and w["start"] >= last_start and w["end"] >= w["start"], (iid, w)
                last_to, last_start = w["to"], w["start"]
        heard = item.get("heard")
        if isinstance(heard, dict):
            holder = d["items"][heard["clip"]]
            assert "media" in (holder.get("content") or {})
            assert 0 <= heard["from"] <= heard["to"] <= int(holder["len"]) + int(holder.get("offset") or 0), iid


def _voice_items(d: dict, part: str | None = None) -> list[tuple[str, dict]]:
    found = [(i, it) for i, it in d["items"].items() if isinstance(it.get("kittyVoice"), dict)
             and (part is None or it["kittyVoice"]["part"] == part)]
    return sorted(found, key=lambda x: int(x[1]["start"]))


def _lane_order(d: dict) -> list[str]:
    sid = d["view"]["showing"]
    return [lid for lid, _lane in doc.lanes_of(d, sid)]


# ---- the script -------------------------------------------------------------------------------

def test_the_script_is_its_non_blank_lines():
    assert voiceover.plan_lines("  Hello there.\n\n  Second   line \r\n") == ["Hello there.", "Second line"]
    for bad in ("", "   \n  ", None):
        with pytest.raises(voiceover.Problem, match="at least one line"):
            voiceover.plan_lines(bad)
    with pytest.raises(voiceover.Problem, match="at most 60"):
        voiceover.plan_lines("\n".join(f"line {n}" for n in range(61)))
    with pytest.raises(voiceover.Problem, match="Line 2 is too long"):
        voiceover.plan_lines("short\n" + "x" * 5001)


def test_captions_group_words_and_end_at_a_sentence():
    words = [{"word": w} for w in "One two three four. Five six".split()]
    assert [[w["word"] for w in g] for g in voiceover.groups(words, 3)] == \
        [["One", "two", "three"], ["four."], ["Five", "six"]]


# ---- making one ---------------------------------------------------------------------------------

def test_a_voice_over_is_one_patch_with_its_own_lanes_and_heard_captions(tmp_path):
    d = _captioned_project()
    lines = [_line(tmp_path, 1, "Welcome back to the channel.", 2.4),
             _line(tmp_path, 2, "Today we test the new voice track.", 3.1),
             _line(tmp_path, 3, "Let's go!", 1.0)]
    result: dict = {}
    applied, command, refs = _apply(d, voiceover.make_transform(lines, 5.0, result=result))
    # One patch: new files, two new lanes, the pieces.
    assert len(command["media"]["put"]) == 3 and len(command["lanes"]["put"]) == 2
    order = _lane_order(applied)
    roles = {lid: applied["lanes"][lid].get("kittyRole") for lid in order}
    assert roles[order[0]] == "voiceover" and roles[order[-1]] == "voiceover_captions"
    # The caption lane takes the clip's caption lane look, and is not the clip's caption lane.
    caption_lane = order[-1]
    assert applied["lanes"][caption_lane]["captions"] == d["lanes"]["T2"]["captions"]
    assert "kittyCaptions" not in applied["lanes"][caption_lane]
    sounds = _voice_items(applied, "sound")
    assert [it["start"] for _i, it in sounds] == [doc.ticks(5.0), doc.ticks(5.0 + 2.4 + 0.3),
                                                  doc.ticks(5.0 + 2.4 + 0.3 + 3.1 + 0.3)]
    assert len({it["kittyVoice"]["take"] for _i, it in sounds}) == 1
    captions = _voice_items(applied, "caption")
    assert captions
    for iid, item in [*sounds, *captions]:
        assert not {k for k in item if k.startswith("kitty")} - {"kittyVoice"}, iid    # no time or look link
    by_id = dict(sounds)
    for iid, cap in captions:
        holder = by_id[cap["heard"]["clip"]]
        assert holder["kittyVoice"]["line"] == cap["kittyVoice"]["line"]
        # Inside its sound piece, and starting where its first word is said.
        assert int(holder["start"]) <= int(cap["start"])
        assert int(cap["start"]) + int(cap["len"]) <= int(holder["start"]) + int(holder["len"])
        title = cap["content"]["title"]
        first = title["words"][0]
        line_words = _words(holder["kittyVoice"]["text"], doc.seconds(holder["len"]))
        said = next(w for w in line_words if w["word"] == title["content"][first["from"]:first["to"]])
        at = int(holder["start"]) + doc.ticks(said["start"])
        assert abs(int(cap["start"]) - at) <= TPS // 1000      # whole milliseconds: far under a frame
        # The clip's caption look, not its link or its words.
        assert title["font_family"] == "Montserrat" and title["color"] == "#ffee00"
        assert cap.get("picture", {}).get("offset_y") == pytest.approx(0.32)
    assert [r["n"] for r in result["lines"]] == [1, 2, 3]
    assert result["overlap"] is False


def test_the_clips_own_captions_at_the_same_time_are_noted(tmp_path):
    d = _captioned_project()
    result: dict = {}
    _apply(d, voiceover.make_transform([_line(tmp_path, 1, "Over the top of it.", 2.0)], 0.5, result=result))
    assert result["overlap"] is True


def test_without_captions_only_the_voice_lane_is_added(tmp_path):
    d = _captioned_project()
    applied, command, _refs = _apply(d, voiceover.make_transform([_line(tmp_path, 1, "Just sound.", 1.2)], 0.0,
                                                                  captions=False))
    assert len(command["lanes"]["put"]) == 1
    assert not _voice_items(applied, "caption")


def test_a_gaming_split_clip_gets_the_voice_under_every_lane_and_captions_on_top(tmp_path):
    d = doc.parse((FIXTURES / "G1" / "project.concat").read_text(encoding="utf-8"))
    look = {"text": {"fontFamily": "Hanken Grotesk", "fontSize": 0.06}, "offsetY": 0.05, "offsetX": 0.0}
    before_lanes = _lane_order(d)
    applied, _command, _refs = _apply(d, voiceover.make_transform(
        [_line(tmp_path, 1, "Watch this play.", 1.5), _line(tmp_path, 2, "Clean.", 0.6)], 2.0, look=look))
    order = _lane_order(applied)
    assert order[1:-1] == before_lanes          # the clip's own lanes keep their order, between the two
    assert applied["lanes"][order[0]]["kittyRole"] == "voiceover"
    assert applied["lanes"][order[-1]]["kittyRole"] == "voiceover_captions"
    for _iid, cap in _voice_items(applied, "caption"):
        assert cap["content"]["title"]["font_size"] == pytest.approx(0.06)
        assert cap.get("picture", {}).get("offset_y") == pytest.approx(0.05)
    # Nothing of the clip's own changed.
    for iid, item in d["items"].items():
        assert applied["items"][iid] == item


def test_a_second_voice_over_reuses_the_lanes_when_it_fits(tmp_path):
    d = _captioned_project()
    once, _c, _r = _apply(d, voiceover.make_transform([_line(tmp_path, 1, "First take.", 1.0)], 0.0))
    twice, command, _r = _apply(once, voiceover.make_transform([_line(tmp_path, 2, "Later take.", 1.0)], 10.0))
    assert "lanes" not in command                       # same two lanes
    overlapping, command, _r = _apply(twice, voiceover.make_transform([_line(tmp_path, 3, "On top.", 1.0)], 0.2))
    assert len(command["lanes"]["put"]) == 2            # a new pair: it would cover the first take


# ---- the clip's own captions are never the voice-over's (design review C1) ----------------------

def _three_line(tmp_path, d):
    lines = [_line(tmp_path, n, text, 1.6) for n, text in
             enumerate(["One more line here please.", "And another one after it.", "Then the last line ends."], 1)]
    return _apply(d, voiceover.make_transform(lines, 1.0))[0]


def test_translate_never_takes_the_voice_overs_captions_on_a_captions_off_clip(tmp_path):
    old = {"media": [{"id": "m1", "path": "C:/media/v.mp4", "kind": "video", "duration": 60.0}],
           "timelines": [{"id": "TL1", "name": "Timeline 1", "tracks": [{"id": "T1", "kittyRole": "picture"}],
                          "clips": [{"id": "c1", "kind": "video", "mediaId": "m1", "trackId": "T1", "start": 0.0,
                                     "duration": 20.0, "kittyRole": "picture"}]}], "activeTimelineId": "TL1"}
    applied = _three_line(tmp_path, import_earlier(old, keep_ids=True))
    timeline = doc.view(applied)["timelines"][0]
    assert len([c for c in timeline["clips"] if c["kind"] == "text"]) >= 3
    assert languages.caption_items(timeline, {}) == []
    assert languages.caption_items(timeline, {"captions": {"follow": {"lines": []}}}) == []


def test_a_3_0_project_keeps_its_own_captions_as_the_clips(tmp_path):
    old = {"media": [{"id": "m1", "path": "C:/media/v.mp4", "kind": "video", "duration": 60.0}],
           "timelines": [{"id": "TL1", "name": "Timeline 1", "tracks": [{"id": "T1"}, {"id": "T2"}],
                          "clips": [{"id": "c1", "kind": "video", "mediaId": "m1", "trackId": "T1", "start": 0.0,
                                     "duration": 20.0},
                                    {"id": "c2", "kind": "text", "trackId": "T2", "start": 12.0, "duration": 1.0,
                                     "text": {"content": "own one"}},
                                    {"id": "c3", "kind": "text", "trackId": "T2", "start": 14.0, "duration": 1.0,
                                     "text": {"content": "own two"}}]}], "activeTimelineId": "TL1"}
    applied = _three_line(tmp_path, import_earlier(old, keep_ids=True))
    timeline = doc.view(applied)["timelines"][0]
    assert [c["id"] for c in languages.caption_items(timeline, {})] == ["c2", "c3"]


def test_a_language_tab_leaves_the_voice_over_on_the_clips_own_tab(tmp_path):
    applied = _three_line(tmp_path, _captioned_project())
    source = doc.view(applied)["timelines"][0]
    voice_lanes = {t["id"] for t in source["tracks"] if t.get("kittyRole") in languages.VOICE_ROLES}
    assert voice_lanes and [c for c in source["clips"] if "kittyVoice" in c]
    n = iter(range(100))
    tab = languages._tab_for(source, "es", {}, lambda p: f"new:z{p}{next(n)}", set(), False)
    assert not [c for c in tab["clips"] if "kittyVoice" in c]
    assert not [t for t in tab["tracks"] if t.get("kittyRole") in languages.VOICE_ROLES]
    kept = {c[doc.SOURCE] for c in tab["clips"]}
    assert kept == {c["id"] for c in source["clips"] if "kittyVoice" not in c and c["trackId"] not in voice_lanes}
    assert kept


def test_only_the_voice_over_adds_voice_over_lines(tmp_path):
    d = _captioned_project()
    transform = voiceover.make_transform([_line(tmp_path, 1, "Sneaky.", 1.0)], 0.0)
    before = doc.view(d)
    command = doc.patch(d, before, transform(copy.deepcopy(before)))
    ops.check(command, kind="voiceover", roots=[tmp_path])
    for kind in ("layout", "animations", "languages"):
        with pytest.raises(ops.NotAllowed):
            ops.check(command, kind=kind, roots=[tmp_path])


def test_other_changes_patches_never_carry_timed_words():
    """record_title writes timed words only when the view title has them
    (design review C8): a change of a clip on a project with none is the
    same patch it always was."""
    for tag in ("G1", "R2", "P4", "P5", "X1"):
        d = doc.parse((FIXTURES / tag / "project.concat").read_text(encoding="utf-8"))
        view = doc.view(d)
        assert "words" not in json.dumps([c.get("text") for t in view["timelines"] for c in t["clips"]])
        after = copy.deepcopy(view)
        for c in after["timelines"][0]["clips"]:
            if c["kind"] == "text":
                c["start"] = round(c["start"] + 0.5, 3)
                c["text"] = {**c["text"], "content": c["text"]["content"] + "!"}
        command = doc.patch(d, view, after)
        for rid, record in ((command.get("items") or {}).get("put") or {}).items():
            title = (record.get("content") or {}).get("title") or {}
            assert title.get("words") == ((d["items"].get(rid, {}).get("content") or {}).get("title") or {}).get("words")


# ---- redo one line --------------------------------------------------------------------------------

def _made(tmp_path) -> tuple[dict, dict]:
    d = _captioned_project()
    lines = [_line(tmp_path, n, text, 2.0) for n, text in
             enumerate(["The first line.", "The second line.", "The third line."], 1)]
    result: dict = {}
    applied, _c, refs = _apply(d, voiceover.make_transform(lines, 5.0, result=result))
    for line in result["lines"]:
        line["id"] = refs[line["item"]]
    return applied, result


def test_redo_puts_the_piece_back_on_its_id_and_moves_only_its_later_lines(tmp_path):
    applied, made = _made(tmp_path)
    second = made["lines"][1]
    spoken = _line(tmp_path, 9, "The second line, said again more slowly.", 3.5)
    result: dict = {}
    redone, command, _refs = _apply(applied, voiceover.redo_transform(second["line"], spoken, result=result))
    sounds = dict(_voice_items(redone, "sound"))
    old = dict(_voice_items(applied, "sound"))
    first_id, second_id, third_id = (line["id"] for line in made["lines"])
    assert second_id in sounds and sounds[second_id]["start"] == old[second_id]["start"]
    assert sounds[second_id]["len"] == doc.ticks(3.5)
    assert sounds[second_id]["kittyVoice"]["text"] == spoken["text"]
    assert sounds[first_id] == old[first_id]
    assert sounds[third_id]["start"] == old[third_id]["start"] + doc.ticks(1.5)
    # The redone line's captions are new; the third line's moved with it.
    captions = _voice_items(redone, "caption")
    mine = [c for _i, c in captions if c["kittyVoice"]["line"] == second["line"]]
    assert " ".join(c["content"]["title"]["content"] for c in mine) == spoken["text"]
    third = [c for _i, c in captions if c["kittyVoice"]["line"] == made["lines"][2]["line"]]
    third_old = [c for _i, c in _voice_items(applied, "caption") if c["kittyVoice"]["line"] == made["lines"][2]["line"]]
    assert [c["start"] for c in third] == [c["start"] + doc.ticks(1.5) for c in third_old]
    # Nothing else on the timeline moved.
    for iid, item in applied["items"].items():
        if "kittyVoice" not in item:
            assert redone["items"][iid] == item
    assert result["moved"] == 1 and result["stopped"] is None


def test_redo_never_moves_another_voice_over_on_the_same_lane(tmp_path):
    applied, made = _made(tmp_path)
    other_result: dict = {}
    both, _c, refs = _apply(applied, voiceover.make_transform([_line(tmp_path, 7, "Another take.", 1.0)], 20.0,
                                                              result=other_result))
    other_id = refs[other_result["lines"][0]["item"]]
    assert both["items"][other_id]["lane"] == both["items"][made["lines"][0]["id"]]["lane"]
    redone, _c, _r = _apply(both, voiceover.redo_transform(made["lines"][0]["line"],
                                                           _line(tmp_path, 8, "Shorter.", 1.0)))
    assert redone["items"][other_id] == both["items"][other_id]
    assert redone["items"][made["lines"][1]["id"]]["start"] == both["items"][made["lines"][1]["id"]]["start"] \
        - doc.ticks(1.0)


def test_redo_stops_moving_at_a_line_that_would_cover_another_piece(tmp_path):
    applied, made = _made(tmp_path)
    third = made["lines"][2]
    voice_lane = applied["items"][third["id"]]["lane"]
    # A piece the person put on the voice lane right after line 3.
    blocker = _wav(tmp_path, "blocker", 2.0)
    view = doc.view(applied)
    end_third = doc.seconds(applied["items"][third["id"]]["start"] + applied["items"][third["id"]]["len"])

    def put_blocker(v):
        v["media"].append({"id": "new:mb", "path": str(blocker), "$probe": str(blocker), "kind": "audio"})
        v["timelines"][0]["clips"].append({"id": "new:cb", "trackId": voice_lane, "kind": "audio",
                                           "mediaId": "new:mb", "start": round(end_third + 0.1, 3),
                                           "duration": 2.0, "sourceStart": 0.0, "speed": 1.0})
        return v

    del view
    blocked, _c, _r = _apply(applied, put_blocker, kind="layout")
    result: dict = {}
    redone, _c, _r = _apply(blocked, voiceover.redo_transform(made["lines"][1]["line"],
                                                              _line(tmp_path, 9, "A bit longer now.", 2.2),
                                                              result=result))
    assert result["stopped"] == 3 and result["moved"] == 0
    assert redone["items"][third["id"]]["start"] == blocked["items"][third["id"]]["start"]


def test_a_longer_take_that_would_cover_a_piece_changes_nothing(tmp_path):
    applied, made = _made(tmp_path)
    with pytest.raises(voiceover.Problem, match="would cover another piece"):
        # Line 3 can't move (it would be fine), but the gap to it is 0.3 s:
        # make line 3 stay by blocking it, then grow line 2 by 1 s.
        lane = applied["items"][made["lines"][2]["id"]]["lane"]
        blocker = _wav(tmp_path, "blocker2", 1.0)
        end = doc.seconds(applied["items"][made["lines"][2]["id"]]["start"]
                          + applied["items"][made["lines"][2]["id"]]["len"])

        def put(v):
            v["media"].append({"id": "new:mb", "path": str(blocker), "$probe": str(blocker), "kind": "audio"})
            v["timelines"][0]["clips"].append({"id": "new:cb", "trackId": lane, "kind": "audio", "mediaId": "new:mb",
                                               "start": round(end + 0.05, 3), "duration": 1.0, "sourceStart": 0.0,
                                               "speed": 1.0})
            return v

        blocked, _c, _r = _apply(applied, put, kind="layout")
        _apply(blocked, voiceover.redo_transform(made["lines"][1]["line"], _line(tmp_path, 9, "Longer.", 3.0)))


def test_lines_of_and_the_line_of_a_selected_piece(tmp_path):
    applied, made = _made(tmp_path)
    view = doc.view(applied)
    found = voiceover.lines_of(view)
    assert [x["text"] for x in found] == ["The first line.", "The second line.", "The third line."]
    assert all(x["captions"] for x in found)
    caption = next(i for i, c in _voice_items(applied, "caption") if c["kittyVoice"]["line"] == found[1]["line"])
    assert voiceover.line_by_item(view, caption)["line"] == found[1]["line"]
    assert voiceover.line_by_item(view, "c1") is None


def test_a_layout_change_keeps_the_voice_over_its_lanes_order_and_heard_captions(tmp_path):
    """Relayout (sections.place) takes off the lanes an earlier layout added
    and nothing else: a voice-over's two lanes stay where they are, with
    their pieces and heard links (design review C10)."""
    from kitty_editor import sections

    d = doc.parse((FIXTURES / "G1" / "project.concat").read_text(encoding="utf-8"))
    applied, _c, _r = _apply(d, voiceover.make_transform(
        [_line(tmp_path, 1, "Keep me through the layout.", 2.0)], 1.0,
        look={"text": {"fontSize": 0.06}, "offsetY": 0.1, "offsetX": 0.0}))
    before = doc.view(applied)
    tl = before["timelines"][0]
    voice_tracks = [t["id"] for t in tl["tracks"] if t.get("kittyRole") in ("voiceover", "voiceover_captions")]
    main = sections.main_lane(tl, [m["id"] for m in before["media"] if m["kind"] == "video"])
    assert main is not None and len(voice_tracks) == 2
    n = iter(range(1, 999))
    after = sections.place(copy.deepcopy(before), sections.framing_specs("letterbox", 1920, 1080),
                           [m["id"] for m in before["media"] if m["kind"] == "video"], lambda p: f"new:z{p}{next(n)}")
    tracks = [t["id"] for t in after["timelines"][0]["tracks"]]
    assert tracks[0] == voice_tracks[0] and tracks[-1] == voice_tracks[1]
    kept = [c for c in after["timelines"][0]["clips"] if "kittyVoice" in c]
    assert kept == [c for c in tl["clips"] if "kittyVoice" in c]


def test_redo_of_a_line_split_on_the_timeline_asks_to_join_it_first(tmp_path):
    applied, made = _made(tmp_path)
    second = made["lines"][1]
    view = doc.view(applied)
    clips = view["timelines"][0]["clips"]
    sound = next(c for c in clips if (c.get("kittyVoice") or {}).get("line") == second["line"]
                 and c["kittyVoice"]["part"] == "sound")
    # Concat's split: two pieces, both still the line's.
    half = round(float(sound["duration"]) / 2, 3)
    other = copy.deepcopy(sound)
    other["id"] = "new:half"
    other["start"] = round(float(sound["start"]) + half, 3)
    other["duration"] = half
    other["sourceStart"] = half
    sound["duration"] = half
    clips.append(other)
    with pytest.raises(voiceover.Problem, match="split into pieces"):
        voiceover.redo_transform(second["line"], _line(tmp_path, 9, "Again.", 1.0))(view)


# ---- bb:voice-1: the clip's own captions on an untagged lane; the voice's loudness ---------------

def _untagged_captions_project() -> dict:
    """A clip made before caption lanes were tagged (the black-box test's
    Flash Flood clip): its captions on a plain lane, size 0.04, at row 0.2468."""
    look = {"fontFamily": "Montserrat", "fontSize": 0.04, "fontWeight": 900.0, "color": "#ffffff"}
    old = {"media": [{"id": "m1", "path": "C:/media/v.mp4", "kind": "video", "duration": 60.0}],
           "timelines": [{"id": "TL1", "name": "Timeline 1",
                          "tracks": [{"id": "T1", "kittyRole": "picture"}, {"id": "T2"}],
                          "clips": [{"id": "c1", "kind": "video", "mediaId": "m1", "trackId": "T1", "start": 0.0,
                                     "duration": 20.0, "kittyRole": "picture"},
                                    {"id": "c2", "kind": "text", "trackId": "T2", "start": 0.5, "duration": 1.0,
                                     "offsetY": 0.2468, "text": {"content": "are we gonna", **look}},
                                    {"id": "c3", "kind": "text", "trackId": "T2", "start": 1.5, "duration": 1.0,
                                     "offsetY": 0.2468, "text": {"content": "make it", **look}}]}],
           "activeTimelineId": "TL1"}
    return import_earlier(old, keep_ids=True)


def test_captions_on_an_untagged_lane_give_their_look_and_the_overlap_is_noted(tmp_path):
    d = _untagged_captions_project()
    result: dict = {}
    applied, _c, _r = _apply(d, voiceover.make_transform(
        [_line(tmp_path, 1, "Water filled the street in minutes.", 2.0)], 0.0, result=result,
        look={"text": {"fontFamily": "Montserrat", "fontSize": 0.05}, "offsetY": 0.2408, "offsetX": 0.0}))
    assert result["overlap"] is True
    for _iid, cap in _voice_items(applied, "caption"):
        title = cap["content"]["title"]
        assert title["font_size"] == pytest.approx(0.04)           # the clip's size, not the default 0.05
        assert cap.get("picture", {}).get("offset_y") == pytest.approx(0.2468)
    # Later, when the clip's own captions are over: nothing to note.
    later: dict = {}
    _apply(d, voiceover.make_transform([_line(tmp_path, 2, "After them.", 1.0)], 10.0, result=later))
    assert later["overlap"] is False


def test_the_caption_record_names_the_clips_caption_lane(tmp_path):
    d = _untagged_captions_project()
    tl = doc.view(d)["timelines"][0]
    manifest = {"captions": {"follow": {"lines": [{"start": 0.5, "end": 1.5}]}}}
    assert voiceover.caption_template(tl, manifest)["id"] == "c2"
    assert voiceover.clip_captions_overlap(tl, 0, 600, manifest) is True
    assert voiceover.clip_captions_overlap(tl, 3000, 4000, manifest) is False


def test_each_piece_is_brought_to_the_loudness_target_and_a_redo_keeps_a_hand_change(tmp_path):
    d = _captioned_project()
    result: dict = {}
    lines = [_line(tmp_path, 1, "Quiet line.", 1.0, volume=3.4), _line(tmp_path, 2, "Unmeasured.", 1.0)]
    applied, _c, refs = _apply(d, voiceover.make_transform(lines, 5.0, result=result))
    sounds = sorted(_voice_items(applied, "sound"), key=lambda x: x[1]["start"])
    assert sounds[0][1]["sound"]["volume"] == pytest.approx(3.4)
    assert sounds[0][1]["kittyVoice"]["gain"] == pytest.approx(3.4)
    assert "volume" not in sounds[1][1].get("sound", {}) and "gain" not in sounds[1][1]["kittyVoice"]
    # Turned down by hand to half, then the line redone with a take that needs 2x.
    iid = sounds[0][0]
    applied["items"][iid]["sound"]["volume"] = 1.7
    line_id = sounds[0][1]["kittyVoice"]["line"]
    redone, _c, _r = _apply(applied, voiceover.redo_transform(
        line_id, _line(tmp_path, 9, "Quiet line again.", 1.0, volume=2.0)))
    assert redone["items"][iid].get("sound", {}).get("volume", 1.0) == pytest.approx(1.0)   # 1.7 / 3.4 * 2
    assert redone["items"][iid]["kittyVoice"]["gain"] == pytest.approx(2.0)


# ---- ux:voice-2 --------------------------------------------------------------------------------

def _with_language_tab(code: str = "es") -> tuple[dict, str]:
    """The captioned clip with a language tab made as the app makes one,
    shown; and that tab's id."""
    d = _captioned_project()

    def add(view: dict) -> dict:
        source = view["timelines"][0]
        n = iter(range(100))
        tab = languages._tab_for(source, code, {"c2": "las palabras", "c3": "más de ellas"},
                                 lambda p: f"new:z{p}{next(n)}", set(), False)
        view["timelines"].append(tab)
        view["activeTimelineId"] = tab["id"]
        return view

    applied, _command, _refs = _apply(d, add, kind="languages")
    tabs = doc.view(applied)["timelines"]
    return applied, tabs[1]["id"]


def test_an_apps_voice_over_goes_on_the_clips_own_tab_and_turns_the_editor_to_it(tmp_path):
    """ux:voice-2: make_voiceover from another app, with a Spanish tab
    showing, put the English line on the Spanish tab over its dub."""
    d, spanish = _with_language_tab()
    assert d["view"]["showing"] == spanish
    manifest = {"languages": {spanish: "es"}}
    result: dict = {}
    lines = [_line(tmp_path, 1, "An app asked for this line.", 1.6)]
    applied, _command, _refs = _apply(d, voiceover.make_transform(lines, 1.0, result=result, manifest=manifest,
                                                                  on_own_tab=True))
    view = doc.view(applied)
    own = view["timelines"][0]
    assert [c for c in own["clips"] if "kittyVoice" in c], "on the clip's own tab"
    assert not [c for c in view["timelines"][1]["clips"] if "kittyVoice" in c], "never on the language tab"
    assert view["activeTimelineId"] == own["id"] and result["switched"] is True
    assert result["timeline"] == own["id"]
    # Already on the own tab: nothing to turn.
    again: dict = {}
    _apply(applied, voiceover.make_transform([_line(tmp_path, 2, "Once more.", 1.0)], 5.0, result=again,
                                             manifest=manifest, on_own_tab=True))
    assert again["switched"] is False


def test_the_pane_still_puts_a_voice_over_on_the_tab_it_shows(tmp_path):
    d, spanish = _with_language_tab()
    applied, _command, _refs = _apply(d, voiceover.make_transform([_line(tmp_path, 1, "Hola.", 1.0)], 1.0))
    view = doc.view(applied)
    assert view["activeTimelineId"] == spanish
    assert [c for c in view["timelines"][1]["clips"] if "kittyVoice" in c]


def test_a_language_tabs_caption_lane_keeps_the_caption_look(tmp_path):
    """ux:voice-2: on a language tab the editor's Captions panel said "No
    captions yet": the copied lane had no caption look, which is how the
    editor knows a caption lane."""
    d, spanish = _with_language_tab("es")
    source_look = d["lanes"]["T2"]["captions"]
    copied = [lane for _lid, lane in doc.lanes_of(d, spanish) if lane.get("captions")]
    assert len(copied) == 1
    assert copied[0]["captions"] == source_look
    # A language written in another font keeps no lane look: a restyle there
    # would bring the old font back over its own.
    d, japanese = _with_language_tab("ja")
    assert not [lane for _lid, lane in doc.lanes_of(d, japanese) if lane.get("captions")]
