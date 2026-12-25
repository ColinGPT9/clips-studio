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
(or another voice app on this PC), or ElevenLabs or OpenRouter on their own
key. Routing is strict: a closed voice app or a key problem is said in plain
words and nothing is added; the built-in voice never stands in.

Where it goes: the editor's window when it shows the project (ONE kittyPatch
through the live-edit bridge, one undo step: kitty_editor/live.py), else the
saved project through a headless editor (kitty_editor/saved.py). The WAVs are
kept in the project's own folder (voiceover/), never in data/voice/spoken,
which is emptied after a day.

The routes refuse a request from a web page (an Origin that is not the app's
own, server/projects_api.local_origin), as the voice routes do. AI Chat and
the MCP server call them without the session header, as they call the
animation routes; only the editor's own Text to speech pane sends it (fix
round 2). Every ask without it (and `agent`, and every ask by clip) is an
app's: it may use ElevenLabs or OpenRouter only when it is the voice chosen in
Settings > Voice (of OpenRouter, only the chosen voice maker), at most
AGENT_PAID_CHARS characters a call and AGENT_PAID_HOUR in any hour across all
apps' calls, counted for each service; every answer that used one says how
many characters it sent.

A line that was spoken but could not be put in (a later line failed, the
editor refused) is kept for an hour in the project's voiceover folder
(takes.json): asking again with the same words, voice, language and speed
uses it instead of speaking (and, with a paid voice, paying for) it again.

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

from server import unfinished
from server.projects_api import local_origin

NO_PROJECT = ("This clip has no editor project yet. Open it on the Editor page once, then ask for the "
              "voice-over again.")
UNKNOWN_PROJECT = "No editor project has that id, so nothing was changed."
NO_EDITOR = "Clips Kitty Editor is not installed here, so a voice-over can't be added."
DAMAGED = "That editor project can't be opened, so nothing was changed."
HELD = "Clips Kitty Editor has this project open in another window. Close it there, then ask again."
NOT_ADDED = "The voice-over could not be added to the editor, so nothing was changed."
SPEED_NOTE = "ElevenLabs speaks between 0.7x and 1.2x, so {speed}x was used."
VOICEBOX_SPEED = "Voicebox has no speed setting, so it spoke at its usual speed (1x)."
OVERLAP = ("Your clip's own captions show at the same time. Turn one caption lane off on the timeline if "
           "both show.")
GUESSED = "This PC could not time the words, so the captions are spread over each line."
REUSED = "{n} of the lines were already spoken in your last try, so they were used again."
PAID_CHARS = "This sent {n} characters to ElevenLabs, on your own account."
AGENT_NOT_CHOSEN = ("ElevenLabs is a paid service on your own account, so AI Chat and other apps can use it only "
                    "when it is your voice in Settings > Voice. Nothing was spoken.")
AGENT_TOO_LONG = ("That script is {n} characters. ElevenLabs is paid, so AI Chat and other apps can send at most "
                  "{cap} characters at a time. Make it shorter, or make it in the editor's Voice-over from text pane. "
                  "Nothing was spoken.")
AGENT_HOUR_FULL = ("ElevenLabs is paid, so AI Chat and other apps can send at most {cap} characters to it in an "
                   "hour. They have sent {spent} in the last hour, and this needs {n}. Make it in the editor's "
                   "Voice-over from text pane, or ask again later. Nothing was spoken.")
# The same for OpenRouter. A free voice has a daily allowance instead of a price.
OR_SPEED_NOTE = "{name} speaks between {low}x and {high}x, so {speed}x was used."
OR_NO_SPEED = "{name} has no speed setting, so it spoke at its usual speed (1x)."
# What a voice-over used: in cents, as Settings > Voice names its price, or in
# characters when the price is not known.
OR_PAID_CHARS = "This sent {n} characters to OpenRouter, on your own account."
OR_PAID = "This used about {price} of your OpenRouter credit."
OR_PAID_LITTLE = "This used less than 1 cent of your OpenRouter credit."
OR_FREE = "Free. It used {n} of your free requests for today."
OR_NOT_FOR_MONEY = "This voice is not for videos that earn money."
OR_NOT_CHOSEN = ("OpenRouter uses your own account, so AI Chat and other apps can use it only when it is your voice in "
                 "Settings > Voice. Nothing was spoken.")
OR_OTHER_MAKER = ("That voice is from {name}, which is not your chosen voice maker in Settings > Voice. Nothing was "
                  "spoken.")
OR_OTHER_LINE = ("That line uses {name}, which is not your chosen voice maker in Settings > Voice. Nothing was "
                 "spoken.")
OR_TOO_LONG = ("That script is {n} characters. {why}, so AI Chat and other apps can send at most {cap} characters at a "
               "time. Make it shorter, or make it in the editor's Voice-over from text pane. Nothing was spoken.")
OR_HOUR_FULL = ("{why}, so AI Chat and other apps can send at most {cap} characters to it in an hour. They have sent "
                "{spent} in the last hour, and this needs {n}. Make it in the editor's Voice-over from text pane, or "
                "ask again later. Nothing was spoken.")
OR_WHY = {False: "OpenRouter is paid", True: "This free voice has a daily limit"}
LINE_TOO_LONG = "That line is {n} characters. Keep each line under {cap}. Nothing was changed."
WRONG_ENGINE = "That voice is not one of {name}'s voices, so nothing was spoken. Pick one of its voices."
AGENT_PAID_CHARS = 5000
AGENT_PAID_HOUR = 20000
TAKES_FILE = "takes.json"
TAKE_KEEP_S = 3600
_takes_lock = threading.Lock()
_LINE_ID = re.compile(r"^[0-9a-f]{32}$")
_LANGUAGE = re.compile(r"^[a-z]{2,3}$")
_RUN = re.compile(r"^[A-Za-z0-9-]{1,64}$")
_PIPER_ID = re.compile(r"^[a-z]{2,3}_[A-Z]{2}-[A-Za-z0-9_]+-[a-z_]+(#\d+)?$")
PROGRESS_KEEP_S = 600
ENGINE_WORDS = {"kokoro": "the built-in voice", "piper": "the built-in voice", "voicebox": "Voicebox",
                "voicestudio": "VoiceStudio", "custom": "your voice app", "elevenlabs": "ElevenLabs",
                "openrouter": "OpenRouter"}
ENGINES = ("builtin", "voicebox", "voicestudio", "custom", "elevenlabs", "openrouter")


def engine_group(engine: str) -> str:
    """A route's engine as Settings names it (Kokoro and Piper are the
    built-in voice)."""
    return "builtin" if engine in ("kokoro", "piper") else engine


class MakeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    script: str = Field(min_length=1, max_length=60 * 5000 + 60)
    voice: str | None = Field(default=None, max_length=300)
    language: str = "en"
    start: float | None = Field(default=None, ge=0, le=24 * 3600)
    captions: bool = True
    speed: float = Field(default=1.0, ge=0.5, le=2.0)
    progress_id: str | None = Field(default=None, max_length=64)
    # The engine picked in the editor's pane: a voice of another is refused.
    engine: str | None = Field(default=None, max_length=40)
    # Set by AI Chat and the MCP server: the paid voices' limits for apps apply.
    agent: bool = False


class RedoIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=5000)
    voice: str | None = Field(default=None, max_length=300)
    language: str | None = None
    speed: float | None = Field(default=None, ge=0.5, le=2.0)
    progress_id: str | None = Field(default=None, max_length=64)
    engine: str | None = Field(default=None, max_length=40)
    agent: bool = False


class ClipIn(BaseModel):
    """The MCP tool's ask: a make, or with `line` a redo of that line."""

    model_config = ConfigDict(extra="forbid")

    script: str = Field(min_length=1, max_length=60 * 5000 + 60)
    project_id: str | None = Field(default=None, max_length=80)
    voice: str | None = Field(default=None, max_length=300)
    # None: English for a make, the line's own language for a redo.
    language: str | None = None
    start: float | None = Field(default=None, ge=0, le=24 * 3600)
    captions: bool = True
    # None: 1.0 for a make, the line's own speed for a redo.
    speed: float | None = Field(default=None, ge=0.5, le=2.0)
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


def install(app, *, config: dict, db, data_dir, broadcaster=None, session_secret: str | None = None) -> None:
    from kitty_editor import registry

    data_dir = Path(data_dir)
    runs = Runs()
    app.state.voiceover_runs = runs

    # [when, characters, service] apps sent (or hold, while speaking) to
    # ElevenLabs or OpenRouter.
    paid: list[list] = []
    paid_lock = threading.Lock()

    def from_pane(request: Request) -> bool:
        """Whether the ask carries the desktop app's session secret (the
        editor's own Text to speech pane): every other ask is an app's."""
        from plugins import session

        return bool(session_secret) and session.matches(session_secret, request.headers.get(session.HEADER))

    def reserve(characters: int, service: str = "elevenlabs", free: bool = False) -> list:
        """Hold `characters` of the apps' hourly budget for `service` before
        anything is spoken, under the lock, so asks made at the same time
        can't all pass the check (review round 3). HTTPException when the
        hour's budget can't take them. settle() puts back what was not sent."""
        now = time.monotonic()
        with paid_lock:
            paid[:] = [e for e in paid if now - e[0] < 3600]
            spent = sum(e[1] for e in paid if e[2] == service)
            if spent + characters > AGENT_PAID_HOUR:
                said = AGENT_HOUR_FULL if service == "elevenlabs" else OR_HOUR_FULL
                raise refuse(429, said.format(cap=f"{AGENT_PAID_HOUR:,}", spent=f"{spent:,}", n=f"{characters:,}",
                                              why=OR_WHY[free]), "hour_full")
            entry = [now, int(characters), service]
            paid.append(entry)
            return entry

    def settle(entry: list | None, sent: int) -> None:
        """A held budget down to what was really sent."""
        if entry is not None:
            with paid_lock:
                entry[1] = max(0, int(sent))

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
            raise refuse(409, DAMAGED, "damaged")
        return manifest

    def language_of(value) -> str:
        value = str(value or "en").strip().lower()
        if not _LANGUAGE.match(value):
            raise refuse(400, "language is a two-letter code like en or es.", "no_voice")
        return value

    def bridge():
        return getattr(app.state, "live_bridge", None)

    def editor_ready(project_id: str, manifest: dict) -> None:
        """Before anything is spoken: the editor's plain sentence when it
        would refuse a change now (an export, an open window, a drag), or
        when the saved project could not be opened at all (no project file
        and nothing to convert), so no paid line is spoken for nothing."""
        from core.binaries import editor_exe
        from kitty_editor import doc, live, saved

        try:
            live.ready(bridge(), data_dir, project_id)
        except live.Refused as e:
            raise refuse(409, str(e) or live.MESSAGES.get(e.code, NOT_ADDED), f"editor_{e.code}") from e
        except Exception:
            traceback.print_exc()
        if live.shown(bridge(), project_id):
            return
        if editor_exe() is None:
            raise refuse(409, NO_EDITOR, "no_editor")
        project_dir = Path(str(manifest.get("project_dir") or ""))
        try:
            openable = saved.read(project_dir) is not None or doc.needs_conversion(project_dir)
        except Exception:
            traceback.print_exc()
            openable = True
        if not openable:
            raise refuse(409, DAMAGED, "damaged")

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
        got = voices(data_dir, language, strict=True)
        listed = got.get("voices") or []
        if not listed and got.get("message"):
            # The chosen voice app is closed (or a paid voice has a problem):
            # that, not "no voice called that".
            raise refuse(409, str(got["message"]), str(got.get("code") or "not_running"))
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

        if engine == "openrouter":
            # From our own table: the line may be of another maker than the
            # one chosen now.
            from voice.base import split
            from voice.engines import openrouter

            return openrouter.voice_name(split(voice_id)[1])
        choice = "builtin" if engine in ("kokoro", "piper") else engine
        try:
            for v in voices(data_dir, language, choice).get("voices") or ():
                if v.get("id") == voice_id:
                    return str(v.get("name") or "")
        except Exception:
            pass
        return ""

    def engine_words(voice_id: str, engine: str) -> str:
        """Who spoke, as the answer names it."""
        if engine == "openrouter":
            from voice.base import split
            from voice.engines import openrouter

            return f"{openrouter.short_name(openrouter.parts(split(voice_id)[1])[0])} on OpenRouter"
        return ENGINE_WORDS.get(engine, engine)

    def take_key(text: str, voice_id, language: str, speed: float) -> str:
        import hashlib
        import json

        raw = json.dumps([text, str(voice_id or ""), language, round(float(speed), 3)], ensure_ascii=False)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def takes_of(folder: Path) -> dict:
        """The kept takes of a project (TAKES_FILE), those older than
        TAKE_KEEP_S removed with their files. Called under _takes_lock."""
        import json

        try:
            kept = json.loads((folder / TAKES_FILE).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(kept, dict):
            return {}
        now = time.time()
        out = {}
        for key, entry in kept.items():
            path = folder / str((entry or {}).get("file") or "")
            fresh = isinstance(entry, dict) and now - float(entry.get("at") or 0) < TAKE_KEEP_S
            if fresh and path.parent == folder and path.is_file():
                out[key] = entry
            elif isinstance(entry, dict) and path.parent == folder:
                path.unlink(missing_ok=True)
        return out

    def write_takes(folder: Path, kept: dict) -> None:
        import json

        try:
            if kept:
                (folder / TAKES_FILE).write_text(json.dumps(kept), encoding="utf-8")
            else:
                (folder / TAKES_FILE).unlink(missing_ok=True)
        except OSError:
            traceback.print_exc()

    def keep_takes(folder: Path, made: list[dict]) -> None:
        """Spoken lines that were not put in, kept for the next try."""
        done = [m for m in made if m.get("key")]
        if not done:
            return
        with _takes_lock:
            kept = takes_of(folder)
            for m in done:
                kept[m["key"]] = {"file": Path(m["path"]).name, "at": time.time(),
                                  **{k: m[k] for k in ("text", "duration", "words", "voice", "language", "speed",
                                                       "engine")}, "volume": m.get("volume", 1.0)}
            write_takes(folder, kept)

    def used_takes(folder: Path, made: list[dict]) -> None:
        """Takes now in the project: no longer kept for a retry (their
        files stay, the project uses them)."""
        keys = {m.get("key") for m in made if m.get("key")}
        if not keys:
            return
        with _takes_lock:
            kept = takes_of(folder)
            if keys & kept.keys():
                write_takes(folder, {k: v for k, v in kept.items() if k not in keys})

    def loudness(path, duration) -> float:
        """A take brought to the renders' loudness (-14 LUFS, as the clip's
        own sound is), whichever engine spoke it: levelled in its own file
        with a limiter on its peaks (sections.level_speech), so its piece
        plays at volume 1. A plain volume stopped at the peaks, about 6 LU
        under the clip's speech (ux:voice-2). When the file can't be
        levelled, the volume that brings it nearest (or 1 when it can't be
        measured)."""
        from kitty_editor import sections

        try:
            if sections.level_speech(path):
                return 1.0
            return sections.loudness_gain(path, 0.0, float(duration or 0.0))
        except Exception:
            return 1.0

    def speak_lines(texts: list[str], *, voice_id, language: str, speed: float, folder: Path,
                    run: str, first: int = 0, total: int | None = None,
                    on_paid=None) -> tuple[list[dict], list[str]]:
        """Each text spoken into the project's voiceover folder, with its
        word times; a take kept from a failed try with the same words,
        voice, language and speed is used instead. VoiceError stops it: the
        lines already spoken are kept for the next try (keep_takes), so a
        paid voice is not paid twice. Each entry's `fresh` is whether it was
        spoken now. `on_paid(characters)` is told each line a paid voice
        spoke now (an app's ask: the hourly limit counts it)."""
        from voice import CLOUD, align, speak

        total = total or len(texts)
        whisper = config.get("whisper") or {}
        made: list[dict] = []
        notes: list[str] = []
        folder.mkdir(parents=True, exist_ok=True)
        with _takes_lock:
            kept = takes_of(folder)
        reused = 0
        out = None
        try:
            for n, text in enumerate(texts):
                key = take_key(text, voice_id, language, speed)
                entry = kept.get(key)
                if entry:
                    reused += 1
                    made.append({**{k: entry[k] for k in ("text", "duration", "words", "voice", "language",
                                                          "speed", "engine")},
                                 "volume": entry.get("volume", 1.0),
                                 "path": folder / entry["file"], "key": key, "fresh": False})
                    continue
                runs.set(run, f"Speaking line {first + n + 1} of {total}", (first + n) / (total + 1))
                out = folder / f"{secrets.token_hex(16)}.wav"
                spoken = speak(data_dir, text, language=language, voice=voice_id, speed=speed, out=out, strict=True, timed=True,
                               previous_text=texts[n - 1] if n > 0 else None,
                               next_text=texts[n + 1] if n + 1 < len(texts) else None)
                if on_paid is not None and spoken.engine in CLOUD:
                    on_paid(len(text) if spoken.sent is None else spoken.sent)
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
                    # it starts a word in the silence before it; inside
                    # connected speech about a tenth of a second early).
                    words = align.offsets(text, align.tighten(heard, spoken.path))
                if spoken.note and spoken.note not in notes:
                    notes.append(spoken.note)
                made.append({"text": text, "path": spoken.path, "duration": spoken.duration, "words": words,
                             "voice": spoken.voice, "language": language, "speed": speed, "engine": spoken.engine,
                             "volume": loudness(spoken.path, spoken.duration), "key": key, "fresh": True,
                             "sent": len(text) if spoken.sent is None else spoken.sent,
                             "requests": spoken.requests or 0})
                out = None
        except BaseException:
            if out is not None:
                Path(out).unlink(missing_ok=True)
            keep_takes(folder, made)
            raise
        if reused:
            notes.append(REUSED.format(n=reused))
        return made, notes

    def paid_note(spoken: list[dict]) -> tuple[int, str]:
        """(characters sent to a paid voice now, the line that says what
        that used and, for a voice known not to be allowed there, that it is
        not for videos that earn money)."""
        from voice import CLOUD

        fresh = [m for m in spoken if m.get("fresh") and m.get("engine") in CLOUD]
        sent = sum(m["sent"] for m in fresh)
        if spoken and spoken[0].get("engine") == "openrouter":
            return sent, openrouter_note(spoken[0]["voice"], fresh, sent)
        return sent, (PAID_CHARS.format(n=f"{sent:,}") if sent else "")

    def openrouter_note(voice_id: str, fresh: list[dict], sent: int) -> str:
        from voice.base import split
        from voice.engines import openrouter

        model_id = openrouter.parts(split(voice_id)[1])[0]
        model = openrouter.BY_ID.get(model_id)
        said = []
        if sent and model and model.free:
            said.append(OR_FREE.format(n=sum(m["requests"] for m in fresh)))
        elif sent:
            # A line made partly of a failed try's parts: only its new part.
            seconds = sum(m["duration"] * m["sent"] / max(1, len(m["text"])) for m in fresh)
            cost = openrouter.spent(model_id, sent, seconds)
            cents = cost["cents"]
            if cost["kind"] == "under_cent":
                said.append(OR_PAID_LITTLE)
            elif cost["kind"] == "cents" and cents:
                said.append(OR_PAID.format(price="1 cent" if cents == 1 else f"{cents} cents" if cents < 100
                                           else f"${cents / 100:.2f}"))
            else:
                said.append(OR_PAID_CHARS.format(n=f"{sent:,}"))
        if model and model.commercial_ok is False:
            said.append(OR_NOT_FOR_MONEY)
        return " ".join(said)

    def agent_limits(r, characters: int, line: bool = False) -> list | None:
        """What AI Chat and the MCP server may spend: ElevenLabs or
        OpenRouter only when it is the chosen engine (and of OpenRouter only
        the chosen maker: another can cost many times more), AGENT_PAID_CHARS
        a call and AGENT_PAID_HOUR an hour. The characters are held (reserve)
        before speaking; the caller settles the hold with what was really
        sent."""
        from voice import settings as voice_settings

        if r.engine == "openrouter":
            from voice.engines import openrouter

            s = voice_settings.load(data_dir)
            if s["engine"] != "openrouter":
                raise refuse(409, OR_NOT_CHOSEN, "not_chosen")
            model_id = openrouter.parts(r.native)[0]
            if model_id != openrouter.chosen_id(s):
                said = OR_OTHER_LINE if line else OR_OTHER_MAKER
                raise refuse(409, said.format(name=openrouter.short_name(model_id)), "not_chosen")
            free = openrouter.BY_ID[model_id].free
            if characters > AGENT_PAID_CHARS:
                raise refuse(400, OR_TOO_LONG.format(n=f"{characters:,}", cap=f"{AGENT_PAID_CHARS:,}",
                                                     why=OR_WHY[free]), "too_long")
            return reserve(characters, "openrouter", free)
        if r.engine != "elevenlabs":
            return None
        if voice_settings.load(data_dir).get("engine") != "elevenlabs":
            raise refuse(409, AGENT_NOT_CHOSEN, "not_chosen")
        if characters > AGENT_PAID_CHARS:
            raise refuse(400, AGENT_TOO_LONG.format(n=f"{characters:,}", cap=f"{AGENT_PAID_CHARS:,}"), "too_long")
        return reserve(characters)

    def same_engine(picked: str | None, engine: str) -> None:
        """The pane's picked engine against the voice's own: a voice of
        another engine is refused, never spoken."""
        from voice import ENGINE_NAMES

        if picked in ENGINES and engine_group(engine) != picked:
            name = "your voice app" if picked == "custom" else ENGINE_NAMES.get(picked, picked)
            raise refuse(409, WRONG_ENGINE.format(name=name), "wrong_engine")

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

    def clamp(r, speed: float) -> tuple[float, str]:
        from voice.engines import elevenlabs, openrouter

        engine = r.engine
        if engine == "openrouter":
            model = openrouter.BY_ID[openrouter.parts(r.native)[0]]
            used = openrouter.clamp_speed(model, speed)
            if abs(used - speed) <= 1e-6:
                return used, ""
            if not model.speed:
                return used, OR_NO_SPEED.format(name=model.name)
            return used, OR_SPEED_NOTE.format(name=model.name, low=f"{model.speed[0]:g}", high=f"{model.speed[1]:g}",
                                              speed=f"{used:g}")
        if engine == "voicebox":
            # Voicebox has no speed setting: the answer says 1x, never a
            # speed that was not used (review round 3).
            return 1.0, (VOICEBOX_SPEED if abs(speed - 1.0) > 1e-6 else "")
        if engine != "elevenlabs":
            return speed, ""
        used = elevenlabs.clamp_speed(speed)
        return used, (SPEED_NOTE.format(speed=f"{used:g}") if abs(used - speed) > 1e-6 else "")

    @unfinished.during("voiceover")
    def make(project_id: str, *, script: str, voice: str | None, language: str, start: float | None,
             captions: bool, speed: float, run: str = "", engine: str | None = None, agent: bool = False) -> dict:
        from kitty_editor import voiceover
        from voice import VoiceError, route

        manifest = project(project_id)
        project_id = str(manifest.get("id") or project_id)
        try:
            texts = voiceover.plan_lines(script)
        except voiceover.Problem as e:
            raise refuse(400, str(e), "problem") from e
        editor_ready(project_id, manifest)
        try:
            r = route(data_dir, language, pick_voice(voice, language), strict=True)
        except VoiceError as e:
            raise voice_refusal(e) from e
        same_engine(engine, r.engine)
        speed, speed_note = clamp(r, speed)
        if start is None:
            start = playhead(project_id, manifest)
        folder = registry.folder(data_dir, project_id) / "voiceover"
        hold = agent_limits(r, sum(len(t) for t in texts)) if agent else None
        sent = [0]
        runs.set(run, f"Speaking line 1 of {len(texts)}", 0.0)
        try:
            spoken, notes = speak_lines(texts, voice_id=r.voice_id or None, language=language, speed=speed,
                                        folder=folder, run=run, on_paid=lambda n: sent.__setitem__(0, sent[0] + n))
        except VoiceError as e:
            sent[0] += e.sent        # may have been billed although it failed
            runs.set(run, str(e), None, finished=True)
            raise voice_refusal(e) from e
        finally:
            settle(hold, sent[0])
        runs.set(run, "Putting it in the editor", len(texts) / (len(texts) + 1))
        result: dict = {}
        transform = voiceover.make_transform(
            spoken, start or 0.0, captions=captions, look=look_for(manifest, language),
            words_per_caption=int((config.get("captions") or {}).get("words_per_caption") or 3), result=result,
            manifest=manifest, on_own_tab=agent)
        try:
            applied = put_in(project_id, transform, "the voice-over")
        except HTTPException as e:
            keep_takes(folder, spoken)
            runs.set(run, str((e.detail or {}).get("message") if isinstance(e.detail, dict) else e.detail), None,
                     finished=True)
            raise
        used_takes(folder, spoken)
        if speed_note:
            notes.insert(0, speed_note)
        if result.get("overlap"):
            notes.append(OVERLAP)
        characters, paid = paid_note(spoken)
        if paid:
            notes.append(paid)
        engine = spoken[0]["engine"]
        voice_id = spoken[0]["voice"]
        lines = [{**line, "line": line["line"], "start": round(line["start"], 3), "duration": round(line["duration"], 3)}
                 for line in result.get("lines") or ()]
        runs.set(run, f"Added {len(lines)} lines at {round(start or 0.0, 2):g} s.", 1.0, finished=True)
        publish({"type": "editor_voiceover", "project_id": project_id, "state": "applied", "applied": applied})
        end = (lines[-1]["start"] + lines[-1]["duration"]) if lines else 0.0
        return {"project_id": project_id, "take": result.get("take"), "lines": lines, "voice": voice_id,
                "voice_name": voice_name(voice_id, engine, language), "engine": engine,
                "engine_name": engine_words(voice_id, engine), "language": language, "speed": speed,
                "start": round(start or 0.0, 3), "length": round(end - (start or 0.0), 3), "captions": captions,
                "applied": applied, "notes": notes, "characters": characters,
                "own_tab": bool(agent), "switched": bool(result.get("switched")),
                "clip_id": (manifest.get("clip") or {}).get("id")}

    @unfinished.during("voiceover")
    def redo(project_id: str, line_id: str, *, text: str, voice: str | None, language: str | None,
             speed: float | None, run: str = "", engine: str | None = None, agent: bool = False) -> dict:
        from kitty_editor import voiceover
        from voice import VoiceError, route

        manifest = project(project_id)
        project_id = str(manifest.get("id") or project_id)
        if not _LINE_ID.match(line_id or ""):
            raise refuse(400, "That is not a voice-over line's id.", "problem")
        text = " ".join(str(text or "").split())
        if not text:
            raise refuse(400, "Type the line's words first.", "problem")
        if len(text) > voiceover.LINE_MAX:
            raise refuse(400, LINE_TOO_LONG.format(n=f"{len(text):,}", cap=f"{voiceover.LINE_MAX:,}"), "too_long")
        view = current_view(project_id, manifest)
        line = next((x for x in voiceover.lines_of(view) if x["line"] == line_id), None) if view else None
        if line is None and view and agent:
            # AI Chat or another app: its voice-overs are on the clip's own
            # tab, whichever tab shows.
            try:
                own = voiceover.own_tab(view, manifest).get("id")
                line = next((x for x in voiceover.lines_of(view, own) if x["line"] == line_id), None)
            except voiceover.Problem:
                line = None
        if line is None:
            raise refuse(404, "That voice-over line is no longer in the project.", "no_line")
        language = language_of(language or line.get("language") or "en")
        editor_ready(project_id, manifest)
        try:
            r = route(data_dir, language, pick_voice(voice, language) or line.get("voice") or None, strict=True)
        except VoiceError as e:
            raise voice_refusal(e) from e
        same_engine(engine, r.engine)
        speed, speed_note = clamp(r, float(speed if speed is not None else line.get("speed") or 1.0))
        folder = registry.folder(data_dir, project_id) / "voiceover"
        hold = agent_limits(r, len(text), line=not voice) if agent else None
        sent = [0]
        try:
            spoken, notes = speak_lines([text], voice_id=r.voice_id or None, language=language, speed=speed,
                                        folder=folder, run=run, on_paid=lambda n: sent.__setitem__(0, sent[0] + n))
        except VoiceError as e:
            sent[0] += e.sent
            runs.set(run, str(e), None, finished=True)
            raise voice_refusal(e) from e
        finally:
            settle(hold, sent[0])
        result: dict = {}
        transform = voiceover.redo_transform(
            line_id, spoken[0], words_per_caption=int((config.get("captions") or {}).get("words_per_caption") or 3),
            result=result)
        runs.set(run, "Putting it in the editor", 0.9)
        try:
            applied = put_in(project_id, transform, "the redone line")
        except HTTPException:
            keep_takes(folder, spoken)
            runs.set(run, NOT_ADDED, None, finished=True)
            raise
        used_takes(folder, spoken)
        if speed_note:
            notes.insert(0, speed_note)
        characters, paid = paid_note(spoken)
        if paid:
            notes.append(paid)
        if result.get("stopped"):
            notes.append(f"Line {result['stopped']} was not moved because it would cover another piece.")
        runs.set(run, "Line redone.", 1.0, finished=True)
        publish({"type": "editor_voiceover", "project_id": project_id, "state": "applied", "applied": applied})
        engine = spoken[0]["engine"]
        return {"project_id": project_id, "line": line_id, "item": result.get("item"), "text": text,
                "start": round(result.get("start") or 0.0, 3), "duration": round(result.get("duration") or 0.0, 3),
                "moved": result.get("moved", 0), "stopped": result.get("stopped"), "voice": spoken[0]["voice"],
                "voice_name": voice_name(spoken[0]["voice"], engine, language), "engine": engine,
                "engine_name": engine_words(spoken[0]["voice"], engine), "applied": applied, "notes": notes,
                "characters": characters, "clip_id": (manifest.get("clip") or {}).get("id")}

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
        for each in [*lines, *([line] if line else [])]:
            if each.get("engine") == "openrouter":
                # What the pane needs to list a voice of another maker than
                # the chosen one, so a redo keeps the line's own voice.
                from voice.base import split
                from voice.engines import openrouter

                model_id = openrouter.parts(split(each["voice"])[1])[0]
                model = openrouter.BY_ID.get(model_id)
                each.update(voice_name=voice_name(each["voice"], "openrouter", str(each.get("language") or "en")),
                            maker=openrouter.short_name(model_id), free=bool(model and model.free))
        return {"lines": lines, "line": line}

    @app.post("/editor/{project_id}/voiceover", dependencies=guarded)
    def voiceover_make(project_id: str, body: MakeIn, request: Request):
        return make(project_id, script=body.script, voice=body.voice, language=language_of(body.language),
                    start=body.start, captions=body.captions, speed=body.speed, run=run_of(body.progress_id),
                    engine=body.engine, agent=body.agent or not from_pane(request))

    @app.post("/editor/{project_id}/voiceover/{line}/redo", dependencies=guarded)
    def voiceover_redo(project_id: str, line: str, body: RedoIn, request: Request):
        return redo(project_id, line, text=body.text, voice=body.voice, language=body.language, speed=body.speed,
                    run=run_of(body.progress_id), engine=body.engine, agent=body.agent or not from_pane(request))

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
        # Asked by clip = asked by AI Chat or an app on the MCP server: the
        # paid-voice limits apply. A redo with no language keeps the line's.
        if body.line:
            got = redo(str(target["id"]), body.line, text=body.script, voice=body.voice,
                       language=language_of(body.language) if body.language else None,
                       speed=body.speed, agent=True)
        else:
            got = make(str(target["id"]), script=body.script, voice=body.voice, language=language_of(body.language),
                       start=body.start, captions=body.captions,
                       speed=body.speed if body.speed is not None else 1.0, agent=True)
        return {**got, "clip_id": clip_id, "clip_title": title}
