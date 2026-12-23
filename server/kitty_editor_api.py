"""Clips Kitty Editor's routes (editor suite step K2): where the editor is,
its projects for a clip, a whole video or a file from the PC, and taking
its exports back in. The work is in kitty_editor/; the contract is
docs/editor-suite/api/k2-editor.md.

Every route is internal (server/api_stability.py) and guarded like the
project routes (server/projects_api.py): the desktop app's session secret in
the X-Clips-Kitty-Session header, and an Origin that is the app's own.

The engine takes no path from a client except a file the person picked
(checked by core.paths.picked_file, as POST /videos/local checks it) and
their export folder; an export is named by its file name only and is looked
for in that project's own out/ folder.
"""

from __future__ import annotations

import json
import os
import queue
import shutil
import sys
import threading
import time
import traceback
from datetime import date
from pathlib import Path

from fastapi import Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, field_validator

from core import cancel, in_use, own_files
from kitty_editor import (
    animations,
    automation,
    build,
    intake,
    languages,
    live,
    phone,
    registry,
    relayout,
    sections,
)
from plugins import session
from server.projects_api import local_origin

MESSAGES = {
    "missing": "The editor is not installed with this copy of Clips Kitty.",
    "not_ours": "The editor found on this PC is not Clips Kitty Editor.",
    "windows_only": "The editor runs on Windows only.",
}
# A run from source has no editor until scripts/fetch_editor.py put it into
# build/editor: the installed app carries it, a checkout does not. Said where
# a developer looks (the status route, and once in the engine's output), not
# in the app's own words, which are for the installed copy.
SOURCE_MISSING = (
    "The editor is not set up in this copy. Run py scripts/fetch_editor.py in the "
    "Clips Kitty folder, then start the app again."
)


def missing_message() -> str:
    """The "missing" words for this copy: the installed app's own, or how to
    set the editor up for a run from source."""
    return MESSAGES["missing"] if getattr(sys, "frozen", False) else SOURCE_MISSING


UNFINISHED = "This project was not finished. Open it again to make it."
# The shape a whole video or a file starts in unless another is picked: the
# video's own (FL3: a 9:16 video no longer opens in a 16:9 frame).
SOURCE_SHAPE = "source"


# The largest "Same as the video" canvas: 1080 on the short side, like the
# four named shapes (9:16 is 1080x1920), and 3840 on the long side. A 4K
# file is scaled down to it, its shape kept: FL2 never went above 1920x1080,
# and a bigger canvas is heavier to play and export at the minimum spec.
SOURCE_SHORT_MAX = 1080
SOURCE_LONG_MAX = 3840


def source_canvas(width: int, height: int) -> tuple[int, int]:
    """A video's own picture size (as shown) as an editor canvas: scaled
    down, its shape kept, to fit SOURCE_SHORT_MAX and SOURCE_LONG_MAX, never
    up; each side even (encoders need it), never below 2."""
    width, height = max(1, int(width)), max(1, int(height))
    scale = min(1.0, SOURCE_SHORT_MAX / min(width, height), SOURCE_LONG_MAX / max(width, height))
    if scale < 1.0:
        width, height = round(width * scale / 2) * 2, round(height * scale / 2) * 2
    return max(2, width - width % 2), max(2, height - height % 2)


class OpenIn(BaseModel):
    """Open or make a project: {"kind": "clip", "clip_id", "fresh"}, {"kind":
    "video", "video_id", "shape"} or {"kind": "file", "path", "shape"}. A
    video's or a file's shape is one of registry.SHAPES, or "source" (also
    when it is left out): the video's own picture size (FL3)."""

    model_config = ConfigDict(extra="forbid")

    kind: str
    clip_id: int | None = None
    fresh: bool | None = None
    video_id: str | None = None
    path: str | None = None
    shape: str | None = None


class ReopenIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # The person's export folder (Settings), for exports recovered on reopen
    # that have no clip to re-point; checked as take_in checks it.
    export_folder: str | None = None


class ExportIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    file: str
    export_folder: str | None = None
    # The tab the export was made from (the editor's host.state says, step
    # KF); left out by an older editor.
    timeline: str | None = None


class LanguagesIn(BaseModel):
    """Make language tabs: the languages, whether to dub, and a voice per
    language (left out: the language's default voice)."""

    model_config = ConfigDict(extra="forbid")

    languages: list[str]
    dub: bool = False
    voices: dict[str, str] | None = None
    # Each new tab's name as the editor showed the language, "Spanish
    # (Español)" (left out: the English name and the own name).
    names: dict[str, str] | None = None

    @field_validator("names")
    @classmethod
    def _plain_names(cls, value):
        for code, name in (value or {}).items():
            if not languages.valid_tab_name(name) or len(code) > 16:
                raise ValueError("A language tab's name is 1 to 80 characters of plain text.")
        return value


class LayoutIn(BaseModel):
    """The Layout picker's choice (step KG): a gaming layout's settings, or
    a framing ("track" is Auto, "letterbox" or "center")."""

    model_config = ConfigDict(extra="forbid")

    gaming: dict | None = None
    crop: str | None = None


def supported() -> bool:
    """Whether the editor can run on this system at all."""
    import os

    return os.name == "nt"


def install(app, *, db, data_dir: Path, session_secret: str, broadcaster, config: dict,
            clip_captions=None, wake_layout=None, live_bridge=None) -> None:
    data_dir = Path(data_dir)
    # A moved library: media paths its rewrite missed are found in the new
    # folder (Settings > "Where Clips Kitty keeps its files", core/paths.py).
    from core.paths import rebase

    registry.set_path_rebase(rebase)
    # Live edits on the project the editor shows (step KL,
    # server/editor_live_api.py): None when they are off.
    bridge = live_bridge
    # Wakes the engine's Layout worker when a Layout change is queued.
    wake_layout = wake_layout or (lambda: None)

    def guard(request: Request) -> None:
        if not session.matches(session_secret, request.headers.get(session.HEADER)):
            raise HTTPException(403, f"This needs the {session.HEADER} header. The desktop app sends it; a "
                                     f"script finds it in {session.path(data_dir)}.")
        if not local_origin(request.headers.get("origin"), request.headers.get("host")):
            raise HTTPException(403, "The editor can only be used from the Clips Kitty app on this PC.")

    guarded = [Depends(guard)]

    def publish(event: dict) -> None:
        if event.get("result") == "saved_to_folder":  # not a new recording for a watched folder
            own_files.note(event["path"])
        try:
            broadcaster.publish(event)
        except Exception:
            pass        # no window is listening; the app can still ask

    # ---- where the editor is (E1) ----------------------------------------

    versions: dict[str, str | None] = {}        # the --version run, once per program file
    told_source: list[bool] = []                # SOURCE_MISSING printed once per engine

    def status() -> dict:
        from core.binaries import editor_exe

        if not supported():
            return {"found": False, "version": "", "message": MESSAGES["windows_only"], "reason": "windows_only"}
        exe = editor_exe()
        if exe is None:
            message = missing_message()
            if message == SOURCE_MISSING and not told_source:
                told_source.append(True)
                print(f"Clips Kitty Editor: {SOURCE_MISSING}", flush=True)
            return {"found": False, "version": "", "message": message, "reason": "missing"}
        if exe not in versions:
            versions[exe] = automation.version_of(exe)
        if versions[exe] is None:
            return {"found": False, "version": "", "message": MESSAGES["not_ours"], "reason": "not_ours"}
        return {"found": True, "version": versions[exe], "message": "", "reason": "", "exe": exe}

    def editor() -> str:
        """The editor's program file, or 503 with the plain reason."""
        found = status()
        if not found["found"]:
            raise HTTPException(503, {"message": found["message"], "reason": found["reason"]})
        return found["exe"]

    @app.get("/editor/status", dependencies=guarded)
    def editor_status():
        """Whether Clips Kitty Editor is there, in plain words when not."""
        return {k: v for k, v in status().items() if k != "exe"}

    @app.get("/editor/launch", dependencies=guarded)
    def editor_launch():
        """Where the editor's program is, for the desktop app's main process
        (the one place the editor is looked for)."""
        exe = editor()
        return {"exe": exe, "cwd": str(Path(exe).parent)}

    # ---- projects (E2, E3) -------------------------------------------------

    building: set[str] = set()                  # waiting for the build thread, or on it
    jobs: queue.Queue = queue.Queue()
    worker_lock = threading.Lock()
    worker: list[threading.Thread] = []

    def view(manifest: dict, d) -> dict:
        """A project as the app is told about it: the manifest, plus whether
        its clip changed or went, and whether its media is still there."""
        out = dict(manifest)
        if out.get("state") == "building" and out["id"] not in building:
            # Its build ended since the manifest was read, or the engine
            # stopped while it was being made: read again to tell.
            try:
                out = dict(registry.load(data_dir, out["id"]))
            except registry.NotFound:
                pass
            if out.get("state") == "building" and out["id"] not in building:
                out.update(state="failed", message=UNFINISHED)
        clip = out.get("clip") if out.get("kind") == "clip" else None
        changed, gone = False, False
        row = None
        if isinstance(clip, dict) and clip.get("id") is not None:
            try:
                row = d.get_clip(int(clip["id"]))
            except OverflowError:
                row = None
            gone = row is None
            if row is not None and clip.get("file"):
                changed = not (registry.same_path(row["path"], clip["file"])
                               and registry.stamp(row["path"]) == clip.get("file_stamp"))
        # The file the editor's project plays (video_file, K-D20), else the
        # media it was made from; a clip project made before K-D20 plays
        # media/base.mp4.
        shown = out.get("video_file")
        files = [shown] if shown else list(out.get("media") or ())
        missing = any(not Path(str(p)).is_file() for p in files)
        if out.get("kind") == "clip" and out.get("state") == "ready" and not shown:
            missing = missing or not (registry.root(data_dir) / out["id"] / "media" / "base.mp4").is_file()
        out.update(clip_changed=changed, clip_gone=gone, media_missing=missing)
        # What the Layout picker shows (KG): none for a project with no
        # layout to pick, or one made from the clip's finished file.
        # The picker's own choice (manifest["layout"]) wins over the clip's.
        if (out.get("live") or {}).get("applied"):
            # A live Layout change (KL) the person may have undone in the
            # editor since: the layout as the saved file shows it.
            out.update(_reconciled(out))
        for own in ("live", "made_mark", "replaces"):       # the engine's own record
            out.pop(own, None)
        # A clip made again since (`clip_changed`) may have another layout
        # than this project was made with.
        chosen = {"layout": out.get("layout") or ((clip or {}).get("layout") if changed else None)}
        out["layout"] = None
        if (row is not None and out.get("kind") == "clip" and out.get("state") == "ready"
                and not {build.NOTE_EXPORT, build.NOTE_SOURCE} & set(out.get("notes") or ())):
            try:
                opts = json.loads(row["render_opts"]) if row["render_opts"] else {}
                out["layout"] = sections.layout_of(opts if isinstance(opts, dict) else {}, chosen, config)
                if out["layout"] and out["layout"]["kind"] == "gaming":
                    # The boxes as they are: the picker (GamingLayoutEditor)
                    # starts from them instead of a new webcam box.
                    out["layout"]["gaming"]["by"] = "user"
            except (ValueError, TypeError):
                out["layout"] = None
        if out.get("kind") != "clip" or gone:
            # Its export goes to the export folder under the name the sheet
            # shows: "<name> - <date>" to begin with (E4), or what the person
            # typed instead (intake keeps it).
            out["export_name"] = default_export_name(out)
        return out

    def _reconciled(manifest: dict) -> dict:
        # While the editor shows the project live, its window is read: the
        # saved project.concat keeps the old layout until the editor saves, so
        # right after a live change it would say the layout just left.
        return live.current(bridge, data_dir, str(manifest.get("id") or ""), manifest) or {}

    def default_export_name(manifest: dict) -> str:
        stem = registry.safe_name(manifest.get("export_name") or manifest.get("name") or "Video", "Video")
        return f"{stem[:47].rstrip(' .') or 'Video'} - {date.today().isoformat()}"

    def new_manifest(kind: str, name: str, **more) -> dict:
        project_id = registry.new_id()
        home = registry.root(data_dir) / project_id
        (home / "out").mkdir(parents=True, exist_ok=True)
        (home / "media").mkdir(parents=True, exist_ok=True)
        stamp = registry.now()
        manifest = {
            "schema": registry.SCHEMA, "id": project_id, "name": name, "kind": kind,
            "state": "building", "progress": 0.0, "message": "",
            "created_at": stamp, "last_opened_at": stamp,
            "canvas": None, "shape": "", "project_dir": str(home / "p" / name),
            "export_dir": str(home / "out"), "export_name": name,
            "clip": None, "video_id": None, "source_file": "", "media": [], "notes": [], "exports": [],
            **more,
        }
        return registry.save(data_dir, manifest)

    def start(project_id: str, exe: str) -> None:
        """Queue the project's build: one at a time, in the order asked."""
        building.add(project_id)
        registry.update(data_dir, project_id,
                        lambda m: m.update(state="building", progress=0.0, message=""))
        jobs.put((project_id, exe))
        with worker_lock:
            if not worker or not worker[0].is_alive():
                thread = threading.Thread(target=run_builds, name="kitty-editor-build", daemon=True)
                worker[:] = [thread]
                thread.start()

    def run_builds() -> None:
        # A project build runs beside the video being processed: that
        # video's Cancel must not stop it partway (#364).
        cancel.ignore_active_video_here()
        while True:
            try:
                project_id, exe = jobs.get(timeout=30)
            except queue.Empty:
                with worker_lock:
                    if jobs.empty():
                        worker.clear()
                        return
                continue
            try:
                build_one(project_id, exe)
            finally:
                building.discard(project_id)

    def build_one(project_id: str, exe: str) -> None:
        last = [0.0, 0.0]       # when it was last said, and how far

        def progress(value: float, force: bool = False) -> None:
            # Never back: the base's own progress and the steps around it
            # come from different places (the render's thread among them).
            value = round(max(last[1], min(0.99, float(value))), 3)
            last[1] = value
            now = time.monotonic()
            if force or now - last[0] >= 0.5:      # at most twice a second
                last[0] = now
                registry.update(data_dir, project_id, lambda m: m.update(progress=value))
                publish({"type": "editor_project", "id": project_id, "state": "building", "progress": value})

        try:
            manifest = registry.load(data_dir, project_id)
            if manifest["kind"] == "clip":
                with in_use.holding([manifest["clip"]["id"]]):
                    changes = build_clip(manifest, exe, progress)
            else:
                changes = build_source(manifest, exe, progress)
            if manifest["kind"] == "clip":
                from kitty_editor import saved as saved_file

                changes["made_mark"] = saved_file.mark(changes["project_dir"])
            changes.update(state="ready", progress=1.0, message="")
        except Failure as e:
            changes = {"state": "failed", "message": str(e)}
        except automation.EditorError as e:
            print(f"  Editor project {project_id}: {e}")
            changes = {"state": "failed", "message": "The editor could not make this project."}
        except Exception as e:
            traceback.print_exc()
            print(f"  Editor project {project_id}: {type(e).__name__}: {e}")
            changes = {"state": "failed", "message": "This project could not be made."}
        shutil.rmtree(registry.root(data_dir) / project_id / "work", ignore_errors=True)
        try:
            saved = registry.update(data_dir, project_id, lambda m: m.update(changes))
            if saved.get("state") == "ready" and saved.get("replaces"):
                _drop_replaced(project_id, saved["replaces"])
            publish({"type": "editor_project", "id": project_id, "state": saved.get("state"),
                     "progress": saved.get("progress")})
        except registry.NotFound:
            pass        # deleted meanwhile

    def _older_look(existing: dict, shown: dict, row) -> bool:
        """Whether a clip's project only shows the clip as it was before it
        was made again: nobody changed anything in it, so the clip is opened
        as it is now, in a new project that takes this one's place. Never
        for a clip whose file is an editor export (a new project would have
        only its finished picture)."""
        from core.state import in_project_exports
        from kitty_editor import saved as saved_file

        if not shown.get("clip_changed") or not row["path"] or in_project_exports(row["path"], data_dir):
            return False
        return Path(row["path"]).is_file() and saved_file.untouched(data_dir, existing)

    def _drop_replaced(project_id: str, old_id: str) -> None:
        """The project the new one took the place of goes once the new one is
        ready, when it is still as it was made. Left alone when the editor
        has it open."""
        from kitty_editor import saved as saved_file

        registry.update(data_dir, project_id, lambda m: m.pop("replaces", None))
        try:
            with registry.project_lock(old_id):
                if saved_file.untouched(data_dir, registry.load(data_dir, old_id)):
                    registry.delete(data_dir, old_id)
        except (registry.NotFound, registry.InUse, OSError):
            pass

    class Failure(Exception):
        """A build that can't be done, with a sentence for the person."""

    def build_clip(manifest: dict, exe: str, progress) -> dict:
        from core.state import in_project_exports

        home = registry.root(data_dir) / manifest["id"]
        d = db()
        try:
            row = d.get_clip(int(manifest["clip"]["id"]))
        finally:
            d.close()
        if row is None:
            raise Failure("This clip isn't in Clips Kitty any more.")
        opts = json.loads(row["render_opts"]) if row["render_opts"] else {}
        clip_file = Path(row["path"]) if row["path"] else None
        stood_on = {"file": str(clip_file) if clip_file else "", "file_stamp": registry.stamp(clip_file),
                    "layout": sections.layout_of(opts, manifest, config)}
        base = _video_target(manifest, ".mp4")
        plain = None        # set when the clip's finished file is the video: nothing else is carried
        progress(0.05, force=True)
        made = {}
        if clip_file is not None and in_project_exports(clip_file, data_dir):
            plain = build.NOTE_EXPORT
        else:
            from core.paths import cached_source

            source = cached_source(data_dir / "downloads", row["video_id"])
            kind = sections.mode(opts, manifest, config, source is not None and Path(source).is_file(), clip_file)
            if kind != "base":
                from kitty_editor import reframe

                try:
                    return build_from_source(manifest, exe, progress, row, opts, Path(source), kind, stood_on)
                except reframe.NotReframed as e:    # step RF: opened from its framed base, as before
                    print(f"  Editor project {manifest['id']}: opened from its framed video ({e})")

            key = build.base_key(row, config, data_dir)
            if _kept_base(manifest, key, base):
                made = {"base_key": key}
            else:
                began = time.monotonic()
                rendered = build.render_base(row, config, data_dir, home / "work",
                                             progress=lambda v: progress(0.05 + 0.75 * max(0.0, min(1.0, v))))
                if rendered is None:
                    plain = build.NOTE_SOURCE
                else:
                    base.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(rendered), str(base))
                    made = {"base_key": key}
                    # Kept with the project at once: a build that fails after
                    # this reuses it when it is made again.
                    registry.update(data_dir, manifest["id"], lambda m: m.update(made, video_file=str(base)))
                    print(f"  Editor project {manifest['id']}: the clip's video made in "
                          f"{time.monotonic() - began:.1f} s")
        planned = time.monotonic()
        if plain is not None:
            if clip_file is None or not clip_file.is_file():
                raise Failure("This clip's video file is gone, so it can't be opened in the editor.")
            base.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(clip_file, base)
        progress(0.8, force=True)

        info = build.probe(base)
        if not info["video"]:
            raise Failure("This clip's video could not be read.")
        canvas = {"width": info["width"], "height": info["height"],
                  "fps_num": info["fps_num"], "fps_den": info["fps_den"]}
        captions = None
        if plain is not None:
            plan = {"pieces": [{"in": 0.0, "out": info["seconds"], "muted": False}], "speed": 1.0, "volume": 1.0,
                    "fade_in": 0.0, "fade_out": 0.0, "length": info["seconds"], "captions": [], "hook": None,
                    "music": None, "watermark_text": None, "watermark_image": None, "notes": [plain]}
            # The clip's file already shows its animations, like its captions.
            shown = {"mode": "in_picture", "baked": animations.records(opts.get("overlays"))}
        else:
            plan, captions = _clip_plan(row, opts, home, info["seconds"], (info["width"], info["height"]))
            shown = {"mode": "layers", "baked": []}
        with build.open_session(exe, home, [base.parent, animations.animations_dir(data_dir)]) as editor_session:
            progress(0.9, force=True)
            # The captions share one look in the editor (the fork's look link),
            # the animations are tagged as layers (kitty_editor/animations.py),
            # and the Phone preview's first app is the one the clip was made for.
            app = phone.app_for(_caption_style(opts), None, canvas)
            project_dir = build.apply_clip_plan(
                editor_session, home, manifest["name"], canvas, base, plan,
                finish=lambda project, made: sections.finish_clip(captions, made.get("animation_ids"), app,
                                                                 video=base,
                                                                 caption_lanes=made.get("caption_lanes"))(project))
        print(f"  Editor project {manifest['id']}: the editor's project made in {time.monotonic() - planned:.1f} s")
        _drop_old_video(manifest, base)
        try:        # the clip's own tab, told from language tabs added later (KF)
            source_tab = languages.read_project({"project_dir": project_dir}).get("activeTimelineId")
        except (OSError, ValueError):
            source_tab = None
        return {"source_timeline": source_tab, "canvas": canvas, "shape": _shape_of(info["width"], info["height"]), "project_dir": project_dir,
                "notes": plan["notes"], "media": [], "clip": {**manifest["clip"], **stood_on},
                "video_file": str(base), "captions": captions, "clock": "base", "animations": shown, **made}

    def _caption_style(opts: dict):
        """The clip's own caption style as saved (not normalized): its own,
        else the app's."""
        return opts.get("caption_style") or (config.get("clips") or {}).get("caption_style")

    def _clip_plan(row, opts: dict, home: Path, base_seconds: float, canvas: tuple[int, int]):
        """build.plan_clip for a clip's project, from the clip's settings,
        and the caption record kept with it."""
        clips_cfg = config.get("clips") or {}
        # Whether the clip burns captions: core.pipeline.captions_on's rule.
        wants = bool(clips_cfg.get("captions", True) and opts.get("captions", opts.get("job_captions", True)))
        style = _caption_style(opts)
        lines, own_lines = [], []
        if wants and clip_captions is not None:
            own_lines = clip_captions(row)
            lines = _spoken_by(own_lines, opts, style)
        watermark = opts["watermark"] if "watermark" in opts else clips_cfg.get("watermark")
        plan = build.plan_clip(
            opts=opts, window=float(row["end_s"]) - float(row["start_s"]), base_seconds=base_seconds,
            lines=lines, canvas=canvas, default_style=clips_cfg.get("caption_style"),
            captions=wants, music_file=_own_copy(_music_file(opts), home, "music"),
            watermark=watermark if isinstance(watermark, dict) else None,
            watermark_image=_own_copy(_logo_file(watermark), home, "watermark"))
        # Kept so an export carries the retyped words back to the clip (KC);
        # "follow" is None when they can't be matched.
        captions = {"follow": build.caption_record(own_lines, plan)} if plan["captions"] else None
        # The clip's animations (HyperFrames), each a layer of its own (HF-L).
        plan["animations"], missing = animations.plan_entries(opts.get("overlays"), data_dir, home, plan["length"])
        plan["notes"] = [*plan["notes"], *(n for n in missing if n not in plan["notes"])]
        return plan, captions

    def build_from_source(manifest: dict, exe: str, progress, row, opts: dict, source: Path, kind: str,
                          stood_on: dict) -> dict:
        """A gaming, Letterbox or Center clip's project, straight from the
        source video with no base render (step KG): the clip's stretch of
        the source on the main lane, cut, sped and captioned as any clip's
        project, then its picture lanes placed (kitty_editor/sections.py)."""
        from kitty_editor import fastbase

        home = registry.root(data_dir) / manifest["id"]
        began = time.monotonic()
        info = build.probe(source)
        if not info["video"]:
            raise Failure("This clip's original video could not be read.")
        width, height = int(info["width"]), int(info["height"])
        start, length = fastbase.window(row, opts, config)
        if info["seconds"]:
            length = min(length, float(info["seconds"]) - start)
        length = max(build.MIN_PIECE, length)
        canvas = {"width": sections.W_OUT, "height": sections.H_OUT,
                  "fps_num": info["fps_num"], "fps_den": info["fps_den"]}
        more: dict = {}
        framing = gaming = heads = None
        if kind == "gaming":
            shown = sections.layout_of(opts, manifest, config) or {}
            settings = gaming = shown.get("gaming") or {}
            cached = manifest.get("heads") if isinstance(manifest.get("heads"), dict) else {}
            heads = sections.heads_from(opts, settings, width, height, cached)
            if heads is None:
                found = sections.look_for_heads(source, settings, width, height, (start, length),
                                                (config.get("tracking") or {}).get("detector") or "yolov8n-pose.pt")
                more["heads"] = {**cached, **found}
                heads = sections.heads_px(found, width, height)
            lanes = sections.gaming_specs(settings, width, height, heads)
        elif kind in ("track", "two_boxes"):
            # Step RF: the wide source placed by the clip's own framing, cut at
            # its camera shots (or two boxes); NotReframed: the base, as before.
            from kitty_editor import reframe

            lanes, framing = reframe.prepare(kind, row, opts, config, source, home, size=(width, height),
                                             start=start, length=length, fps=f"{info['fps_num']}/{info['fps_den']}",
                                             progress=lambda v: progress(0.05 + 0.25 * max(0.0, min(1.0, v))))
        else:
            lanes = sections.framing_specs(kind, width, height)
        from kitty_editor.reframe import caption_rows

        rows = caption_rows(opts, config, gaming=gaming, heads=heads, framing=framing, size=(width, height))
        progress(0.3, force=True)
        plan, captions = _clip_plan(row, opts, home, length, (sections.W_OUT, sections.H_OUT))
        plan["notes"] = [n for n in plan["notes"] if n != build.NOTE_FRAMING]
        # The base's loudness levelling, as the editor's Even Loudness on the
        # main lane's pieces (sections.level_main_lane), one gain measured
        # once for the whole clip, not a volume.
        level = sections.level_gain(source, start, length) if opts.get("normalize_audio", True) else None
        progress(0.5, force=True)
        with build.open_session(exe, home, [source.parent, animations.animations_dir(data_dir)]) as editor_session:
            app = phone.app_for(_caption_style(opts), gaming, canvas)
            project_dir = build.apply_clip_plan(
                editor_session, home, manifest["name"], canvas, source, plan, window=(start, length), frame=False,
                finish=lambda project, made: sections.finish_source(
                    lanes, source, captions, reframe=framing, layers=made.get("animation_ids"), app=app,
                    caption_lanes=made.get("caption_lanes"), level=level, caption_rows=rows)(project))
        progress(0.9, force=True)
        print(f"  Editor project {manifest['id']}: the editor's project made in {time.monotonic() - began:.1f} s")
        _drop_old_video(manifest, source)
        try:        # the clip's own tab, told from language tabs added later (KF)
            source_tab = languages.read_project({"project_dir": project_dir}).get("activeTimelineId")
        except (OSError, ValueError):
            source_tab = None
        return {"source_timeline": source_tab, "canvas": canvas, "shape": "9:16", "project_dir": project_dir,
                "notes": plan["notes"], "media": [], "clip": {**manifest["clip"], **stood_on},
                "video_file": str(source), "captions": captions, "clock": "source", "base_key": None,
                "animations": {"mode": "layers", "baked": []}, **more}

    def _kept_base(manifest: dict, key: str, target: Path) -> bool:
        """The clip's video made before from the same window, framing and
        files (build.base_key), put at `target` instead of being made again:
        this project's own from a build that failed after it, or a copy of
        another project's of the same clip (a copy, not a link: the editor
        may have that one open, and a link to an open file can't be deleted
        with its project). False when there is none."""
        if manifest.get("base_key") == key and manifest.get("video_file") and Path(manifest["video_file"]).is_file():
            kept = Path(manifest["video_file"])
            if registry.same_path(kept, target):
                return True
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                os.replace(kept, target)
                return True
            except OSError:
                return False
        clip_id = (manifest.get("clip") or {}).get("id")
        for other in registry.list_all(data_dir):
            if (other.get("id") == manifest["id"] or other.get("kind") != "clip" or other.get("state") != "ready"
                    or (other.get("clip") or {}).get("id") != clip_id or other.get("base_key") != key):
                continue
            made = Path(str(other.get("video_file") or ""))
            if not made.is_file():
                continue
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(made, target)
                return True
            except OSError:
                continue
        return False

    def _video_target(manifest: dict, suffix: str) -> Path:
        """Where the project's video goes in its media folder, named for
        people (K-D20): the clip's or the video's title as the project's own
        name already has it (registry.safe_name: no character Windows
        refuses, no device name, at most 60 characters), so the editor's
        media list and timeline show that and never an id. The names of the
        project's other media (music, watermark) are never taken."""
        stem = registry.safe_name(manifest.get("name"), "Video")
        if stem.casefold() in ("music", "watermark"):
            stem = f"{stem} video"
        return registry.root(data_dir) / manifest["id"] / "media" / f"{stem}{suffix}"

    def _drop_old_video(manifest: dict, kept: Path) -> None:
        """The video an earlier build of this project left in its own media
        folder under another name (a failed build made again). Only ever a
        file inside the project's media folder."""
        media = registry.root(data_dir) / manifest["id"] / "media"
        for old in (manifest.get("video_file"), str(media / "base.mp4")):
            if not old or registry.same_path(old, kept):
                continue
            old_path = Path(str(old))
            try:
                if old_path.parent.resolve() == media.resolve() and old_path.is_file():
                    old_path.unlink()
            except OSError:
                pass

    def _linked(source: Path, target: Path) -> Path:
        """A Library video under its title, inside the project's folder: a
        hard link to the Library's own download (no copy, no space taken;
        deleting the project removes only the link). Where the drive can't
        link (FAT32, exFAT, another drive), the download itself, which the
        editor then shows under its file name: the editor's automation has no
        display name for a media item, and a 2-hour video is never copied."""
        try:
            if target.exists():
                if os.path.samefile(target, source):
                    return target
                target.unlink()
            target.parent.mkdir(parents=True, exist_ok=True)
            os.link(source, target)
            return target
        except (OSError, NotImplementedError, AttributeError):
            return source

    def _spoken_by(lines, opts: dict, style) -> list:
        """The caption lines, marked where the other speaker says them when
        the clip colours that speaker (as the render marks them)."""
        if not (style or {}).get("second_speaker"):
            return lines
        try:
            from video.captions import paint_turns, tag_lines

            said = paint_turns(opts.get("speaker_turns"), opts.get("speaker_edits"))
            return tag_lines(lines, said) if said else lines
        except Exception:
            return lines

    def _music_file(opts: dict) -> Path | None:
        music = (opts.get("edit") or {}).get("music") if isinstance(opts.get("edit"), dict) else None
        if not isinstance(music, dict):
            return None
        if isinstance(music.get("path"), str) and music["path"].strip():
            found = Path(music["path"].strip())
        elif isinstance(music.get("library"), str) and music["library"].strip():
            # One of the free tracks development builds shipped: the app has no
            # music of its own now, so the project opens without it.
            from video import audio_library

            print(f"Kitty editor: {audio_library.music_gone(music['library'].strip())}, so the project has no music")
            found = None
        else:
            found = None
        return found if found is not None and found.is_file() else None

    def _logo_file(watermark) -> Path | None:
        if not isinstance(watermark, dict) or watermark.get("type") not in ("image", "both"):
            return None
        from core.paths import safe_name

        name = safe_name(str(watermark.get("image_asset") or ""))
        found = data_dir / "branding" / "assets" / name if name else None
        return found if found is not None and found.is_file() else None

    def _own_copy(source: Path | None, home: Path, stem: str) -> Path | None:
        """A small media file copied into the project's own media folder."""
        if source is None:
            return None
        target = home / "media" / f"{stem}{source.suffix.lower()}"
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        return target

    def build_source(manifest: dict, exe: str, progress) -> dict:
        home = registry.root(data_dir) / manifest["id"]
        source = Path(manifest["media"][0])
        if not source.is_file():
            raise Failure("The video's file is gone.")
        info = build.probe(source)
        if not info["video"]:
            raise Failure("That file doesn't look like a video.")
        width, height = registry.canvas_of(manifest) or registry.SHAPES["16:9"]
        canvas = {"width": width, "height": height, "fps_num": info["fps_num"], "fps_den": info["fps_den"]}
        # A Library video's download is named by the engine's cache
        # (local_<hash>.mp4, <video id>.mp4); a file from the PC keeps its own name.
        shown = _linked(source, _video_target(manifest, source.suffix.lower()))             if manifest["kind"] == "video" else source
        progress(0.3, force=True)
        with build.open_session(exe, home, [source.parent]) as editor_session:
            project_dir = build.build_whole(editor_session, home, manifest["name"], canvas, shown)
        if manifest["kind"] == "video":
            _drop_old_video(manifest, shown)
        return {"canvas": canvas, "project_dir": project_dir, "video_file": str(shown)}

    def _shape_of(width: int, height: int) -> str:
        for name, (w, h) in registry.SHAPES.items():
            if width * h == height * w:
                return name
        return f"{width}x{height}"

    def _shape(value) -> str:
        """The shape asked for: one of registry.SHAPES, or SOURCE_SHAPE when
        none is sent (the video's own, FL3)."""
        shape = value or SOURCE_SHAPE
        if shape != SOURCE_SHAPE and shape not in registry.SHAPES:
            raise HTTPException(400, f"shape is {SOURCE_SHAPE} or one of {', '.join(registry.SHAPES)}.")
        return shape

    def _source_shape(info: dict) -> tuple[str, dict]:
        """"Same as the video": the shape a project is kept under, named the
        way a clip project's is (_shape_of: "9:16", or "1440x1080" for one
        that is none of the four), and the manifest fields that give its
        canvas the video's own picture size as shown (source_canvas)."""
        width, height = source_canvas(info.get("shown_width") or info["width"],
                                      info.get("shown_height") or info["height"])
        return _shape_of(width, height), {"source_size": [width, height]}

    def _probed(source: Path) -> dict:
        """The source probed for opening it: "could not read" (503) when
        the probe itself failed, as a download still writing it can make
        it; "doesn't look like a video" (400) only for a file read that has
        no picture."""
        info = build.probe(source)
        if not info.get("read", True):
            raise HTTPException(503, "could not read the video's file")
        if not info["video"]:
            raise HTTPException(400, "that file doesn't look like a video")
        return info

    def _sized_shape(shape: str, source: Path, info: dict | None = None) -> tuple[str, tuple[int, int], dict]:
        """The shape a project is kept under, its canvas size (a project is
        reused only at the same size: 9:16 picked by hand on a 720x1280
        video is not its 720x1280 "Same as the video" project), and the
        manifest fields for a new one."""
        if shape != SOURCE_SHAPE:
            return shape, registry.SHAPES[shape], {}
        named, sized = _source_shape(info or _probed(source))
        return named, tuple(sized["source_size"]), sized

    def _only(body: OpenIn, *allowed: str) -> None:
        extra = [k for k in ("clip_id", "fresh", "video_id", "path", "shape")
                 if getattr(body, k) is not None and k not in allowed]
        if extra:
            raise HTTPException(400, f"{', '.join(extra)}: not part of opening a {body.kind}.")

    @app.post("/editor/projects/open", dependencies=guarded)
    def open_project(body: OpenIn):
        """The project for a clip, a whole video or a file from this PC:
        the one there already ("created": false), or a new one, built in the
        background (its `state` is "building" until it is "ready"). A clip
        made again since gets a new one too, unless its project was changed:
        that one is given, with `clip_changed`."""
        if body.kind not in registry.KINDS:
            raise HTTPException(400, "kind is clip, video or file.")
        d = db()
        try:
            if body.kind == "clip":
                _only(body, "clip_id", "fresh")
                if body.clip_id is None:
                    raise HTTPException(400, "clip_id is needed to open a clip.")
                row = d.get_clip(body.clip_id) if 0 < body.clip_id < 2**63 else None
                if row is None:
                    raise HTTPException(404, "There is no such clip.")
                existing = None if body.fresh else registry.find_for_clip(data_dir, row["id"])
                shown = view(existing, d) if existing is not None else None
                replaces = existing["id"] if shown is not None and _older_look(existing, shown, row) else None
                if shown is not None and shown["state"] != "failed" and replaces is None:
                    return {"project": shown, "created": False}
                exe = editor()
                if existing is not None and replaces is None:        # a build that failed: again, in the same folder
                    start(existing["id"], exe)
                    return {"project": view(registry.load(data_dir, existing["id"]), d), "created": False}
                name = registry.safe_name(row["title"] or row["hook"], f"Clip {row['id']}")
                made = new_manifest("clip", name, video_id=row["video_id"], clip={
                    "id": int(row["id"]), "video_id": row["video_id"], "start_s": float(row["start_s"]),
                    "end_s": float(row["end_s"]), "file": "", "file_stamp": None},
                    **({"replaces": replaces} if replaces else {}))
            elif body.kind == "video":
                _only(body, "video_id", "shape")
                shape = _shape(body.shape)
                if not body.video_id:
                    raise HTTPException(400, "video_id is needed to open a video.")
                video = d.conn.execute("SELECT video_id, title FROM videos WHERE video_id = ?",
                                       (body.video_id,)).fetchone()
                if video is None:
                    raise HTTPException(404, "There is no such video.")
                from core.paths import cached_source

                source = cached_source(data_dir / "downloads", video["video_id"])
                if source is None or not source.is_file():
                    raise HTTPException(404, "This video's file isn't in Clips Kitty any more.")
                shape, size, sized = _sized_shape(shape, source)
                existing = registry.find_for_video(data_dir, video["video_id"], shape, size)
                if existing is not None and view(existing, d)["state"] != "failed":
                    return {"project": view(existing, d), "created": False}
                exe = editor()
                if existing is not None:
                    start(existing["id"], exe)
                    return {"project": view(registry.load(data_dir, existing["id"]), d), "created": False}
                name = registry.safe_name(video["title"], "Video")
                made = new_manifest("video", name, video_id=video["video_id"], shape=shape,
                                    media=[str(source.resolve())], **sized)
            else:
                _only(body, "path", "shape")
                shape = _shape(body.shape)
                from core.paths import picked_file
                from server.api import _VIDEO_SUFFIXES

                picked = picked_file(body.path or "", _VIDEO_SUFFIXES)
                if picked is None:
                    raise HTTPException(400, "not a video file this app can open")
                source = picked[0]
                shape, size, sized = _sized_shape(shape, source, _probed(source))
                existing = registry.find_for_file(data_dir, source, shape, size)
                if existing is not None and view(existing, d)["state"] != "failed":
                    return {"project": view(existing, d), "created": False}
                exe = editor()
                if existing is not None:
                    start(existing["id"], exe)
                    return {"project": view(registry.load(data_dir, existing["id"]), d), "created": False}
                name = registry.safe_name(source.stem, "Video")
                made = new_manifest("file", name, shape=shape, source_file=str(source), media=[str(source)],
                                    **sized)
            start(made["id"], exe)
            return {"project": view(registry.load(data_dir, made["id"]), d), "created": True}
        finally:
            d.close()

    def own_id(project_id: str) -> str:
        """The route's project id as the projects folder names it, used from
        then on in place of the request's own text (404 when it isn't one)."""
        try:
            return registry.checked_id(data_dir, project_id)
        except registry.NotFound as e:
            raise HTTPException(404, "There is no such project.") from e

    def found(project_id: str) -> dict:
        if not registry.is_id(project_id):
            raise HTTPException(404, "There is no such project.")
        try:
            return registry.load(data_dir, project_id)
        except registry.NotFound as e:
            raise HTTPException(404, "There is no such project.") from e

    @app.get("/editor/projects", dependencies=guarded)
    def list_projects():
        """Every project, last opened first. One whose record can't be read
        is listed as failed, never hidden."""
        d = db()
        try:
            return {"projects": [view(m, d) for m in registry.list_all(data_dir)]}
        finally:
            d.close()

    @app.get("/editor/projects/{project_id}", dependencies=guarded)
    def get_project(project_id: str):
        project_id = own_id(project_id)
        manifest = found(project_id)
        d = db()
        try:
            return view(manifest, d)
        finally:
            d.close()

    @app.post("/editor/projects/{project_id}/open", dependencies=guarded)
    def reopen_project(project_id: str, body: ReopenIn | None = None):
        """Open a project again: it is marked as opened now, and exports the
        app never heard the end of are taken in (`recovered`). A project
        whose making failed is made again (its `state` is then "building")."""
        project_id = own_id(project_id)
        manifest = found(project_id)
        if project_id in building:
            raise HTTPException(409, {"message": "This project is still being made.", "reason": "building"})
        recovered: list[dict] = []
        if manifest.get("damaged"):
            pass
        elif manifest.get("state") != "ready":
            start(project_id, editor())
        else:
            # One writer of the project file at a time (HF-L review S2): an
            # animation added from the box waits for this, and this for it.
            with registry.project_lock(project_id):
                manifest = _converted(project_id, manifest)
                manifest = _pending_in(project_id, manifest)
            recovered = intake.recover(data_dir, project_id, open_db=db, publish=publish,
                                       folder=body.export_folder if body is not None else None)
        if not manifest.get("damaged"):
            manifest = registry.update(data_dir, project_id, lambda m: m.update(last_opened_at=registry.now()))
        d = db()
        try:
            return {**view(manifest, d), "recovered": recovered}
        finally:
            d.close()

    def _converted(project_id: str, manifest: dict) -> dict:
        """A project made in Clips Kitty 3.0 converted by the editor's own
        importer before the editor opens it, and the ids the manifest keeps
        moved to the converted project's (kitty_editor/saved.py ensure).
        Left for the next open when the editor already has it open (the
        window converts it then)."""
        from kitty_editor import saved

        try:
            return saved.ensure(data_dir, project_id, exe=editor())
        except (saved.Held, HTTPException) as e:
            print(f"  Editor project {project_id}: not converted for this editor yet: {e}")
            return manifest

    def _pending_in(project_id: str, manifest: dict) -> dict:
        """What was queued while the project was not on screen, put in before
        the editor opens it: language tabs (KF), a layout (KG), animations
        (HF-L). Each is left for later when refused."""
        if languages.has_pending(data_dir, project_id):
            try:
                languages.apply(data_dir, project_id, exe=editor())
            except (languages.Held, languages.Failed, HTTPException) as e:
                print(f"  Editor project {project_id}: language tabs not added yet: {e}")
        if relayout.has_pending(data_dir, project_id):
            try:
                changed = relayout.apply(data_dir, project_id, exe=editor())
                if changed.get("old_video"):
                    _drop_old_video({**manifest, "video_file": changed["old_video"]}, Path(changed["video_file"]))
            except (relayout.Held, relayout.Failed, HTTPException) as e:
                print(f"  Editor project {project_id}: the new layout is not in yet: {e}")
            manifest = registry.load(data_dir, project_id)
        if manifest.get("kind") == "clip":
            if animations.mode_of(manifest)[2]:
                # An older project whose picture has no animations: the clip's
                # animations come in as layers now (review S4).
                d = db()
                try:
                    row = d.get_clip(int((manifest.get("clip") or {}).get("id") or 0))
                finally:
                    d.close()
                opts = json.loads(row["render_opts"]) if row is not None and row["render_opts"] else {}
                animations.bring_in_old(data_dir, project_id, opts.get("overlays"))
            # A layer whose file is gone is linked again, or taken off with a note.
            animations.check_files(data_dir, project_id, exe=status().get("exe"))
            if animations.has_pending(data_dir, project_id):
                try:
                    animations.apply(data_dir, project_id, exe=editor())
                except (animations.Held, animations.Failed, HTTPException) as e:
                    print(f"  Editor project {project_id}: animations not put in yet: {e}")
            manifest = registry.load(data_dir, project_id)
        return manifest

    @app.delete("/editor/projects/{project_id}", dependencies=guarded)
    def delete_project(project_id: str):
        """Remove a project. Exports already taken in stay where they are."""
        project_id = own_id(project_id)
        found(project_id)
        if project_id in building:
            raise HTTPException(409, {"message": "This project is still being made.", "reason": "building"})
        try:
            registry.delete(data_dir, project_id)
        except registry.InUse as e:
            raise HTTPException(409, {"message": "This project is open in the editor. Close it there first.",
                                      "reason": "open_in_editor"}) from e
        except registry.NotFound as e:
            raise HTTPException(404, "There is no such project.") from e
        return {"deleted": True}

    # ---- exports come back (E4) --------------------------------------------

    @app.post("/editor/projects/{project_id}/exports", dependencies=guarded)
    def take_export(project_id: str, body: ExportIn):
        """An export the editor finished, named by its file name in the
        project's own out/ folder: taken in as the clip's video, kept beside
        a clip that changed meanwhile, or saved to the person's export
        folder."""
        project_id = own_id(project_id)
        found(project_id)
        try:
            # While a reopen's recover (or another report) takes this project's
            # exports in, wait for it: the export it took is then answered as
            # it was recorded ("again"), never as busy or failed (K-D17).
            return intake.take_in(data_dir, project_id, body.file, folder=body.export_folder, open_db=db,
                                  publish=publish, wait=intake.LOCK_WAIT, timeline=body.timeline)
        except intake.BadName as e:
            raise HTTPException(400, "file is the export's file name, with no folder.") from e
        except intake.BadFolder as e:
            raise HTTPException(400, str(e)) from e
        except (intake.NoSuchExport, registry.NotFound) as e:
            raise HTTPException(404, "There is no such export in this project.") from e
        except intake.Busy as e:
            raise HTTPException(409, {"message": "This export is being saved right now.", "reason": "busy"}) from e
        except intake.Failed as e:
            raise HTTPException(500, {"message": str(e)}) from e

    # ---- other languages as tabs (KF) ---------------------------------------

    @app.get("/editor/projects/{project_id}/languages", dependencies=guarded)
    def project_languages(project_id: str):
        """The languages this project has a tab for, and those made but not
        added yet."""
        project_id = own_id(project_id)
        found(project_id)
        return languages.tabs(data_dir, project_id)

    @app.post("/editor/projects/{project_id}/languages", dependencies=guarded)
    def make_languages(project_id: str, body: LanguagesIn):
        """Queue the translation (and dub) of the project's captions, one
        language tab each. The tabs are added by .../languages/apply."""
        project_id = own_id(project_id)
        from multilingual.languages import is_supported

        manifest = found(project_id)
        if manifest.get("state") != "ready":
            raise HTTPException(409, {"message": "This project is still being made.", "reason": "building"})
        codes = list(dict.fromkeys(c for c in body.languages if is_supported(c)))
        if not codes:
            raise HTTPException(400, "Pick at least one language.")
        d = db()
        try:
            job_id = d.add_job("editor_languages", json.dumps({
                "project_id": project_id, "languages": codes, "dub": bool(body.dub),
                "voices": {k: v for k, v in (body.voices or {}).items() if k in codes and v},
                "names": {k: v.strip() for k, v in (body.names or {}).items() if k in codes}}),
                title=str(manifest.get("name") or ""))
        finally:
            d.close()
        return {"job_id": job_id, "languages": codes}

    @app.post("/editor/projects/{project_id}/languages/apply", dependencies=guarded)
    def apply_languages(project_id: str):
        """Add the language tabs made for this project. The editor's window
        must have closed the project first."""
        project_id = own_id(project_id)
        found(project_id)
        try:
            return languages.apply(data_dir, project_id, exe=editor())
        except languages.Held as e:
            raise HTTPException(409, {"message": str(e), "reason": "open_in_editor"}) from e
        except languages.Failed as e:
            raise HTTPException(500, {"message": str(e)}) from e

    # ---- animations as layers (HF-L) ----------------------------------------

    @app.post("/editor/projects/{project_id}/animations/apply", dependencies=guarded)
    def apply_animations(project_id: str):
        """Put the animations queued for this project in (added or removed
        from AI Chat while the editor's window held it). The window
        must have closed the project first."""
        project_id = own_id(project_id)
        found(project_id)
        if project_id in building:
            raise HTTPException(409, {"message": "This project is still being made.", "reason": "building"})
        try:
            done = animations.apply(data_dir, project_id, exe=editor())
        except animations.Held as e:
            raise HTTPException(409, {"message": str(e), "reason": "open_in_editor"}) from e
        except animations.Failed as e:
            raise HTTPException(500, {"message": str(e)}) from e
        publish({"type": "editor_animations", "project_id": project_id, "state": "applied"})
        return done

    # ---- the Layout picker (KG) ---------------------------------------------

    @app.post("/editor/projects/{project_id}/layout", dependencies=guarded)
    def make_layout(project_id: str, body: LayoutIn):
        """Queue the change of a clip project's layout: a gaming layout, or
        Auto, Letterbox or Center. The project is rebuilt by .../layout/apply."""
        project_id = own_id(project_id)
        manifest = found(project_id)
        if manifest.get("state") != "ready" or project_id in building:
            raise HTTPException(409, {"message": "This project is still being made.", "reason": "building"})
        d = db()
        try:
            shown = view(manifest, d)
            if shown.get("layout") is None:
                raise HTTPException(400, "This project has no layout to change.")
            try:
                choice = relayout.choice_of(body.model_dump())
            except ValueError as e:
                raise HTTPException(400, str(e)) from e
            job_id = d.add_job("editor_layout", json.dumps({"project_id": project_id, **(
                {"gaming": choice["gaming"]} if choice["kind"] == "gaming" else {"crop": choice["crop"]})}),
                title=str(manifest.get("name") or ""))
        finally:
            d.close()
        wake_layout()   # its own worker starts it now (server/jobs.py), not after the idle poll
        return {"job_id": job_id, "layout": choice}

    @app.post("/editor/projects/{project_id}/layout/apply", dependencies=guarded)
    def apply_layout(project_id: str):
        """Rebuild the project in the layout made for it. The editor's window
        must have closed the project first."""
        project_id = own_id(project_id)
        manifest = found(project_id)
        if project_id in building:
            raise HTTPException(409, {"message": "This project is still being made.", "reason": "building"})
        try:
            changed = relayout.apply(data_dir, project_id, exe=editor())
        except relayout.Held as e:
            raise HTTPException(409, {"message": str(e), "reason": "open_in_editor"}) from e
        except relayout.Failed as e:
            raise HTTPException(500, {"message": str(e)}) from e
        if changed.get("old_video"):
            _drop_old_video({**manifest, "video_file": changed["old_video"]}, Path(changed["video_file"]))
        return {"layout": changed.get("layout")}

    @app.delete("/editor/projects/{project_id}/layout", dependencies=guarded)
    def drop_layout(project_id: str):
        """Forget the layout made for the project, when the app told the
        person it could not go in (the editor exporting, a failed reopen):
        it must not go in later on its own, at the next open."""
        project_id = own_id(project_id)
        found(project_id)
        relayout.drop(data_dir, project_id)
        return {"dropped": True}

    @app.post("/editor/projects/{project_id}/layout/apply_live", dependencies=guarded)
    def apply_layout_live(project_id: str):
        """Put the layout made for the project into the editor while it shows
        it (step KL): one undo step there, no close and reopen. 409 with
        reason "not_live" when it isn't shown with live edits (then
        .../layout/apply, with the editor closed); 409 with another reason
        when the editor refused (an export, an open window, a drag, another
        edit meanwhile), the layout made then dropped: the person is told to
        try again, so it never goes in later on its own. The old layout's
        video stays until the project closes in the editor, for its undo."""
        project_id = own_id(project_id)
        from server.editor_live_api import refusal

        found(project_id)
        if project_id in building:
            raise HTTPException(409, {"message": "This project is still being made.", "reason": "building"})
        try:
            changed = relayout.apply_live(data_dir, project_id, bridge=bridge)
        except (live.NotShown, live.Refused) as e:
            raise refusal(e) from e
        except relayout.Failed as e:
            raise HTTPException(500, {"message": str(e)}) from e
        return {"layout": changed.get("layout"), "live": bool(changed), "rev": changed.get("rev")}

    if bridge is not None:
        # The project left the editor: an undo there is taken into the
        # manifest, and the videos live changes left behind go.
        bridge.on_closed = lambda project_id: live.settle(
            data_dir, project_id, _drop_old_video, wait=30.0, exe=status().get("exe"))
