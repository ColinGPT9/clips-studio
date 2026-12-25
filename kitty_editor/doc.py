"""The editor's project file as Concat 0.2.13 and later keep it (the Concat
update of Clips Kitty Editor).

Concat 0.2.13 replaced the project model: a project's edits now live in
`project.concat`, one JSON text with tables from id to record (media,
sequences, lanes, items), times in whole ticks (705,600,000 a second), lanes
ordered by base-36 fraction keys, and every field it does not know kept as
it was. `concat.json` keeps only the project's name and frame. A project of
an earlier editor (Clips Kitty 3.0) is converted on its first open by
Concat's own importer, which keeps the old file as `concat.earlier.json`.

Clips Kitty's own changes (a layout, a language tab, an animation) are pure
functions of a document in the shape 3.0 used: timelines with tracks and
clips, times in seconds (kitty_editor/sections.py, relayout.py,
languages.py, animations.py, reframe.py). This module is the one place that
knows both:

- view():  the document as that shape, read only by those functions. Every
           id is the document's own (a sequence is a timeline, a lane a
           track, an item a clip), so a change comes back on the same ids;
- patch(): the change between two views as ONE kittyPatch (version 2, the
           editor fork's command: {"op", "media" | "sequences" |
           "lanes" | "items": {"put": {id or new: ref: record}, "remove":
           [ids]}, "sequences" also "tabs" and "showing", "document":
           {hint: value or null}}): the records it puts are the document's
           own records with only the changed fields written over, so what
           Clips Kitty does not know (word looks, heard captions, effects'
           keys, anything a later editor adds) is never lost.

Clips Kitty never writes project.concat by hand: a patch goes in through the
editor (host.live_apply when the project is on screen, a headless editor's
edit_apply otherwise), which checks every record by its own rules and takes
all of it or none.

Standard library only (kitty_editor/__init__.py).
"""

from __future__ import annotations

import copy
import json
import re
from fractions import Fraction
from pathlib import Path

FILE = "project.concat"
PENDING = FILE + ".new"         # a save the disk held: the editor takes it at the next open
MANIFEST = "concat.json"        # the name and frame (an earlier editor's whole project)
EARLIER = "concat.earlier.json"  # the original of a converted project, never replaced
TPS = 705_600_000               # concat-doc TICKS_PER_SECOND
PATCH = "kittyPatch"
# The ids of what a patch makes inside a record (an effect, a mask): the
# editor mints the records' own ids (`new:` refs) but not these, so they are
# made by Clips Kitty's own writer (an id "fx7.3" is writer 7's third), which
# the editor's own mint (writer 0) never reaches.
WRITER = 7
NEW = "new:"
# The fork's own keys, kept by the editor in each record's residual. The
# importer keeps an earlier project's unknown fields under one `imported`
# field; the fork's import hook lifts these to the top level.
KITTY_PREFIX = "kitty"
IMPORTED = "imported"
WAS = "kittyWas"                # a sequence's timeline id in the earlier project
DOC_KEYS = ("media", "sequences", "lanes", "items")
DIGITS = "0123456789abcdefghijklmnopqrstuvwxyz"


class NotExpressible(ValueError):
    """A change a kittyPatch can't say (or that would lose part of a
    person's edit): nothing is sent."""


# ---- the file ----------------------------------------------------------------------------------

def is_document(value) -> bool:
    return isinstance(value, dict) and value.get("concat-project") == 1


def is_earlier(manifest) -> bool:
    """concat.json of an earlier editor (Clips Kitty 3.0): it holds the
    whole project (timelines or tracks), as concat_import::is_earlier_edit
    reads it."""
    return isinstance(manifest, dict) and ("timelines" in manifest or "tracks" in manifest)


def parse(text: str) -> dict:
    """project.concat's text as a document (a dict with the four tables).
    ValueError for anything else."""
    value = json.loads(text)
    if not is_document(value):
        raise ValueError("not a Clips Kitty Editor project file")
    for key in DOC_KEYS:
        if not isinstance(value.get(key, {}), dict):
            raise ValueError(f"its {key} table can't be read")
        value.setdefault(key, {})
    return value


def path_of(folder) -> Path:
    return Path(folder) / FILE


def load(folder) -> dict | None:
    """The project's document as last saved, or None when the folder has no
    project.concat yet (an earlier project not converted, or no project).
    ValueError when the file can't be read."""
    path = path_of(folder)
    if not path.is_file():
        return None
    return parse(path.read_text(encoding="utf-8"))


def read_manifest(folder) -> dict | None:
    try:
        value = json.loads((Path(folder) / MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def needs_conversion(folder) -> bool:
    """An earlier project that the editor has not converted yet: its
    concat.json holds the edits and there is neither project.concat nor a
    held save of one."""
    folder = Path(folder)
    if (folder / FILE).exists() or (folder / PENDING).exists():
        return False
    return is_earlier(read_manifest(folder))


def dump(document: dict) -> str:
    """The document in the editor's own layout (a record a line, tables in
    id order). Only tests and the stand-in editor write it: Clips Kitty
    never writes the real file."""
    head = {k: v for k, v in document.items() if k not in DOC_KEYS}
    lines = ['{"concat-project":1']
    for key, value in head.items():
        if key != "concat-project":
            lines.append(f"{json.dumps(key)}:{_compact(value)}")
    for key in DOC_KEYS:
        table = document.get(key) or {}
        if not table:
            lines.append(f'"{key}":{{}}')
            continue
        rows = [f"  {json.dumps(i)}:{_compact(table[i])}" for i in sorted(table, key=_id_order)]
        lines.append(f'"{key}":{{\n' + ",\n".join(rows) + "\n}")
    return ",\n".join(lines) + "\n}\n"


def _compact(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _id_order(text: str):
    head = text.rstrip("0123456789")
    tail = text[len(head):]
    return head, int(tail) if tail else -1


# ---- numbers -----------------------------------------------------------------------------------

def ticks(seconds) -> int:
    return int(round(float(seconds) * TPS))


def seconds(t) -> float:
    return round(int(t) / TPS, 6)


def rate(value) -> float:
    if isinstance(value, dict):
        try:
            return float(value.get("num", 1)) / float(value.get("den", 1) or 1)
        except (TypeError, ValueError):
            return 1.0
    try:
        return float(value)
    except (TypeError, ValueError):
        return 1.0


def ratio(value: float) -> dict:
    """A decimal speed as the editor's rational one."""
    f = Fraction(float(value)).limit_denominator(10000)
    return {"num": f.numerator, "den": f.denominator}


def _value(animated, default: float) -> float:
    if isinstance(animated, dict):
        animated = animated.get("value", default)
    try:
        return float(animated)
    except (TypeError, ValueError):
        return default


def _keys(animated) -> list:
    return list(animated.get("keys") or ()) if isinstance(animated, dict) else []


# ---- order keys (concat-doc model/order.rs) ----------------------------------------------------

def _midpoint(low: list[int], high: list[int] | None) -> list[int]:
    if high is not None:
        shared = 0
        while shared < len(high) and (low[shared] if shared < len(low) else 0) == high[shared]:
            shared += 1
        if shared > 0:
            return high[:shared] + _midpoint(low[shared:], high[shared:])
    low_digit = low[0] if low else 0
    high_digit = high[0] if high else 36
    if high_digit - low_digit > 1:
        return [(low_digit + high_digit) // 2]
    if high is not None and len(high) > 1:
        return [high[0]]
    return [low_digit, *_midpoint(low[1:], None)]


def order_between(low: str | None, high: str | None) -> str:
    """A lane order key above `low` and below `high` (None: that end), as the
    editor makes one."""
    if low is not None and high is not None and low >= high:
        raise ValueError("low is not below high")
    lo = [DIGITS.index(c) for c in low or ""]
    hi = [DIGITS.index(c) for c in high] if high is not None else None
    return "".join(DIGITS[d] for d in _midpoint(lo, hi))


# ---- records -----------------------------------------------------------------------------------

def kitty(record, key: str, default=None):
    """One of Clips Kitty's own keys on a record: at the top level (the
    fork's import hook and every kittyPatch put it there), else under
    `imported` (a project converted by an editor without the hook)."""
    if not isinstance(record, dict):
        return default
    if key in record:
        return record[key]
    kept = record.get(IMPORTED)
    if isinstance(kept, dict) and key in kept:
        return kept[key]
    return default


def kitty_keys(record) -> dict:
    out = {}
    kept = record.get(IMPORTED) if isinstance(record, dict) else None
    if isinstance(kept, dict):
        out.update({k: v for k, v in kept.items() if k.startswith(KITTY_PREFIX)})
    if isinstance(record, dict):
        out.update({k: v for k, v in record.items() if k.startswith(KITTY_PREFIX)})
    return out


def lanes_of(document: dict, sequence: str) -> list[tuple[str, dict]]:
    """A sequence's lanes, lowest first (by order key)."""
    lanes = [(lid, lane) for lid, lane in (document.get("lanes") or {}).items()
             if isinstance(lane, dict) and lane.get("sequence") == sequence]
    return sorted(lanes, key=lambda pair: (str(pair[1].get("order") or ""), pair[0]))


def items_on(document: dict, lane: str) -> list[tuple[str, dict]]:
    items = [(iid, item) for iid, item in (document.get("items") or {}).items()
             if isinstance(item, dict) and item.get("lane") == lane]
    return sorted(items, key=lambda pair: (int(pair[1].get("start") or 0), pair[0]))


def tabs(document: dict) -> list[str]:
    view = document.get("view") or {}
    listed = [t for t in view.get("tabs") or () if t in (document.get("sequences") or {})]
    return listed + [s for s in document.get("sequences") or {} if s not in listed]


def showing(document: dict) -> str | None:
    shown = (document.get("view") or {}).get("showing")
    if shown in (document.get("sequences") or {}):
        return shown
    order = tabs(document)
    return order[0] if order else None


# ---- the view: the document in 3.0's shape -----------------------------------------------------

# Picture numbers: 3.0's name, the document's, the default.
PICTURE = (("offsetX", "offset_x", 0.0), ("offsetY", "offset_y", 0.0), ("scale", "scale", 1.0),
           ("rotation", "rotation", 0.0), ("stretchX", "stretch_x", 1.0), ("stretchY", "stretch_y", 1.0),
           ("opacity", "opacity", 1.0))
LINEAR = [0.0, 0.0, 1.0, 1.0]
# Title fields: 3.0's name, the document's, the default (concat-doc Title).
TITLE = (("content", "content", "Your text"), ("fontFamily", "font_family", "Hanken Grotesk"),
         ("fontSize", "font_size", 0.09), ("fontWeight", "font_weight", 700.0), ("italic", "italic", False),
         ("underline", "underline", False), ("strikethrough", "strikethrough", False),
         ("color", "color", "#ffffff"), ("opacity", "opacity", 1.0), ("align", "align", "center"),
         ("textCase", "case", "original"), ("lineHeight", "line_height", 1.2), ("tracking", "tracking", 0.0),
         ("maxWidth", "max_width", 0.0), ("maxHeight", "max_height", 0.0),
         ("strokeColor", "stroke_color", "#000000"), ("strokeWidth", "stroke_width", 0.0),
         ("shadow", "shadow", True), ("background", "plate", ""),
         ("backgroundPaddingX", "plate_padding_x", 0.0315), ("backgroundPaddingY", "plate_padding_y", 0.018),
         ("backgroundRadius", "plate_radius", 0.0135))
RUN = (("start", "start"), ("end", "end"), ("color", "color"), ("fontScale", "font_scale"),
       ("fontWeight", "font_weight"), ("italic", "italic"), ("underline", "underline"),
       ("strikethrough", "strikethrough"), ("strokeColor", "stroke_color"))
MASK_NUMBERS = (("x", 0.0), ("y", 0.0), ("scale", 1.0), ("rotation", 0.0), ("feather", 0.0), ("expand", 0.0),
                ("opacity", 1.0))
SHAPE_NUMBERS = (("width", 0.66), ("height", 0.66), ("roundness", 0.0))
# What a view clip carries that is not 3.0's: the record it came from, and
# the piece a caption is heard in.
SOURCE = "$doc"
HEARD = "heard"


def _media_kind(record: dict | None) -> str:
    if not isinstance(record, dict):
        return "video"
    kind = record.get("kind")
    if isinstance(kind, str) and kind in ("image", "audio", "video"):
        return kind
    return "video" if record.get("size") else "audio"


def _key_out(key: dict, prop: str, offset: int, length: int) -> dict:
    at = (int(key.get("at") or 0) - offset) / max(1, length)
    ease = key.get("ease", LINEAR)
    return {"at": round(at, 6), "property": prop, "value": key.get("value"), "ease": ease}


def view_clip(iid: str, item: dict, media: dict) -> dict:
    """One item as a 3.0 clip (the fields Clips Kitty reads and writes)."""
    content = item.get("content") or {}
    picture = item.get("picture") or {}
    sound = item.get("sound") or {}
    start, length, offset = int(item.get("start") or 0), int(item.get("len") or 0), int(item.get("offset") or 0)
    clip: dict = {"id": iid, "trackId": item.get("lane"), "start": seconds(start), "duration": seconds(length),
                  "name": item.get("name", "")}
    if isinstance(content, dict) and "media" in content:
        cut = content["media"] or {}
        mid = cut.get("media")
        clip["kind"] = "audio" if cut.get("take") == "sound" else _media_kind(media.get(mid))
        clip["mediaId"] = mid
        time = cut.get("time") or {}
        # The piece plays its content from `offset` on (a cut or a trim in
        # the editor moves it): the source it starts on is the map's there.
        if "keyed" in time:
            clip["sourceStart"] = seconds(_keyed_source(time["keyed"].get("keys") or [], offset))
            clip["speed"] = 1.0
            clip["speedCurve"] = [{"keyed": True}]
        else:
            linear = time.get("linear") or {}
            speed = rate(linear.get("speed", 1))
            clip["sourceStart"] = seconds(int(linear.get("src_in", 0) or 0) + round(speed * offset))
            clip["speed"] = round(speed, 6)
    else:
        clip.update({"mediaId": "", "sourceStart": 0.0, "speed": 1.0})
        if isinstance(content, dict) and "title" in content:
            clip["kind"] = "text"
            clip["text"] = view_title(content.get("title") or {})
        else:
            clip["kind"] = next(iter(content), "layer") if isinstance(content, dict) else str(content or "layer")
    keys = []
    for old, new, default in PICTURE:
        clip[old] = _value(picture.get(new, default), default)
        keys += [_key_out(k, old, offset, length) for k in _keys(picture.get(new))]
    clip["volume"] = _value(sound.get("volume", 1.0), 1.0)
    keys += [_key_out(k, "volume", offset, length) for k in _keys(sound.get("volume"))]
    if keys:
        clip["keys"] = keys
    clip["fadeIn"] = seconds(sound.get("fade_in", 0))
    clip["fadeOut"] = seconds(sound.get("fade_out", 0))
    if sound.get("muted"):
        clip["muted"] = True
    clip["preservePitch"] = bool(sound.get("keep_pitch", True))
    crop = picture.get("crop")
    if isinstance(crop, dict):
        clip["crop"] = {side: float(crop.get(side, 0.0)) for side in ("left", "top", "right", "bottom")}
    background = picture.get("background")
    if isinstance(background, dict) and "blur" in background:
        clip["background"] = {"kind": "blur", "amount": float(background["blur"])}
    elif isinstance(background, dict) and "color" in background:
        clip["background"] = {"kind": "color", "color": background["color"]}
    elif background is not None:
        clip["background"] = {"kind": "other", "raw": background}
    blend = picture.get("blend")
    if isinstance(blend, str) and blend != "normal":
        clip["blend"] = blend
    clip["videoEffects"] = [view_effect(e) for e in item.get("effects") or ()]
    clip["filters"] = [view_effect(e) for e in item.get("filters") or ()]
    masks = [view_mask(m) for m in item.get("masks") or ()]
    if masks:
        clip["masks"] = masks
    if isinstance(item.get("heard"), dict):
        # A caption heard in a piece (Concat's heard captions): the piece and
        # the source ticks at the caption's start and end. The editor keeps
        # it where that piece plays those moments.
        clip[HEARD] = copy.deepcopy(item["heard"])
    clip.update(kitty_keys(item))
    return clip


def view_title(title: dict) -> dict:
    out = {old: title.get(new, default) for old, new, default in TITLE}
    if out["background"] is None:
        out["background"] = ""
    for key in ("fontSize", "fontWeight", "opacity", "lineHeight", "tracking", "maxWidth", "maxHeight",
                "strokeWidth", "backgroundPaddingX", "backgroundPaddingY", "backgroundRadius"):
        out[key] = float(out[key])
    runs = [{old: run[new] for old, new in RUN if new in run} for run in title.get("runs") or ()
            if isinstance(run, dict)]
    if runs:
        out["runs"] = runs
    return out


def view_effect(effect) -> dict:
    if not isinstance(effect, dict):
        return {"id": "", "params": {}, "enabled": True}
    params = {k: _value(v, 0.0) for k, v in (effect.get("params") or {}).items()
              if isinstance(v, (int, float)) or (isinstance(v, dict) and "value" in v)}
    return {"id": effect.get("package", ""), "params": params, "enabled": bool(effect.get("enabled", True))}


def view_mask(mask) -> dict:
    if not isinstance(mask, dict):
        return {"id": "", "raw": mask}
    out = {"id": mask.get("id", ""), "name": mask.get("name", ""), "mode": mask.get("mode", "add")}
    for name, default in MASK_NUMBERS:
        out[name] = _value(mask.get(name, default), default)
    source = mask.get("source")
    shape = source.get("shape") if isinstance(source, dict) else None
    if source is None or isinstance(shape, dict):
        shape = shape or {}
        out["source"] = {"kind": "shape", "shape": shape.get("shape", "circle"),
                         **{n: _value(shape.get(n, d), d) for n, d in SHAPE_NUMBERS}}
    else:
        out["source"] = {"kind": "other", "raw": source}
    if mask.get("invert"):
        out["invert"] = True
    return out


def view_track(lid: str, lane: dict) -> dict:
    track = {"id": lid}
    for key in ("visible", "muted", "locked"):
        if key in lane:
            track[key] = lane[key]
    track.update(kitty_keys(lane))
    return track


def view_media(mid: str, record: dict) -> dict:
    return {"id": mid, "path": record.get("path", ""), "name": record.get("name", ""),
            "kind": _media_kind(record), "duration": seconds(record.get("length", 0)),
            "hasAudio": bool(record.get("has_sound", False)),
            **({"width": record["size"].get("width"), "height": record["size"].get("height")}
               if isinstance(record.get("size"), dict) else {})}


def view(document: dict) -> dict:
    """The document in 3.0's shape: {"media": [...], "timelines": [{"id",
    "name", "video", "tracks", "clips"}], "activeTimelineId", and
    "kittyPhonePreview" when the project has the hint}. Tabs in the
    editor's order, tracks lowest first, clips by lane then start."""
    media = document.get("media") or {}
    out: dict = {"media": [view_media(mid, rec) for mid, rec in media.items() if isinstance(rec, dict)],
                 "timelines": []}
    for sid in tabs(document):
        sequence = document["sequences"][sid]
        frame = sequence.get("frame") or {}
        timeline = {"id": sid, "name": sequence.get("name", ""),
                    "video": {"width": frame.get("width"), "height": frame.get("height"),
                              "fps": round(rate(frame.get("rate", 30)), 6)},
                    "tracks": [], "clips": []}
        timeline.update(kitty_keys(sequence))
        for lid, lane in lanes_of(document, sid):
            timeline["tracks"].append(view_track(lid, lane))
            timeline["clips"] += [view_clip(iid, item, media) for iid, item in items_on(document, lid)]
        out["timelines"].append(timeline)
    out["activeTimelineId"] = showing(document)
    out.update({k: v for k, v in kitty_keys(document).items() if k != WAS})
    return out


# ---- the patch: a changed view back into the document ------------------------------------------

def _animated(old_value, value: float, keys: list) -> object:
    if not keys:
        return value
    return {"value": value, "keys": keys}


def _key_in(key: dict, offset: int, length: int) -> dict:
    out = {"at": offset + int(round(float(key.get("at") or 0.0) * length)), "value": key.get("value")}
    ease = key.get("ease")
    if ease is not None and not (isinstance(ease, list) and [float(x) for x in ease] == LINEAR):
        out["ease"] = ease
    return out


def record_title(text, base: dict | None) -> dict:
    title = copy.deepcopy(base) if isinstance(base, dict) else {}
    if isinstance(text, str):
        title["content"] = text
        return title
    if not isinstance(text, dict):
        return title
    shown = view_title(base or {})
    for old, new, default in TITLE:
        if old not in text or (base is not None and text[old] == shown.get(old)):
            continue
        value = text[old]
        if old == "background":
            value = value or None
        if value == default or (old == "background" and value is None):
            title.pop(new, None)
        else:
            title[new] = value
    if "runs" in text and (base is None or text["runs"] != shown.get("runs", [])):
        runs = [{new: run[old] for old, new in RUN if old in run} for run in text.get("runs") or ()]
        if runs:
            title["runs"] = runs
        else:
            title.pop("runs", None)
    # Timed words (the voice-over's captions): written only when the view
    # title carries them, so no other change's patch is touched (view_title
    # never shows them; design review C8). Each: start and end in seconds of
    # the title's own time, from and to in characters of its content.
    if "words" in text:
        words = [{"start": float(w["start"]), "end": float(w["end"]), "from": int(w["from"]), "to": int(w["to"]),
                  **({"keyword": True} if w.get("keyword") else {})}
                 for w in text.get("words") or () if isinstance(w, dict)]
        if words:
            title["words"] = words
        else:
            title.pop("words", None)
    return title


def record_effect(effect: dict, base: dict | None, mint) -> dict:
    out = copy.deepcopy(base) if isinstance(base, dict) else {"id": mint("fx"), "package": effect.get("id", "")}
    out["package"] = effect.get("id", out.get("package", ""))
    params = dict(out.get("params") or {})
    for name, number in (effect.get("params") or {}).items():
        old = params.get(name)
        if isinstance(old, dict) and "value" in old:
            if _value(old, 0.0) != number:
                params[name] = {**old, "value": number}
        else:
            params[name] = number
    out["params"] = params
    if effect.get("enabled", True):
        out.pop("enabled", None)
    else:
        out["enabled"] = False
    return out


def record_mask(mask: dict, base: dict | None, mint) -> dict:
    if isinstance(mask.get("raw"), dict) and base is not None:
        return copy.deepcopy(base)
    out = copy.deepcopy(base) if isinstance(base, dict) else {"id": mint("mk")}
    if mask.get("name"):
        out["name"] = mask["name"]
    mode = mask.get("mode", "add")
    if mode == "add":
        out.pop("mode", None)
    else:
        out["mode"] = mode
    for name, default in MASK_NUMBERS:
        value = float(mask.get(name, default))
        if isinstance(out.get(name), dict) and _value(out[name], default) == value:
            continue
        if value == default:
            out.pop(name, None)
        else:
            out[name] = value
    source = mask.get("source") or {}
    if source.get("kind", "shape") == "shape":
        shape = {"shape": source.get("shape", "circle")}
        for name, default in SHAPE_NUMBERS:
            shape[name] = float(source.get(name, default))
        out["source"] = {"shape": shape}
    if mask.get("invert"):
        out["invert"] = True
    else:
        out.pop("invert", None)
    return out


def own_ids(record: dict, mint) -> dict:
    """A copied record (a piece or a tab), in place, with new ids for what it
    holds: its effects, transition, masks and markers. The document holds each
    of those once, and the editor refuses a change that gives one to two
    records."""
    def held(*lists):
        return [h for rows in lists for h in rows or () if isinstance(h, dict) and h.get("id")]

    masks = {}
    for mask in held(record.get("masks")):
        masks[mask["id"]] = mask["id"] = mint("mk")
    for marker in held(record.get("markers")):
        marker["id"] = mint("mr")
    cut, content = record.get("cut_in"), record.get("content")
    # A transition from the Transitions page is a piece of its own.
    own = [cut.get("effect") if isinstance(cut, dict) else None,
           content.get("transition") if isinstance(content, dict) else None]
    for effect in held(record.get("effects"), record.get("filters"), own):
        effect["id"] = mint("fx")
        if effect.get("mask") in masks:
            effect["mask"] = masks[effect["mask"]]
    return record


def record_item(clip: dict, base: dict | None, old_view: dict | None, media_kinds: dict, mint) -> dict:
    """The document's record for 3.0 clip `clip`: `base` (the record it
    came from, or None for a new one) with every field that differs from
    `old_view` (base as viewed) written over. Fields Clips Kitty does not
    know stay as they were."""
    item = copy.deepcopy(base) if isinstance(base, dict) else {}
    was = old_view or {}

    def changed(key) -> bool:
        return base is None or clip.get(key) != was.get(key)

    item["lane"] = clip.get("trackId")
    start, length = ticks(clip.get("start", 0.0)), max(1, ticks(clip.get("duration", 0.0)))
    if changed("start") or "start" not in item:
        item["start"] = start
    if changed("duration") or "len" not in item:
        item["len"] = length
    else:
        length = int(item["len"])
    offset = int(item.get("offset") or 0)
    if changed("name") and clip.get("name") is not None:
        item["name"] = clip.get("name")
    kind = clip.get("kind")
    if kind in ("video", "audio", "image"):
        content = item.get("content") if isinstance(item.get("content"), dict) else {}
        cut = dict(content.get("media") or {})
        if changed("mediaId") or "media" not in cut:
            cut["media"] = clip.get("mediaId")
        if kind == "audio" and media_kinds.get(clip.get("mediaId")) == "video":
            cut["take"] = "sound"
        if changed("sourceStart") or changed("speed") or "time" not in cut:
            if clip.get("speedCurve") and "keyed" in (cut.get("time") or {}):
                if changed("sourceStart") or changed("speed"):
                    raise NotExpressible("A clip with a drawn speed can't be retimed from here.")
            else:
                linear = {}
                speed = float(clip.get("speed") or 1.0)
                # The view's start is the source at content `offset`.
                src_in = ticks(clip.get("sourceStart", 0.0)) - round(speed * offset)
                if src_in:
                    linear["src_in"] = src_in
                if abs(speed - 1.0) > 1e-9:
                    linear["speed"] = ratio(speed)
                if linear:
                    cut["time"] = {"linear": linear}
                else:
                    cut.pop("time", None)
        item["content"] = {"media": cut}
    elif kind == "text":
        content = item.get("content") if isinstance(item.get("content"), dict) else {}
        base_title = content.get("title") if base is not None else None
        if changed("text") or "title" not in content:
            item["content"] = {"title": record_title(clip.get("text"), base_title)}
    elif base is None:
        raise NotExpressible(f"A new {kind!r} clip can't be added from here.")

    picture = dict(item.get("picture") or {})
    sound = dict(item.get("sound") or {})
    old_keys = [k for k in was.get("keys") or () if isinstance(k, dict)]
    new_keys = [k for k in clip.get("keys") or () if isinstance(k, dict)]
    for old, new, default in (*PICTURE, ("volume", "volume", 1.0)):
        target = sound if old == "volume" else picture
        mine = [k for k in new_keys if k.get("property") == old]
        theirs = [k for k in old_keys if k.get("property") == old]
        value = float(clip.get(old, default) if clip.get(old) is not None else default)
        if base is not None and value == float(was.get(old, default) if was.get(old) is not None else default) \
                and mine == theirs and not changed("duration"):
            continue
        keys = [_key_in(k, offset, length) for k in mine]
        if base is not None and mine == theirs and not changed("duration"):
            keys = _keys(target.get(new))
        if not keys and value == default:
            target.pop(new, None)
        else:
            target[new] = _animated(target.get(new), value, keys)
    if changed("crop"):
        crop = clip.get("crop")
        if isinstance(crop, dict) and any(float(crop.get(s) or 0) > 0 for s in ("left", "top", "right", "bottom")):
            picture["crop"] = {s: float(crop.get(s) or 0.0) for s in ("left", "top", "right", "bottom")}
        else:
            picture.pop("crop", None)
    if changed("background"):
        background = clip.get("background")
        if isinstance(background, dict) and background.get("kind") == "blur":
            picture["background"] = {"blur": float(background.get("amount", 0.5))}
        elif isinstance(background, dict) and background.get("kind") == "color":
            picture["background"] = {"color": background.get("color")}
        elif isinstance(background, dict) and background.get("kind") == "other":
            picture["background"] = background.get("raw")
        else:
            picture.pop("background", None)
    if changed("blend"):
        if clip.get("blend") and clip["blend"] != "normal":
            picture["blend"] = clip["blend"]
        else:
            picture.pop("blend", None)
    for old, new in (("fadeIn", "fade_in"), ("fadeOut", "fade_out")):
        if changed(old):
            t = ticks(clip.get(old) or 0.0)
            if t:
                sound[new] = t
            else:
                sound.pop(new, None)
    if changed("muted"):
        if clip.get("muted"):
            sound["muted"] = True
        else:
            sound.pop("muted", None)
    if changed("preservePitch"):
        if clip.get("preservePitch", True):
            sound.pop("keep_pitch", None)
        else:
            sound["keep_pitch"] = False
    for name, table in (("picture", picture), ("sound", sound)):
        if table:
            item[name] = table
        else:
            item.pop(name, None)
    for name, field in (("videoEffects", "effects"), ("filters", "filters")):
        if not changed(name):
            continue
        bases = [e for e in (base or {}).get(field) or () if isinstance(e, dict)]
        chain = []
        for at, effect in enumerate(clip.get(name) or ()):
            match = bases[at] if at < len(bases) and bases[at].get("package") == effect.get("id") else None
            chain.append(record_effect(effect, match, mint))
        if chain:
            item[field] = chain
        else:
            item.pop(field, None)
    if changed("masks"):
        bases = {m.get("id"): m for m in (base or {}).get("masks") or () if isinstance(m, dict)}
        masks = [record_mask(m, bases.get(m.get("id")), mint) for m in clip.get("masks") or ()]
        if masks:
            item["masks"] = masks
        else:
            item.pop("masks", None)
    if changed(HEARD):
        heard = clip.get(HEARD)
        if isinstance(heard, dict) and heard.get("clip"):
            item["heard"] = {"clip": heard["clip"], "from": int(heard.get("from", 0)), "to": int(heard.get("to", 0))}
        else:
            item.pop("heard", None)
        item.pop("unheard", None)
    _put_kitty(item, clip, was)
    return item


def _keyed_source(keys, at: int) -> int:
    """The source tick a keyed map shows at content tick `at`: straight
    between the two keys around it (a smooth stretch is close to that),
    held past the first and last keys."""
    points = [(int(k.get("at") or 0), int(k.get("source") or 0)) for k in keys if isinstance(k, dict)]
    if not points:
        return 0
    if at <= points[0][0]:
        return points[0][1]
    for (a0, s0), (a1, s1) in zip(points, points[1:]):
        if a0 <= at <= a1:
            return s0 if a1 == a0 else s0 + round((s1 - s0) * (at - a0) / (a1 - a0))
    return points[-1][1]


def _source_tick(piece: dict, at: float) -> int:
    """The source tick piece `piece` (a view clip) plays at program time `at`."""
    return ticks(float(piece.get("sourceStart") or 0.0)) + ticks((at - float(piece.get("start") or 0.0))
                                                                  * float(piece.get("speed") or 1.0))


def hear(caption: dict, pieces) -> dict | None:
    """Where caption `caption` (a view clip) is heard: the piece among
    `pieces` (view clips cutting a file) that plays all of it, at linear
    speed, and the source ticks at its start and end. None when no piece
    plays all of it (a caption across a cut stays placed by hand)."""
    start = float(caption.get("start") or 0.0)
    end = start + float(caption.get("duration") or 0.0)
    slack = 0.001
    for piece in pieces:
        if piece.get("speedCurve") or piece.get("kind") not in ("video", "audio"):
            continue
        a = float(piece.get("start") or 0.0)
        b = a + float(piece.get("duration") or 0.0)
        if a - slack <= start and end <= b + slack:
            return {"clip": piece["id"], "from": _source_tick(piece, start), "to": _source_tick(piece, end)}
    return None


def rehear(before: dict, after: dict) -> None:
    """A caption heard in a piece the change took away or moved is heard
    again in the piece of its lane that now plays it (a layout change cuts
    the main lane at its shots), or placed by hand when none does; in place
    on `after`. Concat would otherwise delete a caption with its piece, or
    hide the part its piece no longer plays (design review C1)."""
    old = {c["id"]: c for tl in before.get("timelines") or () for c in tl.get("clips") or ()
           if isinstance(c, dict)}
    for tl in after.get("timelines") or ():
        clips = {c["id"]: c for c in tl.get("clips") or () if isinstance(c, dict)}
        for caption in clips.values():
            heard = caption.get(HEARD)
            if not isinstance(heard, dict):
                continue
            holder, was = clips.get(heard.get("clip")), old.get(heard.get("clip"))
            fields = ("start", "duration", "sourceStart", "speed", "trackId", "mediaId", "speedCurve")
            if holder is not None and was is not None and all(holder.get(f) == was.get(f) for f in fields):
                continue
            lane = (holder or was or {}).get("trackId")
            again = hear(caption, [c for c in clips.values() if c.get("trackId") == lane]) if lane else None
            if again is None:
                caption.pop(HEARD, None)
            else:
                caption[HEARD] = again


def _put_kitty(record: dict, new: dict, old: dict) -> None:
    """Clips Kitty's own keys, at the top level of the record; one that
    is gone is taken off (and out of `imported`)."""
    mine = {k: v for k, v in new.items() if k.startswith(KITTY_PREFIX)}
    gone = [k for k in old if k.startswith(KITTY_PREFIX) and k not in mine]
    kept = record.get(IMPORTED)
    for key in gone:
        record.pop(key, None)
        if isinstance(kept, dict):
            kept.pop(key, None)
    for key, value in mine.items():
        if old.get(key) != value or key not in record:
            record[key] = copy.deepcopy(value)
            if isinstance(kept, dict):
                kept.pop(key, None)
    if isinstance(kept, dict) and not kept:
        record.pop(IMPORTED, None)


class _Mint:
    """`new:` refs for the records a patch adds (the editor mints them), and
    Clips Kitty's own ids (WRITER) for an effect, a mask or a marker inside a
    record, above every one of that writer the document already has."""

    def __init__(self, document: dict | None = None):
        self.n = 0
        text = json.dumps(document or {})
        found = [int(n) for n in re.findall(rf'"(?:fx|mk|mr){WRITER}\.(\d+)"', text)]
        self.own = max(found, default=0)

    def __call__(self, prefix: str) -> str:
        if prefix in ("fx", "mk", "mr"):
            self.own += 1
            return f"{prefix}{WRITER}.{self.own}"
        self.n += 1
        return f"{NEW}k{prefix}{self.n}"      # never one of a transform's own refs ("new:c1")


def _by_id(rows) -> dict:
    return {str(r.get("id")): r for r in rows or () if isinstance(r, dict) and r.get("id") is not None}


def patch(document: dict, before: dict, after: dict) -> dict:
    """The kittyPatch (version 2) that turns `document` (whose view is
    `before`) into the document whose view is `after`.

    Ids are kept: a clip, track or timeline of `after` with an id of the
    document is put on that id (its record with the changed fields written
    over); one with any other id is new (a `new:` ref; a clip copied from
    another carries that clip's record as its base through SOURCE, so a
    language tab's copies keep their words' looks). A caption heard in a
    clip the patch takes away is put without `heard` in the same patch, so
    the editor never deletes it with its clip (the heard rule, concat-doc
    commands/heard.rs). NotExpressible for a change that can't be said."""
    mint = _Mint(document)
    after = copy.deepcopy(after)
    rehear(before, after)
    media_table = document.get("media") or {}
    items_table = document.get("items") or {}
    lanes_table = document.get("lanes") or {}
    seq_table = document.get("sequences") or {}
    out: dict = {"op": PATCH,
                 "media": {"put": {}, "remove": []}, "sequences": {"put": {}, "remove": []},
                 "lanes": {"put": {}, "remove": []}, "items": {"put": {}, "remove": []}}

    # Media: new files by their path (the editor probes them); none removed
    # unless no item of `after` plays it and it is gone from `after`.
    refs: dict[str, str] = {}
    old_media, new_media = _by_id(before.get("media")), _by_id(after.get("media"))
    for mid, rec in new_media.items():
        if mid in media_table:
            continue
        ref = mid if mid.startswith(NEW) else mint("m")
        refs[mid] = ref
        out["media"]["put"][ref] = {"$probe": rec.get("$probe") or rec.get("path")}
    out["media"]["remove"] = [mid for mid in old_media if mid not in new_media and mid in media_table]
    media_kinds = {**{mid: _media_kind(rec) for mid, rec in media_table.items()},
                   **{refs.get(mid, mid): rec.get("kind", "video") for mid, rec in new_media.items()}}

    def ref(table: dict, value, prefix: str):
        if value is None:
            return None
        value = str(value)
        if value in table or value in refs:
            return refs.get(value, value)
        refs[value] = value if value.startswith(NEW) else mint(prefix)
        return refs[value]

    old_tls, new_tls = _by_id(before.get("timelines")), _by_id(after.get("timelines"))
    old_clips = {cid: c for tl in old_tls.values() for cid, c in _by_id(tl.get("clips")).items()}
    new_clips = {cid: (c, tid) for tid, tl in new_tls.items() for cid, c in _by_id(tl.get("clips")).items()}

    # Sequences.
    for sid in old_tls:
        if sid not in new_tls and sid in seq_table:
            out["sequences"]["remove"].append(sid)
    for sid, tl in new_tls.items():
        if sid in seq_table:
            was = old_tls.get(sid) or {}
            rec = copy.deepcopy(seq_table[sid])
            if tl.get("name") != was.get("name"):
                rec["name"] = tl.get("name")
                out["sequences"]["put"][sid] = rec
            if any(tl.get(k) != was.get(k) for k in set(tl) | set(was) if k.startswith(KITTY_PREFIX)):
                _put_kitty(rec, tl, was)
                out["sequences"]["put"][sid] = rec
            continue
        source = tl.get(SOURCE) if isinstance(tl.get(SOURCE), str) else None
        base = seq_table.get(source) or next(iter(seq_table.values()), {})
        rec = own_ids({k: copy.deepcopy(v) for k, v in base.items() if k not in (IMPORTED, WAS)}, mint)
        rec["name"] = tl.get("name", "")
        _put_kitty(rec, {k: v for k, v in tl.items() if k.startswith(KITTY_PREFIX) and k != WAS}, {})
        out["sequences"]["put"][ref(seq_table, sid, "tl")] = rec
    order = [refs.get(sid, sid) for sid in new_tls]
    if order != tabs(document):
        out["sequences"]["tabs"] = order
    shown = after.get("activeTimelineId")
    if shown is not None and refs.get(str(shown), shown) != showing(document):
        out["sequences"]["showing"] = refs.get(str(shown), shown)

    # Lanes: kept in their order; a new one gets a key between its
    # neighbours (the editor's own rule).
    for sid, tl in new_tls.items():
        tracks = [t for t in tl.get("tracks") or () if isinstance(t, dict)]
        was_tracks = _by_id((old_tls.get(sid) or {}).get("tracks"))
        keys = [str(lanes_table[str(t.get("id"))].get("order"))
                if str(t.get("id")) in lanes_table and lanes_table[str(t["id"])].get("sequence") == sid else None
                for t in tracks]
        known = [k for k in keys if k is not None]
        if known != sorted(known) or len(set(known)) != len(known):
            raise NotExpressible("A change never reorders the lanes it keeps.")
        for at, track in enumerate(tracks):
            tid = str(track.get("id"))
            if keys[at] is None:
                low = next((keys[i] for i in range(at - 1, -1, -1) if keys[i] is not None), None)
                high = next((keys[i] for i in range(at + 1, len(keys)) if keys[i] is not None), None)
                keys[at] = order_between(low, high)
                rec = {"sequence": refs.get(sid, sid), "order": keys[at]}
                for key in ("visible", "muted", "locked"):
                    if key in track:
                        rec[key] = track[key]
                # A new caption lane in another lane's caption look (the
                # voice-over's captions in the clip's): that lane's id as SOURCE.
                source = track.get(SOURCE)
                if isinstance(source, str) and isinstance(lanes_table.get(source), dict) \
                        and isinstance(lanes_table[source].get("captions"), dict):
                    rec["captions"] = copy.deepcopy(lanes_table[source]["captions"])
                _put_kitty(rec, track, {})
                out["lanes"]["put"][ref(lanes_table, tid, "t")] = rec
            elif track != was_tracks.get(tid):
                rec = copy.deepcopy(lanes_table[tid])
                for key in ("visible", "muted", "locked"):
                    if track.get(key) != (was_tracks.get(tid) or {}).get(key):
                        if key in track:
                            rec[key] = track[key]
                        else:
                            rec.pop(key, None)
                _put_kitty(rec, track, was_tracks.get(tid) or {})
                out["lanes"]["put"][tid] = rec
    for sid, tl in old_tls.items():
        kept = {str(t.get("id")) for t in (new_tls.get(sid) or {}).get("tracks") or () if isinstance(t, dict)}
        for track in tl.get("tracks") or ():
            tid = str(track.get("id"))
            if tid not in kept and tid in lanes_table:
                out["lanes"]["remove"].append(tid)

    # Items.
    removed = [cid for cid in old_clips if cid not in new_clips and cid in items_table]
    out["items"]["remove"] = removed
    for cid, (clip, _tid) in new_clips.items():
        clip = dict(clip)
        clip["trackId"] = ref(lanes_table, clip.get("trackId"), "t")
        if isinstance(clip.get(HEARD), dict):
            clip[HEARD] = {**clip[HEARD], "clip": ref(items_table, clip[HEARD].get("clip"), "c")}
        if clip.get("mediaId") is not None and clip.get("kind") != "text":
            clip["mediaId"] = refs.get(str(clip["mediaId"]), clip["mediaId"])
        if cid in items_table:
            was = old_clips.get(cid)
            if was is not None and {k: v for k, v in clip.items() if k != SOURCE} == \
                    {**was, "trackId": clip["trackId"], "mediaId": clip.get("mediaId", was.get("mediaId"))} \
                    and clip["trackId"] == items_table[cid].get("lane"):
                continue
            out["items"]["put"][cid] = record_item(clip, items_table[cid], was, media_kinds, mint)
            continue
        source = clip.get(SOURCE)
        base = items_table.get(source) if isinstance(source, str) else None
        base_view = old_clips.get(source) if base is not None else None
        if base is not None:
            base = {k: v for k, v in copy.deepcopy(base).items() if k not in ("heard", "unheard", "link")}
            for key in [k for k in base if k.startswith(KITTY_PREFIX)]:
                base.pop(key)
            if isinstance(base.get(IMPORTED), dict):
                base[IMPORTED] = {k: v for k, v in base[IMPORTED].items() if not k.startswith(KITTY_PREFIX)} \
                    or None
                if base[IMPORTED] is None:
                    base.pop(IMPORTED)
            base_view = {k: v for k, v in (base_view or {}).items() if not k.startswith(KITTY_PREFIX)}
        record = record_item(clip, base, base_view, media_kinds, mint)
        out["items"]["put"][ref(items_table, cid, "c")] = record if base is None else own_ids(record, mint)

    # The heard rule: a caption heard in a clip taken away keeps its place.
    gone = set(removed)
    for iid, item in items_table.items():
        if iid in gone or not isinstance(item, dict):
            continue
        put = out["items"]["put"].get(iid, item)
        heard = put.get("heard")
        if not isinstance(heard, dict) or heard.get("clip") not in gone:
            continue
        put = out["items"]["put"].setdefault(iid, copy.deepcopy(item))
        put.pop("heard", None)
        put.pop("unheard", None)
    # The project's own hints (the phone preview's app): set, or None to take off.
    hints = {k: v for k, v in after.items() if k.startswith(KITTY_PREFIX) and k != WAS}
    was = {k: v for k, v in before.items() if k.startswith(KITTY_PREFIX) and k != WAS}
    document_put = {k: v for k, v in hints.items() if was.get(k) != v}
    document_put.update({k: None for k in was if k not in hints})
    if document_put:
        out["document"] = document_put
    for table in ("media", "sequences", "lanes", "items"):
        if not out[table]["put"]:
            del out[table]["put"]
        if not out[table]["remove"]:
            del out[table]["remove"]
        if not out[table]:
            del out[table]
    return out


def empty(command: dict) -> bool:
    return not any(command.get(t) for t in (*DOC_KEYS, "document"))


def copy_of(clip: dict, new_id: str) -> dict:
    """A copy of view clip `clip` under `new_id` that remembers the record
    it came from (patch() then keeps what Clips Kitty does not know)."""
    out = copy.deepcopy(clip)
    out[SOURCE] = clip.get(SOURCE) or clip.get("id")
    out["id"] = new_id
    return out


# ---- the id stamp of a converted project -------------------------------------------------------

def earlier_ids(document: dict, earlier: dict | None = None) -> dict[str, str]:
    """{earlier timeline id: sequence id} of a converted project: from each
    sequence's kittyWas stamp (the fork's import hook), else by the tabs'
    order and names against the earlier file (`earlier`, its
    concat.earlier.json), which is exact for every project Clips Kitty 3.0
    made (its tab names are unique)."""
    out = {}
    for sid, seq in (document.get("sequences") or {}).items():
        was = kitty(seq, WAS)
        if isinstance(was, str) and was:
            out[was] = sid
    if out or not isinstance(earlier, dict):
        return out
    old = [t for t in earlier.get("timelines") or () if isinstance(t, dict)]
    new = tabs(document)
    if len(old) != len(new):
        return out
    for timeline, sid in zip(old, new):
        if str(timeline.get("name", "")) == str(document["sequences"][sid].get("name", "")):
            out[str(timeline.get("id"))] = sid
    if len(out) != len(old) and len(old) == 1:
        out = {str(old[0].get("id")): new[0]}
    return out
