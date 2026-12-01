"""Animations on clips (HyperFrames, video/hyperframes.py), for the MCP tools.

The routes make the animation. Where it goes:

- the clip's editor project, as a layer of its own (step HF-L,
  kitty_editor/animations.py), when the request names the project open on
  the Editor page (project_id) or the clip's file is an export of an editor
  project: the clip's video gets it at its next export from the editor;
- otherwise the clip itself, by the existing re-render (POST
  /clips/{id}/render with render_opts["overlays"]), so the source video is
  never touched and a clip with no animations renders exactly as before.

    GET    /animations/status          is HyperFrames set up (Node 22+, installed)
    GET    /animations/catalog         their catalog blocks (?query=, ?block= for one's variables)
    GET    /animations/guide           a short how-to from their own docs
    GET    /animations/progress        how far a make is (?run=, AI Chat's id) and the time left
    GET    /clips/{id}/animations      the animations a clip has now (and its editor project's layers)
    POST   /clips/{id}/animations      make one (html | block + variables | request) as a MOV
    DELETE /clips/{id}/animations      take them off the clip's editor project (or say there is none)

Every model call goes through the app's own provider system (llm/registry.py),
so a request to OpenRouter carries the app's attribution headers
(llm/providers/openrouter.attribution_headers) like every other one.
"""

import json
import logging
import os
import re
import subprocess
import threading
import time
import traceback
from pathlib import Path

from fastapi import HTTPException
from pydantic import BaseModel


class AnimationIn(BaseModel):
    html: str | None = None          # a composition in HyperFrames' format
    block: str | None = None         # a catalog block's name
    variables: dict | None = None    # the block's variables
    request: str | None = None       # plain words, for the model to write
    start: float = 0.0               # seconds into the clip
    duration: float | None = None    # for a block or a request
    # The model that writes a request, as a backend spec ("ollama/gemma4:e4b",
    # "openrouter/google/gemma-4-26b-a4b-it"); else the app's chosen model.
    model: str | None = None
    # The editor project open on the Editor page (AI Chat fills it
    # in): the animation becomes a layer there (step HF-L).
    project_id: str | None = None
    # AI Chat's id for this ask: GET /animations/progress?run= reads how far
    # the make is. Never part of the animation itself.
    progress_id: str | None = None


log = logging.getLogger(__name__)

# A finished make's record stays readable this long, for a late poll.
PROGRESS_KEEP_S = 600
# The makes timings.json keeps, for the estimate (hf.estimate).
TIMINGS_KEPT = 20
_RUN_ID = re.compile(r"^[A-Za-z0-9-]{1,64}$")


def run_id(value) -> str:
    """The progress id as given, or "" when it isn't a plain short id."""
    value = str(value or "")
    return value if _RUN_ID.match(value) else ""


def read_timings(data_dir: Path) -> list:
    """The last makes (newest last); [] when the file is missing or bad."""
    path = Path(data_dir) / "animations" / "timings.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except Exception:
        log.warning("animations: timings.json can't be read; estimating from the defaults")
        return []
    return [d for d in data if isinstance(d, dict)][-TIMINGS_KEPT:] if isinstance(data, list) else []


def write_timing(data_dir: Path, entry: dict) -> None:
    """Add one make to timings.json (tmp file, then replace). A failure is
    logged and ignored: the animation is already made."""
    folder = Path(data_dir) / "animations"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        kept = [*read_timings(data_dir), entry][-TIMINGS_KEPT:]
        tmp = folder / "timings.json.tmp"
        tmp.write_text(json.dumps(kept, indent=1), encoding="utf-8")
        os.replace(tmp, folder / "timings.json")
    except Exception:
        log.warning("animations: timings.json couldn't be written", exc_info=True)


class Runs:
    """How far each make is, by AI Chat's id. A finished one is kept
    PROGRESS_KEEP_S seconds for a late poll, then forgotten."""

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.lock = threading.Lock()
        self.runs: dict[str, dict] = {}

    def _expire(self, now: float) -> None:
        old = [k for k, r in self.runs.items() if r["finished"] and now - r["updated"] > PROGRESS_KEEP_S]
        for key in old:
            del self.runs[key]

    def start(self, run: str, kind: str) -> None:
        now = self.clock()
        with self.lock:
            self._expire(now)
            self.runs[run] = {"run": run, "stage": "start", "attempt": 1, "pct": None, "done": None,
                              "total": None, "eta_s": None, "elapsed_s": 0.0, "kind": kind,
                              "finished": False, "error": None, "updated": now}

    def update(self, run: str, change: dict) -> None:
        now = self.clock()
        with self.lock:
            record = self.runs.get(run)
            if record is None:
                return
            stage = change.get("stage") or record["stage"]
            if stage != record["stage"]:
                record.update({"pct": None, "done": None, "total": None})
            record["attempt"] = int(change.get("attempt") or 1) if stage == "write" else 1
            for key in ("pct", "done", "total", "eta_s", "elapsed_s", "finished", "error"):
                if key in change:
                    record[key] = change[key]
            record["stage"] = stage
            record["updated"] = now

    def get(self, run: str) -> dict:
        now = self.clock()
        with self.lock:
            self._expire(now)
            record = self.runs.get(run)
            if record is None:
                return {"run": run, "stage": None}
            out = {k: v for k, v in record.items() if k != "updated"}
            if not record["finished"] and record["eta_s"] is not None:
                # Counted down from the last report, so a long write stage
                # (one report) still shows the time going.
                since = now - record["updated"]
                out["eta_s"] = round(max(0.0, record["eta_s"] - since), 1)
                out["elapsed_s"] = round((record["elapsed_s"] or 0) + since, 1)
            return out


# A clip whose file came from Clips Kitty Editor, with that project deleted:
# a re-render would undo the editor's changes, and there is no project to
# put a layer in (HF-L).
PROJECT_DELETED = ("This clip's video came from Clips Kitty Editor and its project was deleted, so open "
                   "the clip in the Editor first, then ask again.")


def model_spec(config: dict, chosen: str | None) -> str:
    """The backend spec a request is written with: the caller's model (the text
    box's), else the app's chosen one. A bare Ollama model name means Ollama."""
    spec = (chosen or (config.get("llm") or {}).get("backend") or "").strip()
    if spec and "/" not in spec:
        spec = f"ollama/{spec}"
    return spec


# server/agent.py run() talks to Ollama with this context size. A request the
# box makes uses the same one, so Ollama doesn't reload the model around it.
BOX_NUM_CTX = 16384


def llm_for(config: dict, chosen: str | None):
    """A backend from the app's own provider system, for one request."""
    from llm.registry import create_backend
    from video.hyperframes import HyperFramesError

    spec = model_spec(config, chosen)
    if not spec:
        raise HyperFramesError("No AI model is chosen. Pick one in Settings > AI.")
    llm = dict(config.get("llm") or {})
    if chosen and spec.startswith("ollama/"):
        llm["num_ctx"] = max(BOX_NUM_CTX, int(llm.get("num_ctx") or 0))
    try:
        return create_backend({**llm, "backend": spec})
    except ValueError as e:
        raise HyperFramesError(f"That AI model can't be used here: {e}") from e


def _probe(path: Path) -> tuple[tuple[int, int], float, float]:
    """(size, fps, duration) of a finished clip."""
    from core.binaries import ffprobe

    out = subprocess.run(
        [ffprobe(), "-v", "error", "-select_streams", "v:0", "-show_entries",
         "stream=width,height,r_frame_rate:format=duration", "-of", "json", str(path)],
        capture_output=True, text=True, timeout=60,
    )
    data = json.loads(out.stdout or "{}")
    stream = (data.get("streams") or [{}])[0]
    num, _, den = str(stream.get("r_frame_rate") or "30/1").partition("/")
    try:
        fps = float(num) / float(den or 1)
    except (ValueError, ZeroDivisionError):
        fps = 30.0
    size = (int(stream.get("width") or 0), int(stream.get("height") or 0))
    duration = float((data.get("format") or {}).get("duration") or 0)
    return size, fps or 30.0, duration


def install(app, *, config, db, data_dir, broadcaster=None) -> None:
    from kitty_editor import animations
    from video import hyperframes as hf

    data_path = Path(data_dir)
    runs = Runs()

    def publish(event: dict) -> None:
        try:
            if broadcaster is not None:
                broadcaster.publish(event)
        except Exception:
            pass        # no window is listening

    def _target(row, project_id: str | None):
        """The clip's editor project an animation goes to (or None)."""
        try:
            return animations.project_for(data_path, row, project_id)
        except Exception:
            return None

    def _title(row, target) -> str:
        """What the person calls the clip: its editor project's name (the
        title the Editor page shows), else the clip's hook ("" when none)."""
        name = str((target or {}).get("name") or "").strip()
        if not name:
            keys = row.keys() if hasattr(row, "keys") else ()
            name = str(row["hook"] or "").strip() if "hook" in keys else ""
        return " ".join(name.split())[:80]

    def _deleted_project(row) -> bool:
        from core.state import in_project_exports

        return bool(row["path"]) and in_project_exports(row["path"], data_path)

    def _put_in(project_id: str) -> str:
        """Apply the queued change now: "applied", "held" (the editor's
        window has the project: the app closes, applies and reopens it on
        the event) or "later" (no editor here: the next open does it)."""
        from core.binaries import editor_exe

        exe = editor_exe()
        if exe is None:
            return "later"
        try:
            animations.apply(data_path, project_id, exe=exe)
        except animations.Held:
            publish({"type": "editor_animations", "project_id": project_id, "state": "pending"})
            return "held"
        except animations.Failed as e:
            raise HTTPException(500, {"message": str(e)}) from e
        publish({"type": "editor_animations", "project_id": project_id, "state": "applied"})
        return "applied"

    def _fail(e: Exception) -> HTTPException:
        return HTTPException(400, str(getattr(e, "message", None) or e)[:600])

    def _clip(clip_id: int):
        d = db()
        try:
            row = d.get_clip(clip_id)
        finally:
            d.close()
        if row is None:
            raise HTTPException(404, "no such clip")
        return row

    def _overlays(row) -> list:
        opts = json.loads(row["render_opts"]) if row["render_opts"] else {}
        return [o for o in (opts.get("overlays") or []) if isinstance(o, dict)]

    @app.get("/animations/status")
    def animations_status():
        root = hf.vendor_root()
        node = hf.find_node()
        if node is None or node[1] < hf.NODE_MIN:
            return {"ready": False, "message": hf.NODE_MESSAGE}
        if not hf.cli_script(root).exists():
            return {"ready": False, "message": hf.NOT_INSTALLED}
        return {"ready": True, "version": hf.installed_version(root), "node": node[1]}

    @app.get("/animations/catalog")
    def animations_catalog(query: str = "", block: str = ""):
        try:
            if block:
                return {"block": block, "variables": hf.block_variables(block)}
            return {"blocks": hf.catalog(query)}
        except hf.HyperFramesError as e:
            raise _fail(e) from e

    @app.get("/animations/guide")
    def animations_guide():
        try:
            return {"guide": hf.guide()}
        except hf.HyperFramesError as e:
            raise _fail(e) from e

    @app.get("/animations/progress")
    def animations_progress(run: str = ""):
        """How far AI Chat's make is: stage, frames, the seconds left. An
        unknown run is {"stage": null}, so a poll before the make starts
        stays quiet."""
        return runs.get(run_id(run)) if run_id(run) else {"run": run, "stage": None}

    @app.get("/clips/{clip_id}/animations")
    def clip_animations(clip_id: int, project_id: str = ""):
        row = _clip(clip_id)
        out = {"clip_id": clip_id, "video_id": row["video_id"], "start_s": row["start_s"],
               "end_s": row["end_s"], "overlays": _overlays(row)}
        target = _target(row, project_id or None)
        out["clip_title"] = _title(row, target)
        if target is not None:
            out["editor"] = {"project_id": target["id"], "mode": animations.mode_of(target)[0],
                             "layers": animations.layers_of(target)}
        return out

    @app.delete("/clips/{clip_id}/animations")
    def remove_animations(clip_id: int, project_id: str = ""):
        """Take every animation layer off the clip's editor project. Without
        one, {"editor": false}: the caller re-renders the clip without them."""
        row = _clip(clip_id)
        target = _target(row, project_id or None)
        if target is None:
            return {"editor": False, "overlays": _overlays(row), "clip_title": _title(row, None)}
        count = len(animations.layers_of(target))
        mode, baked, _ = animations.mode_of(target)
        shown = len(baked if baked is not None else _overlays(row)) if mode == "in_picture" else 0
        out = {"editor": True, "project_id": target["id"], "count": count, "in_picture": shown,
               "applied": "applied", "clip_title": _title(row, target)}
        if count:
            animations.queue(data_path, target["id"], {"remove": "all"})
            out["applied"] = _put_in(target["id"])
        return out

    @app.post("/clips/{clip_id}/animations")
    def make_animation(clip_id: int, body: AnimationIn):
        """Make one animation for this clip, as a transparent MOV in the data
        folder. Returns it and the clip's overlays with it added, for the
        re-render (POST /clips/{id}/render) that lays them on the clip."""
        from llm.providers.base import LLMError

        row = _clip(clip_id)
        path = Path(row["path"]) if row["path"] else None
        if path is None or not path.exists():
            raise HTTPException(404, "The clip's video file is missing, so nothing can go on it.")
        target = _target(row, body.project_id)
        if target is None and _deleted_project(row):
            # Asked before the animation is made (that can take minutes).
            raise HTTPException(409, {"message": PROJECT_DELETED, "reason": "project_deleted"})
        size, fps, length = _probe(path)
        if target is not None:
            # The project's own frame and program (its cuts may differ from the file's).
            canvas = target.get("canvas") or {}
            if canvas.get("width") and canvas.get("height"):
                size = (int(canvas["width"]), int(canvas["height"]))
                fps = float(canvas.get("fps_num") or 30) / max(1, int(canvas.get("fps_den") or 1))
            length = animations.length_of(target) or length
        if length and body.start >= length:
            raise HTTPException(400, f"The clip is {length:.1f} seconds long, so an animation can't start at "
                                     f"{body.start:g} seconds.")
        spec = body.model_dump(exclude_none=True)
        spec.pop("project_id", None)
        spec.pop("progress_id", None)
        run = run_id(body.progress_id)
        kind = next((k for k in ("block", "html", "request") if spec.get(k)), "")
        writer = model_spec(config, body.model) if kind == "request" else ""
        on_progress = None
        if run:
            runs.start(run, kind)

            def on_progress(change: dict) -> None:
                runs.update(run, change)
        try:
            made = hf.make(spec, size=size, fps=fps, out_dir=hf.animations_dir(data_path),
                           llm_factory=lambda: llm_for(config, body.model),
                           on_progress=on_progress, history=read_timings(data_path), model=writer)
        except (hf.HyperFramesError, LLMError) as e:
            if run:
                runs.update(run, {"finished": True, "error": str(getattr(e, "message", None) or e)[:600]})
            raise _fail(e) from e
        except Exception as e:
            if run:
                runs.update(run, {"finished": True, "error": "The animation could not be made."})
            # The console gets the whole thing; the reply stays plain.
            traceback.print_exc()
            raise HTTPException(500, "The animation could not be made. The backend log has the details.") from e
        if run:
            runs.update(run, {"stage": "done", "eta_s": 0.0, "finished": True})
        seconds = made.get("seconds") or {}
        write_timing(data_path, {
            "kind": made["kind"], "model": writer, "frames": made.get("frames") or 0,
            "seconds": made["duration"], "write_s": seconds.get("write"), "check_s": seconds.get("check"),
            "render_s": seconds.get("render"), "at": int(time.time())})
        overlay = {k: made[k] for k in ("file", "start", "duration", "kind", "label")}
        out = {"overlay": overlay, "seconds": made["seconds"], "total_s": made.get("total_s"),
               "video_id": row["video_id"], "start_s": row["start_s"], "end_s": row["end_s"],
               "clip_title": _title(row, target)}
        if target is not None:
            # A layer of the editor project; the clip's record and file are
            # left alone until the next export from the editor (HF-L).
            animations.queue(data_path, target["id"], {"add": overlay})
            return {**out, "editor": True, "project_id": target["id"], "applied": _put_in(target["id"])}
        return {**out, "editor": False, "overlays": [*_overlays(row), overlay]}
