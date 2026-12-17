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

import os
import secrets
from pathlib import Path

# Concat's own commands (the wire of concat-api wire.rs, Concat 0.2.14), by
# group. 0.2.13 took matchClip away; captions sit on caption lanes now
# (placeCaptions, setCaptionLook).
CLIP_OPS = ("addClip", "addClipAtFirstFree", "addClipsInSequence", "moveClips", "moveClipsToNewTrack",
            "trimClip", "splitClips", "duplicateClips", "removeClips", "freezeFrame", "replaceClipMedia")
TITLE_OPS = ("addTextClip", "updateClip", "styleTextRange", "clearTextStyles", "placeCaptions", "setCaptionLook")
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
PATCH_KINDS = frozenset({"layout", "animations", "languages", "voiceover"})
# kittyPatch version 2: tables of the editor's own records (kitty_editor/doc.py).
PATCH_TABLES = ("media", "sequences", "lanes", "items")
# Clips Kitty's own keys a record of a kittyPatch may carry, by table.
PATCH_KEYS = {"lanes": {"kittyRole", "kittyCaptions"},
              "items": {"kittyRole", "kittyTimeLink", "kittyLookLink", "kittyReframe", "kittyAnimation",
                        "kittyAnimationAdd", "kittyBlend", "kittyVoice"},
              "sequences": set(), "media": set()}
# The project's own hints a kittyPatch may set (the phone preview's app).
DOCUMENT_KEYS = frozenset({"kittyPhonePreview"})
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
    `kind` is who asks: "layout", "animations", "languages" and
    "voiceover" (the engine's own structural changes) may send a kittyPatch;
    nobody else may. Only a voice-over's patch may put a voice-over line
    (kittyVoice) in."""
    if depth > MAX_DEPTH:
        raise NotAllowed("That change is nested too deeply.")
    op = _op(command)
    if op == PATCH:
        if kind not in PATCH_KINDS:
            raise NotAllowed("Only Clips Kitty's own layout and animation changes can rebuild lanes.")
        _check_patch(command, kind)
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


def _check_patch(command: dict, kind: str = "") -> None:
    """A kittyPatch (version 2): per table, records put by id (or `new:`
    ref) and ids removed; a new file only by its path; Clips Kitty's own
    keys only where they belong. The editor checks every record again by
    its own rules and takes all of it or none."""
    for key in command:
        if key not in ("op", "document", *PATCH_TABLES):
            raise NotAllowed("A lane change holds only the project's tables.")
    hints = command.get("document") or {}
    if not isinstance(hints, dict) or set(hints) - DOCUMENT_KEYS:
        raise NotAllowed("A lane change sets only Clips Kitty's own project hints.")
    for table in PATCH_TABLES:
        body = command.get(table) or {}
        if not isinstance(body, dict):
            raise NotAllowed("A lane change lists what it removes and puts.")
        puts, removes = body.get("put") or {}, body.get("remove") or []
        if not isinstance(puts, dict) or not isinstance(removes, list):
            raise NotAllowed("A lane change lists what it removes and puts.")
        if not all(isinstance(r, str) for r in removes):
            raise NotAllowed("Every lane and piece in a lane change has an id.")
        for rid, record in puts.items():
            if not (isinstance(rid, str) and rid and isinstance(record, dict)):
                raise NotAllowed("Every lane and piece in a lane change has an id.")
            if table == "media":
                if not (rid.startswith(NEW) and set(record) == {"$probe"} and isinstance(record["$probe"], str)):
                    raise NotAllowed("A new file in a lane change is added by its path only.")
                continue
            extra = {k for k in record if k.startswith("kitty")} - PATCH_KEYS[table]
            if extra:
                raise NotAllowed("A lane change carries only Clips Kitty's own keys.")
            if table == "items" and "kittyVoice" in record and kind != "voiceover" \
                    and record_is_new(rid):
                raise NotAllowed("Only the voice-over tool adds voice-over lines.")
        for key in ("tabs",):
            if key in body and not (isinstance(body[key], list) and all(isinstance(t, str) for t in body[key])):
                raise NotAllowed("A lane change lists its tabs by id.")


def record_is_new(rid: str) -> bool:
    """A record a patch adds (a `new:` ref), not one it puts on its own id
    (a layout change keeps a voice-over line it moves)."""
    return isinstance(rid, str) and rid.startswith(NEW)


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
# kitty_editor/doc.py patch() makes it (version 2).

class NotExpressible(ValueError):
    """Two documents differ in a way a kittyPatch can't carry."""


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
