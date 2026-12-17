"""The voice-over tool (voice-over design): a typed script spoken by the
person's chosen voice and put on a clip's editor project as its own voice
track, with captions timed to the words; one line spoken again on its own.

    GET  /editor/{project_id}/voiceover                 the voice-over lines on the shown tab (?item= one)
    POST /editor/{project_id}/voiceover                 make one (the editor's Text to speech pane)
    POST /editor/{project_id}/voiceover/{line}/redo     speak one line again
    POST /clips/{clip_id}/voiceover                     make one, or redo a line (AI Chat, the MCP tool)
    GET  /editor/voiceover/progress                     how far a make is (?run=)

The voice is the person's choice in Settings > Voice (voice/): the built-in
voice (Kokoro, Piper for other languages), their own Voicebox or VoiceStudio
(or another voice app on this PC), or ElevenLabs on their own key. Routing
is strict: a closed voice app or an ElevenLabs key problem is said in plain
words and nothing is added; the built-in voice never stands in.

Where it goes: the editor's window when it shows the project (ONE kittyPatch
through the live-edit bridge, one undo step: kitty_editor/live.py), else the
saved project through a headless editor (kitty_editor/saved.py). The WAVs are
kept in the project's own folder (voiceover/), never in data/voice/spoken,
which is emptied after a day.

The routes refuse a request from a web page (an Origin that is not the app's
own, server/projects_api.local_origin), as the voice routes do. They take no
session header: AI Chat and the MCP server call them as they call the
animation routes.

Nothing here is used by a clipping run.
"""

from __future__ import annotations

import difflib
import re
import secrets
import threading
import time
import traceback
from pathlib import Path

from fastapi import Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from server.projects_api import local_origin

NO_PROJECT = ("This clip has no editor project yet. Open it on the Editor page once, then ask for the "
              "voice-over again.")
UNKNOWN_PROJECT = "No editor project has that id, so nothing was changed."
NO_EDITOR = "Clips Kitty Editor is not installed here, so a voice-over can't be added."
HELD = "Clips Kitty Editor has this project open in another window. Close it there, then ask again."
NOT_ADDED = "The voice-over could not be added to the editor, so nothing was changed."
SPEED_NOTE = "ElevenLabs speaks between 0.7x and 1.2x, so {speed}x was used."
OVERLAP = ("Your clip's own captions show at the same time. Turn one caption lane off on the timeline if "
           "both show.")
GUESSED = "This PC could not time the words, so the captions are spread over each line."
_LINE_ID = re.compile(r"^[0-9a-f]{32}$")
_LANGUAGE = re.compile(r"^[a-z]{2,3}$")
_RUN = re.compile(r"^[A-Za-z0-9-]{1,64}$")
_PIPER_ID = re.compile(r"^[a-z]{2,3}_[A-Z]{2}-[A-Za-z0-9_]+-[a-z_]+(#\d+)?$")
PROGRESS_KEEP_S = 600
ENGINE_WORDS = {"kokoro": "the built-in voice", "piper": "the built-in voice", "voicebox": "Voicebox",
                "voicestudio": "VoiceStudio", "custom": "your voice app", "elevenlabs": "ElevenLabs"}


class MakeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    script: str = Field(min_length=1, max_length=60 * 5000 + 60)
    voice: str | None = Field(default=None, max_length=300)
    language: str = "en"
    start: float | None = Field(default=None, ge=0, le=24 * 3600)
    captions: bool = True
    speed: float = Field(default=1.0, ge=0.5, le=2.0)
    progress_id: str | None = Field(default=None, max_length=64)


class RedoIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=5000)
    voice: str | None = Field(default=None, max_length=300)
    language: str | None = None
    speed: float | None = Field(default=None, ge=0.5, le=2.0)
    progress_id: str | None = Field(default=None, max_length=64)


class ClipIn(BaseModel):
    """The MCP tool's ask: a make, or with `line` a redo of that line."""

    model_config = ConfigDict(extra="forbid")

    script: str = Field(min_length=1, max_length=60 * 5000 + 60)
    project_id: str | None = Field(default=None, max_length=80)
    voice: str | None = Field(default=None, max_length=300)
    language: str = "en"
    start: float | None = Field(default=None, ge=0, le=24 * 3600)
    captions: bool = True
    speed: float = Field(default=1.0, ge=0.5, le=2.0)
    line: str | None = Field(default=None, max_length=64)
    in_editor: bool | None = None


class Runs:
    """How far each make is, by the asker's id (the pane's or AI Chat's)."""

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.lock = threading.Lock()
        self.runs: dict[str, dict] = {}

    def set(self, run: str, text: str, fraction: float | None, finished: bool = False) -> None:
        if not run:
            return
        now = self.clock()
        with self.lock:
            for key in [k for k, r in self.runs.items() if now - r["updated"] > PROGRESS_KEEP_S]:
                del self.runs[key]
            self.runs[run] = {"run": run, "text": text, "fraction": fraction, "finished": finished, "updated": now}

    def get(self, run: str) -> dict:
        with self.lock:
            got = self.runs.get(run)
            return {k: v for k, v in got.items() if k != "updated"} if got else {"run": run, "text": None}


def install(app, *, config: dict, db, data_dir, broadcaster=None) -> None:
    from kitty_editor import registry

    data_dir = Path(data_dir)
    runs = Runs()
    app.state.voiceover_runs = runs

    def guard(request: Request) -> None:
        if not local_origin(request.headers.get("origin"), request.headers.get("host")):
            raise HTTPException(403, "A voice-over can only be made from the Clips Kitty app on this PC.")

    guarded = [Depends(guard)]

    def publish(event: dict) -> None:
        try:
            if broadcaster is not None:
                broadcaster.publish(event)
        except Exception:
            pass

    def refuse(status: int, message: str, code: str = "failed") -> HTTPException:
        return HTTPException(status, {"message": message, "code": code})

    def voice_refusal(e) -> HTTPException:
        from server.voice_api import _STATUS

        return refuse(_STATUS.get(e.code, 500), str(e), e.code)

    def project(project_id: str) -> dict:
        try:
            checked = registry.checked_id(data_dir, project_id)
            manifest = registry.load(data_dir, checked)
        except registry.NotFound:
            raise refuse(404, UNKNOWN_PROJECT, "unknown_project") from None
        if manifest.get("damaged") or not manifest.get("project_dir"):
            raise refuse(409, "That editor project can't be opened, so nothing was changed.", "damaged")
        return manifest

    def language_of(value) -> str:
        value = str(value or "en").strip().lower()
        if not _LANGUAGE.match(value):
            raise refuse(400, "language is a two-letter code like en or es.", "no_voice")
        return value

    def bridge():
        return getattr(app.state, "live_bridge", None)

    def editor_ready(project_id: str) -> None:
        """Before anything is spoken: the editor's plain sentence when it
        would refuse a change now (an export, an open window, a drag)."""
        from core.binaries import editor_exe
        from kitty_editor import live

        try:
            live.ready(bridge(), data_dir, project_id)
        except live.Refused as e:
            raise refuse(409, str(e) or live.MESSAGES.get(e.code, NOT_ADDED), f"editor_{e.code}") from e
        except Exception:
            traceback.print_exc()
        if not live.shown(bridge(), project_id) and editor_exe() is None:
            raise refuse(409, NO_EDITOR, "no_editor")

    def pick_voice(given: str | None, language: str) -> str | None:
        """A voice id as given, or the id of a voice named by its name (an
        AI model may say "Heart"): Problem-like 400 with the closest names
        when no voice is called that."""
        from voice import voices
        from voice.base import PREFIXES

        given = (given or "").strip()
        if not given:
            return None
        head, sep, _rest = given.partition(":")
        if (sep and head in PREFIXES) or _PIPER_ID.match(given):
            return given
        listed = voices(data_dir, language).get("voices") or []
        wanted = given.casefold()
        exact = [v for v in listed if str(v.get("name") or "").casefold() == wanted]
        if exact:
            return exact[0]["id"]
        names = list(dict.fromkeys(str(v.get("name") or "") for v in listed if v.get("name")))
        close = difflib.get_close_matches(given, names, n=3, cutoff=0.4) or names[:3]
        tail = f" Voices that come close: {', '.join(close)}." if close else ""
        raise refuse(400, f'There is no voice called "{given[:60]}".{tail}', "no_voice")

    def voice_name(voice_id: str, engine: str, language: str) -> str:
        from voice import voices

        choice = "builtin" if engine in ("kokoro", "piper") else engine
        try:
            for v in voices(data_dir, language, choice).get("voices") or ():
                if v.get("id") == voice_id:
                    return str(v.get("name") or "")
        except Exception:
            pass
        return ""

    def speak_lines(texts: list[str], *, voice_id, language: str, speed: float, folder: Path,
                    run: str, first: int = 0, total: int | None = None) -> tuple[list[dict], list[str]]:
        """Each text spoken into the project's voiceover folder, with its
        word times. VoiceError stops it (the files made so far are removed
        by the caller)."""
        from voice import align, speak

        total = total or len(texts)
        whisper = config.get("whisper") or {}
        made: list[dict] = []
        notes: list[str] = []
        folder.mkdir(parents=True, exist_ok=True)
        try:
            for n, text in enumerate(texts):
                runs.set(run, f"Speaking line {first + n + 1} of {total}", (first + n) / (total + 1))
                out = folder / f"{secrets.token_hex(16)}.wav"
                made.append({"path": out})
                spoken = speak(data_dir, text, language=language, voice=voice_id, speed=speed, out=out, strict=True,
                               previous_text=texts[n - 1] if n > 0 else None,
                               next_text=texts[n + 1] if n + 1 < len(texts) else None)
                words = spoken.words
                if words is None:
                    runs.set(run, "Timing the words", (first + n + 0.5) / (total + 1))
                    try:
                        heard = align.words(spoken.path, text, data_dir=data_dir, language=language,
                                            model_size=str(whisper.get("model") or "auto"),
                                            device=str(whisper.get("device") or "auto"), online=None)
                    except Exception:
                        traceback.print_exc()
                        heard = align.snap(text, [], spoken.duration)
                        if GUESSED not in notes:
                            notes.append(GUESSED)
                    # Whisper's edges onto the sound itself (C2: after a pause
                    # it starts a word in the silence before it).
                    words = align.offsets(text, align.tighten(heard, spoken.path))
                if spoken.note and spoken.note not in notes:
                    notes.append(spoken.note)
                made[-1] = {"text": text, "path": spoken.path, "duration": spoken.duration, "words": words,
                            "voice": spoken.voice, "language": language, "speed": speed, "engine": spoken.engine}
        except BaseException:
            for entry in made:
                Path(entry["path"]).unlink(missing_ok=True)
            raise
        return made, notes

    def put_in(project_id: str, transform, label: str) -> str:
        """The change into the editor's window ("live") or the saved project
        ("saved"); HTTPException with the editor's plain sentence when it
        refuses."""
        from core.binaries import editor_exe
        from kitty_editor import automation, live, saved, voiceover

        try:
            if live.shown(bridge(), project_id):
                try:
                    live.edit(bridge(), data_dir, project_id, transform, kind="voiceover", label=label)
                    return "live"
                except live.NotShown:
                    pass
            exe = editor_exe()
            if exe is None:
                raise refuse(409, NO_EDITOR, "no_editor")
            saved.change(data_dir, project_id, transform, exe=exe, kind="voiceover")
            return "saved"
        except voiceover.Problem as e:
            raise refuse(409, str(e), "problem") from e
        except live.Refused as e:
            raise refuse(409, live.window_sentence(e, data_dir, project_id) or str(e)
                         or live.MESSAGES.get(e.code, NOT_ADDED), f"editor_{e.code}") from e
        except saved.Held as e:
            raise refuse(409, HELD, "held") from e
        except automation.EditorError as e:
            raise refuse(409, NOT_ADDED, "editor_failed") from e

    def current_view(project_id: str, manifest: dict) -> dict | None:
        from kitty_editor import live, saved

        b = bridge()
        if live.shown(b, project_id):
            try:
                snap = b.read(project_id, str(manifest.get("project_dir") or ""))
                if snap.document is not None:
                    return snap.document
            except Exception:
                traceback.print_exc()
        return saved.read(Path(str(manifest.get("project_dir") or "")))

    def look_for(manifest: dict, language: str) -> dict | None:
        """The default caption look for a clip with no captions of its own."""
        try:
            from kitty_editor import build

            canvas = registry.canvas_of(manifest) or (1080, 1920)
            look, row, _notes = build.caption_look(None, canvas, language)
            return {"text": look, "offsetY": row, "offsetX": build.caption_column(None, canvas, language)}
        except Exception:
            traceback.print_exc()
            return None

    def playhead(project_id: str, manifest: dict) -> float:
        """Where a voice-over asked with no start begins: the editor's
        playhead while it shows the project (host.state's project.playhead,
        read through the live bridge), else the clip's start."""
        from kitty_editor import live

        b = bridge()
        if live.shown(b, project_id):
            try:
                snap = b.read(project_id, str(manifest.get("project_dir") or ""), document=False)
                if isinstance(snap.playhead, (int, float)) and snap.playhead >= 0:
                    return float(snap.playhead)
            except Exception:
                traceback.print_exc()
        return 0.0

    def clamp(engine: str, speed: float) -> tuple[float, str]:
        from voice.engines import elevenlabs

        if engine != "elevenlabs":
            return speed, ""
        used = elevenlabs.clamp_speed(speed)
        return used, (SPEED_NOTE.format(speed=f"{used:g}") if abs(used - speed) > 1e-6 else "")

    def make(project_id: str, *, script: str, voice: str | None, language: str, start: float | None,
             captions: bool, speed: float, run: str = "") -> dict:
        from kitty_editor import voiceover
        from voice import VoiceError, route

        manifest = project(project_id)
        project_id = str(manifest.get("id") or project_id)
        try:
            texts = voiceover.plan_lines(script)
        except voiceover.Problem as e:
            raise refuse(400, str(e), "problem") from e
        editor_ready(project_id)
        try:
            r = route(data_dir, language, pick_voice(voice, language), strict=True)
        except VoiceError as e:
            raise voice_refusal(e) from e
        speed, speed_note = clamp(r.engine, speed)
        if start is None:
            start = playhead(project_id, manifest)
        folder = registry.folder(data_dir, project_id) / "voiceover"
        runs.set(run, f"Speaking line 1 of {len(texts)}", 0.0)
        try:
            spoken, notes = speak_lines(texts, voice_id=r.voice_id or None, language=language, speed=speed,
                                        folder=folder, run=run)
        except VoiceError as e:
            runs.set(run, str(e), None, finished=True)
            raise voice_refusal(e) from e
        runs.set(run, "Putting it in the editor", len(texts) / (len(texts) + 1))
        result: dict = {}
        transform = voiceover.make_transform(
            spoken, start or 0.0, captions=captions, look=look_for(manifest, language),
            words_per_caption=int((config.get("captions") or {}).get("words_per_caption") or 3), result=result)
        try:
            applied = put_in(project_id, transform, "the voice-over")
        except HTTPException as e:
            for entry in spoken:
                Path(entry["path"]).unlink(missing_ok=True)
            runs.set(run, str((e.detail or {}).get("message") if isinstance(e.detail, dict) else e.detail), None,
                     finished=True)
            raise
        if speed_note:
            notes.insert(0, speed_note)
        if result.get("overlap"):
            notes.append(OVERLAP)
        engine = spoken[0]["engine"]
        voice_id = spoken[0]["voice"]
        lines = [{**line, "line": line["line"], "start": round(line["start"], 3), "duration": round(line["duration"], 3)}
                 for line in result.get("lines") or ()]
        runs.set(run, f"Added {len(lines)} lines at {round(start or 0.0, 2):g} s.", 1.0, finished=True)
        publish({"type": "editor_voiceover", "project_id": project_id, "state": "applied", "applied": applied})
        end = (lines[-1]["start"] + lines[-1]["duration"]) if lines else 0.0
        return {"project_id": project_id, "take": result.get("take"), "lines": lines, "voice": voice_id,
                "voice_name": voice_name(voice_id, engine, language), "engine": engine,
                "engine_name": ENGINE_WORDS.get(engine, engine), "language": language, "speed": speed,
                "start": round(start or 0.0, 3), "length": round(end - (start or 0.0), 3), "captions": captions,
                "applied": applied, "notes": notes, "clip_id": (manifest.get("clip") or {}).get("id")}

    def redo(project_id: str, line_id: str, *, text: str, voice: str | None, language: str | None,
             speed: float | None, run: str = "") -> dict:
        from kitty_editor import voiceover
        from voice import VoiceError, route

        manifest = project(project_id)
        project_id = str(manifest.get("id") or project_id)
        if not _LINE_ID.match(line_id or ""):
            raise refuse(400, "That is not a voice-over line's id.", "problem")
        text = " ".join(str(text or "").split())
        if not text:
            raise refuse(400, "Type the line's words first.", "problem")
        view = current_view(project_id, manifest)
        line = next((x for x in voiceover.lines_of(view) if x["line"] == line_id), None) if view else None
        if line is None:
            raise refuse(404, "That voice-over line is no longer in the project.", "no_line")
        language = language_of(language or line.get("language") or "en")
        editor_ready(project_id)
        try:
            r = route(data_dir, language, pick_voice(voice, language) or line.get("voice") or None, strict=True)
        except VoiceError as e:
            raise voice_refusal(e) from e
        speed, speed_note = clamp(r.engine, float(speed if speed is not None else line.get("speed") or 1.0))
        folder = registry.folder(data_dir, project_id) / "voiceover"
        try:
            spoken, notes = speak_lines([text], voice_id=r.voice_id or None, language=language, speed=speed,
                                        folder=folder, run=run)
        except VoiceError as e:
            runs.set(run, str(e), None, finished=True)
            raise voice_refusal(e) from e
        result: dict = {}
        transform = voiceover.redo_transform(
            line_id, spoken[0], words_per_caption=int((config.get("captions") or {}).get("words_per_caption") or 3),
            result=result)
        runs.set(run, "Putting it in the editor", 0.9)
        try:
            applied = put_in(project_id, transform, "the redone line")
        except HTTPException:
            Path(spoken[0]["path"]).unlink(missing_ok=True)
            runs.set(run, NOT_ADDED, None, finished=True)
            raise
        if speed_note:
            notes.insert(0, speed_note)
        if result.get("stopped"):
            notes.append(f"Line {result['stopped']} was not moved because it would cover another piece.")
        runs.set(run, "Line redone.", 1.0, finished=True)
        publish({"type": "editor_voiceover", "project_id": project_id, "state": "applied", "applied": applied})
        engine = spoken[0]["engine"]
        return {"project_id": project_id, "line": line_id, "item": result.get("item"), "text": text,
                "start": round(result.get("start") or 0.0, 3), "duration": round(result.get("duration") or 0.0, 3),
                "moved": result.get("moved", 0), "stopped": result.get("stopped"), "voice": spoken[0]["voice"],
                "voice_name": voice_name(spoken[0]["voice"], engine, language), "engine": engine,
                "engine_name": ENGINE_WORDS.get(engine, engine), "applied": applied, "notes": notes,
                "clip_id": (manifest.get("clip") or {}).get("id")}

    def run_of(value) -> str:
        value = str(value or "")
        return value if _RUN.match(value) else ""

    @app.get("/editor/voiceover/progress", dependencies=guarded)
    def voiceover_progress(run: str):
        return runs.get(run_of(run))

    @app.get("/editor/{project_id}/voiceover", dependencies=guarded)
    def voiceover_lines(project_id: str, item: str | None = None):
        """The voice-over lines on the shown tab; with `item`, the line that
        piece (its sound or one of its captions) belongs to, or null."""
        from kitty_editor import voiceover

        manifest = project(project_id)
        view = current_view(str(manifest.get("id") or project_id), manifest)
        if view is None:
            return {"lines": [], "line": None}
        try:
            lines = voiceover.lines_of(view)
            line = voiceover.line_by_item(view, item) if item else None
        except voiceover.Problem:
            lines, line = [], None
        return {"lines": lines, "line": line}

    @app.post("/editor/{project_id}/voiceover", dependencies=guarded)
    def voiceover_make(project_id: str, body: MakeIn):
        return make(project_id, script=body.script, voice=body.voice, language=language_of(body.language),
                    start=body.start, captions=body.captions, speed=body.speed, run=run_of(body.progress_id))

    @app.post("/editor/{project_id}/voiceover/{line}/redo", dependencies=guarded)
    def voiceover_redo(project_id: str, line: str, body: RedoIn):
        return redo(project_id, line, text=body.text, voice=body.voice, language=body.language, speed=body.speed,
                    run=run_of(body.progress_id))

    @app.post("/clips/{clip_id}/voiceover", dependencies=guarded)
    def clip_voiceover(clip_id: int, body: ClipIn):
        """The MCP tool's make_voiceover: the clip's editor project (the one
        named, when it is that clip's, else the clip's newest), never a new
        one: a clip with no project is refused in plain words."""
        from kitty_editor import animations

        d = db()
        try:
            row = d.get_clip(clip_id)
        finally:
            d.close()
        if row is None:
            raise refuse(404, f"There is no clip {clip_id}.", "no_clip")
        target = None
        if body.project_id and registry.is_id(body.project_id):
            target = animations.project_for(data_dir, row, body.project_id)
        if target is None:
            found = registry.find_for_clip(data_dir, clip_id)
            if found is not None and animations._usable(found, clip_id):
                target = found
        if target is None:
            raise refuse(409, NO_PROJECT, "no_project")
        title = " ".join(str(target.get("name") or "").split())[:80]
        if body.line:
            got = redo(str(target["id"]), body.line, text=body.script, voice=body.voice,
                       language=language_of(body.language) if body.language else None,
                       speed=body.speed if body.speed != 1.0 else None)
        else:
            got = make(str(target["id"]), script=body.script, voice=body.voice, language=language_of(body.language),
                       start=body.start, captions=body.captions, speed=body.speed)
        return {**got, "clip_id": clip_id, "clip_title": title}
