"""Typed edits from AI Chat on the project the editor shows (editor suite
step K6).

The person types "add a title that says GG WP at 2 seconds" or "cut the
first second"; the model picks one of a few small tools (server/
editor_tools.py) with plain arguments, and the code here turns them into
Concat's own commands (the same ones its MCP tools send). The model never
writes an editor command, an id or a path (CONTRIBUTING: the model proposes,
code checks and applies).

Every planner is a pure function of the document as the editor has it (with
its unsaved edits), so after a conflict it simply runs again on a fresh
read. Plans only ever name ids the document already has (a batch can't name
an id it mints, KL 0.3). Gaming clips need nothing of their own: an edit on
a main-lane piece reaches every section of its column, and the captions over
it follow, through the fork's links (PATCHES 10).

Standard library only when imported (kitty_editor/__init__.py).
"""

from __future__ import annotations

import re

from kitty_editor import sections

# The longest summary the model is given.
SUMMARY_LIMIT = 1500
# How many titles the summary lists before "and N more".
TITLES_LISTED = 12
# One frame when the timeline says nothing of its rate.
FRAME_S = 1 / 30
# A title's length when the person gives none, and its limits.
TITLE_SECONDS = 3.0
TITLE_MIN, TITLE_MAX = 0.3, 60.0
TEXT_MAX = 200
# The rows of a frame (offsetY, a share of its height): the pipeline's own.
ROWS = {"top": -0.35, "middle": 0.0, "bottom": 0.35}
# Relative sizes; the absolute ones are the pipeline's caption sizes.
GROW = {"bigger": 1.2, "smaller": 0.85}
SIZE_FALLBACK = {"small": 0.04, "medium": 0.05, "large": 0.065}
FONT_MIN, FONT_MAX = 0.01, 0.3
COLOURS = {
    "white": "#ffffff", "black": "#000000", "yellow": "#ffd400", "red": "#ff3b30", "green": "#34c759",
    "blue": "#0a84ff", "orange": "#ff9500", "pink": "#ff6fb5", "purple": "#a259ff", "cyan": "#32d7ff",
    "gold": "#ffc83d",
}
VOLUME_MAX = 200
HEX = re.compile(r"^#[0-9a-fA-F]{6}$")


class Bad(ValueError):
    """An argument the code can't use: the message says why, in plain words,
    and what would work."""


# ---- reading the document --------------------------------------------------------------------------

def active(document: dict) -> dict:
    timelines = [t for t in document.get("timelines") or () if isinstance(t, dict)]
    if not timelines:
        raise Bad("the project has no timeline.")
    return next((t for t in timelines if t.get("id") == document.get("activeTimelineId")), timelines[0])


def _clips(timeline: dict) -> list[dict]:
    return [c for c in timeline.get("clips") or () if isinstance(c, dict)]


def _tracks(timeline: dict) -> list[dict]:
    return [t for t in timeline.get("tracks") or () if isinstance(t, dict)]


def _start(clip: dict) -> float:
    return float(clip.get("start") or 0.0)


def _end(clip: dict) -> float:
    return _start(clip) + float(clip.get("duration") or 0.0)


def frame_s(timeline: dict) -> float:
    video = timeline.get("video") if isinstance(timeline.get("video"), dict) else {}
    try:
        num, den = int(video.get("rateNum") or 0), int(video.get("rateDen") or 0)
    except (TypeError, ValueError):
        return FRAME_S
    return den / num if num > 0 and den > 0 else FRAME_S


def _media(document: dict) -> dict:
    return {str(m.get("id")): m for m in document.get("media") or () if isinstance(m, dict)}


def main_lane(document: dict) -> str | None:
    """The lane the clip's picture is on: Clips Kitty's tagged main lane,
    else the lane with the most video pieces, else the bottom lane with
    any video."""
    timeline = active(document)
    tagged = sections.main_lane(timeline, ())
    if tagged:
        return str(tagged)
    counts: dict[str, int] = {}
    for clip in _clips(timeline):
        if clip.get("kind") == "video":
            counts[str(clip.get("trackId"))] = counts.get(str(clip.get("trackId")), 0) + 1
    if not counts:
        return None
    best = max(counts.values())
    order = [str(t.get("id")) for t in _tracks(timeline)]
    lanes = [lane for lane, n in counts.items() if n == best]
    return max(lanes, key=lambda lane: order.index(lane) if lane in order else -1)


def pieces(document: dict, lane: str | None) -> list[dict]:
    if lane is None:
        return []
    return sorted((c for c in _clips(active(document)) if str(c.get("trackId")) == lane), key=_start)


def length(document: dict) -> float:
    """How long the clip is: the end of its main lane (else of everything)."""
    timeline = active(document)
    lane = main_lane(document)
    on_main = pieces(document, lane)
    chosen = on_main or [c for c in _clips(timeline) if c.get("kind") in ("video", "audio", "image")] \
        or _clips(timeline)
    return round(max((_end(c) for c in chosen), default=0.0), 4)


def section_lanes(document: dict) -> list[str]:
    """Every lane tagged as a section of the picture (gaming: gameplay,
    webcam, game UI), the main one included."""
    return [str(t.get("id")) for t in _tracks(active(document)) if t.get(sections.ROLE)]


def captions(document: dict, manifest: dict | None = None) -> list[dict]:
    """The caption titles: those sharing the captions' look link, else the
    pipeline's own rule (kitty_editor/languages.caption_items)."""
    timeline = active(document)
    linked = [c for c in _clips(timeline) if c.get("kind") == "text"
              and c.get(sections.LOOK_LINK) == sections.CAPTION_LOOK]
    if linked:
        return sorted(linked, key=_start)
    if not manifest:
        return []
    from kitty_editor import languages

    return sorted(languages.caption_items(timeline, manifest or {}), key=_start)


def _is_watermark(clip: dict, total: float) -> bool:
    return total > 5.0 and _start(clip) <= 0.05 and _end(clip) >= total - 0.05


def titles(document: dict, manifest: dict | None = None) -> list[dict]:
    """The titles the person can change by number: text items that are not
    captions and not the watermark (a title for the whole clip), by start
    time, then lane from the top."""
    timeline = active(document)
    caption_ids = {str(c.get("id")) for c in captions(document, manifest)}
    total = length(document)
    order = {str(t.get("id")): i for i, t in enumerate(_tracks(timeline))}
    found = [c for c in _clips(timeline) if c.get("kind") == "text" and str(c.get("id")) not in caption_ids
             and not c.get(sections.LOOK_LINK) and not _is_watermark(c, total)]
    return sorted(found, key=lambda c: (round(_start(c), 3), order.get(str(c.get("trackId")), 99)))


def music_lanes(document: dict) -> list[str]:
    """Lanes holding only sound (media without a picture): the music."""
    timeline = active(document)
    media = _media(document)
    lanes: dict[str, bool] = {}
    for clip in _clips(timeline):
        lane = str(clip.get("trackId"))
        item = media.get(str(clip.get("mediaId"))) or {}
        sound = clip.get("kind") == "audio" or item.get("kind") == "audio"
        lanes[lane] = lanes.get(lane, True) and sound
    return [str(t.get("id")) for t in _tracks(timeline) if lanes.get(str(t.get("id")))]


def _words(clip: dict) -> str:
    text = clip.get("text")
    return str(text.get("content") or "") if isinstance(text, dict) else ""


def _style(clip: dict) -> dict:
    return dict(clip.get("text")) if isinstance(clip.get("text"), dict) else {}


def _row(offset_y) -> str:
    try:
        y = float(offset_y or 0.0)
    except (TypeError, ValueError):
        y = 0.0
    return "top" if y < -0.15 else ("bottom" if y > 0.15 else "middle")


def _colour_name(value) -> str:
    value = str(value or "").lower()
    return next((name for name, code in COLOURS.items() if code == value), value or "white")


def _size_name(size) -> str:
    try:
        size = float(size)
    except (TypeError, ValueError):
        return "medium"
    table = caption_sizes()
    return min(table, key=lambda name: abs(table[name] - size))


def _track(timeline: dict, lane: str) -> dict:
    return next((t for t in _tracks(timeline) if str(t.get("id")) == lane), {})


def summary(document: dict, manifest: dict | None = None) -> str:
    """What is in the shown project, for the model, in plain words: no ids,
    no paths, no JSON. At most SUMMARY_LIMIT characters."""
    manifest = manifest or {}
    timeline = active(document)
    total = length(document)
    video = timeline.get("video") if isinstance(timeline.get("video"), dict) else {}
    lines = []
    clip = manifest.get("clip") if isinstance(manifest.get("clip"), dict) else None
    name = str(manifest.get("name") or "").strip()[:60]
    what = f"clip {clip.get('id')}" if clip and clip.get("id") is not None else "a project"
    if name:
        what += f' ("{name}")'
    roles = [str(t.get(sections.ROLE)) for t in _tracks(timeline) if t.get(sections.ROLE)]
    if len(roles) > 1:
        names = [sections.NAMES.get(r, r).lower() for r in roles]
        what += ", a gaming clip with " + ", ".join(names[:-1]) + " and " + names[-1] + " sections"
    shape = ""
    try:
        w, h = int(video.get("width") or 0), int(video.get("height") or 0)
        if w and h:
            shape = " 9:16," if abs(w / h - 9 / 16) < 0.01 else (" 16:9," if abs(w / h - 16 / 9) < 0.01 else
                                                                   (" 1:1," if w == h else f" {w}x{h},"))
    except (TypeError, ValueError, ZeroDivisionError):
        shape = ""
    lines.append(f"Open in the editor: {what}.{shape} {total:.1f} s long.")
    found = titles(document, manifest)
    if found:
        lines.append("Titles (numbered for editor_change_title):")
        for i, t in enumerate(found[:TITLES_LISTED], 1):
            words = " ".join(_words(t).split())[:60]
            lines.append(f'{i}. "{words}" {_start(t):.1f}-{_end(t):.1f} s, {_row(t.get("offsetY"))}, '
                         f'{_colour_name(_style(t).get("color"))}')
        if len(found) > TITLES_LISTED:
            lines.append(f"and {len(found) - TITLES_LISTED} more")
    else:
        lines.append("Titles: none.")
    caps = captions(document, manifest)
    if caps:
        first = caps[0]
        lanes = {str(c.get("trackId")) for c in caps}
        hidden = all(_track(timeline, lane).get("visible") is False for lane in lanes)
        lines.append(f"Captions: {len(caps)}, {_colour_name(_style(first).get('color'))}, "
                     f"{_size_name(_style(first).get('fontSize'))}, {_row(first.get('offsetY'))}"
                     f"{', hidden' if hidden else ''}.")
    else:
        lines.append("Captions: none.")
    music = music_lanes(document)
    if music:
        clips_on = [c for c in _clips(timeline) if str(c.get("trackId")) in music]
        media = _media(document)
        files = sorted({str((media.get(str(c.get("mediaId"))) or {}).get("name") or "music")[:40] for c in clips_on})
        volume = round(float(clips_on[0].get("volume", 1.0) if clips_on else 1.0) * 100)
        muted = all(_track(timeline, lane).get("muted") is True for lane in music)
        lines.append(f"Music: {', '.join(repr(f) for f in files[:3])}, volume {volume}%, "
                     f"{'muted' if muted else 'not muted'}.")
    else:
        lines.append("Music: none.")
    lane = main_lane(document)
    if lane is not None:
        lines.append(f"Video sound: {'muted' if _track(timeline, lane).get('muted') is True else 'on'}.")
    anims = [c for c in _clips(timeline) if c.get("kittyAnimation")]
    if anims:
        lines.append(f"Animations: {len(anims)}.")
    tabs = [t for t in document.get("timelines") or () if isinstance(t, dict)]
    if len(tabs) > 1:
        lines.append("Language tabs: " + ", ".join(
            str(t.get("name") or "tab")[:30] + (" (this one)" if t is timeline else "") for t in tabs) + ".")
    text = "\n".join(lines)
    return text if len(text) <= SUMMARY_LIMIT else text[:SUMMARY_LIMIT - 3].rstrip() + "..."


# ---- arguments ---------------------------------------------------------------------------------------

def caption_sizes() -> dict:
    """The pipeline's caption sizes (video/caption_presets.SIZES), a share of
    the frame's height."""
    try:
        from video.caption_presets import SIZES

        return {k: float(v) for k, v in SIZES.items()}
    except Exception:
        return dict(SIZE_FALLBACK)


def seconds(value, what: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise Bad(f"{what} must be a number of seconds.") from None
    if number != number or number in (float("inf"), float("-inf")):
        raise Bad(f"{what} must be a number of seconds.")
    return number


def colour(value) -> str:
    text = str(value or "").strip().lower()
    if text in COLOURS:
        return COLOURS[text]
    if HEX.match(text):
        return text
    raise Bad(f"{value!r} isn't a colour I know. Use one of: {', '.join(COLOURS)}, or a code like #ff8800.")


def new_size(current, wanted) -> float:
    wanted = str(wanted or "").strip().lower()
    try:
        now = float(current)
    except (TypeError, ValueError):
        now = SIZE_FALLBACK["medium"]
    if wanted in GROW:
        size = now * GROW[wanted]
    else:
        table = caption_sizes()
        if wanted not in table:
            raise Bad(f"the size must be one of: bigger, smaller, {', '.join(table)}.")
        size = table[wanted]
    return round(min(FONT_MAX, max(FONT_MIN, size)), 5)


def place(value) -> str:
    text = str(value or "").strip().lower()
    text = {"center": "middle", "centre": "middle"}.get(text, text)
    if text not in ROWS:
        raise Bad("the place must be top, middle or bottom.")
    return text


# ---- the planners ------------------------------------------------------------------------------------

def plan_add_title(document: dict, args: dict, manifest: dict | None = None) -> list[dict]:
    text = " ".join(str(args.get("text") or "").split())
    if not text:
        raise Bad("say what the title should say.")
    if len(text) > TEXT_MAX:
        raise Bad(f"a title can have at most {TEXT_MAX} characters.")
    total = length(document)
    start = seconds(args.get("start", 0.0), "start")
    if start < 0 or start >= total:
        raise Bad(f"the clip is {total:.1f} s long, so a title can't start at {start:g} s.")
    duration = seconds(args.get("duration", TITLE_SECONDS), "duration")
    if not TITLE_MIN <= duration <= TITLE_MAX:
        raise Bad(f"a title lasts from {TITLE_MIN:g} to {TITLE_MAX:g} seconds.")
    duration = round(min(duration, total - start), 4)
    row = place(args.get("place") or "middle")
    hook = next((t for t in titles(document, manifest) if _start(t) <= 0.05), None)
    style = {k: v for k, v in _style(hook).items() if k not in ("content", "runs")} if hook else {
        "fontSize": SIZE_FALLBACK["medium"], "color": "#ffffff", "strokeWidth": round(7 / 1920, 5),
        "strokeColor": "#000000"}
    style["content"] = text
    return [{"op": "addTextClip", "above": True, "start": round(start, 4), "duration": duration,
             "offsetY": ROWS[row], "style": style}]


def pick_title(document: dict, number, manifest: dict | None = None) -> dict:
    found = titles(document, manifest)
    try:
        n = int(number)
    except (TypeError, ValueError):
        n = 0
    if not 1 <= n <= len(found):
        if not found:
            raise Bad("this clip has no titles to change.")
        listed = "; ".join(f'{i}. "{" ".join(_words(t).split())[:40]}"' for i, t in enumerate(found[:TITLES_LISTED], 1))
        raise Bad(f"there is no title {number}. The titles are: {listed}.")
    return found[n - 1]


def plan_change_title(document: dict, args: dict, manifest: dict | None = None) -> list[dict]:
    title = pick_title(document, args.get("title"), manifest)
    cid = str(title.get("id"))
    if args.get("remove") is True:
        return [{"op": "removeClips", "clipIds": [cid], "ripple": False}]
    style = _style(title)
    changed = False
    if args.get("text") is not None:
        text = " ".join(str(args["text"]).split())
        if not text or len(text) > TEXT_MAX:
            raise Bad(f"a title needs 1 to {TEXT_MAX} characters.")
        style["content"] = text
        style.pop("runs", None)
        changed = True
    if args.get("color") is not None:
        style["color"] = colour(args["color"])
        changed = True
    if args.get("size") is not None:
        style["fontSize"] = new_size(style.get("fontSize"), args["size"])
        changed = True
    commands: list[dict] = []
    if changed:
        commands.append({"op": "updateClip", "clipId": cid, "patch": {"text": style}})
    if args.get("place") is not None:
        commands.append({"op": "setClipTransform", "clipId": cid, "offsetY": ROWS[place(args["place"])]})
    if args.get("start") is not None:
        total = length(document)
        start = seconds(args["start"], "start")
        if start < 0 or start >= total:
            raise Bad(f"the clip is {total:.1f} s long, so a title can't start at {start:g} s.")
        commands.append({"op": "moveClips", "moves": [{"clipId": cid, "start": round(start, 4),
                                                        "trackId": str(title.get("trackId"))}]})
    if not commands:
        raise Bad("say what to change: its words, colour, size, place or start, or remove it.")
    return commands


def plan_cut(document: dict, args: dict, manifest: dict | None = None) -> list[dict]:
    """Take [start, end) out of the clip: every main-lane piece over it is
    removed or trimmed, the lane closing up (ripple). Pieces are handled from
    the last to the first, so a ripple never moves a piece still to come.
    Only existing ids are named; the links take every section along
    (PATCHES 10). The captions over the cut are trimmed here first, since
    the lane's linkage only moves the ones after it."""
    total = length(document)
    a = seconds(args.get("start"), "start")
    b = seconds(args.get("end"), "end")
    frame = frame_s(active(document))
    a, b = max(0.0, a), min(total, b)
    if not (0 <= a < b <= total + 1e-6):
        raise Bad(f"the clip is {total:.1f} s long; give a start and an end inside it, the start first.")
    if b - a < frame:
        raise Bad("that is less than one frame, so there is nothing to cut.")
    if a <= frame and b >= total - frame:
        raise Bad("that is the whole clip. Cut a part of it.")
    lane = main_lane(document)
    if lane is None:
        raise Bad("this project has no video lane to cut.")
    # The captions over the cut first, in the same single apply, while the
    # times are still the ones read here: one wholly inside goes, one that
    # crosses an edge keeps only what lies outside the cut (both sides for
    # one over the whole cut), and none of these ripple. The main lane's
    # ripple below then pulls the ones after the cut back, so no caption is
    # left over picture it was not spoken on, and none overlaps the next.
    commands: list[dict] = []
    for cap in captions(document, manifest):
        s, e, cid = _start(cap), _end(cap), str(cap.get("id"))
        if e <= a + 1e-6 or s >= b - 1e-6:
            continue
        head, tail = max(0.0, a - s), max(0.0, e - b)
        if head + tail < frame:
            commands.append({"op": "removeClips", "clipIds": [cid], "ripple": False})
        elif head and tail:
            commands.append({"op": "trimClip", "clipId": cid, "edge": "end", "delta": -round(b - a, 4),
                             "ripple": False})
        elif head:
            commands.append({"op": "trimClip", "clipId": cid, "edge": "end", "delta": -round(e - a, 4),
                             "ripple": False})
        else:
            commands.append({"op": "trimClip", "clipId": cid, "edge": "start", "delta": round(b - s, 4),
                             "ripple": False})
    words = len(commands)
    for piece in sorted(pieces(document, lane), key=_start, reverse=True):
        s, e, cid = _start(piece), _end(piece), str(piece.get("id"))
        if e <= a + 1e-6 or s >= b - 1e-6:
            continue
        if a <= s + 1e-6 and e <= b + 1e-6:
            commands.append({"op": "removeClips", "clipIds": [cid], "ripple": True})
        elif s < a and b < e:
            commands.append({"op": "splitClips", "clipIds": [cid], "time": round(b, 4)})
            commands.append({"op": "trimClip", "clipId": cid, "edge": "end", "delta": -round(b - a, 4),
                             "ripple": True})
        elif a <= s + 1e-6:
            commands.append({"op": "trimClip", "clipId": cid, "edge": "start", "delta": round(b - s, 4),
                             "ripple": True})
        else:
            commands.append({"op": "trimClip", "clipId": cid, "edge": "end", "delta": -round(e - a, 4),
                             "ripple": True})
    if len(commands) == words:
        raise Bad("there is no video in that stretch to cut.")
    return commands


def plan_captions(document: dict, args: dict, manifest: dict | None = None) -> list[dict]:
    caps = captions(document, manifest)
    if not caps:
        raise Bad("this clip has no captions.")
    timeline = active(document)
    commands: list[dict] = []
    linked = all(c.get(sections.LOOK_LINK) == sections.CAPTION_LOOK for c in caps)
    # One caption when they share the look link (the editor lays the look
    # over every caption, each keeping its words); each one otherwise.
    targets = caps[:1] if linked else caps
    if args.get("color") is not None or args.get("size") is not None:
        hue = colour(args["color"]) if args.get("color") is not None else None
        for cap in targets:
            style = _style(cap)
            if hue is not None:
                style["color"] = hue
            if args.get("size") is not None:
                style["fontSize"] = new_size(style.get("fontSize"), args["size"])
            commands.append({"op": "updateClip", "clipId": str(cap.get("id")), "patch": {"text": style}})
    if args.get("place") is not None:
        row = ROWS[place(args["place"])]
        for cap in targets:
            commands.append({"op": "setClipTransform", "clipId": str(cap.get("id")), "offsetY": row})
    if args.get("hide") is not None:
        lanes = []
        for cap in caps:
            if str(cap.get("trackId")) not in lanes:
                lanes.append(str(cap.get("trackId")))
        for lane in lanes:
            if _track(timeline, lane):
                commands.append({"op": "setTrackFlag", "trackId": lane, "flag": "visible",
                                 "value": not bool(args["hide"])})
    if not commands:
        raise Bad("say what to change: colour, size, place, or hide or show them.")
    return commands


def plan_volume(document: dict, args: dict, manifest: dict | None = None) -> list[dict]:
    what = str(args.get("what") or "").strip().lower()
    if what not in ("music", "video", "all"):
        raise Bad("say which sound: music, video or all.")
    lanes: list[str] = []
    if what in ("music", "all"):
        lanes += music_lanes(document)
        if what == "music" and not lanes:
            raise Bad("this clip has no music.")
    if what in ("video", "all"):
        lane = main_lane(document)
        if lane is not None:
            lanes.append(lane)
    if not lanes:
        raise Bad("this clip has no sound to change.")
    level = str(args.get("level") if args.get("level") is not None else "").strip().lower().rstrip("%").strip()
    if level in ("mute", "unmute"):
        return [{"op": "setTrackFlag", "trackId": lane, "flag": "muted", "value": level == "mute"} for lane in lanes]
    try:
        percent = int(round(float(level)))
    except (TypeError, ValueError):
        raise Bad(f"the level must be mute, unmute or a percent from 0 to {VOLUME_MAX}.") from None
    if not 0 <= percent <= VOLUME_MAX:
        raise Bad(f"the level must be mute, unmute or a percent from 0 to {VOLUME_MAX}.")
    timeline = active(document)
    commands = [{"op": "updateClip", "clipId": str(c.get("id")), "patch": {"volume": round(percent / 100, 3)}}
                for c in _clips(timeline) if str(c.get("trackId")) in lanes and c.get("kind") in ("video", "audio")]
    # The sound comes back too when it was muted.
    commands += [{"op": "setTrackFlag", "trackId": lane, "flag": "muted", "value": False} for lane in lanes
                 if _track(timeline, lane).get("muted") is True]
    if not commands:
        raise Bad("this clip has no sound to change.")
    return commands


PLANNERS = {
    "editor_add_title": plan_add_title,
    "editor_change_title": plan_change_title,
    "editor_cut": plan_cut,
    "editor_captions": plan_captions,
    "editor_volume": plan_volume,
}


# ---- reading back --------------------------------------------------------------------------------------

def _ends(document: dict, lanes: list[str]) -> dict:
    timeline = active(document)
    return {lane: max((_end(c) for c in _clips(timeline) if str(c.get("trackId")) == lane), default=0.0)
            for lane in lanes}


def verify(tool: str, before: dict, after: dict, args: dict, manifest: dict | None = None) -> tuple[str, str | None]:
    """(what changed, in plain words; what differs from what was asked, or
    None when the editor shows what was asked). Read from the documents
    either side, never from the arguments alone."""
    if before == after:
        return "", "nothing in the project changed"
    if tool == "editor_add_title":
        text = " ".join(str(args.get("text") or "").split())
        old = {str(c.get("id")) for c in _clips(active(before))}
        made = [c for c in _clips(active(after)) if c.get("kind") == "text" and str(c.get("id")) not in old]
        hit = next((c for c in made if _words(c) == text), None)
        if hit is None:
            return "", "no new title with those words is on the timeline"
        return (f'added the title "{text}" at {_start(hit):.1f} s for {_end(hit) - _start(hit):.1f} s, '
                f'{_row(hit.get("offsetY"))}'), None
    if tool == "editor_cut":
        a, b = float(args["start"]), float(args["end"])
        cut = min(b, length(before)) - max(0.0, a)
        shrink = length(before) - length(after)
        frame = frame_s(active(before)) * 1.5
        said = f"cut {max(0.0, a):.1f} s to {min(b, length(before)):.1f} s out; the clip is now {length(after):.1f} s long"
        if abs(shrink - cut) > frame:
            return said, f"the clip got {shrink:.2f} s shorter instead of {cut:.2f} s"
        lanes = section_lanes(after)
        main = main_lane(after)
        if main is not None and len(lanes) > 1:
            ends = _ends(after, lanes)
            off = [lane for lane in lanes if abs(ends[lane] - ends.get(main, 0.0)) > frame and ends[lane] > 0]
            if off:
                return said, "a section of the picture doesn't end where the gameplay ends"
            said += ", every section of the picture with it"
        return said, None
    if tool == "editor_change_title":
        if args.get("remove") is True:
            return "removed the title", None
        return "changed the title", None
    if tool == "editor_captions":
        caps = captions(after, manifest)
        if not caps:
            return "", "the captions are gone"
        parts = []
        if args.get("color") is not None:
            want = colour(args["color"])
            if any(str(_style(c).get("color", "")).lower() != want for c in caps):
                return "", "not every caption took the colour"
            parts.append(f"made the captions {_colour_name(want)}")
        if args.get("size") is not None:
            parts.append(f"made the captions {args['size']}")
        if args.get("place") is not None:
            parts.append(f"moved the captions to the {place(args['place'])}")
        if args.get("hide") is not None:
            parts.append("hid the captions" if args["hide"] else "showed the captions")
        if [_words(c) for c in caps] != [_words(c) for c in captions(before, manifest)]:
            return ", ".join(parts), "the caption words changed"
        return ", ".join(parts) or "changed the captions", None
    if tool == "editor_volume":
        level = str(args.get("level")).strip().lower()
        what = {"music": "the music", "video": "the video's sound", "all": "all the sound"}[str(args["what"]).lower()]
        if level == "mute":
            return f"muted {what}", None
        if level == "unmute":
            return f"unmuted {what}", None
        return f"set {what} to {level.rstrip('%')}%", None
    return "made the change", None
