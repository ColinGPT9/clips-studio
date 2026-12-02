"""Shared test documents and a small model of Concat's commands for the K6
tests (typed edits from AI Chat). Not a test module itself."""

from __future__ import annotations

import copy
import itertools


def text_clip(cid, track, start, duration, words, *, color="#ffffff", size=0.05, offset_y=0.0, look=None):
    clip = {"id": cid, "trackId": track, "mediaId": "", "kind": "text", "name": words, "start": start,
            "duration": duration, "sourceStart": 0.0, "volume": 1.0, "offsetY": offset_y,
            "text": {"content": words, "fontFamily": "Inter", "fontSize": size, "color": color, "strokeWidth": 0.0}}
    if look:
        clip["kittyLookLink"] = look
    return clip


def piece(cid, track, start, duration, media="m1", link=None, kind="video", source=None):
    clip = {"id": cid, "trackId": track, "mediaId": media, "kind": kind, "name": "v", "start": start,
            "duration": duration, "sourceStart": start if source is None else source, "volume": 1.0}
    if link:
        clip["kittyTimeLink"] = link
    return clip


def gaming(tabs: int = 1) -> dict:
    """A 20 s gaming clip: gameplay, webcam and game UI lanes in two linked
    columns, four captions (look-linked), the title "GG WP" 2-5 s, a hook
    at 0 s and music for the whole clip."""
    tracks = [{"id": "tc", "visible": True, "muted": False}, {"id": "tt", "visible": True, "muted": False},
              {"id": "tu", "visible": True, "muted": False, "kittyRole": "ui"},
              {"id": "tw", "visible": True, "muted": False, "kittyRole": "cam"},
              {"id": "tg", "visible": True, "muted": False, "kittyRole": "game"},
              {"id": "tm", "visible": True, "muted": False}]
    clips = []
    for lane, prefix in (("tg", "g"), ("tw", "w"), ("tu", "u")):
        clips.append(piece(f"{prefix}1", lane, 0.0, 10.0, link="L1"))
        clips.append(piece(f"{prefix}2", lane, 10.0, 10.0, link="L2"))
    for i, (a, b) in enumerate(((0.0, 4.0), (4.0, 9.0), (9.0, 14.0), (14.0, 20.0)), 1):
        clips.append(text_clip(f"k{i}", "tc", a, b - a, f"line {i}", offset_y=0.35, look="captions"))
    clips.append(text_clip("h1", "tt", 0.0, 1.5, "wait for it", color="#ffd400", offset_y=-0.35))
    clips.append(text_clip("t1", "tt", 2.0, 3.0, "GG WP", offset_y=-0.35))
    clips.append(piece("a1", "tm", 0.0, 20.0, media="m2", kind="audio"))
    timelines = [{"id": "tl1", "name": "English", "video": {"width": 1080, "height": 1920, "rateNum": 30,
                                                             "rateDen": 1}, "tracks": tracks, "clips": clips}]
    for n in range(1, tabs):
        other = copy.deepcopy(timelines[0])
        other["id"], other["name"] = f"tl{n + 1}", "Spanish"
        timelines.append(other)
    return {"media": [{"id": "m1", "path": "D:/x/clip.mp4", "name": "clip.mp4", "kind": "video"},
                      {"id": "m2", "path": "D:/x/song.mp3", "name": "song.mp3", "kind": "audio"}],
            "timelines": timelines, "activeTimelineId": "tl1"}


def plain() -> dict:
    """A talking clip: one video lane in three pieces, no captions, no music."""
    tracks = [{"id": "t1", "visible": True, "muted": False}, {"id": "t2", "visible": True, "muted": False}]
    clips = [piece("p1", "t2", 0.0, 5.0), piece("p2", "t2", 5.0, 5.0, source=8.0), piece("p3", "t2", 10.0, 6.0)]
    return {"media": [{"id": "m1", "path": "D:/x/a.mp4", "name": "a.mp4", "kind": "video"}],
            "timelines": [{"id": "tl1", "name": "Timeline 1", "video": {"width": 1080, "height": 1920,
                                                                         "rateNum": 30, "rateDen": 1},
                           "tracks": tracks, "clips": clips}], "activeTimelineId": "tl1"}


# ---- a small model of the commands the planners send -----------------------------------------------

_ids = itertools.count(900)


def _tl(doc):
    return next(t for t in doc["timelines"] if t["id"] == doc["activeTimelineId"])


def _by(doc, cid):
    return next((c for c in _tl(doc)["clips"] if c["id"] == cid), None)


def _linked(doc, cid, key="kittyTimeLink"):
    clip = _by(doc, cid)
    if clip is None:
        return []
    link = clip.get(key)
    if not link:
        return [cid]
    return [c["id"] for c in _tl(doc)["clips"] if c.get(key) == link]


def _ripple(doc, lane, after, by):
    for c in _tl(doc)["clips"]:
        if c["trackId"] == lane and c["start"] >= after - 1e-9:
            c["start"] = round(c["start"] - by, 6)


def _follow_main(doc, lane, span, held):
    """The main lane's linkage (commands/clips.rs follow_main) after a
    ripple took `span` out of `lane`: a title wholly inside it goes, every
    clip of another lane, not held, that starts after the span's start
    moves back by what went before it. A title that crosses an edge keeps
    its length, as in the editor."""
    from kitty_editor import typed

    if lane != typed.main_lane(doc):
        return
    a, b = span
    tl = _tl(doc)
    tl["clips"] = [c for c in tl["clips"] if not (
        c["trackId"] != lane and c["trackId"] not in held and c.get("kind") == "text"
        and c["start"] >= a - 1e-6 and c["start"] + c["duration"] <= b + 1e-6)]
    for c in tl["clips"]:
        if c["trackId"] != lane and c["trackId"] not in held and a < c["start"]:
            c["start"] = round(max(0.0, c["start"] - (min(b, c["start"]) - a)), 6)


def apply(doc: dict, command: dict) -> dict:
    """Concat's effect, roughly: links followed for removes, trims and
    splits (every section of the column), and the main lane's ripple moving
    the other lanes the way the editor's linkage does."""
    op = command["op"]
    tl = _tl(doc)
    if op == "batch":
        for one in command["commands"]:
            apply(doc, one)
    elif op == "addTextClip":
        tl["clips"].append({**text_clip(f"c{next(_ids)}", "tt", command["start"], command["duration"],
                                        command["style"]["content"], offset_y=command.get("offsetY", 0.0)),
                            "text": dict(command["style"])})
    elif op == "removeClips":
        for cid in command["clipIds"]:
            members = _linked(doc, cid)
            held = {_by(doc, one)["trackId"] for one in members}
            for one in members:
                clip = _by(doc, one)
                tl["clips"].remove(clip)
                if command.get("ripple"):
                    _ripple(doc, clip["trackId"], clip["start"] + clip["duration"], clip["duration"])
                    _follow_main(doc, clip["trackId"], (clip["start"], clip["start"] + clip["duration"]), held)
    elif op == "trimClip":
        members = _linked(doc, command["clipId"])
        held = {_by(doc, one)["trackId"] for one in members}
        for one in members:
            clip = _by(doc, one)
            d = command["delta"]
            if command["edge"] == "end":
                end = clip["start"] + clip["duration"]
                clip["duration"] = round(clip["duration"] + d, 6)
                if command.get("ripple"):
                    _ripple(doc, clip["trackId"], end, -d)
                    if d < 0:
                        _follow_main(doc, clip["trackId"], (end + d, end), held)
            else:
                end = clip["start"] + clip["duration"]
                clip["duration"] = round(clip["duration"] - d, 6)
                clip["sourceStart"] = clip.get("sourceStart", 0.0) + d
                if command.get("ripple"):
                    _ripple(doc, clip["trackId"], end, d)
                    if d > 0:
                        _follow_main(doc, clip["trackId"], (clip["start"], clip["start"] + d), held)
                else:
                    clip["start"] = round(clip["start"] + d, 6)
    elif op == "splitClips":
        t = command["time"]
        for cid in command["clipIds"]:
            for one in _linked(doc, cid):
                clip = _by(doc, one)
                if not clip["start"] < t < clip["start"] + clip["duration"]:
                    continue
                tail = copy.deepcopy(clip)
                tail["id"] = f"c{next(_ids)}"
                tail["start"] = t
                tail["duration"] = round(clip["start"] + clip["duration"] - t, 6)
                tail["sourceStart"] = clip["sourceStart"] + (t - clip["start"])
                if tail.get("kittyTimeLink"):
                    tail["kittyTimeLink"] = clip["kittyTimeLink"] + "b"
                clip["duration"] = round(t - clip["start"], 6)
                tl["clips"].append(tail)
    elif op == "updateClip":
        targets = _linked(doc, command["clipId"], "kittyLookLink") if "text" in command["patch"] else \
            [command["clipId"]]
        for one in targets:
            clip = _by(doc, one)
            patch = dict(command["patch"])
            if "text" in patch:
                style = dict(patch.pop("text"))
                if one != command["clipId"]:
                    style["content"] = clip["text"]["content"]
                clip["text"] = style
            clip.update(patch)
    elif op == "setClipTransform":
        for one in _linked(doc, command["clipId"], "kittyLookLink"):
            _by(doc, one).update({k: v for k, v in command.items() if k in ("offsetY", "offsetX", "scale")})
    elif op == "setTrackFlag":
        track = next(t for t in tl["tracks"] if t["id"] == command["trackId"])
        track[command["flag"]] = command["value"]
    elif op == "moveClips":
        for move in command["moves"]:
            _by(doc, move["clipId"]).update(start=move["start"], trackId=move["trackId"])
    else:
        raise AssertionError(f"not modelled: {op}")
    return doc


def run(doc: dict, commands: list) -> dict:
    out = copy.deepcopy(doc)
    for c in commands:
        apply(out, c)
    return out
