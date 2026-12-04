"""HyperFrames animations as layers of a clip's editor project (step HF-L).

Colin, 2026-11-26: "i think the hypeframes animations should be a layer".
Each animation AI Chat added (a transparent MOV in the data folder's
animations folder, listed in the clip's render_opts["overlays"]) comes into
Clips Kitty Editor as one video clip on a lane of its own, on top of the
captions, the hook and the logo, so it can be moved, trimmed, resized, faded
and deleted like any other layer. The design is
D:/clips_research/kitty-editor/hf-layer/DESIGN.md, with its review.

- The record: render_opts["overlays"] stays the list of the animations ON THE
  CLIP'S FILE. An editor export rewrites it from the layers
  (follow_animations), with "in", "speed" and "editor" (how the layer was
  left) added; the app's burn reads "start", "in", "duration" and "speed".
- The clip on its lane carries "kittyAnimation" (the file's bare name) and
  "kittyBlend": "display" in the editor's Clip::extra: the fork draws it
  over the picture in display gamma, as HyperFrames' own render and the
  app's burn do (fork PATCHES.md section 15). No kittyRole (a Layout change
  keeps the lane) and no time link.
- The manifest's "animations": {"mode": "layers" | "in_picture", "baked"}:
  "in_picture" for a project made from a file that already shows them (an
  editor export, a clip with no source), with the animations it showed.
- Adding or removing one while a project is the target (project_for): the
  change is queued in <project home>/animations/pending.json and applied at
  once under the project's lock (apply); when the editor's window holds the
  project it stays queued until the window lets go (the app's close, apply
  and reopen, or the next open).

Standard library only when imported (kitty_editor/__init__.py).
"""

from __future__ import annotations

import copy
import json
import os
import re
import threading
import uuid
from pathlib import Path

from kitty_editor import registry

KEY = "kittyAnimation"           # the bare file name, on the clip
BLEND_KEY = "kittyBlend"
BLEND = "display"                # drawn in display gamma (fork section 15)
ADD_KEY = "kittyAnimationAdd"    # the queued change that made the clip (apply runs each once)
NOTE_MISSING = "animation_missing"
NOTE_LEFT_OUT = "animations_left_out"     # made by 441a8aec, no longer made
PENDING = "pending.json"
APPLYING = "pending.applying"
BACKUP = "concat.json.anim-backup"
NOT_APPLIED = "The animation could not be put in the editor. Your project is as it was."
HELD = "The editor still has this project open."
# How the layer was left in the editor, kept with the record entry.
EDITOR_KEYS = ("scale", "offsetX", "offsetY", "rotation", "opacity", "fadeIn", "fadeOut")
MIN_SECONDS = 1 / 30
# The blends a layer may carry in Concat's own clip "blend" (concat-core
# timeline.rs Blend); "normal" keeps kittyBlend "display" as before.
CLIP_BLENDS = ("screen", "add", "lighten", "multiply")
AMBIGUOUS = "Two animation layers match {which!r}: {names}. Say which one."
NO_LAYER = "This clip has no animation layer that matches {which!r}."
_FILE = re.compile(r"^[\w.-]+\.(?:mov|webm)$", re.IGNORECASE)
_QUEUE_GUARD = threading.Lock()


class Held(RuntimeError):
    """Another program (the editor's window) has the project open."""


class Failed(RuntimeError):
    """The change could not be made; the project is as it was."""


# ---- the record --------------------------------------------------------------------


def animations_dir(data_dir) -> Path:
    """Where the animations are made (video/hyperframes.animations_dir)."""
    return Path(data_dir) / "animations"


def bare_file(value) -> str | None:
    """An animation's file name when it is a plain one (no folder part)."""
    name = str(value or "")
    return name if _FILE.match(name) and Path(name).name == name and ".." not in name else None


def records(overlays) -> list[dict]:
    """The usable entries of a clip's overlays list."""
    return [o for o in overlays or () if isinstance(o, dict) and bare_file(o.get("file"))]


def _num(value, default: float) -> float:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return default
    return out if out == out and abs(out) != float("inf") else default


def layer_name(entry: dict) -> str:
    """The lane's clip name on the timeline: "Animation: lower third"."""
    label = " ".join(str(entry.get("label") or "").split())
    kind = entry.get("kind")
    if kind in ("block", "template", "component") and label:
        words = label.replace("-", " ").replace("_", " ")
    elif kind == "request" and label:
        words = label[:40].rstrip()
    elif kind == "editor" and label:
        words = label[:40]
    else:
        words = ""
    return f"Animation: {words}" if words else "Animation"


# ---- the project file ------------------------------------------------------------


def _project_file(manifest: dict) -> Path:
    return Path(str(manifest.get("project_dir") or "")) / "concat.json"


def _timelines(project: dict) -> list[dict]:
    return [t for t in project.get("timelines") or () if isinstance(t, dict)]


def _write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(temp, path)


def _mirror(project: dict) -> None:
    active = next((t for t in _timelines(project) if t.get("id") == project.get("activeTimelineId")), None)
    if active is not None:
        # The flat mirror of the active tab every save writes (doc.rs).
        project["tracks"], project["clips"] = active.get("tracks"), active.get("clips")


def is_layer(clip) -> bool:
    return isinstance(clip, dict) and bool(bare_file(clip.get(KEY)))


def program_length(timeline: dict) -> float:
    """Where the tab's program ends: the last end of anything that is not
    an animation layer (0.0 for an empty tab)."""
    end = 0.0
    for clip in timeline.get("clips") or ():
        if isinstance(clip, dict) and not is_layer(clip):
            end = max(end, _num(clip.get("start"), 0.0) + _num(clip.get("duration"), 0.0))
    return end


def source_tab(project: dict, manifest: dict) -> dict | None:
    """The clip's own tab (languages.source_timeline), else the active one."""
    from kitty_editor import languages

    return languages.source_timeline(project, manifest)


def layers(timeline: dict) -> list[dict]:
    """The animation layers of a tab, bottom lane first, then by start:
    {"clip_id", "file", "start", "duration", "name"}."""
    order = {str(t.get("id")): i for i, t in enumerate(timeline.get("tracks") or ()) if isinstance(t, dict)}
    found = [c for c in timeline.get("clips") or () if is_layer(c)]
    found.sort(key=lambda c: (order.get(str(c.get("trackId")), 0), _num(c.get("start"), 0.0)))
    return [{"clip_id": c.get("id"), "file": c[KEY], "start": round(_num(c.get("start"), 0.0), 3),
             "duration": round(_num(c.get("duration"), 0.0), 3), "name": c.get("name") or "Animation"}
            for c in found]


def shape(clip: dict, entry: dict, length: float | None) -> None:
    """A layer just added (clip_add at its start, the whole file) given the
    entry's trim, speed and length, how it was left in the editor, its name
    and its keys. `length` is the program's (never past it)."""
    start = _num(clip.get("start"), 0.0)
    whole = max(MIN_SECONDS, _num(clip.get("duration"), 0.0))   # the file, at speed 1
    speed = max(0.1, min(10.0, _num(entry.get("speed"), 1.0)))
    skip = max(0.0, min(whole - MIN_SECONDS, _num(entry.get("in"), 0.0)))
    shown = (whole - skip) / speed
    wanted = _num(entry.get("duration"), 0.0)
    if wanted > 0:
        shown = min(shown, wanted)
    if length:
        shown = min(shown, max(MIN_SECONDS, float(length) - start))
    clip["sourceStart"] = round(skip, 6)
    clip["speed"] = round(speed, 6)
    clip["duration"] = round(max(MIN_SECONDS, shown), 6)
    looks = entry.get("editor") if isinstance(entry.get("editor"), dict) else {}
    for key in EDITOR_KEYS:
        if key in looks:
            clip[key] = _num(looks[key], clip.get(key, 0.0) or 0.0)
    clip["name"] = layer_name(entry)
    clip[KEY] = bare_file(entry.get("file"))
    blend = str(entry.get("blend") or "normal")
    if blend in CLIP_BLENDS:
        # A light leak's screen (video/hyperframes.blend_of): the clip's own
        # Concat blend, drawn by the fork in preview and export; the
        # Inspector shows it and he can change it.
        clip["blend"] = blend
        clip.pop(BLEND_KEY, None)
    else:
        clip[BLEND_KEY] = BLEND
    if entry.get("add_id"):
        clip[ADD_KEY] = str(entry["add_id"])
    for key in ("kittyTimeLink", "kittyLookLink", "kittyRole"):
        clip.pop(key, None)


def tag(project: dict, made, length: float | None = None) -> int:
    """shape() on the clips the editor just made for animations, by id, on
    every tab ({clip id: entry} or [(clip id, entry)]). How many."""
    by_id = dict(made or ())
    done = 0
    for timeline in _timelines(project) or [project]:
        cut = length if length is not None else program_length(timeline)
        for clip in timeline.get("clips") or ():
            if isinstance(clip, dict) and clip.get("id") in by_id:
                shape(clip, by_id[clip["id"]], cut)
                done += 1
    return done


# ---- opening a clip ----------------------------------------------------------------


def link_into(media: Path, file: Path) -> Path:
    """The animation inside the project's own media folder under its own
    name: a hard link (no space taken; deleting the data folder's file or
    the project leaves the other). Where the drive can't link, the file
    where it is."""
    target = Path(media) / file.name
    try:
        if target.exists():
            if os.path.samefile(target, file):
                return target
            return file
        target.parent.mkdir(parents=True, exist_ok=True)
        os.link(file, target)
        return target
    except (OSError, NotImplementedError, AttributeError):
        return file


def plan_entries(overlays, data_dir, home, length: float) -> tuple[list[dict], list[str]]:
    """The clip's recorded animations as layers to add: each entry with
    "path" (linked into the project's media folder). One that starts at or
    past the program's end is left out (the burn never lengthens a clip);
    one whose file is gone is left out with NOTE_MISSING."""
    folder = animations_dir(data_dir)
    planned, notes = [], []
    for entry in records(overlays):
        if _num(entry.get("start"), 0.0) >= float(length) - MIN_SECONDS:
            continue
        file = folder / entry["file"]
        if not file.is_file():
            if NOTE_MISSING not in notes:
                notes.append(NOTE_MISSING)
            continue
        planned.append({**entry, "path": str(link_into(Path(home) / "media", file))})
    return planned, notes


def add_layers(session, path: str, planned: list[dict]) -> list[tuple[str, dict]]:
    """Each planned animation on a new lane on top (track_add), the whole
    file at its start (clip_add), with the editor's own calls; in order, so
    a later one is above an earlier one, as the burn lays them. Returns
    [(clip id, entry)] for tag()."""
    made = []
    for entry in planned:
        media = session.tool("media_import", path=path, file=str(entry["path"]))["createdId"]
        lane = session.tool("track_add", path=path)["createdId"]
        result = session.tool("clip_add", path=path, mediaId=media, trackId=lane,
                              start=max(0.0, _num(entry.get("start"), 0.0)))
        made.append((result["createdId"], {k: v for k, v in entry.items() if k != "path"}))
    return made


def mode_of(manifest: dict) -> tuple[str, list | None, bool]:
    """(mode, baked, to_import) of a project. `baked` None means "the
    clip's record as it is when exported" (an old project whose picture may
    show them); `to_import` True: an old project whose picture has no
    animations (441a8aec's note, or made from the source), whose record's
    animations come in as layers at its next open."""
    found = manifest.get("animations")
    if isinstance(found, dict) and found.get("mode") in ("layers", "in_picture"):
        return found["mode"], records(found.get("baked")), False
    notes = set(manifest.get("notes") or ())
    if {"from_export", "source_missing"} & notes:
        return "in_picture", None, False
    if NOTE_LEFT_OUT in notes or manifest.get("clock") == "source":
        return "layers", [], True
    return "in_picture", None, False


# ---- export ------------------------------------------------------------------------


def overlays_from(project: dict, manifest: dict, old) -> list[dict]:
    """The clip tab's animation layers as record entries, bottom lane
    first: what the export shows. A layer on a hidden lane, at no opacity,
    or starting past the program's end is left out; one running past it is
    cut there."""
    tab = source_tab(project, manifest)
    if tab is None:
        return []
    hidden = {str(t.get("id")) for t in tab.get("tracks") or () if isinstance(t, dict) and t.get("visible") is False}
    length = program_length(tab)
    by_file = {o["file"]: o for o in records(old)}
    clips = {c.get("id"): c for c in tab.get("clips") or () if is_layer(c)}
    out = []
    for item in layers(tab):
        clip = clips[item["clip_id"]]
        if str(clip.get("trackId")) in hidden or _num(clip.get("opacity"), 1.0) <= 0:
            continue
        start = _num(clip.get("start"), 0.0)
        duration = _num(clip.get("duration"), 0.0)
        if length:
            if start >= length - MIN_SECONDS:
                continue
            duration = min(duration, length - start)
        if duration < MIN_SECONDS:
            continue
        before = by_file.get(item["file"]) or {}
        entry = {"file": item["file"], "start": round(start, 3), "duration": round(duration, 3),
                 "in": round(max(0.0, _num(clip.get("sourceStart"), 0.0)), 3),
                 "speed": round(_num(clip.get("speed"), 1.0), 4),
                 "kind": before.get("kind") or "editor",
                 "label": before.get("label") or str(clip.get("name") or "").removeprefix("Animation: ")[:80],
                 "editor": {k: _num(clip.get(k), 1.0 if k in ("scale", "opacity") else 0.0) for k in EDITOR_KEYS}}
        out.append(entry)
    return out


def follow_animations(db, clip_id: int, manifest: dict) -> int | None:
    """After an export became the clip's video: the clip's record of its
    animations says what that video shows (the editor's layers, plus those
    already in an in_picture project's picture). Reads the clip again, so
    the caption words follow_captions just saved stay (review S3). How many
    layers were recorded; None when nothing was compared (the record
    stays). Never raises: the export is the clip's video whatever happens."""
    try:
        project = json.loads(_project_file(manifest).read_text(encoding="utf-8"))
        if not isinstance(project, dict):
            return None
        row = db.get_clip(int(clip_id))
        if row is None:
            return None
        opts = json.loads(row["render_opts"]) if row["render_opts"] else {}
        old = records(opts.get("overlays"))
        mode, baked, _ = mode_of(manifest)
        if baked is None:
            baked = old if mode == "in_picture" else []
        shown = overlays_from(project, manifest, old)
        new = [*baked, *shown]
        if new != list(opts.get("overlays") or []):
            if new:
                opts["overlays"] = new
            else:
                opts.pop("overlays", None)
            db.set_clip(int(clip_id), render_opts=json.dumps(opts))
        return len(shown)
    except Exception:
        return None


# ---- which project an add or a remove goes to -----------------------------------


def _usable(manifest: dict, clip_id: int) -> bool:
    clip = manifest.get("clip") if isinstance(manifest.get("clip"), dict) else {}
    return (manifest.get("kind") == "clip" and manifest.get("state") == "ready" and not manifest.get("damaged")
            and clip.get("id") == int(clip_id) and _project_file(manifest).is_file())


def project_exists(data_dir, project_id) -> bool:
    """Whether this id names an editor project at all (any clip's, any
    state). A mistyped id names none (check:anim r4)."""
    if not registry.is_id(project_id):
        return False
    try:
        registry.load(data_dir, project_id)
    except registry.NotFound:
        return False
    return True


def project_for(data_dir, row, project_id: str | None = None) -> dict | None:
    """The clip project an animation goes to, or None for the clip's own
    re-render (review S5): the project the request names (the one open on
    the Editor page), else the project whose export the clip's file is."""
    clip_id = int(row["id"])
    if project_id and registry.is_id(project_id):
        try:
            named = registry.load(data_dir, project_id)
            if _usable(named, clip_id):
                return named
        except registry.NotFound:
            pass
    made_by = registry.project_of_export(row["path"], data_dir) if row["path"] else ""
    if made_by:
        try:
            found = registry.load(data_dir, made_by)
            if _usable(found, clip_id):
                return found
        except registry.NotFound:
            pass
    return None


def layers_of(manifest: dict) -> list[dict]:
    """The layers on a project's clip tab as saved ([] when it can't be read)."""
    try:
        project = json.loads(_project_file(manifest).read_text(encoding="utf-8"))
        tab = source_tab(project, manifest)
        return layers(tab) if tab is not None else []
    except (OSError, ValueError, TypeError, AttributeError):
        return []


def pick(found: list[dict], which) -> list[dict]:
    """The layers `which` means, from layers_of (bottom lane first):
    "all"; "last" (the top lane: the newest add lands on a new top lane);
    else a name, matched case-insensitively against the layer's name and
    file. Raises ValueError with a plain sentence when none or two match."""
    which = str(which or "all").strip()
    if which.lower() == "all":
        return list(found)
    if not found:
        raise ValueError(NO_LAYER.format(which=which))
    if which.lower() in ("last", "latest", "newest", "top"):
        return [found[-1]]
    words = which.lower().removeprefix("animation:").strip()
    hits = [layer for layer in found
            if words in str(layer.get("name") or "").lower() or words == str(layer.get("file") or "").lower()]
    if not hits:
        raise ValueError(NO_LAYER.format(which=which))
    if len({h["file"] for h in hits}) > 1:
        raise ValueError(AMBIGUOUS.format(which=which, names=" and ".join(f'"{h["name"]}"' for h in hits[:2])))
    return hits[:1]


def length_of(manifest: dict) -> float:
    """The program's length on the project's clip tab (0.0 when unknown)."""
    try:
        project = json.loads(_project_file(manifest).read_text(encoding="utf-8"))
        tab = source_tab(project, manifest)
        return program_length(tab) if tab is not None else 0.0
    except (OSError, ValueError, TypeError, AttributeError):
        return 0.0


# ---- queued changes --------------------------------------------------------------


def folder(data_dir, project_id: str) -> Path:
    return registry.folder(data_dir, project_id) / "animations"


def _read_list(path: Path) -> list[dict]:
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [c for c in found if isinstance(c, dict) and c.get("id")] if isinstance(found, list) else []


def queue(data_dir, project_id: str, change: dict) -> dict:
    """Queue {"add": entry} or {"remove": "all"} for the project; it gets an
    id (a change applied twice is applied once)."""
    change = {"id": uuid.uuid4().hex, **change}
    with _QUEUE_GUARD:
        path = folder(data_dir, project_id) / PENDING
        _write_json(path, [*_read_list(path), change])
    return change


def has_pending(data_dir, project_id: str) -> bool:
    home = folder(data_dir, project_id)
    return bool(_read_list(home / PENDING) or _read_list(home / APPLYING))


def bring_in_old(data_dir, project_id: str, overlays) -> int:
    """An old project whose picture has no animations (mode_of: to_import):
    the clip's recorded animations are queued as layers, the manifest says
    "layers" from now on, and 441a8aec's note goes. How many were queued."""
    manifest = registry.load(data_dir, project_id)
    _, _, to_import = mode_of(manifest)
    if not to_import:
        return 0
    entries = records(overlays)
    with _QUEUE_GUARD:
        path = folder(data_dir, project_id) / PENDING
        known = {c["id"] for c in _read_list(path)}
        added = [{"id": f"old-{n}-{e['file']}", "add": e} for n, e in enumerate(entries)]
        if added:
            _write_json(path, [*_read_list(path), *(c for c in added if c["id"] not in known)])

    def note(m: dict) -> None:
        m["animations"] = {"mode": "layers", "baked": []}
        m["notes"] = [n for n in m.get("notes") or () if n != NOTE_LEFT_OUT]

    registry.update(data_dir, project_id, note)
    return len(entries)


def _take(data_dir, project_id: str) -> list[dict]:
    """The queued changes, moved to pending.applying (a crash leaves them
    there and the next apply runs them again; their ids keep that safe)."""
    with _QUEUE_GUARD:
        home = folder(data_dir, project_id)
        changes = [*_read_list(home / APPLYING), *_read_list(home / PENDING)]
        if changes:
            _write_json(home / APPLYING, changes)
        try:
            (home / PENDING).unlink()
        except OSError:
            pass
    return changes


def _put_back(data_dir, project_id: str, changes: list[dict]) -> None:
    with _QUEUE_GUARD:
        home = folder(data_dir, project_id)
        later = _read_list(home / PENDING)
        _write_json(home / PENDING, [*changes, *(c for c in later if c["id"] not in {x["id"] for x in changes})])
        try:
            (home / APPLYING).unlink()
        except OSError:
            pass


def withdraw(data_dir, project_id: str, change_id: str) -> None:
    """Take one queued change back out (by its id), wherever it waits: the
    person was told it failed, so it must not land later on its own (at the
    next close or open) as a copy they never saw (black-box X1)."""
    with _QUEUE_GUARD:
        home = folder(data_dir, project_id)
        for name in (PENDING, APPLYING):
            path = home / name
            found = _read_list(path)
            kept = [c for c in found if c.get("id") != change_id]
            if len(kept) == len(found):
                continue
            if kept:
                _write_json(path, kept)
            else:
                try:
                    path.unlink()
                except OSError:
                    pass


def _done(data_dir, project_id: str) -> None:
    try:
        (folder(data_dir, project_id) / APPLYING).unlink()
    except OSError:
        pass


def _strip(project: dict, keep: set, files: set | None = None) -> int:
    """Every animation layer (but those in `keep`; only those of `files`
    when given) off every tab, and the lanes that held nothing else. How
    many came off the active tab."""
    off = 0
    for timeline in _timelines(project) or [project]:
        clips = timeline.get("clips") or []
        gone = [c for c in clips if is_layer(c) and c.get("id") not in keep
                and (files is None or c.get(KEY) in files)]
        if not gone:
            continue
        lanes = {str(c.get("trackId")) for c in gone}
        timeline["clips"] = [c for c in clips if c not in gone]
        left = {str(c.get("trackId")) for c in timeline["clips"] if isinstance(c, dict)}
        timeline["tracks"] = [t for t in timeline.get("tracks") or ()
                              if not (isinstance(t, dict) and str(t.get("id")) in lanes - left)]
        if timeline.get("id") == project.get("activeTimelineId") or not _timelines(project):
            off += len(gone)
    return off


def _unused_media(project: dict, files: set) -> None:
    """Animation media items no clip on any tab uses any more."""
    used = {str(c.get("mediaId")) for t in _timelines(project) or [project] for c in t.get("clips") or ()
            if isinstance(c, dict)}
    project["media"] = [m for m in project.get("media") or ()
                        if not (isinstance(m, dict) and str(m.get("id")) not in used
                                and Path(str(m.get("path") or "")).name in files)]


def _copy_to_tabs(project: dict, source: dict, ids: list[str], mint) -> None:
    """The layers just made on the clip's tab, onto every other tab, each on
    a new lane on top, with new ids (as languages._tab_for copies a tab)."""
    made = [c for c in source.get("clips") or () if isinstance(c, dict) and c.get("id") in ids]
    for timeline in _timelines(project):
        if timeline is source:
            continue
        for clip in made:
            lane = {"id": mint("t"), "muted": False, "visible": True}
            timeline.setdefault("tracks", []).append(lane)
            copied = copy.deepcopy(clip)
            copied["id"], copied["trackId"] = mint("c"), lane["id"]
            timeline.setdefault("clips", []).append(copied)


def _media_seconds(project: dict, clip: dict) -> float | None:
    item = next((m for m in project.get("media") or () if isinstance(m, dict)
                 and str(m.get("id")) == str(clip.get("mediaId"))), None)
    seconds = _num((item or {}).get("duration"), 0.0)
    return seconds if seconds > 0 else None


def _replace(project: dict, old: str, add_id: str) -> int:
    """On every tab: the clips the add `add_id` made take the old layer's
    lane, start and editor looks; the old clips and the lanes the add made
    go. One lane before, one lane after. How many were replaced."""
    done = 0
    for timeline in _timelines(project) or [project]:
        clips = timeline.get("clips") or []
        olds = [c for c in clips if is_layer(c) and c.get(KEY) == old]
        news = [c for c in clips if is_layer(c) and str(c.get(ADD_KEY)) == add_id]
        if not olds or not news:
            continue
        before, made = olds[0], news[0]
        made_lane = str(made.get("trackId"))
        made["trackId"] = before.get("trackId")
        made["start"] = before.get("start", made.get("start"))
        for key in EDITOR_KEYS:
            if key in before:
                made[key] = before[key]
        timeline["clips"] = [c for c in clips if c not in olds]
        left = {str(c.get("trackId")) for c in timeline["clips"] if isinstance(c, dict)}
        timeline["tracks"] = [t for t in timeline.get("tracks") or ()
                              if not (isinstance(t, dict) and str(t.get("id")) == made_lane and made_lane not in left)]
        done += 1
    return done


def _retime(project: dict, file: str, start, duration) -> int:
    """That file's layers on every tab get the new start and length, capped
    at the file's own length (no empty hold) and at the program's end."""
    done = 0
    for timeline in _timelines(project) or [project]:
        end = program_length(timeline)
        for clip in timeline.get("clips") or ():
            if not (is_layer(clip) and clip.get(KEY) == file):
                continue
            if start is not None:
                clip["start"] = round(max(0.0, _num(start, 0.0)), 6)
            begin = _num(clip.get("start"), 0.0)
            want = _num(duration, _num(clip.get("duration"), 0.0)) if duration is not None else _num(
                clip.get("duration"), 0.0)
            media = _media_seconds(project, clip)
            if media is not None:
                speed = max(0.1, _num(clip.get("speed"), 1.0))
                want = min(want, (media - _num(clip.get("sourceStart"), 0.0)) / speed)
            if end:
                want = min(want, end - begin)
            clip["duration"] = round(max(MIN_SECONDS, want), 6)
            done += 1
    return done


def apply(data_dir, project_id: str, *, exe: str, open_session=None) -> dict:
    """Make the queued changes on the saved project, under its lock: a
    remove takes every layer off; each add after the last remove is made
    with the editor's own calls on the clip's tab (an add already made is
    skipped) and copied to the other tabs. Held when the editor (or any
    other program) has the project open: nothing changes and the changes
    stay queued. Failed when anything goes wrong: the project file is put
    back and the changes stay queued. Returns {"added", "removed"}.

    The project shown in the editor with live edits goes through apply_live
    instead (server/animations_api._put_in decides): one undo step there."""
    if open_session is None:
        from kitty_editor.build import open_session
    from kitty_editor import automation, languages

    with registry.project_lock(project_id):
        changes = _take(data_dir, project_id)
        if not changes:
            return {"added": 0, "removed": 0}
        try:
            manifest = registry.load(data_dir, project_id)
            path = _project_file(manifest)
            original = path.read_bytes()
            project = json.loads(original.decode("utf-8"))
            source = source_tab(project, manifest)
            if source is None:
                raise ValueError("no clip tab")
        except Exception as e:
            _put_back(data_dir, project_id, changes)
            raise Failed(NOT_APPLIED) from e
        last = max((i for i, c in enumerate(changes) if c.get("remove") == "all"), default=-1)
        removing = last >= 0
        present = {str(c.get(ADD_KEY)) for c in source.get("clips") or () if isinstance(c, dict) and c.get(ADD_KEY)}
        home = registry.folder(data_dir, project_id)
        todo, missing = [], False
        # One layer at a time (remove some, replace, retime): made on the
        # saved JSON after the editor's own adds, under the same lock and the
        # same Held check, so the window never holds a project they change.
        ops = [c for c in changes[last + 1:]
               if isinstance(c.get("remove"), dict) or isinstance(c.get("replace"), dict)
               or isinstance(c.get("retime"), dict)]
        for change in changes[last + 1:]:
            entry = change.get("add")
            if entry is None and isinstance(change.get("replace"), dict):
                entry = change["replace"].get("add")
            if not isinstance(entry, dict) or change["id"] in present or not bare_file(entry.get("file")):
                continue
            file = animations_dir(data_dir) / entry["file"]
            if not file.is_file():
                missing = True
                continue
            todo.append({**entry, "add_id": change["id"], "path": str(link_into(home / "media", file))})
        if not removing and not todo and not ops:
            _done(data_dir, project_id)
            return {"added": 0, "removed": 0}
        project_dir = str(path.parent)
        backup = path.with_name(BACKUP)
        made: list[tuple[str, dict]] = []
        # Whether this apply has written the project file yet (the editor's
        # save or ours). Only then is a failure undone by writing `original`
        # back: before that, the file may hold a newer save by another
        # program (the desktop editor's own save as it closes), which must
        # not be thrown away (black-box S7).
        wrote = False
        try:
            backup.write_bytes(original)
            with open_session(exe, home, [home / "media", animations_dir(data_dir)]) as editor:
                try:
                    editor.tool("project_open", path=project_dir)
                except automation.EditorError as e:
                    raise Held(HELD) from e
                # Read again now that this session holds the file: another
                # program (the desktop editor closing) may have saved it
                # since the first read, and that save is what we build on.
                fresh = path.read_bytes()
                if fresh != original:
                    original = fresh
                    project = json.loads(fresh.decode("utf-8"))
                    source = source_tab(project, manifest)
                    if source is None:
                        raise ValueError("no clip tab")
                    backup.write_bytes(original)
                if todo:
                    editor.tool("edit_apply", path=project_dir,
                                command={"op": "selectTimeline", "timelineId": source.get("id")})
                    made = add_layers(editor, project_dir, todo)
                    wrote = True
                    editor.tool("project_save", path=project_dir)
                    editor.tool("project_close", path=project_dir, save=True)
                else:
                    editor.tool("project_close", path=project_dir, save=False)
            project = json.loads(path.read_text(encoding="utf-8")) if todo else project
            source = source_tab(project, manifest)
            ids = [clip_id for clip_id, _ in made]
            tag(project, made)
            removed = _strip(project, set(ids)) if removing else 0
            if removing:
                _unused_media(project, {e for e in (bare_file(c.get(KEY)) for t in _timelines(json.loads(original))
                                                     for c in t.get("clips") or () if isinstance(c, dict)) if e})
            counter = [languages._highest(project)]

            def mint(prefix: str) -> str:
                counter[0] += 1
                return f"{prefix}{counter[0]}"

            _copy_to_tabs(project, source, ids, mint)
            gone: set = set()
            changed = 0
            for change in ops:
                if isinstance(change.get("remove"), dict):
                    files = {f for f in (bare_file(x) for x in change["remove"].get("files") or ()) if f}
                    removed += _strip(project, set(), files=files)
                    gone |= files
                elif isinstance(change.get("replace"), dict):
                    old = bare_file(change["replace"].get("file"))
                    if old and _replace(project, old, change["id"]):
                        gone.add(old)
                        changed += 1
                elif isinstance(change.get("retime"), dict):
                    when = change["retime"]
                    changed += _retime(project, bare_file(when.get("file")) or "", when.get("start"),
                                       when.get("duration")) and 1
            if gone:
                _unused_media(project, gone)
            before = json.loads(original.decode("utf-8")).get("activeTimelineId")
            if before and any(t.get("id") == before for t in _timelines(project)):
                project["activeTimelineId"] = before
            _mirror(project)
            wrote = True
            _write_json(path, project)
            if missing:
                registry.update(data_dir, project_id, lambda m: m.update(
                    notes=[*(n for n in m.get("notes") or () if n != NOTE_MISSING), NOTE_MISSING]))
        except Held:
            _put_back(data_dir, project_id, changes)
            raise
        except Exception as e:
            if wrote:
                try:
                    path.write_bytes(original)
                except OSError:
                    pass
            _put_back(data_dir, project_id, changes)
            raise Failed(NOT_APPLIED) from e
        _done(data_dir, project_id)
        return {"added": len(made), "removed": removed, "changed": changed}


def apply_live(data_dir, project_id: str, *, bridge) -> dict:
    """The queued changes put into the editor's window while it shows the
    project (step KL's hook, its DESIGN section 4; KL black-box S3): the same
    adds, removes, replaces and retimes as apply, made on the document as
    the editor has it (unsaved edits kept) and sent as ONE kittyPatch, so
    one Ctrl+Z there takes them back and nothing closes. An animation file
    stays in the editor's bin after a remove (a live change never takes a
    file out of it). Raises live.NotShown (use apply then; the changes stay
    queued), live.Refused (the plain reason; the changes stay queued for
    the next try) or Failed. Returns {"added", "removed", "changed",
    "live": True, "rev"}."""
    import itertools

    from kitty_editor import live

    with registry.project_lock(project_id):
        if not live.shown(bridge, project_id):
            raise live.NotShown(project_id)
        changes = _take(data_dir, project_id)
        if not changes:
            return {"added": 0, "removed": 0, "changed": 0, "live": True, "rev": None}
        try:
            manifest = registry.load(data_dir, project_id)
            home = registry.folder(data_dir, project_id)
            last = max((i for i, c in enumerate(changes) if c.get("remove") == "all"), default=-1)
            removing = last >= 0
            ops = [c for c in changes[last + 1:]
                   if isinstance(c.get("remove"), dict) or isinstance(c.get("replace"), dict)
                   or isinstance(c.get("retime"), dict)]
            planned, missing = [], False
            for change in changes[last + 1:]:
                entry = change.get("add")
                if entry is None and isinstance(change.get("replace"), dict):
                    entry = change["replace"].get("add")
                if not isinstance(entry, dict) or not bare_file(entry.get("file")):
                    continue
                file = animations_dir(data_dir) / entry["file"]
                if not file.is_file():
                    missing = True
                    continue
                path = link_into(home / "media", file)
                seconds = registry.probe_seconds(path)
                if seconds <= 0:
                    # The file's length can't be told here: the editor's own
                    # import (the file path) reads it.
                    raise live.NotShown(project_id)
                planned.append({**entry, "add_id": change["id"], "path": str(path), "seconds": seconds})
        except live.NotShown:
            _put_back(data_dir, project_id, changes)
            raise
        except Exception as e:
            _put_back(data_dir, project_id, changes)
            raise Failed(NOT_APPLIED) from e
        counts: dict = {}

        def transform(document: dict) -> dict:
            # A pure function of the document: live.edit runs it again after
            # a conflict.
            source = source_tab(document, manifest)
            if source is None:
                raise ValueError("no clip tab")
            present = {str(c.get(ADD_KEY)) for c in source.get("clips") or ()
                       if isinstance(c, dict) and c.get(ADD_KEY)}
            numbers = itertools.count(1)

            def mint(prefix: str) -> str:
                return f"new:{prefix}{next(numbers)}"

            made: list[tuple[str, dict]] = []
            for entry in planned:
                if entry["add_id"] in present:
                    continue
                # As add_layers: the file in the bin (once), a lane on top,
                # the whole file at its start; shaped by tag() below.
                media = next((str(m.get("id")) for m in document.get("media") or () if isinstance(m, dict)
                              and registry.same_path(str(m.get("path") or m.get("$probe") or ""), entry["path"])),
                             None)
                if media is None:
                    media = mint("m")
                    document.setdefault("media", []).append({"id": media, "path": entry["path"],
                                                             "$probe": entry["path"]})
                lane = {"id": mint("t"), "muted": False, "visible": True}
                source.setdefault("tracks", []).append(lane)
                clip = {"id": mint("c"), "kind": "video", "mediaId": media, "trackId": lane["id"],
                        "start": max(0.0, _num(entry.get("start"), 0.0)), "duration": entry["seconds"],
                        "sourceStart": 0.0, "speed": 1.0, "volume": 1.0, "scale": 1.0, "offsetX": 0.0,
                        "offsetY": 0.0, "rotation": 0.0, "opacity": 1.0, "fadeIn": 0.0, "fadeOut": 0.0,
                        "name": Path(entry["path"]).name}
                source.setdefault("clips", []).append(clip)
                made.append((clip["id"], {k: v for k, v in entry.items() if k not in ("path", "seconds")}))
            ids = [clip_id for clip_id, _ in made]
            tag(document, made)
            removed = _strip(document, set(ids)) if removing else 0
            _copy_to_tabs(document, source, ids, mint)
            changed = 0
            for change in ops:
                if isinstance(change.get("remove"), dict):
                    files = {f for f in (bare_file(x) for x in change["remove"].get("files") or ()) if f}
                    removed += _strip(document, set(), files=files)
                elif isinstance(change.get("replace"), dict):
                    old = bare_file(change["replace"].get("file"))
                    if old and _replace(document, old, change["id"]):
                        changed += 1
                elif isinstance(change.get("retime"), dict):
                    when = change["retime"]
                    changed += _retime(document, bare_file(when.get("file")) or "", when.get("start"),
                                       when.get("duration")) and 1
            counts.update(added=len(made), removed=removed, changed=changed)
            return document

        try:
            done = live.edit(bridge, data_dir, project_id, transform, kind="animations",
                             label=", ".join(layer_name(e) for e in planned) or "the animation")
        except (live.NotShown, live.Refused):
            _put_back(data_dir, project_id, changes)
            raise
        except Exception as e:
            _put_back(data_dir, project_id, changes)
            raise Failed(NOT_APPLIED) from e
        if missing:
            registry.update(data_dir, project_id, lambda m: m.update(
                notes=[*(n for n in m.get("notes") or () if n != NOTE_MISSING), NOTE_MISSING]))
        _done(data_dir, project_id)
        return {"added": counts.get("added", 0), "removed": counts.get("removed", 0),
                "changed": counts.get("changed", 0), "live": True, "rev": done.rev_after}


def check_files(data_dir, project_id: str) -> int:
    """Before a project opens: an animation layer whose file is gone from
    the project's media folder is linked again from the animations folder by
    its name; one that can't be is taken off every tab (with its media item
    and the lanes left empty) and NOTE_MISSING added, so the editor never
    asks for a missing file. How many were taken off. Never raises."""
    try:
        with registry.project_lock(project_id):
            manifest = registry.load(data_dir, project_id)
            path = _project_file(manifest)
            project = json.loads(path.read_text(encoding="utf-8"))
            used = {str(c.get("mediaId")) for t in _timelines(project) or [project] for c in t.get("clips") or ()
                    if is_layer(c)}
            lost = set()
            for item in project.get("media") or ():
                if not isinstance(item, dict) or str(item.get("id")) not in used:
                    continue
                where = Path(str(item.get("path") or ""))
                if where.is_file():
                    continue
                made = animations_dir(data_dir) / where.name
                if bare_file(where.name) and made.is_file():
                    try:
                        os.link(made, where)
                        continue
                    except OSError:
                        pass
                lost.add(str(item.get("id")))
            if not lost:
                return 0
            gone = 0
            for timeline in _timelines(project) or [project]:
                clips = timeline.get("clips") or []
                off = [c for c in clips if is_layer(c) and str(c.get("mediaId")) in lost]
                lanes = {str(c.get("trackId")) for c in off}
                timeline["clips"] = [c for c in clips if c not in off]
                left = {str(c.get("trackId")) for c in timeline["clips"] if isinstance(c, dict)}
                timeline["tracks"] = [t for t in timeline.get("tracks") or ()
                                      if not (isinstance(t, dict) and str(t.get("id")) in lanes - left)]
                gone += len(off)
            project["media"] = [m for m in project.get("media") or ()
                                if not (isinstance(m, dict) and str(m.get("id")) in lost)]
            _mirror(project)
            _write_json(path, project)
            registry.update(data_dir, project_id, lambda m: m.update(
                notes=[*(n for n in m.get("notes") or () if n != NOTE_MISSING), NOTE_MISSING]))
            return gone
    except Exception:
        return 0
