"""What Clips Kitty may ask the editor to do to the project on screen (editor
suite step KL, live edits): the allow-list of Concat's own commands, the
check of every file path a command names, and the structural change
(`kittyPatch`, a command of the fork) between two versions of a project's
document.

The editor checks each command again as it applies it; this is the engine's
check, and ui/src/main/editorLive.ts mirrors the list and the path rule (the
engine is a separate process, so the main process checks once more).

Standard library only when imported (kitty_editor/__init__.py).
"""

from __future__ import annotations

import copy
import os
import secrets
from pathlib import Path

# Concat's own commands (concat-project/src/commands/mod.rs), by group.
CLIP_OPS = ("addClip", "addClipAtFirstFree", "addClipsInSequence", "moveClips", "trimClip", "splitClips",
            "removeClips", "freezeFrame", "replaceClipMedia", "matchClip")
TITLE_OPS = ("addTextClip", "updateClip", "styleTextRange", "clearTextStyles")
SPEED_OPS = ("setClipSpeed", "setClipSpeedCurve")
TRANSFORM_OPS = ("setClipTransform", "frameClip")
KEY_OPS = ("setClipKey", "clearClipKey", "clearClipKeys", "setEffectKey", "clearEffectKey", "clearEffectKeys",
           "setMaskKey", "clearMaskKey", "clearMaskKeys")
TRACK_OPS = ("addTrack", "removeTrack", "setTrackFlag")
MEDIA_OPS = ("addFont", "addMedia")
ALLOWED_OPS = frozenset(CLIP_OPS + TITLE_OPS + SPEED_OPS + TRANSFORM_OPS + KEY_OPS + TRACK_OPS + MEDIA_OPS
                        + ("batch",))
# The fork's structural command: only for the engine's own changes.
PATCH = "kittyPatch"
PATCH_KINDS = frozenset({"layout", "animations"})
# A batch inside a batch inside ... : more than this is refused.
MAX_DEPTH = 8
# The refs a kittyPatch mints its new ids from.
NEW = "new:"
# The keys of a clip or track that name another item; a `new:` ref is only
# ever in one of these.
REF_KEYS = ("id", "trackId", "mediaId")


class NotAllowed(ValueError):
    """A command that is not on the list (or a kittyPatch outside the
    engine's own changes, or a malformed one)."""

    code = "not_allowed"


class BadPath(ValueError):
    """A command naming a file outside the project's home and Clips Kitty's
    data folder."""

    code = "path"


def _op(command) -> str:
    if not isinstance(command, dict) or not isinstance(command.get("op"), str):
        raise NotAllowed("That isn't an editor command.")
    return command["op"]


def check(command, *, kind: str = "", roots=(), depth: int = 0) -> None:
    """Raise NotAllowed or BadPath unless `command` (and every command in a
    batch, however deep) is on the list and names files only under `roots`.
    `kind` is who asks: "layout" and "animations" (the engine's own
    structural changes) may send a kittyPatch; nobody else may."""
    if depth > MAX_DEPTH:
        raise NotAllowed("That change is nested too deeply.")
    op = _op(command)
    if op == PATCH:
        if kind not in PATCH_KINDS:
            raise NotAllowed("Only Clips Kitty's own layout and animation changes can rebuild lanes.")
        _check_patch(command)
    elif op not in ALLOWED_OPS:
        raise NotAllowed(f"Clips Kitty can't do {op!r} in the editor from here.")
    if op == "batch":
        inner = command.get("commands")
        if not isinstance(inner, list) or not inner:
            raise NotAllowed("A batch needs its commands.")
        for one in inner:
            check(one, kind=kind, roots=roots, depth=depth + 1)
    if op == "addMedia":
        item = command.get("item")
        if not (isinstance(item, dict) and isinstance(item.get("$probe"), str)):
            raise NotAllowed("A file is added by its path only; the editor reads it itself.")
    if depth == 0:
        for path in paths(command):
            if not inside(path, roots):
                raise BadPath("That file is outside this project's folder.")


def _check_patch(command: dict) -> None:
    for item in command.get("media") or ():
        if not (isinstance(item, dict) and str(item.get("ref", "")).startswith(NEW)
                and isinstance(item.get("item"), dict) and isinstance(item["item"].get("$probe"), str)):
            raise NotAllowed("A new file in a lane change is added by its path only.")
    timelines = command.get("timelines")
    if not isinstance(timelines, list):
        raise NotAllowed("A lane change needs its timelines.")
    for entry in timelines:
        if not (isinstance(entry, dict) and isinstance(entry.get("id"), str)):
            raise NotAllowed("A lane change names each timeline.")
        for part in ("tracks", "clips"):
            body = entry.get(part) or {}
            if not isinstance(body, dict):
                raise NotAllowed("A lane change lists what it removes and puts.")
            for key in ("remove", "put"):
                if not isinstance(body.get(key, []), list):
                    raise NotAllowed("A lane change lists what it removes and puts.")
            for put in body.get("put") or ():
                if not (isinstance(put, dict) and isinstance(put.get("id"), str)):
                    raise NotAllowed("Every lane and piece in a lane change has an id.")
        for track in (entry.get("tracks") or {}).get("put") or ():
            extra = {k for k in track if k.startswith("kitty")}
            if extra - {"kittyRole"}:
                raise NotAllowed("A lane carries only its role.")


def paths(command) -> list[str]:
    """Every file path a command names (`path` and `$probe` values, at any
    depth: batches, media items, fonts, a kittyPatch's media)."""
    found: list[str] = []

    def walk(value, key: str = "") -> None:
        if isinstance(value, dict):
            for k, v in value.items():
                walk(v, k)
        elif isinstance(value, list):
            for v in value:
                walk(v, key)
        elif isinstance(value, str) and key in ("path", "$probe"):
            found.append(value)

    walk(command)
    return found


def _real(path) -> str:
    try:
        return os.path.normcase(os.path.realpath(str(path)))
    except (OSError, ValueError):
        return ""


def inside(path, roots) -> bool:
    """Whether `path` is (after following links and junctions) under one of
    `roots`. A relative path, an empty one or a root that can't be resolved
    never counts."""
    if not isinstance(path, str) or not path or not Path(path).is_absolute():
        return False
    real = _real(path)
    if not real:
        return False
    for root in roots:
        base = _real(root)
        if not base:
            continue
        if real == base or real.startswith(base.rstrip("\\/") + os.sep):
            return True
    return False


# ---- the structural change between two documents ------------------------------------------------

class NotExpressible(ValueError):
    """Two documents differ in a way a kittyPatch can't carry (a tab added,
    a timeline's own settings, a file taken out of the bin)."""


def _by_id(items) -> dict:
    return {str(i.get("id")): i for i in items or () if isinstance(i, dict) and i.get("id") is not None}


def settle_links(document: dict, *, salt: str | None = None) -> dict:
    """Link values (kittyTimeLink and kittyLookLink) a transform made from a
    `new:` id (reframe.split links a new piece to itself) become plain
    group names, the same for every piece that shares one: refs are only
    ever resolved in ids. In place; the document returned."""
    salt = salt or secrets.token_hex(3)
    renamed: dict[str, str] = {}
    for timeline in document.get("timelines") or ():
        if not isinstance(timeline, dict):
            continue
        for clip in timeline.get("clips") or ():
            if not isinstance(clip, dict):
                continue
            for key, value in list(clip.items()):
                if key in REF_KEYS or not key.startswith("kitty") or not isinstance(value, str):
                    continue
                if value.startswith(NEW):
                    clip[key] = renamed.setdefault(value, f"kl{salt}{value[len(NEW):]}")
    return document


def diff(old: dict, new: dict) -> dict:
    """The kittyPatch that turns document `old` into `new`: per timeline,
    the lanes and pieces taken off and those put (new ones by their `new:`
    ref, changed ones whole under their own id), and the new files in the
    bin (`new:` media with a `$probe` path). Raises NotExpressible for
    anything else that differs. Applied in order (media, removes, puts by
    ascending index) it gives `new` exactly."""
    old_media, new_media = _by_id(old.get("media")), _by_id(new.get("media"))
    media = []
    for mid, item in new_media.items():
        if mid in old_media:
            continue
        probe = item.get("$probe") or item.get("path")
        if not mid.startswith(NEW) or not isinstance(probe, str):
            raise NotExpressible("A file in the bin can only be added by a new ref.")
        media.append({"ref": mid, "item": {"$probe": probe}})
    if set(old_media) - set(new_media):
        raise NotExpressible("A lane change never takes a file out of the bin.")
    old_tls, new_tls = _by_id(old.get("timelines")), _by_id(new.get("timelines"))
    if list(old_tls) != list(new_tls):
        raise NotExpressible("A lane change never adds or removes a tab.")
    timelines = []
    for tid, new_tl in new_tls.items():
        old_tl = old_tls[tid]
        others = set(old_tl) | set(new_tl)
        for key in others - {"tracks", "clips"}:
            if old_tl.get(key) != new_tl.get(key):
                raise NotExpressible(f"A lane change never changes a tab's {key}.")
        entry = {"id": tid, "tracks": _diff_tracks(old_tl.get("tracks"), new_tl.get("tracks")),
                 "clips": _diff_clips(old_tl.get("clips"), new_tl.get("clips"))}
        if any(entry[p]["remove"] or entry[p]["put"] for p in ("tracks", "clips")):
            timelines.append(entry)
    return {"op": PATCH, "media": media, "timelines": timelines}


def _diff_tracks(old, new) -> dict:
    old_by, new_list = _by_id(old), [t for t in new or () if isinstance(t, dict)]
    new_ids = [str(t.get("id")) for t in new_list]
    removed = [tid for tid in old_by if tid not in set(new_ids)]
    kept_order = [tid for tid in (str(t.get("id")) for t in old or () if isinstance(t, dict)) if tid in set(new_ids)]
    if kept_order != [tid for tid in new_ids if tid in old_by]:
        raise NotExpressible("A lane change never reorders the lanes it keeps.")
    put = []
    for index, track in enumerate(new_list):
        tid = str(track.get("id"))
        if tid in old_by and old_by[tid] == track:
            continue
        put.append({**copy.deepcopy(track), "index": index})
    return {"remove": removed, "put": put}


def _diff_clips(old, new) -> dict:
    old_by, new_by = _by_id(old), _by_id(new)
    removed = [cid for cid in old_by if cid not in new_by]
    put = [copy.deepcopy(clip) for cid, clip in new_by.items() if old_by.get(cid) != clip]
    return {"remove": removed, "put": put}


def empty(patch: dict) -> bool:
    """A kittyPatch that changes nothing."""
    return not patch.get("media") and not patch.get("timelines")
