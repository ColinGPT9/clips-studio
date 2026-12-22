"""Animations on clips (HyperFrames, video/hyperframes.py), for the MCP tools.

The routes make the animation. Where it goes:

- the clip's editor project, as a layer of its own (step HF-L,
  kitty_editor/animations.py), when the request names the project open on
  the Editor page (project_id) or the clip's file is an export of an editor
  project: the clip's video gets it at its next export from the editor;
- otherwise the clip itself, by the existing re-render (POST
  /clips/{id}/render with render_opts["overlays"]), so the source video is
  never touched and a clip with no animations renders exactly as before.

    GET    /animations/status          is HyperFrames set up (Node 22.19+, installed)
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

from fastapi import HTTPException, Query
from pydantic import BaseModel

from server import unfinished


class AnimationIn(BaseModel):
    html: str | None = None          # a composition in HyperFrames' format
    effect: str | None = None        # a ready-made effect: a template, block or component
    block: str | None = None         # the older name for effect (outside clients, Fire Kitty)
    variables: dict | None = None    # the effect's variables
    request: str | None = None       # plain words, for a cloud model to write
    start: float = 0.0               # seconds into the clip
    duration: float | None = None    # seconds; left out: the default length (length_for)
    until_end: bool | None = None    # from start to the clip's end
    # Change this layer instead of adding another: "last" or a layer's name.
    replace: str | None = None
    # The model that writes a request, as a backend spec ("ollama/gemma4:e4b",
    # "openrouter/google/gemma-4-26b-a4b-it"); else the app's chosen model.
    model: str | None = None
    # The editor project open on the Editor page (AI Chat fills it
    # in): the animation becomes a layer there (step HF-L).
    project_id: str | None = None
    # AI Chat's id for this ask: GET /animations/progress?run= reads how far
    # the make is. Never part of the animation itself.
    progress_id: str | None = None
    # Who asked: "page" (Animations by hand) or "chat" (AI Chat). Kept in the
    # layer's record only to word the page's "Selected layer" band.
    source: str | None = None
    # The clip is open on the Editor page: a layer there or a plain refusal,
    # never a re-render of the clip's file.
    in_editor: bool | None = None


class ChangeIn(BaseModel):
    which: str = "last"              # "last", "all" (when there is one) or a layer's name
    start: float | None = None
    duration: float | None = None
    until_end: bool | None = None
    variables: dict | None = None
    model: str | None = None
    project_id: str | None = None
    progress_id: str | None = None
    source: str | None = None
    in_editor: bool | None = None


log = logging.getLogger(__name__)

UNKNOWN_PROJECT = ("No editor project has that id, so nothing was changed. Open the clip on the Editor page "
                   "and ask again.")
NOT_IN_EDITOR = ("The clip open in the editor can't take a layer right now, so nothing was changed. Close "
                 "and reopen the clip on the Editor page, then ask again.")
LONGEST_S = 120.0
CAPPED = "It covers the first 120 seconds (the longest an animation can be)."
OLD_LAYER = ("That animation was made before this version, so it can't be changed. Remove it and add it "
             "again.")
WRITTEN_LAYER = ("That animation was written for this clip, not picked from the catalog, so only its start "
                 "and a shorter length can change. Remove it and add a new one for more.")
NO_EDITOR = ("This clip isn't open in Clips Kitty Editor, so one animation can't be changed on its own. Open "
             "it on the Editor page and ask again.")


def length_for(item: dict | None, kind: str, length: float, start: float, duration: float | None,
               until_end: bool | None) -> tuple[float | None, bool]:
    """(seconds, capped) an animation gets on a clip `length` seconds long:
    the asked duration (capped at the clip's end); else to the end
    (until_end, a full-frame effect or a request: the whole clip, at most
    120 s); else (cards and titles) the effect's own length, capped. None
    when nothing is known (html keeps its own)."""
    room = max(0.0, length - start) if length else None
    if duration:
        return (min(duration, room) if room else duration), False
    item = item or {}
    # A one-beat full-frame effect (a leak, a flash) keeps its own length
    # even when the model asks for the clip's end: stretched, a 4 s leak was
    # one slow wash over 25 s, empty most of the time (check:anim-r2 M-D).
    # An asked duration (above) still sets any length.
    one_beat = bool(item.get("full_frame")) and isinstance(item.get("default_length"), (int, float))
    whole = (bool(until_end) and not one_beat) or kind == "request" or item.get("default_length") == "whole"
    if whole and room:
        return min(LONGEST_S, room), room > LONGEST_S
    own = (item or {}).get("duration")
    if isinstance(own, (int, float)) and own > 0:
        return (min(float(own), room) if room else float(own)), False
    return None, False


def one_beat(item: dict | None) -> bool:
    """A full-frame effect with its own short length: a leak, a flash."""
    item = item or {}
    return bool(item.get("full_frame")) and isinstance(item.get("default_length"), (int, float))


def loop_for(item: dict | None, length: float, start: float, duration: float | None,
             until_end: bool | None) -> tuple[float | None, bool]:
    """(loop_to, capped) for a one-beat effect asked for to the clip's end:
    its beat (length_for) is made once and played again and again to the
    end, so "through the whole clip" is kept without the slow stretched wash
    (check:anim-r3 S3-A). (None, False) otherwise."""
    if duration or not until_end or not one_beat(item) or not length:
        return None, False
    room = max(0.0, length - start)
    if room <= float(item["default_length"]) + 0.05:
        return None, False
    return min(LONGEST_S, room), room > LONGEST_S


ANIMATION_FPS_MAX = 30.0


def overlay_fps(fps: float) -> float:
    """The frame rate an animation is made at: the clip's, at most 30 (a
    60 fps clip gets 30: every frame shows twice)."""
    fps = float(fps or 30.0)
    if fps <= ANIMATION_FPS_MAX + 0.01:
        return fps
    # Half (or a third) of the clip's rate, so the frames line up.
    for step in (2, 3, 4):
        if fps / step <= ANIMATION_FPS_MAX + 0.01:
            return fps / step
    return ANIMATION_FPS_MAX


def layers_after(found: list[dict], change: dict) -> list[dict]:
    """The layers as they will be once a queued change goes in (the
    editor's window may hold the project, so the saved file still shows the
    old ones: review:anim R5): an add, a replace or a retime."""
    from kitty_editor import animations

    def entry(overlay: dict) -> dict:
        return {"name": animations.layer_name(overlay), "file": overlay.get("file"),
                "start": float(overlay.get("start") or 0), "duration": float(overlay.get("duration") or 0)}

    out = [dict(f) for f in found or ()]
    if "add" in change:
        out.append(entry(change["add"]))
    elif "replace" in change:
        old = change["replace"].get("file")
        out = [entry(change["replace"]["add"]) if f.get("file") == old else f for f in out]
    elif "retime" in change:
        r = change["retime"]
        out = [{**f, "start": float(r["start"]), "duration": float(r["duration"])} if f.get("file") == r.get("file")
               else f for f in out]
    return out


def unknown_effect(name: str, items: list[dict]) -> str:
    """The refusal for an effect name that isn't in the catalog, with the
    ones its words match, so the model's next call can use a real name."""
    found = suggestion(name, items)
    shown = " ".join(str(name or "").split())[:60]
    if not found:
        return f'"{shown}" isn\'t an effect name. Search hyperframes_catalog for one.'
    names = ", ".join(f"{s['name']} ({s.get('title') or s['name']})" for s in found)
    return f'"{shown}" isn\'t an effect name. Effects that match: {names}. Use the name before the brackets.'


def suggestion(request: str, items: list[dict]) -> list[dict]:
    """The 3 effects that best match a request, for a local writer."""
    from video import hyperframes as hf

    if not [w for w in hf._words(request) if w not in hf.ALL_WORDS]:
        return []
    found = [i for i in hf.search(request, items) if i.get("addable", True)]
    return [{"name": i["name"], "kind": i.get("kind"), "title": i.get("title")} for i in found[:3]]


# A finished make's record stays readable this long, for a late poll.
PROGRESS_KEEP_S = 600
# From an ask that may make an animation until the make starts, the model
# picks the effect: 8-22 s on gemma4:e4b (ux-anim-round-2). The make after it
# is guessed for the open clip's whole length (ASK_GUESS_S with none), at
# ASK_GUESS_FPS: more than most makes, so the time left starts high, not low.
PICK_S = 20.0
ASK_GUESS_S = 10.0
ASK_GUESS_FPS = 30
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

    def asked(self, run: str, eta_s: float, later_s: float) -> None:
        """An ask that may make an animation: "Getting it ready" with the time
        left (eta_s) from the moment it is sent, while the model picks the
        effect. The time left counts down to later_s (the make's guess) and
        waits there until the make starts or the reply comes (settle)."""
        now = self.clock()
        with self.lock:
            self._expire(now)
            self.runs[run] = {"run": run, "stage": "start", "attempt": 1, "pct": None, "done": None,
                              "total": None, "eta_s": round(eta_s, 1), "elapsed_s": 0.0, "kind": "",
                              "finished": False, "error": None, "updated": now, "asked": now,
                              "later": later_s}

    def settle(self, run: str) -> None:
        """The reply came: an ask that made nothing leaves no line behind."""
        with self.lock:
            record = self.runs.get(run)
            if record is not None and record["stage"] == "start" and record.get("later") is not None:
                del self.runs[run]

    def start(self, run: str, kind: str) -> None:
        now = self.clock()
        with self.lock:
            self._expire(now)
            before = self.runs.get(run)
            # The seconds since the ask, so the bar and the time go on from
            # where "Getting it ready" left them.
            asked = before.get("asked", now) if before and not before["finished"] else now
            self.runs[run] = {"run": run, "stage": "start", "attempt": 1, "pct": None, "done": None,
                              "total": None, "eta_s": None, "elapsed_s": round(now - asked, 1), "kind": kind,
                              "finished": False, "error": None, "updated": now, "asked": asked,
                              "offset": now - asked}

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
            if change.get("elapsed_s") is not None:
                record["elapsed_s"] = round(change["elapsed_s"] + record.get("offset", 0.0), 1)
            record.pop("later", None)
            record["stage"] = stage
            record["updated"] = now

    def get(self, run: str) -> dict:
        now = self.clock()
        with self.lock:
            self._expire(now)
            record = self.runs.get(run)
            if record is None:
                return {"run": run, "stage": None}
            out = {k: v for k, v in record.items() if k not in ("updated", "asked", "offset", "later")}
            if not record["finished"] and record["eta_s"] is not None:
                # Counted down from the last report, so a long write stage
                # (one report) still shows the time going.
                since = now - record["updated"]
                out["eta_s"] = round(max(record.get("later") or 0.0, record["eta_s"] - since), 1)
                out["elapsed_s"] = round((record["elapsed_s"] or 0) + since, 1)
            return out


def ask_estimate(length_s: float | None, history=None) -> tuple[float, float]:
    """The time left to show while the model picks an effect: (PICK_S plus
    the make, the make alone), the make guessed for the open clip's length."""
    from video import hyperframes as hf

    seconds = float(length_s) if length_s and length_s > 0 else ASK_GUESS_S
    frames = int(round(seconds * ASK_GUESS_FPS))
    make = sum(hf.estimate("template", frames, seconds, history=history).values())
    return PICK_S + make, make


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
    """KL's live.Bridge is app.state.live_bridge once the editor routes are
    up (server/api.py sets it later): with it, a change goes into the editor
    that shows the project as one undo step (_put_in)."""
    from kitty_editor import animations
    from video import hyperframes as hf

    data_path = Path(data_dir)
    runs = Runs()
    # AI Chat's ask (server/api.py agent_chat) starts the line before a make.
    app.state.animation_runs = runs

    def publish(event: dict) -> None:
        try:
            if broadcaster is not None:
                broadcaster.publish(event)
        except Exception:
            pass        # no window is listening

    def _target(row, project_id: str | None, in_editor: bool = False):
        """The clip's editor project an animation goes to (or None for the
        clip's own re-render). A project id that names no project is refused,
        never quietly passed over (check:anim r4: a mistyped id skipped the
        editor and queued a re-render). in_editor: the clip is open on the
        Editor page, so there is no re-render to fall back to."""
        if project_id:
            from kitty_editor import registry

            # From here on the id as the projects folder names it, not the
            # request's own text (py/path-injection).
            try:
                project_id = registry.checked_id(data_path, project_id)
            except registry.NotFound as e:
                raise HTTPException(409, {"message": UNKNOWN_PROJECT, "reason": "unknown_project"}) from e
        if project_id and not animations.project_exists(data_path, project_id):
            raise HTTPException(409, {"message": UNKNOWN_PROJECT, "reason": "unknown_project"})
        try:
            found = animations.project_for(data_path, row, project_id)
        except Exception:
            found = None
        if found is None and in_editor:
            raise HTTPException(409, {"message": NOT_IN_EDITOR, "reason": "not_in_editor"})
        return found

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

    def _put_in(project_id: str, change: dict | None = None) -> str:
        """Apply the queued change now: "applied", "held" (the editor's
        window has the project: the app closes, applies and reopens it on
        the event) or "later" (no editor here: the next open does it). On a
        failure `change` (what queue() returned) is taken back out: the
        person is told it failed, so it never lands later on its own."""
        from core.binaries import editor_exe
        from kitty_editor import live

        try:
            # The editor shows the project with live edits (step KL): the
            # change goes into its window as ONE undo step, nothing closes
            # (KL's DESIGN section 4, black-box S3, the by-hand page). Not
            # shown: today's queued path. Refused (an export, an open window,
            # a drag): the editor's plain reason is the failure (KL DESIGN
            # section 4 step 2), and the change is taken back out.
            bridge = getattr(app.state, "live_bridge", None)
            if live.shown(bridge, project_id):
                try:
                    animations.apply_live(data_path, project_id, bridge=bridge)
                except live.NotShown:
                    pass
                except live.Refused as e:
                    # An open window is named, Save for a clip (fix-1205b T4).
                    raise animations.Failed(live.window_sentence(e, data_path, project_id)
                                            or animations.NOT_APPLIED) from e
                else:
                    publish({"type": "editor_animations", "project_id": project_id, "state": "applied"})
                    return "applied"
            exe = editor_exe()
            if exe is None:
                return "later"
            animations.apply(data_path, project_id, exe=exe)
        except animations.Held:
            publish({"type": "editor_animations", "project_id": project_id, "state": "pending"})
            return "held"
        except animations.Failed as e:
            if change and change.get("id"):
                animations.withdraw(data_path, project_id, change["id"])
            raise HTTPException(500, {"message": str(e)}) from e
        publish({"type": "editor_animations", "project_id": project_id, "state": "applied"})
        return "applied"

    def _editor_ready(target) -> None:
        """Before an animation is made for a project the editor shows: a
        409 with the editor's plain sentence when it would refuse the change
        now (an export running, one of its windows open, a drag). Asked
        first, since making it takes a minute or more (fix-1205: the Export
        window refused it only after the make)."""
        from kitty_editor import live

        if target is None:
            return
        try:
            live.ready(getattr(app.state, "live_bridge", None), data_path, target["id"])
        except live.Refused as e:
            raise HTTPException(409, {"message": str(e) or live.MESSAGES[e.code],
                                      "reason": f"editor_{e.code}"}) from e
        except Exception:  # a probe that fails never stops the make: the put-in still checks
            traceback.print_exc()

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
            return {"ready": False, "message": hf.node_message()}
        if not hf.cli_script(root).exists():
            return {"ready": False, "message": hf.not_installed_message()}
        return {"ready": True, "version": hf.installed_version(root), "node": node[1][0]}

    def _busy() -> bool:
        """A video is being processed: a make timed now is not this PC's
        usual speed, so it is not kept for the estimate (review:anim 5)."""
        try:
            d = db()
            try:
                return bool(d.list_jobs(limit=1, statuses=("running",)))
            finally:
                d.close()
        except Exception:
            return False

    def _layers_now(target) -> list[dict]:
        return animations.layers_of(target) if target is not None else []

    def _layers_then(target, applied: str, before: list[dict], change: dict) -> list[dict]:
        """The layers after a change: read back when it went in now, else
        as they will be once the editor takes it (held or later). Put in
        live, the saved file lags until the editor's autosave: as planned."""
        from kitty_editor import live

        shown = target is not None and live.shown(getattr(app.state, "live_bridge", None), target["id"])
        return _layers_now(target) if applied == "applied" and not shown else layers_after(before, change)

    @app.get("/animations/catalog")
    def animations_catalog(query: str = "", block: str = "", effect: str = "", kind: str = "",
                           page: int = 1, per_page: int = 30, every: int = Query(0, alias="all")):
        """The catalog (in-app templates, their blocks and components),
        searched and paged for the tools. effect (or block) gives one
        effect's typed variables. all=1: every template and block (no
        components), unsearched and unpaged, each with its page group, for
        the "Animations by hand" page."""
        try:
            if every:
                items = hf.page_catalog(hf.catalog_all(data_dir=data_path))
                return {"items": items, "total": len(items), "groups": list(hf.GROUPS),
                        "version": hf.installed_version(hf.vendor_root())}
            name = effect or block
            if name:
                item = hf.find_effect(name, data_dir=data_path)
                name = str((item or {}).get("name") or name)
                return {"block": name, "effect": item,
                        "variables": hf.effect_variables(name, data_dir=data_path)}
            items = hf.catalog(query, data_dir=data_path)
            if kind:
                items = [i for i in items if i.get("kind") == kind]
            per_page = max(1, min(100, int(per_page or 30)))
            pages = max(1, -(-len(items) // per_page))
            page = max(1, min(int(page or 1), pages))
            shown = items[(page - 1) * per_page:page * per_page]
            return {"items": shown, "blocks": shown, "page": page, "pages": pages, "total": len(items),
                    "query": query}
        except hf.HyperFramesError as e:
            raise _fail(e) from e

    @app.get("/animations/effect")
    def animation_effect(name: str):
        try:
            item = hf.find_effect(name, data_dir=data_path)
            if item is None:
                raise HTTPException(404, f"No effect called {name!r} in the catalog.")
            return {**item, "variables": hf.effect_variables(item["name"], data_dir=data_path)}
        except hf.HyperFramesError as e:
            raise _fail(e) from e

    @app.get("/animations/preview")
    def animation_preview(name: str):
        """One effect's preview for the page: {"poster", "frames"} (paths in
        the data folder or the app's templates), or {"error"}: only the
        catalog's own preview files are ever downloaded."""
        if not name or len(name) > 80:
            raise HTTPException(400, "Give the effect's name.")
        return {"name": name, **hf.preview_files(name, data_path)}

    @app.get("/animations/record")
    def animation_record(file: str):
        """What one layer was made from (effect, variables, length, fit,
        blend, the gate's numbers): the "Animations by hand" page edits it."""
        name = animations.bare_file(file)
        record = hf.read_record(hf.animations_dir(data_path), name) if name else None
        if record is None:
            raise HTTPException(404, OLD_LAYER)
        return record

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
                             "layers": animations.layers_of(target), "length": animations.length_of(target)}
        return out

    @app.delete("/clips/{clip_id}/animations")
    def remove_animations(clip_id: int, project_id: str = "", which: str = "all", in_editor: bool = False):
        """Take animation layers off the clip's editor project: every one
        (which=all, the default), the newest (last) or one by name. Without
        a project, {"editor": false}: the caller re-renders the clip."""
        row = _clip(clip_id)
        target = _target(row, project_id or None, in_editor)
        if target is None:
            return {"editor": False, "overlays": _overlays(row), "clip_title": _title(row, None)}
        found = animations.layers_of(target)
        mode, baked, _ = animations.mode_of(target)
        shown = len(baked if baked is not None else _overlays(row)) if mode == "in_picture" else 0
        out = {"editor": True, "project_id": target["id"], "count": len(found), "in_picture": shown,
               "applied": "applied", "clip_title": _title(row, target)}
        if not found:
            return out
        try:
            chosen = animations.pick(found, which)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        out["count"] = len(chosen)
        out["names"] = [c["name"] for c in chosen]
        if (which or "all").lower() == "all":
            queued = animations.queue(data_path, target["id"], {"remove": "all"})
        else:
            queued = animations.queue(data_path, target["id"], {"remove": {"files": [c["file"] for c in chosen]}})
        out["applied"] = _put_in(target["id"], queued)
        out["layers"] = [la for la in found if la["file"] not in {c["file"] for c in chosen}]
        return out

    def _run(progress_id, kind):
        run = run_id(progress_id)
        if not run:
            return "", None
        runs.start(run, kind)
        return run, (lambda change: runs.update(run, change))

    def _make(spec: dict, size, fps, model: str | None, run: str, on_progress):
        """hf.make with the run record kept up to date and failures in plain words."""
        from llm.providers.base import LLMError

        kind = spec.get("kind_for_estimate") or ""
        writer = model_spec(config, model) if kind == "request" else ""
        busy = _busy()
        try:
            with unfinished.during("animation"):
                made = hf.make(spec, size=size, fps=fps, out_dir=hf.animations_dir(data_path),
                               llm_factory=lambda: llm_for(config, model), on_progress=on_progress,
                               history=read_timings(data_path), model=writer, data_dir=data_path)
        except (hf.HyperFramesError, LLMError) as e:
            if run:
                runs.update(run, {"finished": True, "error": str(getattr(e, "message", None) or e)[:600]})
            raise _fail(e) from e
        except HTTPException:
            raise
        except Exception as e:
            if run:
                runs.update(run, {"finished": True, "error": "The animation could not be made."})
            traceback.print_exc()
            raise HTTPException(500, "The animation could not be made. The backend log has the details.") from e
        if run:
            runs.update(run, {"stage": "done", "eta_s": 0.0, "finished": True})
        if not busy:
            seconds = made.get("seconds") or {}
            write_timing(data_path, {
                "kind": made["kind"], "model": writer, "frames": made.get("frames") or 0,
                "seconds": made.get("rendered") or made["duration"], "write_s": seconds.get("write"), "check_s": seconds.get("check"),
                "render_s": seconds.get("render"), "at": int(time.time())})
        return made

    def _same_layer(target, effect, given, start: float, seconds) -> dict | None:
        """A layer already on the project with this effect, the asked
        settings and the same span (within a frame), else None."""
        for layer in _layers_now(target):
            record = hf.read_record(hf.animations_dir(data_path), layer["file"]) or {}
            if record.get("effect") != effect:
                continue
            values = record.get("variables") or {}
            if any(str(values.get(k)).strip().lower() != str(v).strip().lower() for k, v in (given or {}).items()):
                continue
            if abs(float(layer["start"]) - start) < 0.05 and (
                    seconds is None or abs(float(layer["duration"]) - float(seconds)) < 0.05):
                return layer
        return None

    def _canvas(row, target, path: Path):
        """(size, fps, length) an animation is made at. Never above
        ANIMATION_FPS_MAX: a 60 fps gaming project made a 25 s leak 1524
        frames and 192 s (check:anim M7); the editor and the burn hold
        each overlay frame for two."""
        size, fps, length = _probe(path)
        if target is not None:
            canvas = target.get("canvas") or {}
            if canvas.get("width") and canvas.get("height"):
                size = (int(canvas["width"]), int(canvas["height"]))
                fps = float(canvas.get("fps_num") or 30) / max(1, int(canvas.get("fps_den") or 1))
            length = animations.length_of(target) or length
        return size, overlay_fps(fps), length

    @app.post("/clips/{clip_id}/animations")
    def make_animation(clip_id: int, body: AnimationIn):
        """Make one animation for this clip, as a transparent MOV in the data
        folder. Returns it and the clip's overlays with it added, for the
        re-render (POST /clips/{id}/render) that lays them on the clip.

        A request with a model on this PC is never written: it answers with
        the ready-made effects that match ({"suggest": [...]}) instead."""
        row = _clip(clip_id)
        path = Path(row["path"]) if row["path"] else None
        if path is None or not path.exists():
            raise HTTPException(404, "The clip's video file is missing, so nothing can go on it.")
        target = _target(row, body.project_id, bool(body.in_editor))
        if target is None and _deleted_project(row):
            # Asked before the animation is made (that can take minutes).
            raise HTTPException(409, {"message": PROJECT_DELETED, "reason": "project_deleted"})
        spec = body.model_dump(exclude_none=True)
        for key in ("project_id", "progress_id", "until_end", "replace", "in_editor"):
            spec.pop(key, None)
        if spec.get("source") not in ("page", "chat"):
            spec.pop("source", None)
        if spec.get("block") and not spec.get("effect"):
            spec["effect"] = spec.pop("block")
        spec.pop("block", None)
        kind = next((k for k in ("effect", "html", "request") if spec.get(k)), "")
        if kind == "request" and hf._local(model_spec(config, body.model)):
            # Catalog-first (his decision, 2026-11-30): the model on this PC
            # picks ready-made effects and never writes one.
            try:
                items = hf.catalog_all(data_dir=data_path)
            except hf.HyperFramesError as e:
                raise _fail(e) from e
            return {"suggest": suggestion(body.request or "", items), "request": body.request,
                    "clip_title": _title(row, target)}
        old = None
        if body.replace:
            if target is None:
                raise HTTPException(400, NO_EDITOR)
            try:
                old = animations.pick(animations.layers_of(target), body.replace)[0]
            except ValueError as e:
                raise HTTPException(400, str(e)) from e
        size, fps, length = _canvas(row, target, path)
        start = body.start if old is None or "start" in body.model_fields_set else old["start"]
        if length and start >= length:
            raise HTTPException(400, f"The clip is {length:.1f} seconds long, so an animation can't start at "
                                     f"{start:g} seconds.")
        # The editor asked first, before the effect is looked up or anything
        # is made (fix-1205b T4): an open window is refused at once, named.
        _editor_ready(target)
        # A title or loose words find the effect the model meant ("Snow",
        # check:anim S1). Unknown with no listing here (offline) is not
        # refused: their `add` says whether it exists.
        item = None
        if kind == "effect":
            try:
                item = hf.find_effect(spec["effect"], data_dir=data_path, fetch=True)
            except hf.HyperFramesError:
                item = None
            if item is not None:
                spec["effect"] = item["name"]
            elif hf._listed(None, data_path) is not None:
                raise HTTPException(400, unknown_effect(spec["effect"], hf.catalog_all(data_dir=data_path)))
        seconds, capped = length_for(item, kind, length, start, body.duration, body.until_end)
        if seconds is not None:
            spec["duration"] = round(seconds, 3)
        loop_to, loop_capped = loop_for(item, length, start, body.duration, body.until_end)
        if loop_to:
            spec["loop_to"], seconds, capped = round(loop_to, 3), loop_to, loop_capped
        spec["start"] = start
        same = _same_layer(target, spec.get("effect"), body.variables, start, seconds) if (
            target is not None and old is None and item is not None) else None
        if same is not None:
            # His ask 4 replayed: the model added a second rain layer over the
            # first (fix:anim e2e). The same effect over the same span is
            # already there: nothing to make, nothing to add.
            return {"editor": True, "mode": "same", "project_id": target["id"], "layer": same["name"],
                    "start": round(same["start"], 3), "duration": round(same["duration"], 3),
                    "length": round(length or 0, 3), "clip_title": _title(row, target),
                    "layers": _layers_now(target)}
        if item is not None:
            spec["item"] = item
        spec["under"] = {"path": str(path), "offset": 0.0}
        spec["kind_for_estimate"] = "request" if kind == "request" else kind
        run, on_progress = _run(body.progress_id, "template" if (item or {}).get("kind") == "template"
                                else ("block" if kind == "effect" else kind))
        made = _make(spec, size, fps, body.model, run, on_progress)
        overlay = {k: made[k] for k in ("file", "start", "duration", "kind", "label")}
        if made.get("blend") and made["blend"] != "normal":
            overlay["blend"] = made["blend"]
        out = {"overlay": overlay, "seconds": made["seconds"], "total_s": made.get("total_s"),
               "video_id": row["video_id"], "start_s": row["start_s"], "end_s": row["end_s"],
               "clip_title": _title(row, target), "length": round(length or 0, 3), "capped": capped,
               "title": (item or {}).get("title") or made.get("label"), "loop": made.get("loop")}
        if target is not None:
            # A layer of the editor project, shown in its preview at once; the
            # clip's record and file are left alone until the next export (HF-L).
            change = ({"replace": {"file": old["file"], "add": overlay}} if old is not None else {"add": overlay})
            before = _layers_now(target)
            queued = animations.queue(data_path, target["id"], change)
            applied = _put_in(target["id"], queued)
            return {**out, "editor": True, "project_id": target["id"], "applied": applied,
                    "replaced": old["name"] if old else None, "layers": _layers_then(target, applied, before, change)}
        return {**out, "editor": False, "overlays": [*_overlays(row), overlay]}

    @app.patch("/clips/{clip_id}/animations")
    def change_animation(clip_id: int, body: ChangeIn):
        """Change one layer already on the clip's editor project: its start,
        its length (until_end: to the clip's end) or its settings. A length
        that fits in its file is a retime; a longer one or new settings make
        it again (as long as the layer) and replace it on the same lane. Both
        go through the same queue and Held path as an add."""
        row = _clip(clip_id)
        path = Path(row["path"]) if row["path"] else None
        target = _target(row, body.project_id, bool(body.in_editor))
        if target is None or path is None or not path.exists():
            raise HTTPException(400, NO_EDITOR)
        found = animations.layers_of(target)
        which = body.which or "last"
        if which.lower() == "all" and len(found) == 1:
            which = "last"
        try:
            if which.lower() == "all":
                raise ValueError("Say which animation to change: " + ", ".join(f'"{f["name"]}"' for f in found) + ".")
            layer = animations.pick(found, which)[0]
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        size, fps, length = _canvas(row, target, path)
        start = layer["start"] if body.start is None else max(0.0, body.start)
        if length and start >= length:
            raise HTTPException(400, f"The clip is {length:.1f} seconds long, so an animation can't start at "
                                     f"{start:g} seconds.")
        record = hf.read_record(hf.animations_dir(data_path), layer["file"])
        file_len = float((record or {}).get("duration") or 0) or None
        # Settings the layer already has are no change: "thanks, the rain is
        # heavier now" answered with amount heavy was a full re-make with no
        # undo (review:anim-r3).
        saved = (record or {}).get("variables") or {}
        given = {k: v for k, v in (body.variables or {}).items()
                 if str(saved.get(k)).strip().lower() != str(v).strip().lower()} or None
        if body.until_end or (body.duration is None and body.start is not None and not given):
            want = min(LONGEST_S, length - start) if body.until_end and length else layer["duration"]
        else:
            want = body.duration if body.duration is not None else layer["duration"]
        if length:
            want = min(want, length - start)
        capped = bool(body.until_end and length and length - start > LONGEST_S)
        frame = 1.0 / max(1.0, fps)
        fits = file_len is not None and want <= file_len + frame
        out = {"editor": True, "project_id": target["id"], "clip_title": _title(row, target),
               "layer": layer["name"], "start": round(start, 3), "duration": round(want, 3),
               "length": round(length or 0, 3), "capped": capped}
        if not given and (fits or (file_len is None and want <= layer["duration"] + frame)):
            if abs(want - layer["duration"]) < frame and abs(start - layer["start"]) < frame:
                return {**out, "mode": "same", "applied": "applied", "layers": found}
            change = {"retime": {"file": layer["file"], "start": start, "duration": want}}
            queued = animations.queue(data_path, target["id"], change)
            applied = _put_in(target["id"], queued)
            return {**out, "mode": "retime", "applied": applied,
                    "layers": _layers_then(target, applied, found, change)}
        if record is None:
            raise HTTPException(400, OLD_LAYER)
        if not record.get("effect"):
            raise HTTPException(400, WRITTEN_LAYER)
        spec = {"effect": record["effect"], "variables": {**(record.get("variables") or {}),
                                                          **(given or {})},
                "start": start, "duration": round(want, 3), "kind_for_estimate": record.get("kind") or "block",
                "under": {"path": str(path), "offset": 0.0}}
        source = body.source if body.source in ("page", "chat") else record.get("by")
        if source:
            spec["source"] = source
        if record.get("fit", {}).get("mode") == "box":
            spec["fit"] = record["fit"]
        item = hf.find_effect(record["effect"], data_dir=data_path)
        if item is not None:
            spec["item"] = item
        beat = float((record.get("loop") or {}).get("beat") or (item or {}).get("default_length") or 0) \
            if one_beat(item) else 0.0
        if beat and want > beat + frame:
            # The same rule as an add: a leak's beat repeats to the new
            # length, never one slow stretched wash (review:anim-r3 S3-A).
            spec["duration"], spec["loop_to"] = round(beat, 3), round(want, 3)
        _editor_ready(target)
        run, on_progress = _run(body.progress_id, record.get("kind") or "block")
        made = _make(spec, size, fps, body.model, run, on_progress)
        overlay = {k: made[k] for k in ("file", "start", "duration", "kind", "label")}
        if made.get("blend") and made["blend"] != "normal":
            overlay["blend"] = made["blend"]
        change = {"replace": {"file": layer["file"], "add": overlay}}
        queued = animations.queue(data_path, target["id"], change)
        applied = _put_in(target["id"], queued)
        return {**out, "mode": "remake", "overlay": overlay, "total_s": made.get("total_s"), "loop": made.get("loop"),
                "applied": applied, "layers": _layers_then(target, applied, found, change)}
