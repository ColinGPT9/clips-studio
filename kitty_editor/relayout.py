"""The Layout picker on the Editor page (editor suite step KG): a clip's
project rebuilt in another layout, its cuts, captions and the rest kept.

Two steps, like the language tabs (kitty_editor/languages.py), because the
editor's window holds the project while it is shown:

- prepare (the engine's `editor_layout` job, while the person keeps
  editing): works out the new lanes (kitty_editor/sections.py) and makes
  what they need: the heads in a gaming layout's webcams when they are not
  known, the tracker's framing read back from the clip for Auto (step RF:
  kitty_editor/reframe.py; a framed base video when it can't be read), or
  the people in each shot for Two boxes. Kept in
  <project home>/layout/pending.json;
- apply (POST /editor/projects/{id}/layout/apply, with the editor's window
  closed for a few seconds): the main lane is pointed at the new video
  (the source, or Auto's base), its pieces' times moved between the two
  clocks, the old section lanes taken off and the new ones placed. Only
  picture lanes change: cuts, speed, titles, music and language tabs stay as
  they are, and the captions too, except that those nobody moved go where
  the layout wants them (reframe.py caption_rows).

Standard library only when imported (kitty_editor/__init__.py).
"""

from __future__ import annotations

import copy
import itertools
import json
import os
from pathlib import Path

from kitty_editor import live, registry, sections

PENDING = "pending.json"
NOT_APPLIED = "The layout could not be changed. Your project is as it was."
HELD = "The editor still has this project open."
SOURCE_GONE = "This clip's original video isn't in Clips Kitty any more, so its layout can't be changed here."


class Held(RuntimeError):
    """Another program (the editor's window) has the project open."""


class Failed(RuntimeError):
    """The layout could not be changed; the project is as it was."""


def folder(data_dir, project_id: str) -> Path:
    return registry.folder(data_dir, project_id) / "layout"


def _write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(temp, path)


def _read_pending(data_dir, project_id: str) -> dict | None:
    try:
        found = json.loads((folder(data_dir, project_id) / PENDING).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return found if isinstance(found, dict) and isinstance(found.get("lanes"), list) else None


def has_pending(data_dir, project_id: str) -> bool:
    return _read_pending(data_dir, project_id) is not None


def pending_video(data_dir, project_id: str) -> str:
    """The video the pending layout plays, "" when none is pending."""
    return str((_read_pending(data_dir, project_id) or {}).get("video") or "")


def drop(data_dir, project_id: str) -> None:
    """Forget the layout made for the project: the person was told it did
    not go in and to try again, so it must never go in later on its own (at
    the next open, black-box run 2 X2)."""
    with registry.project_lock(project_id):
        try:
            (folder(data_dir, project_id) / PENDING).unlink()
        except OSError:
            pass


def choice_of(body: dict) -> dict:
    """The picker's answer as the manifest keeps it: {"kind": "gaming",
    "gaming": settings} or {"kind": "framing", "crop": ...}. ValueError for
    anything else."""
    gaming, crop = body.get("gaming"), body.get("crop")
    if isinstance(gaming, dict) and crop is None:
        from gaming.layout import PRESETS

        if gaming.get("preset") is not None and gaming.get("preset") not in PRESETS:
            raise ValueError("That layout doesn't exist.")
        return {"kind": "gaming", "gaming": {k: gaming[k] for k in sections.LAYOUT_KEYS if k in gaming}}
    if crop in sections.FRAMINGS and gaming is None:
        return {"kind": "framing", "crop": crop}
    raise ValueError("Pick one layout.")


def prepare(data_dir, project_id: str, body: dict, *, row, config: dict, progress=None) -> dict:
    """Work out the new layout's lanes for the project of clip `row` and make
    what they need; kept in layout/pending.json. Raises ValueError with a
    sentence for the person when it can't be done."""
    from core.paths import cached_source
    from kitty_editor import build, fastbase

    manifest = registry.load(data_dir, project_id)
    choice = choice_of(body)
    opts = json.loads(row["render_opts"]) if row["render_opts"] else {}
    source = cached_source(Path(data_dir) / "downloads", row["video_id"])
    if source is None or not Path(source).is_file():
        raise ValueError(SOURCE_GONE)
    start, length = fastbase.window(row, opts, config)
    info = build.probe(source)
    if not info["video"]:
        raise ValueError(SOURCE_GONE)
    width, height = int(info["width"]), int(info["height"])
    # Whether the clip's sound was levelled (core.pipeline: normalize_audio),
    # so a layout from the source levels it too (transform).
    pending = {"layout": choice, "start": start, "length": length,
               "level": bool(opts.get("normalize_audio", True))}
    heads = None
    if choice["kind"] == "gaming":
        settings = choice["gaming"]
        cached = manifest.get("heads") if isinstance(manifest.get("heads"), dict) else {}
        heads = sections.heads_from(opts, settings, width, height, cached)
        if heads is None:
            if progress:
                progress("Finding the faces in the webcams", 0, 1)
            found = sections.look_for_heads(source, settings, width, height, (start, length),
                                            (config.get("tracking") or {}).get("detector") or "yolov8n-pose.pt")
            pending["heads"] = found
            heads = sections.heads_px(found, width, height)
        pending.update(video=str(Path(source)), clock="source",
                       lanes=sections.gaming_specs(settings, width, height, heads))
    elif choice["crop"] in ("letterbox", "center"):
        pending.update(video=str(Path(source)), clock="source",
                       lanes=sections.framing_specs(choice["crop"], width, height))
    elif _reframed(pending, choice["crop"], data_dir, project_id, row, opts, config, source, (width, height),
                   info, progress):
        pass            # Auto or Two boxes from the source (step RF)
    else:
        # Auto: the tracker's framing, rendered as the clip's base video.
        if progress:
            progress("Framing the clip", 0, 1)
        from core import modes

        tracked = sections.gaming_of(opts) is None and not modes.shows_two_people(opts) and opts.get("crop", "track") == "track"
        # "gaming": None keeps a gaming job's split off (core.pipeline D33).
        plain = {**{k: v for k, v in opts.items() if k not in ("gaming", "two_people")}, "crop": "track",
                 "gaming": None}
        auto_row = {k: row[k] for k in row.keys()}
        auto_row["render_opts"] = json.dumps(plain)
        if not tracked:
            # The clip's own file has another layout: no tracked crop to read back from it.
            auto_row["path"] = None
        home = registry.folder(data_dir, project_id)
        made = build.render_base(auto_row, config, data_dir, home / "work-layout")
        if made is None:
            raise ValueError(SOURCE_GONE)
        target = registry.unique_target(home / "media", registry.safe_name(f"{manifest.get('name') or 'Clip'} auto",
                                                                        "Clip auto"))
        target.parent.mkdir(parents=True, exist_ok=True)
        os.replace(made, target)
        pending.update(video=str(target), clock="base", lanes=sections.framing_specs("track", 1080, 1920),
                       seconds=float(build.probe(target)["seconds"] or 0),
                       base_key=build.base_key(auto_row, config, data_dir))
    from kitty_editor.reframe import caption_rows

    pending["caption_rows"] = caption_rows(
        opts, config, gaming=choice.get("gaming"), heads=heads, framing=pending.get("reframe"), size=(width, height))
    if pending.get("clock") == "source" and pending["level"]:
        # One gain for the whole clip, measured here once, so every piece
        # (and every piece a cut makes later) gets the same (transform).
        pending["level_gain"] = sections.level_gain(source, start, length)
    _write_json(folder(data_dir, project_id) / PENDING, pending)
    return {"layout": choice}


def _reframed(pending: dict, crop: str, data_dir, project_id: str, row, opts: dict, config: dict, source,
              size: tuple, info: dict, progress) -> bool:
    """Auto from the source, placed by the clip's own framing, or Two boxes
    (kitty_editor/reframe.py), into `pending`. False for Auto when the
    clip's framing can't be read: it is made as a base video then."""
    from kitty_editor import reframe

    if (crop == "track" and not reframe.candidate(opts, config, row["path"])
            and not reframe.auto_of_two_people(opts, config)):
        return False
    if progress:
        progress("Framing the clip" if crop == "track" else "Finding the people in each shot", 0, 1)
    try:
        lanes, framing = reframe.prepare(crop, row, opts, config, source, registry.folder(data_dir, project_id),
                                         size=size, start=pending["start"], length=pending["length"],
                                         fps=f"{info['fps_num']}/{info['fps_den']}")
    except reframe.NotReframed:
        return False
    pending.update(video=str(Path(source)), clock="source", lanes=lanes, reframe=framing)
    return True


def _forget_dropped(project: dict, old_video, video: Path, media_folder: Path, keep: set) -> None:
    """Take the old layout's video out of the project's bin when the server
    deletes that file after the change (a video in the project's own media
    folder, kitty_editor_api _drop_old_video), so the editor does not ask
    for a missing file on the next open. An item a piece still uses stays."""
    if not old_video or registry.same_path(old_video, video):
        return
    old = Path(str(old_video))
    try:
        if old.parent.resolve() != media_folder.resolve():
            return
    except OSError:
        return
    gone = set(sections.media_ids_for(project, old)) - keep
    if not gone:
        return
    used = {str(clip.get("mediaId")) for timeline in project.get("timelines") or () if isinstance(timeline, dict)
            for clip in timeline.get("clips") or () if isinstance(clip, dict)}
    project["media"] = [item for item in project.get("media") or ()
                        if not (isinstance(item, dict) and str(item.get("id")) in gone - used)]


def _clock(manifest: dict) -> str:
    """Whether the project's pieces count the source's time ("source", made
    from the source in step KG) or the base video's ("base")."""
    return "source" if manifest.get("clock") == "source" else "base"


def _hold_inside(clip: dict, seconds) -> None:
    """A piece that ends past the new video's end ends with it: a base made
    of a clip at the very end of its video is a few frames shorter than the
    source said, and the editor refuses a piece that shows more than there
    is."""
    speed = float(clip.get("speed") or 1.0)
    if not seconds or speed <= 0 or clip.get("speedCurve"):
        return
    room = (float(seconds) - float(clip["sourceStart"])) / speed
    if 0 < room < float(clip.get("duration") or 0.0):
        clip["duration"] = round(room, 6)


# The manifest fields a layout change sets, which an undo in the editor puts
# back (kitty_editor/live.py reconcile).
FIELDS = ("layout", "video_file", "clock", "base_key", "notes", "caption_row")


def transform(project: dict, pending: dict, manifest: dict, mint, *, video_ids: list) -> dict:
    """The layout change itself, on a project document in place (and
    returned): the main lane pointed at the new video (`video_ids`, its
    media items) with its pieces moved between the two clocks, cut at the
    camera shots for Auto (step RF), the old section lanes taken off and the
    new ones placed. The same for the file (apply) and for the editor's
    window (apply_live); `mint(prefix)` gives the new ids."""
    from kitty_editor import reframe

    old_ids = set(sections.media_ids_for(project, manifest.get("video_file") or ""))
    shift = 0.0
    before, after = _clock(manifest), pending.get("clock", "source")
    if before != after:
        shift = float(pending["start"]) if after == "source" else -float(pending["start"])
    for timeline in project.get("timelines") or ():
        if not isinstance(timeline, dict):
            continue
        ours = old_ids | set(video_ids)
        lane = sections.main_lane(timeline, ours)
        for clip in timeline.get("clips") or ():
            if (isinstance(clip, dict) and str(clip.get("trackId")) == str(lane)
                    and str(clip.get("mediaId")) in ours):
                clip["sourceStart"] = round(max(0.0, float(clip.get("sourceStart") or 0.0) + shift), 6)
                _hold_inside(clip, pending.get("seconds"))
                clip["mediaId"] = video_ids[0]
    framing = pending.get("reframe")
    if framing:     # cut at the camera shots before the lanes are copied (step RF)
        reframe.split(project, framing, mint, set(video_ids))
    sections.place(project, pending["lanes"], set(video_ids), mint, captions=manifest.get("captions"))
    reframe.tag(project, pending["lanes"], framing)
    rows = pending.get("caption_rows")
    if rows:        # the captions nobody moved go where this layout wants them
        if manifest.get("caption_row") is not None:
            rows = {**rows, "ours": [*rows["ours"], manifest["caption_row"]]}
        for timeline in project.get("timelines") or ():
            if isinstance(timeline, dict):
                reframe.place_captions(timeline, rows, framing, manifest.get("captions"), set(video_ids))
    if before != after:
        # The source's sound is levelled in the editor as the clip's render
        # levelled it; a base video already is (sections.level_main_lane).
        # The same clock keeps the pieces' sound as the person left it.
        gain = pending.get("level_gain") if after == "source" and pending.get("level", True) else None
        sections.level_main_lane(project, video_ids, gain)
    return project


def _note(m: dict, pending: dict, video: Path, manifest: dict) -> None:
    """The manifest after a layout change. `manifest`: as the change was
    planned on, an undo in the editor already taken into account."""
    after = pending.get("clock", "source")
    for key in FIELDS:
        if key in manifest:
            m[key] = copy.deepcopy(manifest[key])
    m.update(layout=pending["layout"], video_file=str(video), clock=after)
    if pending.get("caption_rows"):
        m["caption_row"] = pending["caption_rows"]["row"]
    if pending.get("heads"):
        m["heads"] = {**(m.get("heads") or {}), **pending["heads"]}
    if after == "base":
        m["base_key"] = pending.get("base_key")
    else:
        m.pop("base_key", None)
    m["notes"] = [n for n in m.get("notes") or () if n != "framing_baked"] + (
        ["framing_baked"] if after == "base" else [])


def _fields(m: dict) -> dict:
    return {k: copy.deepcopy(m.get(k)) for k in FIELDS}


def apply_live(data_dir, project_id: str, *, bridge) -> dict:
    """The pending layout put into the editor's window while it shows the
    project (step KL): one undo step there, no close and reopen, unsaved
    edits kept. The old layout's video stays until the project closes in
    the editor, since an undo still plays it (kitty_editor/live.py settle).
    Raises live.NotShown (use apply then; the pending layout is kept for
    it), live.Refused (the plain reason; the pending layout is dropped, since
    the person is told to try again: it must not go in at the next open) or
    Failed. Returns
    {"layout", "video_file", "old_video", "live": True, "rev"} ({} when
    nothing was pending)."""
    with registry.project_lock(project_id):
        pending = _read_pending(data_dir, project_id)
        if pending is None:
            return {}
        if not live.shown(bridge, project_id):
            raise live.NotShown(project_id)
        manifest = registry.load(data_dir, project_id)
        video = Path(str(pending["video"]))
        if not video.is_file():
            raise Failed(NOT_APPLIED)
        seen: dict = {}

        def change(document: dict) -> dict:
            # The manifest as the document shows it (an undo in the editor).
            planned = {**manifest, **(live.reconcile(manifest, document) or {})}
            seen["manifest"] = planned
            ids = sections.media_ids_for(document, video)
            if not ids:
                target = str(video.resolve())
                document.setdefault("media", []).append({"id": "new:m1", "path": target, "$probe": target})
                ids = ["new:m1"]
            numbers = itertools.count(1)
            return transform(document, pending, planned, lambda prefix: f"new:{prefix}{next(numbers)}",
                             video_ids=ids)

        try:
            done = live.edit(bridge, data_dir, project_id, change, kind="layout", label="the new layout")
        except live.Refused:
            drop(data_dir, project_id)
            raise
        planned = seen["manifest"]

        def note(m: dict) -> None:
            before = _fields(planned)
            _note(m, pending, video, planned)
            live.record(m, job=f"layout-{done.rev_after}", kind="layout", applied=done, before=before,
                        after=_fields(m))

        registry.update(data_dir, project_id, note)
        try:
            (folder(data_dir, project_id) / PENDING).unlink()
        except OSError:
            pass
        return {"layout": pending["layout"], "video_file": str(video), "old_video": planned.get("video_file"),
                "live": True, "rev": done.rev_after}


def apply(data_dir, project_id: str, *, exe: str, open_session=None) -> dict:
    """_apply under the project's lock: one writer of its file at a time
    (the animations, the layout, the language tabs, an export taken in)."""
    with registry.project_lock(project_id):
        return _apply(data_dir, project_id, exe=exe, open_session=open_session)


def _apply(data_dir, project_id: str, *, exe: str, open_session=None) -> dict:
    """Rebuild the saved project in the pending layout, as one change made
    through a headless editor (kitty_editor/saved.py: the same change
    apply_live puts into the window). Held when the editor (or any other
    program) has the project open: nothing changes. Failed when anything
    goes wrong on the way: the editor takes all of the change or none of
    it, and pending.json is kept for the next try. Returns {"layout",
    "video_file", "old_video"} ({} when nothing was pending)."""
    from kitty_editor import saved

    pending = _read_pending(data_dir, project_id)
    if pending is None:
        return {}
    manifest = registry.load(data_dir, project_id)
    home = registry.folder(data_dir, project_id)
    video = Path(str(pending["video"]))
    if not video.is_file():
        raise Failed(NOT_APPLIED)
    seen: dict = {}

    def change(document: dict) -> dict:
        # An undo in the editor after a live change: the manifest as the file shows it.
        planned = {**manifest, **(live.reconcile(manifest, document) or {})}
        seen["manifest"] = planned
        ids = sections.media_ids_for(document, video)
        if not ids:
            target = str(video.resolve())
            document.setdefault("media", []).append({"id": "new:m1", "path": target, "$probe": target})
            ids = ["new:m1"]
        numbers = itertools.count(1)
        transform(document, pending, planned, lambda prefix: f"new:{prefix}{next(numbers)}", video_ids=ids)
        _forget_dropped(document, planned.get("video_file"), video, home / "media", set(ids))
        return document

    try:
        saved.change(data_dir, project_id, change, exe=exe, kind="layout",
                     roots=[folder(data_dir, project_id), video.parent], open_session=open_session)
    except saved.Held as e:
        raise Held(HELD) from e
    except Exception as e:
        raise Failed(NOT_APPLIED) from e
    planned = seen.get("manifest") or manifest
    old_video = planned.get("video_file")
    registry.update(data_dir, project_id, lambda m: _note(m, pending, video, planned))
    try:
        (folder(data_dir, project_id) / PENDING).unlink()
    except OSError:
        pass
    return {"layout": pending["layout"], "video_file": str(video), "old_video": old_video}
