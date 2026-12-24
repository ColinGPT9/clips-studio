"""A tracked clip opened as the ORIGINAL wide video, placed where the auto
clip had it, one camera shot at a time (editor suite step RF).

Until now the editor opened such a clip as its finished 9:16 base video, so
what the crop left out was gone. Here the clip's stretch of the source goes
on the main lane at the 9:16 Fill size, cut at each camera shot, and each
piece is placed where the tracker's crop was: one offsetX, or offsetX keys
where the auto clip panned inside a shot. The tracker's crop is read back
from the clip's own file (kitty_editor/fastbase.py framing, the read the
fast base makes, with no render). The camera shots are where that crop
snaps: the tracker's pan is held to 0.30 frame widths a second, so a move
of more than fastbase.JUMP between two keys is a cut.

Each placed piece carries one clip key, KEY ("kittyReframe"), that the
editor fork (studio/reframe.rs) reads: dragging a tagged piece slides it
left or right, clamped to the source's edges, with the parts outside the
frame shown faded; every piece of the same shot moves together, the auto
keys go, and "Automatic framing" puts them back from the key's `auto`.
Untagged clips, and editors without the fork's change, behave as before.

The same key is put on:
- the two boxes ("Two boxes" in Layout...): two crops of
  the source, one above the other, each sliding inside its box;
- a gaming clip's sections with a crop (KG), sliding inside their boxes;
- Center (one still crop).

The two boxes' crops are video/two_people.py's, which the Two people clips
are made with. `_merge_short_scenes` is MIT-licensed helper code; its licence
text is licences/MIT-reframe-helpers.txt.

Standard library only when imported (kitty_editor/__init__.py); the rest of
the app is imported inside functions.
"""

from __future__ import annotations

import copy
import json
import os
import subprocess
from pathlib import Path

KEY = "kittyReframe"
VERSION = 1
MIN_SHOT = 0.4                  # s: a shorter shot joins its neighbour
SIMPLIFY_PX = 1.0               # source px a dropped key may be off the tracker's path
KEY_EPSILON = 0.002             # concat-project model.rs: two keys closer than this are one
LINEAR = [0.0, 0.0, 1.0, 1.0]   # KeyEase::LINEAR
CACHE = "reframe.json"
READ = 2                        # the read-back's version, in the kept framing's stamp (2: animations' frames skipped)
TOP_BOX = (0, 0, 1080, 960)     # the two boxes on the 1080x1920 Short
BOTTOM_BOX = (0, 960, 1080, 960)
BOX_ROLES = ("picture", "picture2")
SECTION_ROLES = ("game", "cam", "cam2", "ui")
HIDDEN = 0.001                  # a crop hiding less than this share of a side hides nothing


class NotReframed(Exception):
    """The clip can't be opened from the source this way: it opens as
    before, from its framed base video."""


def _rate(fps) -> float:
    num, _, den = str(fps).partition("/")
    return float(num) / float(den or 1)


# ---- which clips --------------------------------------------------------------------------

def candidate(opts: dict, config: dict, clip_path) -> bool:
    """Whether a clip may open from the source, placed by its own framing:
    a 9:16 clip framed by the tracker's crop (fastbase.plain_layout: no
    gaming, podcast, sport, Vertical Live, Longform, edit of its own), with
    no colour look (the editor can't make it yet), and its file at hand.
    Whether its framing can be read is found out by framing_for."""
    from kitty_editor import fastbase

    if not clip_path or not Path(str(clip_path)).is_file():
        return False
    if not fastbase.plain_layout(opts, config):
        return False
    return _no_look(opts, config)


def framing_for(row, opts: dict, config: dict, source, clip_file, home, progress=None, compute: bool = True) -> dict:
    """The clip's framing (fastbase.framing) and its camera shots, kept in
    <home>/reframe.json for as long as the clip's file and window are the
    same: {"v", "layout", "src", "crop_w", "fps", "start", "seconds",
    "frames", "keys", "shots", "lead", "stamp"}. Frame f of the framing is
    at the editor's source time start - lead + f / fps. Raises NotReframed when it can't be
    read (or, with compute False, when none is kept)."""
    from kitty_editor import fastbase, registry

    start, length = fastbase.window(row, opts, config)
    stamp = {"v": VERSION, "read": READ, "file": registry.stamp(clip_file) if clip_file else None,
             "window": [round(float(start), 3), round(float(length), 3)]}
    cache = Path(home) / CACHE
    try:
        kept = json.loads(cache.read_text(encoding="utf-8"))
        if isinstance(kept, dict) and kept.get("stamp") == stamp and kept.get("keys") and kept.get("shots"):
            return kept
    except (OSError, ValueError):
        pass
    if not compute or clip_file is None:
        raise NotReframed("no framing kept")
    try:
        found = fastbase.framing(row, opts, config, Path(source), Path(clip_file), Path(home) / "work-reframe",
                                 progress=progress)
    except Exception as e:      # whatever goes wrong, the clip still opens as before
        print(f"      Editor: reading the clip's framing failed ({type(e).__name__}: {e})")
        found = None
    if found is None:
        raise NotReframed("the clip's framing can't be read back")
    if found.get("vf_extra"):
        raise NotReframed("the clip has a colour look")
    found.pop("vf_extra", None)
    found["v"] = VERSION
    found["lead"] = lead(source)
    found["shots"] = shots_from_keys(found["keys"], found["frames"], found["src"][0], found["fps"])
    found["stamp"] = stamp
    cache.parent.mkdir(parents=True, exist_ok=True)
    temp = cache.with_name(cache.name + ".tmp")
    temp.write_text(json.dumps(found), encoding="utf-8")
    os.replace(temp, cache)
    return found


def lead(source) -> float:
    """How far the source's first picture is from its start, in seconds
    (the video stream's start time less the file's). FFmpeg's -ss, with
    which the clip was cut and its framing read, counts from the file's
    start; the editor counts a source's time from its first picture. 0 when
    it can't be told."""
    from core.binaries import ffprobe

    try:
        done = subprocess.run([ffprobe(), "-v", "error", "-select_streams", "v:0", "-show_entries",
                               "stream=start_time:format=start_time", "-of", "json", str(source)],
                              capture_output=True, text=True, timeout=60,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        found = json.loads(done.stdout or "{}")
        stream = float(((found.get("streams") or [{}])[0]).get("start_time") or 0.0)
        whole = float((found.get("format") or {}).get("start_time") or 0.0)
    except Exception:       # no FFprobe, an unreadable file: as if none
        return 0.0
    return round(max(0.0, min(1.0, stream - whole)), 6)


def _clock(framing: dict) -> float:
    """The editor's source time of the framing's frame 0 (lead)."""
    return float(framing["start"]) - float(framing.get("lead") or 0.0)


# ---- camera shots -------------------------------------------------------------------------

def _merge_short_scenes(bounds, fps, min_sec):
    # MIT-licensed helper code; licence text: licences/MIT-reframe-helpers.txt.
    """Absorb scenes shorter than min_sec into a neighbor. Ultra-short scenes
    cause camera-snap bursts and starve the per-scene strategy sampling."""
    if len(bounds) <= 1 or min_sec <= 0:
        return bounds
    min_frames = max(1, int(round(min_sec * float(fps))))

    merged = []
    for s, e in bounds:
        if merged and (e - s) < min_frames:
            merged[-1] = (merged[-1][0], e)
        else:
            merged.append((s, e))
    # The first scene can still be short — fold it into the one after it.
    if len(merged) > 1 and (merged[0][1] - merged[0][0]) < min_frames:
        merged[1] = (merged[0][0], merged[1][1])
        merged.pop(0)
    return merged


def shots_from_keys(keys, frames: int, src_w: int, fps) -> list[list[int]]:
    """The camera shots of a clip, [first frame, end frame) each: a cut
    where the crop moves more than fastbase.JUMP of the source's width from
    one key to the next (on the later key's frame), and a shot shorter than
    MIN_SHOT joined to its neighbour."""
    from kitty_editor.fastbase import JUMP

    jump = JUMP * float(src_w)
    cuts = [int(keys[i][0]) for i in range(1, len(keys)) if abs(float(keys[i][1]) - float(keys[i - 1][1])) > jump]
    edges = [0, *[c for c in cuts if 0 < c < frames], int(frames)]
    bounds = [(a, b) for a, b in zip(edges, edges[1:]) if b > a] or [(0, max(1, int(frames)))]
    return [[int(a), int(b)] for a, b in _merge_short_scenes(bounds, _rate(fps), MIN_SHOT)]


def simplify(points, tol: float = SIMPLIFY_PX) -> list[tuple[float, float]]:
    """The fewest of `points` ((frame, x), by frame) whose straight lines
    stay within `tol` of every point (Ramer-Douglas-Peucker, measured along
    x): a still path is one point, a steady pan two."""
    pts = [(float(f), float(x)) for f, x in points]
    if not pts:
        return []
    xs = [x for _, x in pts]
    if max(xs) - min(xs) <= 2 * tol:
        return [(pts[0][0], (max(xs) + min(xs)) / 2)]
    keep = {0, len(pts) - 1}
    todo = [(0, len(pts) - 1)]
    while todo:
        a, b = todo.pop()
        (fa, xa), (fb, xb) = pts[a], pts[b]
        worst, at = -1.0, None
        for i in range(a + 1, b):
            f, x = pts[i]
            line = xa if fb == fa else xa + (xb - xa) * (f - fa) / (fb - fa)
            off = abs(x - line)
            if off > worst:
                worst, at = off, i
        if at is not None and worst > tol:
            keep.add(at)
            todo += [(a, at), (at, b)]
    return [pts[i] for i in sorted(keep)]


# ---- the single box ---------------------------------------------------------------------

def _layout(name: str, src_w: int, src_h: int):
    from kitty_editor import fastbase

    found = [lay for lay in fastbase.layouts(src_w, src_h) if lay.name == name]
    if not found:
        raise NotReframed(f"no {name} layout for this video")
    return found[0]


def _screen_scale(name: str, src_w: int, src_h: int) -> tuple[float, float]:
    """Screen px per source px across and down, as video/cropper lays the
    crop out: the 9:16 crop (606 px of a 1080 px tall source, an even width)
    scaled to 1080x1920, a hair wider than tall; the 4:5 crop to the Short's
    width."""
    from kitty_editor import fastbase

    lay = _layout(name, src_w, src_h)
    across = fastbase.OUT_W / lay.crop_w
    return across, (fastbase.OUT_H / src_h if name == "full" else lay.height / src_h)


def placement(layout: str, src_w: int, src_h: int) -> dict:
    """The editor's numbers for the whole source shown as the clip's layout
    shows its crop: {"scale", "stretchX", "offsetY", "background"} (offsetX
    per shot). stretchX is the clip's own few thousandths wider (1.002475 for
    606 px of 1080), measured to bring the editor's picture closer to it."""
    from kitty_editor import fastbase, sections

    across, down = _screen_scale(layout, src_w, src_h)
    fit = min(fastbase.OUT_W / src_w, fastbase.OUT_H / src_h)       # the editor's contain fit
    numbers = {"scale": round(down / fit, 6), "stretchX": round(across / down, 6)}
    if layout == "full":
        return {**numbers, "offsetY": 0.0, "background": None}
    lay = _layout(layout, src_w, src_h)
    middle = fastbase.FACE_TOP + lay.height / 2
    return {**numbers, "offsetY": round((middle - fastbase.OUT_H / 2) / fastbase.OUT_H, 6),
            "background": dict(sections.BLUR)}


def _overhang(layout: str, src_w: int, src_h: int) -> float:
    """How far the picture may move either way and still fill the frame's
    width, in frame widths (the fork's clamp)."""
    from kitty_editor import fastbase

    across, _down = _screen_scale(layout, src_w, src_h)
    return max(0.0, (src_w * across / fastbase.OUT_W - 1) / 2)


def offset_x(x_left: float, layout: str, src_w: int, src_h: int) -> float:
    """The offsetX that puts the source's crop starting at x_left (px) in
    the middle of the frame: 0 for a centred crop, held to the picture's
    edges."""
    from kitty_editor import fastbase

    lay = _layout(layout, src_w, src_h)
    across, _down = _screen_scale(layout, src_w, src_h)
    value = (src_w / 2 - float(x_left) - lay.crop_w / 2) * across / fastbase.OUT_W
    half = _overhang(layout, src_w, src_h)
    return round(max(-half, min(half, value)), 6)


def lane_specs(framing: dict) -> list[dict]:
    """The picture lanes for a framing: the one box (its offsetX per shot is
    put by tag), or the two boxes when the framing has them."""
    from kitty_editor import sections

    w, h = (int(v) for v in framing["src"])
    if framing.get("boxes"):
        return box_specs(w, h)
    p = placement(framing["layout"], w, h)
    return [sections._lane("picture", {"crop": None, "scale": p["scale"], "offsetX": 0.0, "offsetY": p["offsetY"],
                                       "stretchY": 1.0, "masks": []}, background=p["background"],
                           stretchX=p["stretchX"])]


# ---- the two boxes -------------------------------------------------------------------------

def box_specs(src_w: int, src_h: int) -> list[dict]:
    """The two boxes' lanes: "picture" on top (with the sound), "picture2"
    below (muted, as every copy lane), each a crop of the source filling its
    half. The crop each shot shows is put by tag; these start a third
    and two thirds across."""
    from kitty_editor import sections
    from video.two_people import split_geometry

    out = []
    for role, rect, share, name in (("picture", TOP_BOX, 0.3, "Top box"), ("picture2", BOTTOM_BOX, 0.7, "Bottom box")):
        w, h, x, y, _half = split_geometry(src_w, src_h, 1080, 1920, (src_w * share, src_h / 2))
        out.append(sections._lane(role, sections.place_box((x, y, w, h), rect, src_w, src_h), name=name))
    return out


def _still(source, at: float, out: Path) -> bool:
    """One frame of the source at `at` seconds as a picture file."""
    from core.binaries import ffmpeg

    out.parent.mkdir(parents=True, exist_ok=True)
    try:
        done = subprocess.run([ffmpeg(), "-v", "error", "-y", "-ss", f"{max(0.0, at):.3f}", "-i", str(source),
                               "-frames:v", "1", "-q:v", "2", str(out)], capture_output=True, timeout=60,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0 and out.is_file()


def _x_at(keys, frame: float) -> float | None:
    """The crop's left edge (px) at a frame, the keys joined by lines."""
    if not keys:
        return None
    if frame <= keys[0][0]:
        return float(keys[0][1])
    for (fa, xa), (fb, xb) in zip(keys, keys[1:]):
        if fa <= frame <= fb:
            return float(xa) if fb == fa else float(xa) + (float(xb) - float(xa)) * (frame - fa) / (fb - fa)
    return float(keys[-1][1])


def people_per_shot(source, framing: dict | None, *, start: float, length: float, fps, size: tuple, home,
                    detector: str = "yolov8n-pose.pt", progress=None) -> dict:
    """A framing with the two boxes of each shot: the shots of `framing`
    (the clip's, when it has one) or one shot for the whole window, and in
    each the people on its middle frame (gaming.detect.people_on)."""
    from video.two_people import boxes_for

    w, h = (int(v) for v in size)
    rate = _rate(fps)
    if framing:
        out = copy.deepcopy(framing)
    else:
        frames = max(1, round(float(length) * rate))
        out = {"v": VERSION, "layout": "full", "src": [w, h], "fps": str(fps), "start": float(start),
               "seconds": float(length), "frames": frames, "keys": [], "shots": [[0, frames]]}
    boxes = []
    shots = out["shots"]
    for n, (f0, f1) in enumerate(shots):
        middle = (f0 + f1) / 2
        still = Path(home) / "layout" / f"shot-{n}.jpg"
        people: list = []
        if _still(source, float(out["start"]) + middle / rate, still):
            try:
                from gaming import detect

                people = detect.people_on(still, detector).get("people") or []
            except Exception as e:      # framed the default way instead
                print(f"      Editor: couldn't look for the people in shot {n + 1} ({type(e).__name__}: {e})")
        x = _x_at(out.get("keys") or [], middle)
        crop_w = out.get("crop_w")
        fallback = None if x is None or not crop_w else x + float(crop_w) / 2
        boxes.append(boxes_for(people, w, h, fallback))
        if progress is not None:
            progress((n + 1) / len(shots))
    out["boxes"] = boxes
    return out


def _two_people(row, opts: dict, config: dict, source, home, *, size: tuple, start: float, length: float,
                fps) -> dict | None:
    """The framing of a clip made with Two people, from the record saved with
    it, so the editor's boxes are the clip's own: its shots, each with two
    boxes or None for one framed as Auto. A clip with an edit of its own (its
    record is on the cut clip's clock), or whose window has changed since, is
    looked at again over its stretch of the source. None for a clip not made
    this way, and when nobody is found this time."""
    from core import modes

    if not modes.shows_two_people(opts):
        return None
    record = opts["two_people"]
    rate = float(record.get("fps") or 0) or _rate(fps)
    if (opts.get("edit") or [int(v) for v in record.get("src") or ()] != [int(v) for v in size]
            or abs(float(record.get("frames") or 0) / rate - float(length)) > 0.5
            or abs(float(record.get("start", start)) - float(start)) > 0.05):
        record = _look_again(source, config, home, start, length)
        if record is None:
            return None
        rate = float(record["fps"])
    out = copy.deepcopy(record)
    near = abs(rate - _rate(fps)) < 0.01
    out.update(fps=str(fps) if near else str(rate), start=float(start), lead=lead(source),
               seconds=round(out["frames"] / rate, 3))
    return out


def _no_look(opts: dict, config: dict) -> bool:
    """No colour look on the clip: the editor can't make one yet."""
    from video.filters import combined_chain

    return combined_chain(opts.get("filter") or (config.get("clips") or {}).get("filter") or "none",
                          opts.get("adjust")) == ""


def auto_of_two_people(opts: dict, config: dict) -> bool:
    """Whether Auto on this clip can come from its Two people record: its
    file has the boxes, so Auto's crop can't be read back from it."""
    from core import modes

    return modes.shows_two_people(opts) and _no_look(opts, config)


def _as_auto(record: dict) -> dict:
    """A Two people record as Auto alone: every shot framed as Auto."""
    out = {k: v for k, v in record.items() if k not in ("auto", "captions_y")}
    return {**out, **copy.deepcopy(record["auto"]), "boxes": [None] * len(record["auto"]["shots"])}


def _look_again(source, config: dict, home, start: float, length: float) -> dict | None:
    """video/two_people.py's record for a stretch of the source."""
    from core.models import ClipCandidate
    from core.paths import discard
    from video import cuts, two_people
    from video.cutter import cut_clip

    tracking = config.get("tracking") or {}
    piece = Path(home) / "work-reframe" / "two-people.mp4"
    piece.parent.mkdir(parents=True, exist_ok=True)
    try:
        cut_clip(Path(source), ClipCandidate(start=float(start), end=float(start) + float(length), score=0), piece)
        return two_people.analyze(piece, model_name=tracking.get("detector") or "yolov8n-pose.pt",
                                  sample_fps=float(tracking.get("sample_fps") or 8.0),
                                  shot_aware=cuts.shot_aware_on(tracking),
                                  no_subject=tracking.get("shot_aware_no_subject", "center")).get("two_people")
    except Exception as e:      # the boxes are looked for the editor's own way instead
        print(f"      Editor: couldn't look for the two people again ({type(e).__name__}: {e})")
        return None
    finally:
        discard(piece)


# ---- what a clip or a Layout change uses -------------------------------------------------------

def prepare(kind: str, row, opts: dict, config: dict, source, home, *, size: tuple, start: float, length: float,
            fps, progress=None) -> tuple[list, dict]:
    """The lanes and the framing for "track" (Auto, from the source) or
    "two_boxes": (lanes, framing). Raises NotReframed for a track clip whose
    framing can't be read (it opens or changes as before)."""
    from core import modes

    path = row["path"] if "path" in row.keys() else None
    clip_file = Path(path) if path else None
    if kind == "track" and modes.shows_two_people(opts):
        made = _two_people(row, opts, config, source, home, size=size, start=start, length=length, fps=fps) \
            if auto_of_two_people(opts, config) else None
        if made is None or not made.get("auto"):
            raise NotReframed("the clip's Two people record has no Auto framing")
        framing = _as_auto(made)
        # One lane: every shot is Auto's, so nothing goes in the bottom box.
        return [{**box_specs(*size)[0], "name": ""}], framing
    if kind == "track":
        framing = framing_for(row, opts, config, source, clip_file, home, progress=progress)
        return lane_specs(framing), framing
    made = _two_people(row, opts, config, source, home, size=size, start=start, length=length, fps=fps)
    if made is not None:
        return lane_specs(made), made
    try:
        kept = framing_for(row, opts, config, source, clip_file, home, compute=False) \
            if candidate(opts, config, clip_file) else None
    except NotReframed:
        kept = None
    detector = (config.get("tracking") or {}).get("detector") or "yolov8n-pose.pt"
    framing = people_per_shot(source, kept, start=start, length=length, fps=fps, size=size, home=home,
                              detector=detector, progress=progress)
    return lane_specs(framing), framing


# ---- the project file --------------------------------------------------------------------------

def _cut_keys(keys: list, length: float, at: float) -> tuple[list, list]:
    """A clip's keys (fractions of `length`) for its two halves cut `at`
    seconds in, with a key on each side of the cut where a property had keys
    on both sides (its value there, by a straight line)."""
    head, tail = [], []
    props: dict = {}
    for k in keys:
        if isinstance(k, dict) and "at" in k:
            props.setdefault(k.get("property"), []).append(k)
    for prop, ks in props.items():
        ks = sorted(ks, key=lambda k: float(k["at"]))
        times = [float(k["at"]) * length for k in ks]
        before = [(t, k) for t, k in zip(times, ks) if t < at - 1e-9]
        after = [(t, k) for t, k in zip(times, ks) if t > at + 1e-9]
        on = [k for t, k in zip(times, ks) if abs(t - at) <= 1e-9]
        middle = None
        if on:
            middle = on[0]
        elif before and after:
            (ta, ka), (tb, kb) = before[-1], after[0]
            value = float(ka["value"]) + (float(kb["value"]) - float(ka["value"])) * (at - ta) / (tb - ta)
            middle = {**kb, "value": round(value, 6)}
        rest = length - at
        for t, k in before:
            head.append({**k, "at": round(t / at, 6)})
        if middle is not None and before:
            head.append({**middle, "at": 1.0})
        if middle is not None and after:
            tail.append({**middle, "at": 0.0})
        for t, k in after:
            tail.append({**k, "at": round((t - at) / rest, 6)})
    return head, tail


def _cut(clip: dict, at_source: float, mint) -> tuple[dict, dict]:
    """A main lane piece split where the source reaches `at_source`."""
    from kitty_editor import sections

    speed = float(clip.get("speed") or 1.0)
    length = float(clip["duration"])
    head_len = round((at_source - float(clip.get("sourceStart") or 0.0)) / speed, 6)
    tail = copy.deepcopy(clip)
    tail["id"] = mint("c")
    tail["start"] = round(float(clip.get("start") or 0.0) + head_len, 6)
    tail["duration"] = round(length - head_len, 6)
    tail["sourceStart"] = round(at_source, 6)
    tail[sections.TIME_LINK] = tail["id"]
    clip["duration"] = head_len
    if "fadeOut" in clip:
        clip["fadeOut"] = 0.0
    if "fadeIn" in tail:
        tail["fadeIn"] = 0.0
    keys = clip.get("keys") or []
    if keys:
        head_keys, tail_keys = _cut_keys(keys, length, head_len)
        for piece, ks in ((clip, head_keys), (tail, tail_keys)):
            if ks:
                piece["keys"] = ks
            else:
                piece.pop("keys", None)
    return clip, tail


def split(project: dict, framing: dict, mint, media_ids=()) -> None:
    """The main lane's pieces of every tab cut at the framing's camera shots
    (a cut more than a frame inside a piece), in place, so each piece is in
    one shot. A piece with a speed curve is left whole. Running it again
    changes nothing."""
    from kitty_editor import sections

    rate = _rate(framing["fps"])
    start = _clock(framing)
    cuts = [start + int(s[0]) / rate for s in (framing.get("shots") or [])[1:]]
    if not cuts:
        return
    frame = 1.0 / rate
    for timeline in sections._timelines(project):
        lane = sections.main_lane(timeline, media_ids)
        if lane is None:
            continue
        out = []
        for clip in timeline.get("clips") or ():
            if (not isinstance(clip, dict) or str(clip.get("trackId")) != str(lane) or clip.get("kind") != "video"
                    or clip.get("speedCurve") or float(clip.get("speed") or 1.0) <= 0):
                out.append(clip)
                continue
            pieces = [clip]
            for at in cuts:
                last = pieces[-1]
                begin = float(last.get("sourceStart") or 0.0)
                end = begin + float(last["duration"]) * float(last.get("speed") or 1.0)
                if at - begin > frame and end - at > frame:
                    pieces[-1:] = list(_cut(last, at, mint))
            out.extend(pieces)
        timeline["clips"] = out


def _shot_of(clip: dict, framing: dict) -> int:
    rate = _rate(framing["fps"])
    middle = float(clip.get("sourceStart") or 0.0) + float(clip.get("duration") or 0.0) * float(
        clip.get("speed") or 1.0) / 2
    frame = (middle - _clock(framing)) * rate
    shots = framing.get("shots") or [[0, 1]]
    for n, (_a, b) in enumerate(shots):
        if frame < b:
            return n
    return len(shots) - 1


def _auto_keys(framing: dict, n: int) -> tuple[list, float]:
    """A shot's auto path as offsetX keys in source seconds ([] for a still
    shot), and its value when it is still."""
    w, h = (int(v) for v in framing["src"])
    f0, f1 = framing["shots"][n]
    keys = [(float(f), float(x)) for f, x in framing.get("keys") or ()]
    inside = [(f, x) for f, x in keys if f0 <= f < f1]
    if not inside:
        x = _x_at(keys, (f0 + f1) / 2)
        return [], offset_x(x if x is not None else (w - float(framing.get("crop_w") or w)) / 2,
                            framing["layout"], w, h)
    if framing.get("boxes") and f1 - 1 > inside[-1][0]:
        # A Two people clip's keys are the clip's own: the crop goes on
        # moving to the next shot's first key, so it does here too.
        inside.append((float(f1 - 1), _x_at(keys, f1 - 1)))
    path = simplify(inside)
    rate = _rate(framing["fps"])
    if len(path) == 1:
        return [], offset_x(path[0][1], framing["layout"], w, h)
    start = _clock(framing)
    return [{"t": round(start + f / rate, 6), "v": offset_x(x, framing["layout"], w, h)} for f, x in path], 0.0


def _value_at(auto: list, t: float) -> float:
    if t <= auto[0]["t"]:
        return float(auto[0]["v"])
    for a, b in zip(auto, auto[1:]):
        if a["t"] <= t <= b["t"]:
            span = b["t"] - a["t"]
            return float(a["v"]) if span <= 0 else float(a["v"]) + (float(b["v"]) - float(a["v"])) * (t - a["t"]) / span
    return float(auto[-1]["v"])


def map_keys(auto: list, source_start: float, speed: float, duration: float) -> list[dict]:
    """A shot's auto keys ({t: source seconds, v}) as one piece's offsetX
    keys (DESIGN section 1, as the fork's "Automatic framing" maps them):
    those inside the piece, and a key at each end where there are keys on
    both sides of it; two closer than the editor's KEY_EPSILON are one (the
    later wins, an end key always)."""
    if not auto or duration <= 0:
        return []
    speed = speed or 1.0
    points = [(((float(k["t"]) - source_start) / speed) / duration, float(k["v"])) for k in auto]
    out = [(min(1.0, max(0.0, a)), v, False) for a, v in points if -1e-9 <= a <= 1 + 1e-9]
    for edge in (0.0, 1.0):
        if any(abs(a - edge) <= 1e-9 for a, _v, _e in out):
            continue
        before = [p for p in points if p[0] < edge]
        after = [p for p in points if p[0] > edge]
        if before and after:
            (aa, va), (ab, vb) = before[-1], after[0]
            out.append((edge, va + (vb - va) * (edge - aa) / (ab - aa), True))
    out.sort(key=lambda p: p[0])
    kept: list = []
    for a, v, end in out:
        if kept and a - kept[-1][0] < KEY_EPSILON:
            if kept[-1][2] and not end:
                continue
            kept[-1] = (a, v, end)
        else:
            kept.append((a, v, end))
    return [{"property": "offsetX", "at": round(a, 6), "value": round(v, 6), "ease": list(LINEAR)}
            for a, v, _e in kept]


def _place_auto(clip: dict, framing: dict, n: int, shot: str) -> None:
    """A shot of a Two people clip that shows one person or none: the whole
    source placed as Auto shows it, off the top box's crop."""
    from kitty_editor import sections

    w, h = (int(v) for v in framing["src"])
    for key in ("crop", "masks", "stretchX", "stretchY", "background"):
        clip.pop(key, None)
    if framing["layout"] == "region":
        # Part of the frame at the Short's full width, on a blur of itself.
        x0, y0, x1, y1 = (float(v) for v in framing.get("region") or (0, 0, 1, 1))
        if x0 > 0 or y0 > 0 or x1 < 1 or y1 < 1:
            clip["crop"] = {"left": round(x0, 6), "top": round(y0, 6), "right": round(1 - x1, 6),
                            "bottom": round(1 - y1, 6)}
        across = sections.W_OUT / ((x1 - x0) * w)
        fit = min(across, sections.H_OUT / ((y1 - y0) * h))
        clip["scale"], clip["offsetX"], clip["offsetY"] = round(across / fit, 6), 0.0, 0.0
        clip["background"] = dict(sections.BLUR)
        _hold_tag(clip, shot)
        return
    p = placement(framing["layout"], w, h)
    if p["background"]:
        clip["background"] = p["background"]
    auto, value = _auto_keys(framing, n)
    _place_offset(clip, p["scale"], p["offsetY"], value, auto, shot, p["stretchX"])


def caption_rows(opts: dict, config: dict, *, gaming: dict | None = None, heads: dict | None = None,
                 framing: dict | None = None, size: tuple = ()) -> dict | None:
    """Where the app puts a clip's captions in a layout, as the editor's rows
    (offsetY): {"row": the layout's own place for them (Dual blur's band,
    between a Two people clip's boxes) or the usual one, "usual": the usual
    one, "ours": the rows the clip's own captions are at when nobody moved
    them}. None when a person chose their place."""
    from video.caption_presets import look, normalize, placed_by_app

    style = normalize(opts.get("caption_style") or (config.get("clips") or {}).get("caption_style"))
    ours = []
    if placed_by_app(opts):
        ours, style = [look(style)["offsetY"]], {**style, "y": None}
    elif "captions_placed" in opts:
        return None                     # put back at the bottom by a person
    if style["position"] != "bottom" or style.get("y") is not None:
        return None
    usual = look(style)["offsetY"]
    y = (framing or {}).get("captions_y")
    if gaming is not None:
        from gaming import layout

        y = layout.caption_y(layout.plan(*size, gaming, heads or {}))
    return {"row": usual if y is None else look({**style, "y": y})["offsetY"], "usual": usual, "ours": [*ours, usual]}


def place_captions(timeline: dict, rows: dict | None, framing: dict | None, captions, media_ids) -> int:
    """The captions still where the app put them moved to where the layout
    wants them: in a Two people clip's shots framed as Auto the usual place,
    else the layout's own. One a person moved stays. How many moved."""
    from kitty_editor import languages, sections

    if not rows:
        return 0
    alone = []
    if (framing or {}).get("boxes") and rows["row"] != rows["usual"]:
        lane = sections.main_lane(timeline, media_ids)
        alone = [(float(c["start"]), float(c["start"]) + float(c["duration"])) for c in timeline.get("clips") or ()
                 if isinstance(c, dict) and str(c.get("trackId")) == str(lane) and c.get(KEY)
                 and framing["boxes"][_shot_of(c, framing)] is None]
    done = 0
    for item in languages.caption_items(timeline, {"captions": captions}):
        now = float(item.get("offsetY") or 0.0)
        if not any(abs(now - row) < 0.002 for row in rows["ours"]):
            continue
        middle = float(item.get("start") or 0.0) + float(item.get("duration") or 0.0) / 2
        row = rows["usual"] if any(a <= middle < b for a, b in alone) else rows["row"]
        if abs(now - row) >= 0.002:
            item["offsetY"] = row
            done += 1
    return done


def _axes(crop: dict | None) -> str:
    crop = crop or {}
    x = float(crop.get("left") or 0) + float(crop.get("right") or 0) > HIDDEN
    y = float(crop.get("top") or 0) + float(crop.get("bottom") or 0) > HIDDEN
    return ("x" if x else "") + ("y" if y else "")


def _place_offset(clip: dict, scale: float, offset_y: float, value: float, auto: list, shot: str,
                  stretch_x: float = 1.0) -> None:
    if abs(stretch_x - 1.0) > 1e-9:      # place() leaves it off; the slide never changes it
        clip["stretchX"] = stretch_x
    speed = float(clip.get("speed") or 1.0)
    source_start = float(clip.get("sourceStart") or 0.0)
    duration = float(clip.get("duration") or 0.0)
    first = round(_value_at(auto, source_start), 6) if auto else round(value, 6)
    clip["scale"], clip["offsetX"], clip["offsetY"] = scale, first, offset_y
    keys = [k for k in clip.get("keys") or () if not (isinstance(k, dict) and k.get("property") == "offsetX")]
    keys += map_keys(auto, source_start, speed, duration)
    if keys:
        clip["keys"] = keys
    else:
        clip.pop("keys", None)
    clip[KEY] = {"v": VERSION, "by": "offset", "axes": "x", "shot": shot,
                 "auto": {"scale": scale, "offsetX": first, "offsetY": offset_y, "keys": copy.deepcopy(auto)}}


def _crop_tag(clip: dict, crop: dict, shot: str, axes: str) -> None:
    clip["crop"] = copy.deepcopy(crop)
    clip[KEY] = {"v": VERSION, "by": "crop", "axes": axes, "shot": shot, "auto": {"crop": copy.deepcopy(crop)}}


def _hold_tag(clip: dict, shot: str) -> None:
    """A section shown whole (the game at Whole, a blurred webcam): nothing
    hides past its box, so the editor's slide holds it where it is, the way
    a shot's slide stops at the picture's edges, instead of a plain drag
    moving it off its place and leaving a dark strip."""
    clip[KEY] = {"v": VERSION, "by": "offset", "axes": "x", "shot": shot,
                 "auto": {"scale": float(clip.get("scale") or 1.0), "offsetX": float(clip.get("offsetX") or 0.0),
                          "offsetY": float(clip.get("offsetY") or 0.0), "keys": []}}


def tag(project: dict, lanes: list, framing: dict | None = None) -> None:
    """Every Clips Kitty picture piece that hides part of the source gets
    KEY (and, from a framing, its shot's placement), in place; any older KEY
    is taken off first, so a Letterbox piece has none.

    - With a framing: the main lane ("picture") placed per shot as the auto
      clip was (offsetX, keys inside a shot); with its two boxes, "picture"
      and "picture2" each get their shot's crop; a shot whose boxes are None
      (a Two people clip, video/two_people.py) is placed as Auto on the
      "picture" lane and has no piece on the other.
    - Without one: a gaming section with a crop (not a webcam's blur or a
      game shown whole) slides its crop inside its box, one shot for the
      whole clip; a section shown whole is held in place (_hold_tag);
      Center slides its one still crop."""
    from kitty_editor import sections

    specs = {s.get("role"): s for s in lanes or () if isinstance(s, dict)}
    shot_keys: dict = {}
    for timeline in sections._timelines(project):
        roles = {str(t.get("id")): t.get(sections.ROLE) for t in timeline.get("tracks") or ()
                 if isinstance(t, dict) and t.get(sections.ROLE)}
        gone: list = []
        for clip in timeline.get("clips") or ():
            if not isinstance(clip, dict):
                continue
            clip.pop(KEY, None)
            role = roles.get(str(clip.get("trackId")))
            spec = specs.get(role)
            if role is None or spec is None or clip.get("kind") != "video":
                continue
            if framing and role in BOX_ROLES:
                n = _shot_of(clip, framing)
                if framing.get("boxes") and framing["boxes"][n] is None:
                    if role == "picture":
                        _place_auto(clip, framing, n, f"{role}-{n}")
                    else:
                        gone.append(id(clip))       # nobody below: Auto fills the Short
                elif framing.get("boxes"):
                    _crop_tag(clip, framing["boxes"][n][role], f"{role}-{n}", "x")
                elif role == "picture":
                    if n not in shot_keys:
                        shot_keys[n] = _auto_keys(framing, n)
                    auto, value = shot_keys[n]
                    _place_offset(clip, float(spec["scale"]), float(spec["offsetY"]), value, auto, f"picture-{n}",
                                  float(spec.get("stretchX") or 1.0))
                continue
            if role in SECTION_ROLES:
                axes = _axes(spec.get("crop")) if spec.get("crop") and not spec.get("background") else ""
                if axes:
                    _crop_tag(clip, spec["crop"], f"{role}-0", axes)
                else:
                    _hold_tag(clip, f"{role}-0")
            elif role == "picture" and spec.get("axes") and not spec.get("crop") and not spec.get("background"):
                _place_offset(clip, float(spec["scale"]), float(spec["offsetY"]), float(spec["offsetX"]), [],
                              "picture-0")
                clip[KEY]["axes"] = spec["axes"]
        if gone:
            timeline["clips"] = [c for c in timeline["clips"] if id(c) not in gone]
