"""Editor suite step K6: the planners behind AI Chat's typed edits
(kitty_editor/typed.py). Pure functions of the document; the commands are
Concat's own and name only ids the document already has."""

from __future__ import annotations

import json
import re

import k6_docs as docs
import pytest

from kitty_editor import ops, typed


def _ids(commands) -> set:
    found = set()
    for c in commands:
        for key in ("clipId", "trackId"):
            if key in c:
                found.add(c[key])
        found.update(c.get("clipIds") or ())
        for m in c.get("moves") or ():
            found.add(m["clipId"])
    return found


def _existing(doc) -> set:
    tl = typed.active(doc)
    return {c["id"] for c in tl["clips"]} | {t["id"] for t in tl["tracks"]}


# ---- the summary ---------------------------------------------------------------------------------------

def test_the_summary_is_short_plain_and_numbers_titles_by_time():
    doc = docs.gaming(tabs=2)
    text = typed.summary(doc, {"name": "Big clutch", "clip": {"id": 12}})
    assert len(text) <= typed.SUMMARY_LIMIT
    assert 'clip 12 ("Big clutch")' in text and "gaming clip" in text and "20.0 s long" in text and "9:16" in text
    assert '1. "wait for it" 0.0-1.5 s, top, yellow' in text
    assert '2. "GG WP" 2.0-5.0 s, top, white' in text
    assert "Captions: 4, white, medium, bottom." in text
    assert "Music: 'song.mp3', volume 100%, not muted." in text
    assert "Language tabs: English (this one), Spanish." in text
    for secret in ("D:/x", "tg", "m1", "k1", "{"):
        assert secret not in text


def test_many_titles_are_cut_with_and_n_more():
    doc = docs.plain()
    tl = typed.active(doc)
    tl["clips"] += [docs.text_clip(f"x{i}", "t1", i * 0.5, 0.4, f"t{i}") for i in range(20)]
    text = typed.summary(doc)
    assert "and 8 more" in text and "12. " in text and "13. " not in text


# ---- add a title ---------------------------------------------------------------------------------------

def test_add_title_takes_the_hook_look_and_is_clamped_to_the_clip():
    doc = docs.gaming()
    [cmd] = typed.plan_add_title(doc, {"text": " GG  WP ", "start": 18, "duration": 5, "place": "top"})
    assert cmd["op"] == "addTextClip" and cmd["above"] is True and cmd["start"] == 18
    assert cmd["duration"] == 2.0 and cmd["offsetY"] == -0.35
    assert cmd["style"]["content"] == "GG WP" and cmd["style"]["color"] == "#ffd400"
    ops.check(cmd)


@pytest.mark.parametrize("args, said", [
    ({"text": "x", "start": 40}, "the clip is 20.0 s long, so a title can't start at 40 s"),
    ({"text": "", "start": 1}, "say what the title should say"),
    ({"text": "x", "start": 1, "duration": 0.1}, "a title lasts from"),
    ({"text": "x", "start": 1, "place": "left"}, "top, middle or bottom"),
    ({"text": "x" * 201, "start": 1}, "at most 200"),
])
def test_add_title_refusals(args, said):
    with pytest.raises(typed.Bad, match=said):
        typed.plan_add_title(docs.gaming(), args)


# ---- change a title ------------------------------------------------------------------------------------

def test_change_title_by_number_keeps_the_whole_style():
    doc = docs.gaming()
    cmds = typed.plan_change_title(doc, {"title": 2, "color": "red", "size": "bigger", "text": "NO WAY",
                                         "start": 4, "place": "bottom"})
    upd = next(c for c in cmds if c["op"] == "updateClip")
    assert upd["clipId"] == "t1"
    style = upd["patch"]["text"]
    assert style["content"] == "NO WAY" and style["color"] == "#ff3b30" and style["fontSize"] == 0.06
    assert style["fontFamily"] == "Inter"            # the whole style, not just the changes
    assert {"op": "setClipTransform", "clipId": "t1", "offsetY": 0.35} in cmds
    assert {"op": "moveClips", "moves": [{"clipId": "t1", "start": 4.0, "trackId": "tt"}]} in cmds
    assert typed.plan_change_title(doc, {"title": 1, "remove": True}) == [
        {"op": "removeClips", "clipIds": ["h1"], "ripple": False}]


def test_change_title_refuses_unknown_numbers_and_colours():
    doc = docs.gaming()
    with pytest.raises(typed.Bad, match=re.escape('there is no title 3. The titles are: 1. "wait for it"; 2. "GG WP"')):
        typed.plan_change_title(doc, {"title": 3, "color": "red"})
    with pytest.raises(typed.Bad, match="isn't a colour I know"):
        typed.plan_change_title(doc, {"title": 1, "color": "mauve-ish"})
    assert typed.plan_change_title(doc, {"title": 1, "color": "#AABBCC"})[0]["patch"]["text"]["color"] == "#aabbcc"
    with pytest.raises(typed.Bad, match="say what to change"):
        typed.plan_change_title(doc, {"title": 1})
    with pytest.raises(typed.Bad, match="no titles"):
        typed.plan_change_title(docs.plain(), {"title": 1, "color": "red"})


# ---- cut -------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("a, b", [(0, 1), (5, 8), (8, 12), (10, 20 - 3), (9.5, 10.5), (2, 15)])
def test_a_cut_shortens_every_section_by_its_length_and_names_only_existing_ids(a, b):
    doc = docs.gaming()
    cmds = typed.plan_cut(doc, {"start": a, "end": b})
    assert _ids(cmds) <= _existing(doc)
    assert "new:" not in json.dumps(cmds)
    ops.check({"op": "batch", "commands": cmds})
    after = docs.run(doc, cmds)
    assert typed.length(after) == pytest.approx(20 - (b - a), abs=1e-6)
    ends = typed._ends(after, typed.section_lanes(after))
    assert len({round(v, 6) for v in ends.values()}) == 1
    said, differs = typed.verify("editor_cut", doc, after, {"start": a, "end": b})
    assert differs is None and "every section of the picture" in said


def _word_captions():
    """The gaming clip with captions the way the pipeline writes them: one
    short line after another, 1.3 s each, 0.2 s apart."""
    doc = docs.gaming()
    tl = typed.active(doc)
    tl["clips"] = [c for c in tl["clips"] if not c["id"].startswith("k")]
    for i in range(13):
        tl["clips"].append(docs.text_clip(f"k{i}", "tc", round(i * 1.5, 2), 1.3, f"word {i}", look="captions"))
    return doc


@pytest.mark.parametrize("a, b", [(0, 1), (5, 8), (1.4, 1.6), (2.0, 2.5), (3.1, 9.2), (17, 20), (9.5, 10.5)])
def test_a_cut_leaves_no_caption_over_another_or_over_picture_it_was_not_spoken_on(a, b):
    doc = _word_captions()
    cmds = typed.plan_cut(doc, {"start": a, "end": b})
    assert _ids(cmds) <= _existing(doc)
    ops.check({"op": "batch", "commands": cmds})
    after = docs.run(doc, cmds)

    def back(t):  # where a time outside the cut lands after it
        return t if t <= a else t - (b - a)

    want = {}
    for c in typed.captions(doc):
        s, e = c["start"], c["start"] + c["duration"]
        kept = (min(e, a) - s if s < a else 0.0) + (e - max(s, b) if e > b else 0.0)
        if kept >= 1 / 30:
            want[c["id"]] = (back(s if s < a else max(s, b)), back(e if e > b else min(e, a)))
    got = {c["id"]: (c["start"], c["start"] + c["duration"]) for c in typed.captions(after)}
    assert set(got) == set(want)
    for cid, (s, e) in got.items():
        assert (s, e) == pytest.approx(want[cid], abs=1e-4), cid
    spans = sorted(got.values())
    for (s1, e1), (s2, _) in zip(spans, spans[1:]):
        assert e1 <= s2 + 1e-6
    assert max(e for _, e in spans) <= typed.length(after) + 1e-6


def test_cut_trims_the_captions_first_without_a_ripple():
    cmds = typed.plan_cut(_word_captions(), {"start": 1.0, "end": 4.0})
    assert cmds[:3] == [
        {"op": "trimClip", "clipId": "k0", "edge": "end", "delta": -0.3, "ripple": False},
        {"op": "removeClips", "clipIds": ["k1"], "ripple": False},
        {"op": "trimClip", "clipId": "k2", "edge": "start", "delta": 1.0, "ripple": False},
    ]
    assert all(c["op"] == "splitClips" or c["ripple"] for c in cmds[3:])
    over = typed.plan_cut(_word_captions(), {"start": 3.2, "end": 3.8})
    assert over[0] == {"op": "trimClip", "clipId": "k2", "edge": "end", "delta": -0.6, "ripple": False}


def test_cut_cases_on_a_plain_clip_from_the_last_piece_first():
    doc = docs.plain()
    cmds = typed.plan_cut(doc, {"start": 3, "end": 12})
    assert [c["op"] for c in cmds] == ["trimClip", "removeClips", "trimClip"]
    assert cmds[0] == {"op": "trimClip", "clipId": "p3", "edge": "start", "delta": 2.0, "ripple": True}
    assert cmds[1] == {"op": "removeClips", "clipIds": ["p2"], "ripple": True}
    assert cmds[2] == {"op": "trimClip", "clipId": "p1", "edge": "end", "delta": -2.0, "ripple": True}
    inside = typed.plan_cut(doc, {"start": 6, "end": 8})
    assert inside == [{"op": "splitClips", "clipIds": ["p2"], "time": 8.0},
                      {"op": "trimClip", "clipId": "p2", "edge": "end", "delta": -2.0, "ripple": True}]
    assert typed.length(docs.run(doc, inside)) == pytest.approx(14.0)


@pytest.mark.parametrize("args, said", [
    ({"start": 0, "end": 16}, "the whole clip"),
    ({"start": 3, "end": 3.01}, "less than one frame"),
    ({"start": 5, "end": 2}, "the start first"),
    ({"start": "x", "end": 2}, "number of seconds"),
])
def test_cut_refusals(args, said):
    with pytest.raises(typed.Bad, match=said):
        typed.plan_cut(docs.plain(), args)


def test_a_cut_that_did_not_land_is_reported():
    doc = docs.plain()
    assert typed.verify("editor_cut", doc, doc, {"start": 0, "end": 1})[1] == "nothing in the project changed"
    wrong = docs.run(doc, typed.plan_cut(doc, {"start": 0, "end": 2}))
    assert "shorter instead of 1.00 s" in typed.verify("editor_cut", doc, wrong, {"start": 0, "end": 1})[1]


# ---- captions --------------------------------------------------------------------------------------------

def test_linked_captions_change_through_one_caption_and_keep_their_words():
    doc = docs.gaming()
    cmds = typed.plan_captions(doc, {"color": "yellow", "size": "bigger"})
    assert len(cmds) == 1 and cmds[0]["clipId"] == "k1"
    style = cmds[0]["patch"]["text"]
    assert style["color"] == "#ffd400" and style["fontSize"] == 0.06 and style["content"] == "line 1"
    after = docs.run(doc, cmds)
    said, differs = typed.verify("editor_captions", doc, after, {"color": "yellow", "size": "bigger"})
    assert differs is None and "yellow" in said
    assert [c["text"]["content"] for c in typed.captions(after)] == ["line 1", "line 2", "line 3", "line 4"]


def test_captions_hide_place_and_none():
    doc = docs.gaming()
    assert typed.plan_captions(doc, {"hide": True}) == [
        {"op": "setTrackFlag", "trackId": "tc", "flag": "visible", "value": False}]
    assert typed.plan_captions(doc, {"place": "top"}) == [{"op": "setClipTransform", "clipId": "k1", "offsetY": -0.35}]
    with pytest.raises(typed.Bad, match="no captions"):
        typed.plan_captions(docs.plain(), {"color": "red"})
    with pytest.raises(typed.Bad, match="say what to change"):
        typed.plan_captions(doc, {})


def test_unlinked_captions_found_from_the_record_change_one_by_one():
    doc = docs.gaming()
    for c in typed.active(doc)["clips"]:
        c.pop("kittyLookLink", None)
    manifest = {"captions": {"follow": {"lines": [{"start": 0.0, "end": 4.0, "text": "line 1"}]}}}
    cmds = typed.plan_captions(doc, {"color": "red"}, manifest)
    assert [c["clipId"] for c in cmds] == ["k1", "k2", "k3", "k4"]
    assert [c["patch"]["text"]["content"] for c in cmds] == ["line 1", "line 2", "line 3", "line 4"]


# ---- sound -------------------------------------------------------------------------------------------------

def test_volume_mute_and_percent():
    doc = docs.gaming()
    assert typed.music_lanes(doc) == ["tm"]
    assert typed.plan_volume(doc, {"what": "music", "level": "mute"}) == [
        {"op": "setTrackFlag", "trackId": "tm", "flag": "muted", "value": True}]
    assert typed.plan_volume(doc, {"what": "video", "level": "mute"}) == [
        {"op": "setTrackFlag", "trackId": "tg", "flag": "muted", "value": True}]
    cmds = typed.plan_volume(doc, {"what": "music", "level": "30%"})
    assert cmds == [{"op": "updateClip", "clipId": "a1", "patch": {"volume": 0.3}}]
    with pytest.raises(typed.Bad, match="no music"):
        typed.plan_volume(docs.plain(), {"what": "music", "level": "mute"})
    with pytest.raises(typed.Bad, match="percent from 0 to 200"):
        typed.plan_volume(doc, {"what": "music", "level": "loud"})
    for c in [*typed.plan_volume(doc, {"what": "all", "level": "50"})]:
        ops.check(c)
