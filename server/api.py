"""Local HTTP API for the desktop app.

Bound to 127.0.0.1 only — this is a local service, not a web server.
Start with:  python main.py serve   (default port 8765)

The Electron renderer talks exclusively to this API; it never touches
Python or the filesystem directly.
"""

import asyncio
import json
import os
import re
import shutil
import threading
import time
import traceback
import urllib.error
from pathlib import Path

import requests as _requests
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel

from core import cancel, in_use, own_files, queue
from core.binaries import ffmpeg, ffprobe
from core.paths import discard, picked_file, safe_name
from core.paths import local_video_id as _local_video_id
from core.state import StateDB
from server.attachments import VIDEO_SUFFIXES as _ATTACH_VIDEO_SUFFIXES
from server.events import broadcaster
from server.jobs import Worker

# Version of the supported API described in docs/API.md. Bumped only when a
# supported endpoint changes shape, never for additions.
API_VERSION = 1

# The app_state key the default export preset (Settings → Export) is kept under.
EXPORT_SETTING = "export_settings"
# The most clips one video can be asked for (Max clips, #258). 10 was too few
# for a 2-3 hour stream, where Auto often keeps dozens; past 50 a cap stops
# saving any waiting and Auto is the better choice. Clips over the cap are
# never rendered: the highest-scoring ones are kept (analysis/fusion.py).
MAX_CLIPS_LIMIT = 50

# ---- request bodies ----------------------------------------------------------


class JobIn(BaseModel):
    whole: bool | None = None  # one candidate spanning the measured source
    url: str
    force: bool = False
    max_clips: int | None = None  # per-job override of clips.max_clips_per_video
    caption_style: dict | None = None  # style applied to every clip of this job
    captions: bool | None = None  # burn captions into this job's clips (default true)
    long_clips: bool | None = None  # 61-180s clips (TikTok monetization needs >60s)
    filter: str | None = None  # color preset name (video/filters.py) for the whole job
    min_score: int | None = None  # per-job quality bar override (0-100)
    focus: str | None = None  # the person's clip direction, in their words (analysis/intent.py)
    sport: dict | str | None = None  # the Sports toggle: {name, highlights, period, teams} (sports/)
    longform: dict | None = None  # {"mode": short_clips|clips_140|highlights|edited_stream}
    watermark_profile_id: int | None = None  # branding profile applied to all clips
    podcast: bool | None = None   # multi-cam podcast: letterbox, no subject tracking
    two_people: bool | None = None  # both people on screen, one above the other (wins over podcast)
    vertical_live: bool | None = None  # an already-composed 9:16 live: keep its layout, no face tracking
    gaming: bool | None = None  # Gaming / Split-Screen: webcam over the game, or the game alone
    gaming_scoring: bool | None = None  # score as a gaming stream (with Vertical Live etc.)
    gaming_layout: dict | None = None  # the split set up before processing (gaming/run.py keys)
    gaming_remember: bool | None = None  # ...also kept for this creator's next videos
    webhook_url: str | None = None  # POST once when this job reaches a terminal state
    webhook_secret: str | None = None  # signs that POST (X-Clips-Kitty-Signature)
    hashtags: list[str] | None = None  # tags every clip of this job must carry
    pipeline: dict | str | None = None  # a plugin pipeline picks the moments: {id, version, settings} (plugins/)
    # Rate & understand (plugins/steps.py): up to 3 plugins each, run on the
    # moments once they are found. Choices shaped like `pipeline`, in order.
    rate: list | dict | str | None = None
    understand: list | dict | str | None = None
    # Suggest edits (plugins/steps.py): up to 3 plugins, run on the clips
    # once they are chosen. Their suggestions wait for the creator in the
    # editor; this is a list of plugins, not an edit list (render_opts.edit).
    edit: list | dict | str | None = None
    then: dict | None = None  # what to do once this job finishes, e.g.
    #     {"action": "publish", "platforms": ["youtube"]}
    # Queueing returns in a second and the clips appear an hour later, so a
    # request like "process this and publish them" has to survive the gap.


class JobPatch(BaseModel):
    """Per-video settings for a job that hasn't started yet.

    The same options as JobIn minus url/force: the settings snapshot stays
    editable right up until the worker claims the row, and is untouchable
    afterwards — a job whose configuration changed halfway would render some
    of its clips one way and the rest another."""

    whole: bool | None = None
    max_clips: int | None = None
    caption_style: dict | None = None
    captions: bool | None = None
    long_clips: bool | None = None
    filter: str | None = None
    min_score: int | None = None
    focus: str | None = None
    sport: dict | str | None = None
    longform: dict | None = None
    watermark_profile_id: int | None = None
    podcast: bool | None = None
    two_people: bool | None = None  # both people on screen, one above the other (wins over podcast)
    vertical_live: bool | None = None
    gaming: bool | None = None
    gaming_scoring: bool | None = None  # score as a gaming stream (with Vertical Live etc.)
    gaming_layout: dict | None = None  # the split set up before processing (gaming/run.py keys)
    gaming_remember: bool | None = None  # ...also kept for this creator's next videos
    webhook_url: str | None = None
    webhook_secret: str | None = None
    pipeline: dict | str | None = None
    rate: list | dict | str | None = None
    understand: list | dict | str | None = None
    edit: list | dict | str | None = None
    # Options to drop back to the app-wide default. Needed because null means
    # "unchanged" above, so there would otherwise be no way to turn one off.
    clear: list[str] = []


class RemakeIn(BaseModel):
    """Make clips again (POST /videos/{video_id}/remake): JobIn's options that
    a person sets, the ones core/remake.py OPTIONS carries over from the
    video's last run. No link or force: the video's own link (or its file) is
    used, and the run is forced. `longform` is here only to be refused, since
    this makes the 9:16 clips again: left out, it would be dropped unsaid."""

    whole: bool | None = None
    max_clips: int | None = None
    caption_style: dict | None = None
    captions: bool | None = None
    long_clips: bool | None = None
    filter: str | None = None
    min_score: int | None = None
    focus: str | None = None
    sport: dict | str | None = None
    watermark_profile_id: int | None = None
    podcast: bool | None = None
    two_people: bool | None = None  # both people on screen, one above the other (wins over podcast)
    vertical_live: bool | None = None
    gaming: bool | None = None
    gaming_scoring: bool | None = None
    gaming_layout: dict | None = None
    gaming_remember: bool | None = None
    hashtags: list[str] | None = None
    pipeline: dict | str | None = None
    rate: list | dict | str | None = None
    understand: list | dict | str | None = None
    edit: list | dict | str | None = None
    longform: dict | None = None


class BatchItemIn(BaseModel):
    """One video and the settings chosen for IT.

    Options are per item, not per batch: the user stages a list and configures
    each row before any of it runs, so "these three as podcasts, that one
    longform" has to survive the trip. A batch-wide option set could not
    express that."""

    whole: bool | None = None
    url: str
    force: bool = False
    max_clips: int | None = None
    caption_style: dict | None = None
    captions: bool | None = None
    long_clips: bool | None = None
    filter: str | None = None
    min_score: int | None = None
    focus: str | None = None
    sport: dict | str | None = None
    longform: dict | None = None
    watermark_profile_id: int | None = None
    podcast: bool | None = None
    two_people: bool | None = None  # both people on screen, one above the other (wins over podcast)
    vertical_live: bool | None = None
    gaming: bool | None = None
    gaming_scoring: bool | None = None  # score as a gaming stream (with Vertical Live etc.)
    gaming_layout: dict | None = None  # the split set up before processing (gaming/run.py keys)
    gaming_remember: bool | None = None  # ...also kept for this creator's next videos
    webhook_url: str | None = None
    webhook_secret: str | None = None
    pipeline: dict | str | None = None
    rate: list | dict | str | None = None
    understand: list | dict | str | None = None
    edit: list | dict | str | None = None


class BatchJobIn(BaseModel):
    items: list[BatchItemIn] = []


class QueueMoveIn(BaseModel):
    delta: int = 0            # -1 earlier, +1 later
    to: str | None = None     # "top" | "bottom"


class ClipPatch(BaseModel):
    title: str | None = None
    description: str | None = None
    hashtags: list[str] | None = None
    exported: bool | None = None  # the clip's star; exporting also sets it
    # Hide or show an edit a plugin suggested: {"id", "state": "hidden" | "new"}
    # (plugins/edit_marks.py). A suggestion is used by applying it, never here.
    suggestion: dict | None = None


class MergeIn(BaseModel):
    from_id: int
    into_id: int


class LearningIn(BaseModel):
    enabled: bool


class CreatorDescriptionIn(BaseModel):
    description: str = ""   # "About this creator"; cut to 600 characters, never refused


class AccountIn(BaseModel):
    platform: str   # youtube | twitch | kick
    channel: str    # channel/username on that platform


class PreviewIn(BaseModel):
    edit: dict | None = None            # pending edit list from the editor
    caption_lines: list[dict] | None = None  # pending caption text, if changed
    crop: str | None = None             # pending layout (track/letterbox/center)
    caption_style: dict | None = None   # pending caption font/size/etc.
    watermark: dict | None = None       # pending branding config (or {} to clear)
    normalize_audio: bool | None = None  # pending loudness-matching toggle
    # pending Gaming / Reaction split (gaming/run.py keys), or gaming_off to
    # preview the clip without it
    gaming: dict | None = None
    gaming_off: bool = False
    # pending hand fixes of who is talking (video/captions.py paint_turns);
    # None keeps the clip's saved ones, an empty list previews it with none
    speaker_edits: list | None = None
    # pending Captions on/off switch; None keeps the clip's saved choice
    captions: bool | None = None


class CreatorGamingLayoutIn(BaseModel):
    layout: dict | None = None   # the clip's gaming settings to remember, or null to forget


class BrandingIn(BaseModel):
    name: str
    config: dict


# What the two "import a file from this computer" endpoints will accept. Kept
# next to the models that carry those paths so the two stay in step, and passed
# to picked_file() so a path is rejected before anything opens it.
_IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp")
# One tuple, shared with AI Chat's "Attach a video" (server/attachments.py),
# so a file the chat accepts is exactly one Add videos accepts.
_VIDEO_SUFFIXES = _ATTACH_VIDEO_SUFFIXES


class BrandingAssetIn(BaseModel):
    path: str   # image file on this computer to import as a branding asset


class CreatorBrandingIn(BaseModel):
    branding_id: int | None = None   # default branding profile, or null to clear


class LocalVideoIn(BaseModel):
    path: str                  # video file on this computer (mp4/mov/mkv/…)
    title: str = ""            # defaults to the file name
    channel: str = ""          # creator/channel name for the Creators tab
    platform: str = "youtube"  # which platform profile this creator belongs to
    captions: bool | None = None
    caption_style: dict | None = None
    long_clips: bool | None = None
    podcast: bool | None = None  # multi-cam podcast: letterbox, no subject tracking
    two_people: bool | None = None  # both people on screen, one above the other (wins over podcast)
    vertical_live: bool | None = None  # an already-composed 9:16 live: keep its layout, no face tracking
    gaming: bool | None = None  # Gaming / Split-Screen: webcam over the game, or the game alone
    gaming_scoring: bool | None = None  # score as a gaming stream (with Vertical Live etc.)
    gaming_layout: dict | None = None  # the split set up before processing (gaming/run.py keys)
    gaming_remember: bool | None = None  # ...also kept for this creator's next videos
    # Where the file came from, when the user knows (a downloaded live's
    # original link). Optional: never invented. Kept with the video so the
    # clips' publishing footers can point back to it.
    source_url: str = ""
    # The rest of the per-video options, so an uploaded file can be set up
    # exactly like a pasted link — the list builder offers the same switches
    # for both, and a switch that silently did nothing on your own upload
    # would be worse than not offering it. _process_options reads these by
    # name, so listing them here is all that is needed.
    longform: dict | None = None
    watermark_profile_id: int | None = None
    filter: str | None = None
    min_score: int | None = None
    focus: str | None = None
    sport: dict | str | None = None
    max_clips: int | None = None
    force: bool = False
    webhook_url: str | None = None
    webhook_secret: str | None = None
    pipeline: dict | str | None = None
    rate: list | dict | str | None = None
    understand: list | dict | str | None = None
    edit: list | dict | str | None = None


class RenderIn(BaseModel):
    start: float | None = None
    end: float | None = None
    render_opts: dict | None = None  # crop / captions / caption_style / caption_lines
    # The edits plugins suggested that this render puts in the clip, as the
    # editor used them: {"used": [{"id", "applied"}]} (plugins/edit_marks.py).
    # The worker keeps only what the render really changed.
    suggestions: dict | None = None
    # The clip's file is an export of Clips Kitty Editor (editor suite step
    # K2, E5): a render from the clip's own settings would replace it with
    # the clip as it was before the editor's changes. Refused (409) unless
    # the person said that is what they want.
    replace_project_edits: bool = False


class CaptionsIn(BaseModel):
    lines: list[dict]  # [{"start", "end", "text"}] clip-relative
    replace_project_edits: bool = False     # as RenderIn's (editor suite step K2)


class TightenIn(BaseModel):
    """Which kinds of dead weight to propose cutting."""

    silence: bool = True
    fillers: bool = True


class TermIn(BaseModel):
    """A creator's ruling on one word for translation."""

    term: str
    rule: str = "protect"  # protect | ignore | auto (forget the ruling)


class TranslationPatch(BaseModel):
    """A creator's corrections to one language's translated captions."""

    lines: list[dict]           # [{"start", "end", "text"}] clip-relative
    post: dict | None = None    # {title, description, hashtags}, unchanged if omitted


class CancelIn(BaseModel):
    video_id: str | None = None
    url: str | None = None


class AiEditIn(BaseModel):
    message: str
    replace_project_edits: bool = False     # as RenderIn's (editor suite step K2)


class AttachmentIn(BaseModel):
    path: str                 # the attached video, from the native dialog or a drop
    force: bool = False       # only from the panel's "Make clips again" button


class AttachmentCheckIn(BaseModel):
    path: str


class AgentIn(BaseModel):
    message: str
    # Prior turns, so "now schedule them an hour apart" knows what "them" is.
    history: list[dict] = []
    # The Generate bar's toggles, sent by the window. A job the assistant
    # queues should render the same way as one started by hand: these choices
    # live in the renderer, so without them the chat silently used the config
    # defaults and burned captions in on a video whose box was unticked.
    defaults: dict = {}
    # The box's own model, from its picker ("ollama/gemma4:e4b",
    # "openrouter/google/gemma-4-26b-a4b-it"). Empty: the one it remembers.
    model: str = ""
    # Where the box is (the Dashboard, or the Clip Editor with clip 7 open),
    # so "add a lower third to this clip" needs no id.
    context: str = ""
    # The panel's id for this ask: add_animation reports its progress under
    # it (GET /animations/progress?run=), for the time-left line.
    run: str = ""
    # A video attached to this message with the paperclip or a drop (a path on
    # this PC, from the native dialog or the drop; nothing is uploaded). Only
    # ever from the window, never from the model, and checked again here.
    attachment: AttachmentIn | None = None
    # The latest attached video of this conversation that has (or is getting)
    # clips, so "these clips" can be found. A video id, checked against the
    # library.
    attached_video: str = ""


class AgentModelIn(BaseModel):
    # "" goes back to following the app's model.
    model: str = ""


class ExportIn(BaseModel):
    folder: str
    # Optional (video/export_presets.py): absent, null or "original" copies the
    # clip exactly as before; "default" is the preset saved in Settings; an
    # object is a preset. Anything but Original is an editor-lane job and
    # needs the X-Clips-Kitty-Session header.
    preset: dict | str | None = None


class BatchExportIn(BaseModel):
    clip_ids: list[int]
    folder: str
    preset: dict | str | None = None  # as ExportIn's


class EstimateIn(BaseModel):
    preset: dict | str | None = None
    clip_id: int | None = None    # that clip's own file; without one, a 1080x1920 60 fps clip...
    seconds: float | None = None  # ...this long (default 60)


class ModelIn(BaseModel):
    tag: str


class SettingsPatch(BaseModel):
    model: str | None = None
    channel: str | None = None
    auto_upload: bool | None = None
    privacy: str | None = None
    content_language: str | None = None  # auto / ISO code (es, pt, hi, id...)
    translation_model: str | None = None  # local model used for translation
    outro: bool | None = None  # append the Clips Kitty end card (clips.outro)
    min_score: int | None = None  # clips.min_score: the quality bar, 0-100
    # "" none or "firefox": asked with only when YouTube takes the PC for a
    # bot (sources/ytdlp_common.py, #136). A cookies.txt comes as its text in
    # youtube_cookies_text, kept in the data folder, and the setting is "file".
    youtube_cookies: str | None = None
    youtube_cookies_text: str | None = None
    # The default export preset (Settings → Export), kept in the database,
    # not settings.yaml. Needs the X-Clips-Kitty-Session header.
    export: dict | str | None = None


class TranslateIn(BaseModel):
    """Multilingual publishing for one or more finished clips."""

    clip_ids: list[int]
    languages: list[str]          # ISO codes from multilingual.languages
    stage: str = "export"         # translate (review first) | export (write files)
    folder: str = ""              # where the files are written (export only)
    include_video: bool = False   # copy the clip AS IT IS (original captions
                                  # burned in) beside the translated ones —
                                  # opt-in, matching the editor's checkbox
    burn: bool = False            # also make a video per language with captions burned in
    dub: bool = False             # also speak the translation over the clip
    subtitles: bool = False       # write .srt/.vtt files as well
    post_text: bool = False       # write the translated post text as well
    voices: dict | None = None    # {language: voice id} chosen by the creator
    style: dict | None = None     # subtitle font/size/colour/position; falls
                                  # back to the clip's own caption style
    without_project_edits: bool = False  # "Make it anyway": a clip whose file is
                                  # an editor export is translated from the
                                  # clip as the AI made it (project_edits_left_out)


class FeedbackIn(BaseModel):
    kind: str  # bug | feature | improvement
    title: str
    answers: dict = {}
    areas: list[str] = []
    severity: str = ""
    include_diagnostics: bool = True
    video_id: str | None = None
    images: list[dict] = []  # [{"b64": ..., "ext": "png"|"jpg"}]


# ---- app factory ---------------------------------------------------------------


_BUILD: dict | None = None


def _build_stamp() -> dict:
    """Which commit this PROCESS is running, and how long it has been up.

    Python imports a module once. A backend left running while the checkout
    moves on keeps executing the code it started with, and nothing anywhere
    says so — the app reports the version on disk, which can be hours ahead of
    what is actually running.

    That is not hypothetical. A 70-minute run once produced clips with a
    tracker bug that had been fixed two hours earlier, and the only way to
    tell was comparing the process start time against the commit timestamps.
    From the outside it looked exactly like the fix not working.

    Read once and cached: this is a subprocess call on a hot endpoint, and the
    answer cannot change without restarting the process — which is the whole
    point of reporting it.
    """
    import time  # module scope, not inside the cache guard: the return below
    #              uses it on EVERY call, not just the first

    global _BUILD
    if _BUILD is None:
        import subprocess

        sha = ""
        try:
            sha = subprocess.run(
                ["git", "rev-parse", "--short", "HEAD"],
                cwd=Path(__file__).resolve().parent.parent,
                capture_output=True, text=True, timeout=5,
            ).stdout.strip()
        except Exception:
            pass  # a packaged build has no git; the field just stays empty
        _BUILD = {"build_sha": sha, "started_at": time.time()}
    return {**_BUILD, "uptime_seconds": round(time.time() - _BUILD["started_at"])}


def _unlink_best_effort(path: Path, root: Path) -> bool:
    """Delete a file inside `root`, or report that it could not be deleted.

    Never raises, and never touches anything outside `root`. The containment
    check is here, at the unlink itself, rather than only at the call sites:
    every caller already checks, but this is the one line that actually
    removes a file, so it is the one line where being wrong costs a user
    their data. A path that escapes is a bug, not a request to be honoured.

    On Windows a file that is currently open cannot be removed at all: the
    app's own video players hold the clip they are showing, so deleting a
    clip the user is looking at raised WinError 32. The row had already gone
    by then, so the clip vanished from the library, the file stayed on disk
    and the request returned 500 — the user saw a failure for something that
    had mostly worked.

    Removing the clip from the library is what "delete" means to the person
    clicking it. The file is disk space, and core/housekeeping already finds
    and reclaims clip files with no row pointing at them, so a locked file is
    recovered on the next cleanup rather than lost.
    """
    try:
        base = root.resolve()
        # relative_to raises if `path` is not under root. The segments it
        # gives back are then used to WALK DOWN from the trusted root: each
        # step is whatever the directory listing says is there, matched by
        # name, so the thing that finally gets deleted came off the
        # filesystem rather than out of the request. That is belt to the
        # check's braces, and unlike a bare "raise if outside" it is a form a
        # taint scanner can follow — the same reason the branding asset
        # lookup is written this way.
        parts = path.resolve().relative_to(base).parts
    except (ValueError, OSError):
        print(f"refusing to delete {path} — outside {root}")
        return False
    target = base
    for part in parts:
        try:
            found = next((e for e in target.iterdir() if e.name == part), None)
        except OSError:
            return False
        if found is None:
            return True  # not on disk; missing_ok=True means that is a success
        target = found
    if target == base or not target.is_file():
        return True      # a directory, or the root itself: not ours to unlink
    try:
        target.unlink(missing_ok=True)
        return True
    except OSError as e:
        print(f"could not remove {path.name} yet ({e.__class__.__name__}); "
              f"housekeeping will reclaim it")
        return False


def _pin_then(d, payload: dict, data_dir) -> None:
    """A job's "publish when done" keeps the exact accounts from now on
    (woopsocial_service.pin_then). A channel that isn't connected is refused."""
    if not isinstance(payload.get("then"), dict) or payload["then"].get("pinned"):
        return
    from publish.errors import PublishError
    from server import woopsocial_service as woop

    try:
        payload["then"] = woop.pin_then(d, Path(data_dir), payload["then"])
    except PublishError as e:
        raise HTTPException(400, f"then: {e.message}") from e


def _process_options(body, into: dict | None = None, data_dir: Path | None = None) -> dict:
    """Turn job options into the payload the worker reads.

    Shared by POST /jobs, POST /jobs/batch and PATCH /jobs/{id}: three doors
    onto the same settings, and a limit enforced at only two of them is not a
    limit. `into` lets a patch merge onto an existing snapshot instead of
    replacing it, since an unset field there means "leave this alone".
    `data_dir`, when given, is where a named plugin (the pipeline, or one
    chosen to rate or understand the moments or to suggest edits for the
    clips) must be installed."""
    payload: dict = dict(into or {})
    if getattr(body, "whole", None) is not None:
        payload["whole"] = body.whole
    if getattr(body, "max_clips", None) is not None:
        payload["max_clips"] = max(1, min(MAX_CLIPS_LIMIT, body.max_clips))
    if getattr(body, "caption_style", None):
        payload["caption_style"] = body.caption_style
    if getattr(body, "captions", None) is not None:
        payload["captions"] = body.captions
    if getattr(body, "long_clips", None):
        payload["long_clips"] = True
    if getattr(body, "podcast", None):
        payload["podcast"] = True
    if getattr(body, "two_people", None):
        payload["two_people"] = True
    if getattr(body, "vertical_live", None):
        payload["vertical_live"] = True
    if getattr(body, "gaming", None):
        payload["gaming"] = True
    if getattr(body, "gaming_scoring", None):
        # Score as a gaming stream (analysis/gaming.py) with whatever layout
        # the video gets, e.g. an already-vertical live of a game.
        payload["gaming_scoring"] = True
    if getattr(body, "gaming_layout", None):
        # Set up on the video's own frames before processing: it is the user's
        # choice, so no detection second-guesses the parts they set.
        from core.modes import clean_gaming

        try:
            payload["gaming_layout"] = {**clean_gaming(body.gaming_layout), "by": "user"}
        except ValueError as e:
            raise HTTPException(400, f"gaming_layout: {e}") from e
    if getattr(body, "gaming_remember", None):
        payload["gaming_remember"] = True
    if getattr(body, "longform", None):
        payload["longform"] = body.longform
    if getattr(body, "sport", None):
        # The Sports toggle (sports/): checked against the sports that exist,
        # so a job can't be queued for one that doesn't.
        import sports

        try:
            payload["sport"] = sports.clean(body.sport)
        except ValueError as e:
            raise HTTPException(400, f"sport: {e}") from e
    focus = " ".join(str(getattr(body, "focus", None) or "").split())
    if focus:
        # What the clips should be about, in the person's words: it only adds
        # points (analysis/intent.py), and a job without one is untouched.
        from analysis.intent import MAX_CHARS

        payload["focus"] = focus[:MAX_CHARS]
    if getattr(body, "pipeline", None):
        # A plugin pipeline (plugins/): it picks the moments, and everything
        # after that is made as usual. Checked against what is installed, so a
        # job can't be queued for a pipeline that isn't there.
        from plugins import store

        try:
            payload["pipeline"] = store.clean_choice(body.pipeline)
            if data_dir is not None:
                store.installed_choice(data_dir, payload["pipeline"])
        except ValueError as e:
            raise HTTPException(400, f"pipeline: {e}") from e
    if getattr(body, "rate", None) or getattr(body, "understand", None) or getattr(body, "edit", None):
        # Rate & understand and Suggest edits (plugins/steps.py): plugins
        # that look at the moments once they're found, and at the clips once
        # they're chosen. Checked like the pipeline, each list in its own
        # words ("rate[0]: ..."). Imported only here, so a job without them
        # never loads plugins.steps.
        from plugins import steps as plugin_steps

        for field in plugin_steps.FIELDS:
            value = getattr(body, field, None)
            if not value:
                continue
            try:
                choices = plugin_steps.clean(field, value)
                if data_dir is not None:
                    plugin_steps.check_installed(data_dir, field, choices)
                    if getattr(body, "sport", None):
                        from plugins import store

                        installed = [store.get(data_dir, choice["id"]) for choice in choices]
                        if any(plugin is not None and plugin.manifest.get("category") == "gaming"
                               for plugin in installed):
                            raise ValueError(f"{field}: gaming detectors can't be used with Sports.")
            except ValueError as e:
                raise HTTPException(400, str(e)) from e
            payload[field] = choices
    if getattr(body, "watermark_profile_id", None):
        payload["watermark_profile_id"] = body.watermark_profile_id
    if getattr(body, "filter", None):
        from video.filters import is_valid

        if not is_valid(body.filter):
            raise HTTPException(400, f"unknown filter '{body.filter}'")
        payload["filter"] = body.filter
    if getattr(body, "min_score", None) is not None:
        payload["min_score"] = max(0, min(100, body.min_score))
    if getattr(body, "hashtags", None):
        payload["hashtags"] = [str(h) for h in body.hashtags if str(h).strip()]
    if getattr(body, "then", None):
        payload["then"] = body.then
    if getattr(body, "webhook_url", None):
        from server.webhooks import is_deliverable

        # Rejected here rather than at delivery time: a typo that is only
        # discovered when the job ends, forty minutes later, is a bad trade.
        if not is_deliverable(body.webhook_url):
            raise HTTPException(400, "webhook_url must be an http or https URL")
        payload["webhook_url"] = body.webhook_url
        if getattr(body, "webhook_secret", None):
            payload["webhook_secret"] = body.webhook_secret
    # Explicit "back to the default" — an absent field means unchanged, so a
    # toggle being switched off needs to say so.
    for key in getattr(body, "clear", []) or []:
        payload.pop(key, None)
    if payload.get("whole") and any(payload.get(key) for key in
                                    ("longform", "long_clips", "sport", "pipeline", "rate", "edit")):
        raise HTTPException(400, "Whole clips can't be combined with Longform, long clips, Sports, a pipeline, Rate or Suggest edits.")
    # Vertical Live keeps a finished 9:16 layout as it is; Podcast reframes a
    # multi-camera set and Longform makes 16:9. Asking for both is a mistake
    # worth saying out loud rather than quietly picking one.
    if payload.get("vertical_live") and (payload.get("podcast") or payload.get("longform")):
        raise HTTPException(400, "Vertical Live can't be combined with Podcast or Longform: "
                                 "it keeps the live's own 9:16 layout. Turn one of them off.")
    # Gaming lays out a landscape game stream as webcam + game; each of the
    # others is a different answer to the same question of what the frame is.
    if payload.get("gaming") and (payload.get("vertical_live") or payload.get("podcast")
                                  or payload.get("longform")):
        raise HTTPException(400, "Gaming / Split-Screen can't be combined with Vertical Live, "
                                 "Podcast or Longform: each lays out the video its own way. "
                                 "Turn one of them off.")
    # Two people is a way to frame a regular video (Podcast included, which it
    # wins over); each of these lays out the frame its own way.
    if payload.get("two_people") and any(payload.get(k) for k in ("gaming", "sport", "vertical_live", "longform",
                                                                  "whole")):
        raise HTTPException(400, "Two people can't be combined with Gaming / Reaction, Sports, Vertical Live, "
                                 "Longform or whole clips: each lays out the video its own way. "
                                 "Turn one of them off.")
    # A plugin pipeline picks the moments its own way, as Sports and Gaming
    # scoring do theirs; Longform is a different system altogether.
    if payload.get("pipeline") and (payload.get("sport") or payload.get("gaming_scoring")
                                    or payload.get("longform")):
        raise HTTPException(400, "A plugin pipeline can't be combined with Sports, Gaming scoring or "
                                 "Longform: each picks the moments its own way. Turn one of them off.")
    # Rate & understand work on the moments a Shorts run finds, whoever found
    # them (Sports, Gaming scoring and a pipeline included). Longform, with
    # Shorts beside it or not, has no such step.
    if (payload.get("rate") or payload.get("understand")) and payload.get("longform"):
        raise HTTPException(400, "Rate & understand can't be combined with Longform: Longform picks and "
                                 "writes its clips its own way. Turn one of them off.")
    # Suggest edits works on the clips a Shorts run makes. A job's own
    # pipeline may be named under it: a find run is never asked to edit.
    if payload.get("edit") and payload.get("longform"):
        raise HTTPException(400, "Suggest edits can't be combined with Longform: Longform picks and "
                                 "writes its clips its own way. Turn one of them off.")
    own = payload.get("pipeline")
    own_id = own.get("id") if isinstance(own, dict) else own
    for field in ("rate", "understand"):
        for choice in payload.get(field) or []:
            if own_id and (choice.get("id") if isinstance(choice, dict) else choice) == own_id:
                raise HTTPException(400, f"{field}: {own_id} is this job's pipeline, so it already scores "
                                         "and describes the moments it finds")
    if payload.get("gaming_scoring") and (payload.get("podcast") or payload.get("longform")):
        raise HTTPException(400, "Gaming / reaction scoring works with the standard layout, Vertical "
                                 "Live and Gaming / Reaction, not with Podcast or Longform.")
    # A match is scored as a match: not also as a game stream or a podcast.
    if payload.get("sport") and (payload.get("gaming") or payload.get("gaming_scoring")
                                 or payload.get("podcast")):
        raise HTTPException(400, "Sports can't be combined with Gaming / Reaction or Podcast: "
                                 "each scores and lays out the video its own way. Turn one of them off.")
    return payload


def _standard_retry(payload: dict) -> tuple[tuple[str, ...], dict | None]:
    """What "Use standard processing" takes off a job Vertical Live refused,
    and what it sets. A job that asked for Vertical Live's gaming content
    becomes Gaming / Reaction, its 16:9 form: left as gaming scoring alone,
    it scored the clips as a game and framed them with the plain crop (#213)."""
    if payload.get("gaming_scoring") and not payload.get("gaming"):
        return ("vertical_live", "gaming_scoring"), {"gaming": True}
    return ("vertical_live",), None


def _clean_render_gaming(render_opts: dict) -> dict:
    """render_opts from the editor, with its "gaming" settings made valid.
    None stays None: it turns the split off for the clip."""
    from core.modes import clean_gaming

    if render_opts.get("gaming") is not None:
        try:
            render_opts["gaming"] = clean_gaming(render_opts["gaming"])
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
    return render_opts


def _quiet_connection_resets(loop, context: dict) -> None:
    """Windows' event loop reports a connection the other side already closed
    (the app's window reloading, a websocket dropped) as a traceback when it
    shuts its end, WinError 10054, and it landed in job logs as if a job had
    failed. Only that is dropped; anything else is reported as before."""
    if (isinstance(context.get("exception"), ConnectionResetError)
            and "_call_connection_lost" in str(context.get("message") or "")):
        return
    loop.default_exception_handler(context)


# How long a model download may sit on the same "pulling" line before it
# counts as stuck. Ollama's last part can stall while it keeps sending the
# same progress line, so the read timeout never fires and the download sat
# at 99% until the app was closed (#229). Any movement resets the clock.
PULL_STALL_SECONDS = 600


def create_app(config: dict, settings_path: Path) -> FastAPI:
    from server import feedback as feedback_mod

    feedback_mod.install_log_capture()  # pipeline prints -> bug-report log tail
    from sources import ytdlp_common

    ytdlp_common.set_cookies(config.get("youtube_cookies"), config["paths"]["data_dir"])  # #136
    app = FastAPI(title="Clips Kitty API", version="0.1")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],  # Vite dev server
        allow_methods=["*"],
        allow_headers=["*"],
    )
    # Answer only requests addressed to this machine. There is no auth, so a web
    # page could otherwise reach the API by DNS rebinding: its own domain pointed
    # at 127.0.0.1 passes the browser's same-origin rules, but still carries its
    # own name in the Host header, which this refuses.
    from starlette.middleware.trustedhost import TrustedHostMiddleware

    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])

    # Read once: `git rev-parse` in a checkout is not free, and the version
    # cannot change while the process runs.
    app_version = feedback_mod._app_version().get("app", "?")

    data_dir = Path(config["paths"]["data_dir"]).resolve()
    db_path = data_dir / "state.db"
    # settings' video.encoder, for every encode this engine makes. "auto" (the
    # shipped setting) changes nothing: renders probe as they always have.
    from video import encoding

    encoding.configure(config)
    worker = Worker(config)

    def db() -> StateDB:
        # sqlite connections aren't shareable across FastAPI's threadpool
        # threads; per-request connections are effectively free.
        return StateDB(db_path)

    # Uploads get their own thread. They must not queue behind an hour of GPU
    # work, must not be blocked by the queue's default-paused state, and must
    # never be re-run by crash recovery — see server/publisher.py.
    from server.publisher import PublishWorker

    publish_worker = PublishWorker(config, db_path, data_dir)

    # Exports in other sizes and codecs (and the new editor's previews, later)
    # run on a lane of their own, beside the processing queue and never
    # behind it: server/editor_lane.py.
    from server.editor_lane import EditorLane
    from video import export_presets

    editor_lane = EditorLane(data_dir)
    app.state.editor_lane = editor_lane

    def _lane_clips() -> set[int]:
        """Clips an export on the lane is making or about to: Make clips
        again keeps them (core/remake.py)."""
        return {j["clip_id"] for j in editor_lane.jobs()
                if j["status"] in ("queued", "running") and j.get("clip_id") is not None}

    worker.clips_in_use = _lane_clips

    @app.on_event("startup")
    async def _startup():
        asyncio.get_running_loop().set_exception_handler(_quiet_connection_resets)
        broadcaster.attach_loop(asyncio.get_running_loop())
        worker.start()
        publish_worker.start()
        editor_lane.start()
        stream_watcher.start()
        channel_watcher.start()
        clip_update_bot.start()
        account_runtime.start()

    @app.on_event("shutdown")
    async def _shutdown():
        worker.stop()
        publish_worker.stop()
        editor_lane.stop()
        stream_watcher.stop()
        channel_watcher.stop()
        clip_update_bot.stop()
        account_runtime.close()

    # Publishing lives in its own module: it is optional, self-contained and
    # removable, and threading ~15 routes through this file would end that.
    from server import youtube_api

    youtube_api.install(
        app,
        config=config,
        db=db,
        data_dir=data_dir,
        worker=worker,
        publish_worker=publish_worker,
    )

    # Publishing to several platforms at once, through the user's own
    # Upload-Post account. Installed the same way and just as removable: it
    # owns its own settings, its own key and its own routes, and touches
    # nothing above when it is switched off.
    from server import uploadpost_api

    uploadpost_api.install(
        app,
        config=config,
        db=db,
        data_dir=data_dir,
        publish_worker=publish_worker,
    )

    # Remote rendering (remote_render/): off unless switched on under
    # Settings -> Advanced settings; then a separate, authenticated gateway
    # for render workers, and routes here for the Settings page.
    from remote_render import service as remote_render_service

    remote_render_service.install(app, config, data_dir)

    # A second multi-platform provider beside Upload-Post, not instead of it:
    # a creator uses whichever they have an account with. Independent
    # settings, independent key, independent routes.
    from server import woopsocial_api

    woopsocial_api.install(
        app,
        config=config,
        db=db,
        data_dir=data_dir,
        publish_worker=publish_worker,
    )

    # The posting schedule across both providers, kept in step with what the
    # services really have.
    from server import publish_api

    publish_api.install(app, db=db, data_dir=data_dir)

    # Where a clip went, across every provider and the direct YouTube upload,
    # behind no provider's switch.
    from server import posts_api

    posts_api.install(app, db=db)

    # The caption fonts that ship with the app, for the caption preview, and
    # the caption presets (server/fonts_api.py). Read-only.
    from server import fonts_api

    fonts_api.install(app)

    # The free sound effects that ship with the app, for the editor
    # (server/audio_library_api.py). Read-only. The app ships no music.
    from server import audio_library_api

    audio_library_api.install(app)

    # Settings → AI: local Ollama (the default) or a cloud model on the
    # user's own key. Its own module, the same way the publishers are.
    from server import ai_api

    ai_api.install(app, config=config, db=db, data_dir=data_dir, settings_path=settings_path)

    # Animations on clips with HyperFrames (video/hyperframes.py), for the MCP
    # tools; laying one on a clip is the re-render (render_opts overlays).
    from server import animations_api

    # KL's live bridge (app.state.live_bridge) is set once the editor routes
    # are installed below.
    animations_api.install(app, config=config, db=db, data_dir=data_dir, broadcaster=broadcaster)

    # Plugins: install, turn on and off, roll back and remove community
    # pipelines (plugins/api.py). Its own module, the same way; the routes
    # that change what is installed need the desktop app's session secret.
    from plugins import api as plugins_api

    desktop_session = plugins_api.install(app, data_dir=data_dir, config=config, app_version=app_version)

    def _require_session(request: Request) -> None:
        """The session check the plugin routes make (plugins/api.py), for what
        here starts an encode or changes the export settings."""
        from plugins import session

        if not session.matches(desktop_session, request.headers.get(session.HEADER)):
            raise HTTPException(403, f"This needs the {session.HEADER} header. The desktop app sends it; a "
                                     f"script finds it in {session.path(data_dir)}.")

    def _from_app(request: Request) -> bool:
        """Whether a request is the desktop app's own: its session secret and
        an Origin the app uses. What spends the person's paid voice
        (ElevenLabs, OpenRouter) on a route without a session guard asks this first, so
        a web page or another program can't run up their bill."""
        from plugins import session
        from server.projects_api import local_origin

        return (session.matches(desktop_session, request.headers.get(session.HEADER))
                and local_origin(request.headers.get("origin"), request.headers.get("host")))

    # Settings > "Where Clips Kitty keeps its files" (#313): where the data
    # folder is and moving it (server/storage_api.py, core/storage_move.py).
    from server import storage_api

    storage_api.install(app, db=db, data_dir=data_dir, require_session=_require_session,
                        editor_lane=editor_lane, app_version=app_version)

    # What closing the app now would interrupt: the desktop app asks before it
    # closes (server/unfinished.py).
    from server import unfinished

    @app.get("/unfinished")
    def unfinished_work():
        """What is running now that closing the app would interrupt, with
        what happens to each. Empty when it can just close."""
        return {"items": unfinished.items(db, data_dir=data_dir, editor_lane=editor_lane)}

    # Account connections belong to the desktop engine. Watches, the UI and
    # other integrations share this service; no plugin implements OAuth.
    from server import connected_accounts_api
    from server.connected_feed import ConnectedFeed

    account_service = connected_accounts_api.make_service(data_dir)
    connected_feed = ConnectedFeed(account_service)

    # Settings → Discord (campaigns/): sign-in and webhook destinations for
    # clipping campaigns. Its changing routes take the same session secret.
    from server import discord_api

    discord_api.install(app, db=db, data_dir=data_dir, session_secret=desktop_session,
                        publish_worker=publish_worker)

    # Clipping campaigns and their submissions (campaigns/): the publish
    # worker follows each post and sends what a webhook may send.
    from server import campaigns_api

    campaigns_api.install(app, db=db, data_dir=data_dir, publish_worker=publish_worker,
                          session_secret=desktop_session)

    # The new editor's projects (video_editor/project/, editor suite step 5):
    # engine only so far, no screen uses them. Every route takes the session
    # secret and an Origin of this PC's own.
    from server import projects_api

    projects_api.install(app, db=db, data_dir=data_dir, session_secret=desktop_session)

    # Clips Kitty Editor (kitty_editor/, editor suite step K2): where the
    # editor is, its projects for a clip, a whole video or a file, and taking
    # its exports back in. Guarded like the project routes; nothing here runs
    # unless one of these routes is called.
    from server import editor_live_api, kitty_editor_api

    # Live edits on the project the editor shows (step KL): a bridge to the
    # desktop app's main process, off without its secret.
    live_bridge = editor_live_api.install(app, data_dir=data_dir, session_secret=desktop_session)
    # AI Chat's and the by-hand page's animations go in through it too
    # (server/animations_api.py _put_in).
    app.state.live_bridge = live_bridge
    kitty_editor_api.install(app, db=db, data_dir=data_dir, session_secret=desktop_session,
                             broadcaster=broadcaster, config=config,
                             clip_captions=lambda row: _clip_captions(row, as_burned=True),
                             wake_layout=worker.notify_layout, live_bridge=live_bridge)
    # Settings > AI > "Connect AI apps" (step K6): the switch that lets the
    # person's own AI apps edit the shown project, and their setup lines.
    from server import ai_apps_api

    ai_apps_api.install(app, db=db, session_secret=desktop_session, data_dir=data_dir, bridge=live_bridge)

    # Settings → Voice and speech on request (voice/, editor suite step V1):
    # the built-in voice, or the person's own Voicebox, VoiceStudio or other
    # local voice app. Guarded like the project routes.
    from server import voice_api

    voice_api.install(app, config=config, data_dir=data_dir, session_secret=desktop_session)

    # Settings > Advanced settings > Local server (LM Studio and others, #363):
    # an OpenAI-compatible server the person already runs. Guarded like voice.
    from server import local_server_api

    local_server_api.install(app, config=config, db=db, data_dir=data_dir, settings_path=settings_path,
                             session_secret=desktop_session, ai_status=app.state.ai_status)

    # The voice-over tool (the editor's Text to speech pane, AI Chat and the
    # MCP tool): a script spoken by the person's voice onto the clip's editor
    # project as its own voice track (server/voiceover_api.py).
    from server import voiceover_api

    voiceover_api.install(app, config=config, db=db, data_dir=data_dir, broadcaster=broadcaster,
                          session_secret=desktop_session)

    # Streamer integrations such as the OBS plugin: hand over a finished stream,
    # find its VOD, report progress. Its own module for the same reason.
    from server import integrations

    stream_watcher = integrations.install(app, db=db, worker=worker, broadcaster=broadcaster)

    # Watched channels: a creator posts, the video is queued and its clips are
    # published without anyone pasting a link. Off until switched on.
    from server import automation, text_updates, text_updates_api
    from server.discord_bot import DiscordBot

    clip_texts = text_updates.TextUpdates(db, data_dir, config)
    clip_update_bot = DiscordBot(clip_texts)
    clip_texts.bot = clip_update_bot

    def _watch_options(raw: dict) -> dict:
        # The same door a queued job's options go through, so a watch cannot
        # hold a setting the queue would refuse.
        try:
            patch = JobPatch(**raw)
        except Exception as e:
            raise HTTPException(400, f"invalid options: {e}") from e
        return _process_options(patch, data_dir=data_dir)

    channel_watcher = automation.install(
        app,
        db=db,
        worker=worker,
        broadcaster=broadcaster,
        options_from=_watch_options,
        data_dir=data_dir,
        interval_minutes=float(config.get("poll_interval_minutes") or 15),
        feed=connected_feed,
        texts=clip_texts,
        session_secret=desktop_session,
    )
    clip_texts.wake = channel_watcher.wake

    # Clipto Mining, a switch on each watched channel: only its routes here,
    # everything else is imported when one of them is used.
    from server import clipto_api

    app.state.clipto = clipto_api.install(
        app, db=db, data_dir=data_dir, session_secret=desktop_session, broadcaster=broadcaster,
        app_version=app_version, watcher=channel_watcher)
    text_updates_api.install(app, runtime=clip_texts, session_secret=desktop_session, broadcaster=broadcaster)

    account_runtime = connected_accounts_api.install(
        app, data_dir=data_dir, db=db, session_secret=desktop_session,
        service=account_service, watcher=channel_watcher, broadcaster=broadcaster,
    )
    from plugins import accounts as plugin_accounts
    from server import stream_workflows_api

    stream_workflow = stream_workflows_api.install(
        app, data_dir=data_dir, service=account_service,
        event_manager=account_runtime.events, session_secret=desktop_session,
        db=db,
    )
    account_runtime.workflow = stream_workflow
    connected_feed.mapped_broadcaster = stream_workflow.mapped_broadcaster
    account_runtime.events.add_sink(stream_workflow.record_event)
    account_runtime.gateway = plugin_accounts.install(
        app, data_dir=data_dir, service=account_service,
        binding_for_video=connected_feed.binding_for_video,
        event_manager=account_runtime.events,
        audience_for_binding=stream_workflow.audience_for_binding,
        timeline_mapper=stream_workflow.source_to_vod,
    )

    # ---- health / system -----------------------------------------------

    @app.get("/health")
    def health():
        # Integrations such as the OBS plugin read these to tell "Clips Kitty is
        # running" apart from "this Clips Kitty is too old for me". api_version
        # moves only when a supported endpoint changes shape.
        return {"ok": True, "app_version": app_version, "api_version": API_VERSION}

    @app.get("/health/preflight")
    def preflight_check():
        """Can this install actually make a clip?

        An installed copy can be half-ready in ways a dev checkout never is —
        no FFmpeg, no Ollama, no model, no disk. Each used to surface as a
        stack trace deep inside a stage, long after the user pressed Generate.
        This names the missing piece and what to do about it, up front.
        """
        from core import preflight

        return preflight.run(config).as_dict()

    @app.get("/system/stats")
    def system_stats():
        import psutil

        disk = shutil.disk_usage(data_dir)
        stats = {
            "cpu_percent": psutil.cpu_percent(interval=0.1),
            "ram_percent": psutil.virtual_memory().percent,
            "data_dir_bytes": sum(f.stat().st_size for f in data_dir.rglob("*") if f.is_file()),
            "disk_free_bytes": disk.free,
            "gpu": (gpu := _gpu_stats()),
            # Built-in AMD/Intel graphics, named so the dashboard does not say
            # "CPU-only" on a PC that has graphics. Only when `gpu` is None.
            "display_adapter": None if gpu else _built_in_graphics(),
            **_build_stamp(),
        }
        return stats

    # ---- feedback hub -----------------------------------------------------

    @app.get("/feedback/diagnostics")
    def feedback_diagnostics(video_id: str | None = None):
        """The auto-collected diagnostics block, exactly as it would be sent
        — the UI shows this under 'see what will be shared'."""
        d = db()
        try:
            return feedback_mod.collect_diagnostics(config, d, video_id)
        finally:
            d.conn.close()

    @app.post("/feedback/submit")
    def feedback_submit(body: FeedbackIn):
        """Build the report and send it through the feedback relay (which
        files it as a GitHub issue — no account needed by the user). The
        Markdown comes back either way, so the UI can save it to a file
        when the relay is unreachable or not configured."""
        missing = feedback_mod.missing_fields(body.kind, body.answers)
        if missing:
            raise HTTPException(400, f"please answer: {', '.join(missing)}")
        diagnostics = None
        if body.include_diagnostics:
            d = db()
            try:
                diagnostics = feedback_mod.collect_diagnostics(config, d, body.video_id)
            finally:
                d.conn.close()
        markdown = feedback_mod.build_markdown(body.kind, body.answers, diagnostics)
        title = feedback_mod.redact(body.title.strip())[:140]

        relay = (config.get("feedback") or {}).get("relay_url", "").strip()
        if not relay:
            return {"ok": False, "markdown": markdown,
                    "error": "feedback relay not configured in this build"}
        try:
            res = feedback_mod.submit_to_relay(
                relay, body.kind, title, markdown,
                body.areas, body.severity, feedback_mod.encode_images(body.images),
            )
            return {"ok": True, "url": res.get("url", ""), "markdown": markdown}
        except Exception as e:
            # The exception text stays here. An error from an HTTP call can
            # carry the relay URL, a token in a query string, or a path with
            # the user's name in it, and nothing needs it: FeedbackHub only
            # reads `ok`, and on false it saves the report to a file and
            # explains that itself. Passing the detail out gained nobody
            # anything and risked putting a secret on screen.
            print(f"feedback relay failed: {e}")  # local console only
            return {
                "ok": False,
                "markdown": markdown,
                "error": "could not reach the report service",
            }

    # ---- jobs -------------------------------------------------------------

    @app.post("/jobs")
    def create_job(body: JobIn, status_code=201):
        # Re-pasting an already-done URL without force would silently no-op —
        # tell the UI instead, so it can offer "process again with current
        # settings" (e.g. the same video in both 60s+ and regular modes).
        # Longform jobs skip the guard: making longform outputs of an
        # already-processed video is the normal case, not a re-run. And a
        # video with only Longform output has no Shorts yet, so asking for
        # them isn't a re-run either (#98).
        from sources.dispatch import identify

        vid = ""
        if not body.force and not body.longform:
            _, vid = identify(body.url)
            if vid:
                d0 = db()
                try:
                    made = d0.shorts_made(vid)
                finally:
                    d0.close()
                if made:
                    return {"job_id": None, "already_processed": True, "video_id": vid}
        elif not body.longform:
            _, vid = identify(body.url)

        payload = _process_options(body, {"url": body.url, "force": body.force}, data_dir=data_dir)
        d = db()
        try:
            if queue.capacity(d) <= 0:
                raise HTTPException(
                    409,
                    f"the queue is full ({queue.MAX_ACTIVE} videos) — let one finish or remove one first",
                )
            # Same video already waiting or running: with a queue the likely
            # mistake is pasting a link twice into a batch, and processing it
            # twice costs an hour and produces duplicate clips.
            existing = queue.duplicate_of(d, vid) if vid else None
            if existing is not None:
                return {"job_id": None, "already_queued": True, "video_id": vid,
                        "queued_job_id": existing}
            # `identify` returns None for anything without an extractable
            # video id (a channel page, a live URL, a typo). The column is NOT
            # NULL, so passing None through turns a perfectly ordinary link
            # into a 500 — the pipeline is what should report a bad URL.
            _pin_then(d, payload, data_dir)
            if not body.longform:
                payload.update(automation.made_again(d, vid))
            job_id = d.add_job("process", json.dumps(payload), video_id=vid or "")
        finally:
            d.close()
        worker.notify()
        broadcaster.publish({"type": "queue"})
        return {"job_id": job_id}

    @app.get("/videos/local/shape")
    def local_video_shape(path: str):
        """A picked file's size and shape, before it is added: the Generate bar
        suggests Vertical Live for a 9:16 file (only suggests; the toggle is
        the user's) and warns when it is on for a file that isn't 9:16."""
        from core import modes

        picked = picked_file(path, _VIDEO_SUFFIXES)
        if picked is None:
            raise HTTPException(400, f"not a video file this app can open: {path}")
        width, height = modes.probe_size(picked[0])
        return {"width": width, "height": height, "orientation": modes.orientation(width, height)}

    @app.post("/videos/local")
    def add_local_video(body: LocalVideoIn):
        """Import a video FILE from this computer and run the normal clip
        pipeline on it — for editing/clipping a video before it's published
        anywhere. The user's title/creator/platform fill the same fields a
        downloaded video would get, so it lands in the library and the
        Creators tab exactly like a processed URL."""
        import subprocess as sp

        # Normalised and checked before anything reads it — see picked_file().
        # The path comes from a native file dialog, so a rejection here means
        # the request did not come from the app. It hands back the resolved
        # path and the stat it already took, so nothing below has to ask the
        # filesystem about a user-supplied string a second time.
        picked = picked_file(body.path, _VIDEO_SUFFIXES)
        if picked is None:
            raise HTTPException(400, f"not a video file this app can open: {body.path}")
        src, _suffix, src_stat = picked

        # Must contain a video stream (catches audio files / random files).
        probe = sp.run(
            [ffprobe(), "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=codec_name", "-of", "csv=p=0", str(src)],
            capture_output=True, text=True,
        )
        if probe.returncode != 0 or not probe.stdout.strip():
            raise HTTPException(400, "that file doesn't look like a video")

        # Length, while we already have the file open. Local files are the one
        # path where the queue can know a video's duration before it runs, and
        # duration is what its time estimate scales by.
        seconds = 0.0
        try:
            dur = sp.run(
                [ffprobe(), "-v", "error", "-show_entries", "format=duration",
                 "-of", "csv=p=0", str(src)],
                capture_output=True, text=True,
            )
            seconds = float(dur.stdout.strip() or 0)
        except (ValueError, OSError):
            pass  # only costs a less precise estimate

        # A stable short id for the file (_local_video_id). src is already
        # resolved and src_stat already taken, both by picked_file() — re-doing
        # either here would be a second unchecked look at the same
        # user-supplied string.
        vid = _local_video_id(src, src_stat)
        dest = data_dir / "downloads" / f"{vid}.mp4"
        dest.parent.mkdir(parents=True, exist_ok=True)

        # H.264, H.265, AV1 and VP9 are stream-copied into the pipeline's mp4
        # layout, which takes seconds; the job converts the slow three to
        # H.264 where the window can show it. Anything else (ProRes, old AVI
        # codecs) is converted here. Never left half-written: see
        # import_local_source, and #122 for what a half-written copy cost.
        from video.encoding import import_local_source

        if not import_local_source(src, dest, probe.stdout.strip()):
            raise HTTPException(
                400,
                "couldn't convert this file — export it as MP4 (H.264) and try again",
            )

        title = body.title.strip() or src.stem
        platform = body.platform if body.platform in ("youtube", "twitch", "kick") else "youtube"
        d = db()
        try:
            # The same file added again: say so, as for a pasted link, so the
            # app can offer "Make clips again". Queued anyway, it finished in
            # two seconds with nothing made and no word why (#98).
            if not body.force and not body.longform and d.shorts_made(vid):
                return {"job_id": None, "already_processed": True, "video_id": vid}
            if queue.capacity(d) <= 0:
                raise HTTPException(
                    409,
                    f"the queue is full ({queue.MAX_ACTIVE} videos) — let one finish or remove one first",
                )
            d.upsert_video(
                vid, title=title, channel_name=body.channel.strip(), duration=seconds
            )
            # The file's original link, only when the user gave one (a downloaded
            # live's page). Never required, never guessed.
            from sources.dispatch import platform_of_link

            original = body.source_url.strip()
            if original and platform_of_link(original):
                d.set_video_source(vid, original, platform_of_link(original))
            creator_id = None
            if body.channel.strip():
                from creator.identity import tag_video

                creator_id = tag_video(d, vid, body.channel.strip(), platform=platform)
            # force is part of the job, as for a pasted link: without it "Make clips
            # again" on an uploaded file finished at once, with nothing made.
            payload = _process_options(body, {"url": f"local:{vid}", "force": body.force}, data_dir=data_dir)
            _pin_then(d, payload, data_dir)
            if creator_id is not None and payload.get("gaming"):
                # The creator is known already, so both are settled now and
                # not when this job gets its turn: a layout to remember is
                # remembered, and a file without one of its own keeps the one
                # remembered now, whatever is remembered while it waits.
                if not payload.get("gaming_layout"):
                    remembered = d.creator_gaming_layout(creator_id)
                    if remembered:
                        payload["gaming_layout"] = {**remembered, "by": "creator"}
                elif payload.pop("gaming_remember", None):
                    d.set_creator_gaming_layout(
                        creator_id, {k: v for k, v in payload["gaming_layout"].items() if k != "by"})
            job_id = d.add_job("process", json.dumps(payload), video_id=vid, title=title)
        finally:
            d.close()
        worker.notify()
        broadcaster.publish({"type": "queue"})
        return {"job_id": job_id, "video_id": vid}

    @app.get("/jobs")
    def jobs():
        d = db()
        try:
            return [dict(r) for r in d.list_jobs()]
        finally:
            d.close()

    @app.get("/jobs/{job_id}")
    def job(job_id: int):
        d = db()
        try:
            row = d.get_job(job_id)
        finally:
            d.close()
        if row is None:
            raise HTTPException(404, "no such job")
        return dict(row)

    # ---- queue ------------------------------------------------------------
    # Management around the job queue that already existed: ordering, pausing,
    # retrying, and an estimate. GET /jobs above is deliberately left alone —
    # ProcessingBar uses it as its liveness oracle when the WebSocket drops.

    @app.get("/queue")
    def queue_snapshot():
        d = db()
        try:
            shown = queue.snapshot(d)
            held = worker.held_jobs(d)
            for job in shown["queued"]:
                if job["id"] in held:
                    job["waiting_for_recording"] = True
            return shown
        finally:
            d.close()

    @app.post("/queue/pause")
    def queue_pause():
        d = db()
        try:
            queue.set_paused(d, True)
        finally:
            d.close()
        broadcaster.publish({"type": "queue"})
        return {"paused": True}

    @app.post("/queue/resume")
    def queue_resume():
        d = db()
        try:
            queue.set_paused(d, False)
        finally:
            d.close()
        worker.notify()  # start the next video now, not after the idle poll
        broadcaster.publish({"type": "queue"})
        return {"paused": False}

    @app.post("/jobs/{job_id}/move")
    def move_job(job_id: int, body: QueueMoveIn):
        d = db()
        try:
            if body.to in ("top", "bottom"):
                # "Run this one next" is the actual need, and stepping a job up
                # six places one click at a time is not a way to express it.
                steps = len(d.queued_jobs())
                delta = -1 if body.to == "top" else 1
                moved = False
                for _ in range(steps):
                    if not queue.move(d, job_id, delta):
                        break
                    moved = True
            else:
                moved = queue.move(d, job_id, body.delta)
        finally:
            d.close()
        broadcaster.publish({"type": "queue"})
        return {"moved": moved}

    @app.post("/jobs/{job_id}/retry")
    def retry_job(job_id: int, request: Request, standard: bool = False):
        """Run a failed or cancelled job again. `standard` runs it without
        Vertical Live: the answer to a video Vertical Live refused as not 9:16
        (_standard_retry). A dub in a paid voice is run again only for the
        app itself, as it is started (POST /translate)."""
        from voice import ENGINE_NAMES, paid_dub

        d = db()
        try:
            drop, updates = (), None
            job = d.get_job(job_id)
            settings = json.loads(job["payload"] or "{}") if job else {}
            services = paid_dub(data_dir, settings)
            if services and not _from_app(request):
                name = ENGINE_NAMES[sorted(services)[0]]
                raise HTTPException(403, f"{name} uses your own account, so this dub can only be run again in the "
                                         "Clips Kitty app. Nothing was queued.")
            if standard:
                drop, updates = _standard_retry(settings)
            new_id = queue.retry(d, job_id, drop=drop, updates=updates)
        finally:
            d.close()
        if new_id is None:
            raise HTTPException(409, "only a failed or cancelled job can be retried")
        worker.notify()
        broadcaster.publish({"type": "queue"})
        return {"job_id": new_id}

    @app.patch("/jobs/{job_id}")
    def patch_job(job_id: int, body: JobPatch):
        """Change one queued video's settings. Never touches any other job."""
        d = db()
        try:
            row = d.get_job(job_id)
            if row is None:
                raise HTTPException(404, "no such job")
            if row["status"] != "queued":
                raise HTTPException(409, "that video has already started — cancel it first")
            if row["type"] != "process":
                raise HTTPException(409, "only video jobs have these settings")
            current = json.loads(row["payload"]) if row["payload"] else {}
            keep = {k: current[k] for k in ("url", "force") if k in current}
            payload = _process_options(body, {**current, **keep}, data_dir=data_dir)
            if getattr(body, "then", None):
                _pin_then(d, payload, data_dir)
            queue.update_settings(d, job_id, payload)
        finally:
            d.close()
        broadcaster.publish({"type": "queue"})
        return {"ok": True}

    @app.delete("/jobs/{job_id}")
    def delete_job(job_id: int):
        """Drop a waiting job. Any video already downloaded for it stays on
        disk — Settings > Storage owns file cleanup, not the queue."""
        d = db()
        try:
            row = d.get_job(job_id)
            if row is None:
                raise HTTPException(404, "no such job")
            if row["status"] == "running":
                raise HTTPException(409, "that video is processing — cancel it instead")
            d.conn.execute("DELETE FROM jobs WHERE id = ?", (job_id,))
            d.conn.commit()
        finally:
            d.close()
        broadcaster.publish({"type": "queue"})
        return {"deleted": job_id}

    @app.post("/queue/clear")
    def clear_queue(body: dict):
        what = str(body.get("what", "completed"))
        d = db()
        try:
            removed = queue.clear(d, what)
        except ValueError as e:
            raise HTTPException(400, str(e))
        finally:
            d.close()
        broadcaster.publish({"type": "queue"})
        return {"deleted": removed}

    @app.post("/jobs/batch")
    def create_jobs_batch(body: BatchJobIn):
        """Queue a staged list, each video carrying its own settings.

        Deliberately tolerant: one unreadable link in a list of twelve reports
        itself and the other eleven are still queued. Failing the whole batch
        would mean re-staging the good ones."""
        from sources.dispatch import identify

        created: list[dict] = []
        skipped: list[dict] = []
        d = db()
        try:
            for item in body.items:
                url = item.url.strip()
                if not url:
                    continue
                # Pasting a block of text is how this box gets used, so a
                # stray line that isn't a link at all is an ordinary mistake —
                # catch it here rather than an hour later in the pipeline.
                # Only obvious non-links are refused: channel and live pages
                # have no video id either, and the single-URL path has always
                # accepted them, so URL-shaped input still goes through.
                if not (url.startswith("http://") or url.startswith("https://")
                        or url.startswith("local:")):
                    skipped.append({"url": url, "reason": "unrecognized"})
                    continue
                try:
                    _, vid = identify(url)
                except Exception as e:
                    skipped.append({"url": url, "reason": "unrecognized", "detail": str(e)[:200]})
                    continue
                if vid and not item.force:
                    # As POST /jobs: Longform output of a processed video is
                    # the normal case, and Shorts of a Longform-only one too.
                    if not item.longform and d.shorts_made(vid):
                        skipped.append({"url": url, "reason": "already_processed", "video_id": vid})
                        continue
                    if queue.duplicate_of(d, vid) is not None:
                        skipped.append({"url": url, "reason": "already_queued", "video_id": vid})
                        continue
                # Enforced here as well as in the UI: the cap is a real limit,
                # not a disabled button. Reported per item so the videos that
                # do fit are still queued.
                if queue.capacity(d) <= 0:
                    skipped.append({"url": url, "reason": "queue_full"})
                    continue
                # Same builder as POST /jobs and PATCH, so this row's options
                # get the identical clamps and filter validation.
                try:
                    payload = _process_options(item, {"url": url, "force": item.force}, data_dir=data_dir)
                    _pin_then(d, payload, data_dir)
                except HTTPException as e:
                    skipped.append({"url": url, "reason": "bad_option", "detail": str(e.detail)[:200]})
                    continue
                if not item.longform:
                    payload.update(automation.made_again(d, vid))
                job_id = d.add_job("process", json.dumps(payload), video_id=vid or "")
                created.append({"url": url, "job_id": job_id, "video_id": vid or ""})
        finally:
            d.close()
        if created:
            worker.notify()  # no-op while stopped; wakes it if already running
        broadcaster.publish({"type": "queue"})
        return {"created": created, "skipped": skipped}

    @app.get("/jobs/{job_id}/log")
    def job_log(job_id: int, tail: int = 300):
        """The run's own log. The in-memory ring only holds minutes, which is
        no help for a batch that failed at 3am."""
        d = db()
        try:
            row = d.get_job(job_id)
        finally:
            d.close()
        if row is None:
            raise HTTPException(404, "no such job")
        path = Path(row["log_path"]) if row["log_path"] else None
        if path is None or not path.exists():
            return {"log": "", "missing": True}
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except Exception as e:
            raise HTTPException(500, f"could not read the log: {e}")
        return {"log": "\n".join(lines[-max(1, tail):]), "missing": False}

    @app.post("/cancel")
    def cancel_processing(body: CancelIn):
        """Cancel the in-flight processing of a video. Cooperative — the
        pipeline stops at its next stage boundary (or aborts the download)."""
        from core import cancel
        from sources.dispatch import identify

        vid = body.video_id
        if not vid and body.url:
            _, vid = identify(body.url)
        if not vid:
            raise HTTPException(400, "provide video_id or a resolvable url")
        cancel.request_cancel(vid)
        return {"cancelling": vid}

    def _log_feedback(d: StateDB, row, action: str, extra: dict | None = None) -> None:
        """Append a learning signal for creator preference learning (which
        clip styles this creator's user keeps, edits, exports). Snapshot the
        clip's stats — the clip row itself may be deleted later. Best-effort:
        a logging failure must never fail the user's actual request."""
        try:
            from core.state import _now

            v = d.conn.execute(
                "SELECT creator_id FROM videos WHERE video_id = ?", (row["video_id"],)
            ).fetchone()
            meta = {
                "score": row["score"],
                "scores": json.loads(row["scores"]) if row["scores"] else None,
                "duration": round(row["end_s"] - row["start_s"], 1),
                **(extra or {}),
            }
            d.conn.execute(
                "INSERT INTO clip_feedback (creator_id, clip_id, action, clip_meta, created_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (v["creator_id"] if v else None, row["id"], action, json.dumps(meta), _now()),
            )
            d.conn.commit()
        except Exception:
            pass  # an audit row is not worth failing the request over

    @app.get("/storage")
    def storage():
        """Where the disk went, and how much of it is safe to reclaim."""
        from core import housekeeping

        d = db()
        try:
            found = housekeeping.survey(d, data_dir)
        finally:
            d.close()
        found.pop("_groups", None)  # Paths aren't JSON, and the UI doesn't need them
        return found

    @app.get("/storage/videos")
    def storage_videos():
        """What each processed video costs on disk, biggest first.

        The cleanup above only removes leftovers — it deliberately never
        touches a source or clip the library knows about, which on a real
        library is a rounding error next to the sources themselves. Deleting
        individual clips does not help either: it frees the clip file and
        leaves the multi-gigabyte source behind.

        So this lists the actual cost per video, and the UI pairs it with
        DELETE /videos/{id}, which removes the clips, the source, the
        transcript and the rows together.
        """
        def total(paths) -> int:
            out = 0
            for p in paths:
                try:
                    if p.is_file():
                        out += p.stat().st_size
                except OSError:
                    pass  # vanished under us; it costs nothing either way
            return out

        d = db()
        try:
            rows = d.conn.execute(
                "SELECT v.video_id, v.title, v.channel_name, v.created_at,"
                "       COUNT(c.id) AS clips"
                "  FROM videos v LEFT JOIN clips c ON c.video_id = v.video_id"
                " GROUP BY v.video_id"
            ).fetchall()
        finally:
            d.close()

        downloads, transcripts, clips_root = (
            data_dir / "downloads", data_dir / "transcripts", data_dir / "clips"
        )
        out = []
        for r in rows:
            vid = r["video_id"]
            source = total(
                p for p in downloads.iterdir()
                if p.is_file() and p.name.startswith(f"{vid}.")
            ) if downloads.is_dir() else 0
            transcript = total([transcripts / f"{vid}.json"])
            clip_bytes = 0
            if clips_root.is_dir():
                for creator in clips_root.iterdir():
                    if not creator.is_dir():
                        continue
                    for folder in creator.iterdir():
                        # Clip folders are named "<title> [<video_id>]".
                        if folder.is_dir() and folder.name.endswith(f"[{vid}]"):
                            clip_bytes += total(folder.rglob("*"))
            out.append({
                "video_id": vid,
                "title": r["title"] or vid,
                "channel": r["channel_name"] or "",
                "created_at": r["created_at"],
                "clips": r["clips"],
                "source_bytes": source,
                "transcript_bytes": transcript,
                "clip_bytes": clip_bytes,
                "total_bytes": source + transcript + clip_bytes,
            })
        out.sort(key=lambda v: -v["total_bytes"])
        return {"videos": out, "total_bytes": sum(v["total_bytes"] for v in out)}

    @app.post("/storage/cleanup")
    def storage_cleanup():
        """Delete leftovers from failed renders, interrupted downloads and
        old previews. Never removes a clip or a source the library still
        references."""
        from core import housekeeping

        d = db()
        try:
            result = housekeeping.clean(d, data_dir)
        finally:
            d.close()
        print(f"  Housekeeping: freed {result['bytes_freed']/1e9:.2f} GB "
              f"across {result['files_removed']} file(s)")
        return result

    @app.delete("/videos/{video_id}")
    def delete_video(video_id: str):
        """Delete a video: its download, transcript, clip files, and all its
        database rows. Only blocked if the video is ACTIVELY processing right
        now (not merely stuck in an in-progress status from a past crash)."""
        from core import cancel

        # This id comes off the URL and is then used to unlink files. A path
        # parameter cannot contain "/" — the route would not match — but it
        # CAN contain "\", which traverses just as well on Windows, and the
        # transcript line below is an unlink(). Real ids are the platform's
        # own (tw_2814378156, grMkMHCx9Bo, local_a7266e1b1a02), so requiring
        # a plain name costs nothing.
        if safe_name(video_id) is None:
            raise HTTPException(400, "invalid video id")

        if cancel.active_video() == video_id:
            raise HTTPException(409, "video is processing right now — cancel it first")

        # Remove files: download, transcript, and the clip folder.
        #
        # Everything below is chosen by LISTING a folder and comparing names,
        # never by building a path out of the id. That matters because these
        # are unlinks and an rmtree: a path assembled from a parameter is one
        # missed check away from deleting something else, whereas a path taken
        # from a directory listing is, by construction, a thing that is in
        # that directory.
        downloads = data_dir / "downloads"
        if downloads.is_dir():
            for f in downloads.iterdir():
                # Mirrors the old glob("<id>.*") exactly. Not `f.stem == id`,
                # which would miss yt-dlp's intermediates ("<id>.f137.mp4",
                # "<id>.mp4.part") and quietly leave gigabytes behind.
                if f.is_file() and f.name.startswith(f"{video_id}."):
                    _unlink_best_effort(f, data_dir)

        transcripts = data_dir / "transcripts"
        if transcripts.is_dir():
            for f in transcripts.iterdir():
                if f.is_file() and f.name == f"{video_id}.json":
                    _unlink_best_effort(f, data_dir)

        # Whose voice is whose in it (analysis/voice_turns.py).
        voice_profiles = data_dir / "voice_profiles"
        if voice_profiles.is_dir():
            for f in voice_profiles.iterdir():
                if f.is_file() and f.name == f"{video_id}.json":
                    _unlink_best_effort(f, data_dir)

        clips_root = data_dir / "clips"
        if clips_root.is_dir():
            for creator_dir in clips_root.iterdir():
                if not creator_dir.is_dir():
                    continue
                for clip_dir in creator_dir.iterdir():
                    # Folders are named "<title> [<video_id>]".
                    if clip_dir.is_dir() and clip_dir.name.endswith(f"[{video_id}]"):
                        shutil.rmtree(clip_dir, ignore_errors=True)

        d = db()
        try:
            d.delete_video(video_id)
        finally:
            d.close()
        return {"deleted": video_id}

    @app.delete("/clips/{clip_id}")
    def delete_clip(clip_id: int):
        """Delete ONE clip — its file, its editor preview, and its rows —
        so the creator can cull clips they won't post and reclaim the space.
        The video and every other clip are untouched."""
        from core.remake import file_in_use

        d = db()
        try:
            path = d.delete_clip(clip_id)
            # Two clips can share one file: a run names a clip's file by its
            # whole seconds, so a window with the same whole-second start and
            # end was written over an older clip's. The other one keeps it.
            shared = path is not None and file_in_use(d, path)
        finally:
            d.close()
        if path is None:
            raise HTTPException(404, "no such clip")
        freed = 0
        clip_file = Path(path)
        # Only delete inside our own data dir — never follow a stray path out.
        if not shared and clip_file.exists() and data_dir in clip_file.resolve().parents:
            size = clip_file.stat().st_size
            if _unlink_best_effort(clip_file, data_dir):
                freed = size
        _unlink_best_effort(data_dir / "previews" / f"clip_{clip_id}.mp4", data_dir)
        return {"deleted": clip_id, "bytes_freed": freed}

    @app.websocket("/ws")
    async def ws(socket: WebSocket):
        await socket.accept()
        queue = broadcaster.subscribe()
        try:
            while True:
                event = await queue.get()
                await socket.send_json(event)
        except WebSocketDisconnect:
            pass  # the browser closed the tab; the finally below cleans up
        finally:
            broadcaster.unsubscribe(queue)

    # ---- videos + clips ------------------------------------------------------

    @app.get("/videos")
    def videos():
        d = db()
        try:
            rows = d.conn.execute(
                """SELECT v.*, COUNT(c.id) AS clip_count, cr.display_name AS creator_name
                   FROM videos v
                   LEFT JOIN clips c ON c.video_id = v.video_id
                   LEFT JOIN creators cr ON cr.creator_id = v.creator_id
                   GROUP BY v.video_id ORDER BY v.created_at DESC"""
            ).fetchall()
            # `outcome` is stored as JSON (why this run produced the clips it
            # did). Decoded here rather than in the UI, the same way clips
            # decode their scores/render_opts at this boundary.
            out = []
            for r in rows:
                v = dict(r)
                raw = v.get("outcome")
                try:
                    v["outcome"] = json.loads(raw) if raw else None
                except (ValueError, TypeError):
                    v["outcome"] = None
                out.append(v)
            return out
        finally:
            d.close()

    @app.get("/videos/{video_id}/clips")
    def clips_for_video(video_id: str):
        d = db()
        try:
            return _with_editor_exports([_clip_json(r) for r in d.clips_for_video(video_id)], data_dir)
        finally:
            d.close()

    # ---- make clips again (#190, core/remake.py) ---------------------------
    #
    # The Library's "Make clips again…": the video's clips made again with
    # new settings, from its download or its link, with no need to add it
    # again. Contract: docs/editor-suite/api/step2-remake.md.

    _GONE = {
        "file": "This video's file isn't in Clips Kitty any more, so its clips can't be made again. "
                "Add the file again.",
        "link": "Clips Kitty no longer has this video's download or a link to it, so its clips can't "
                "be made again. Add the video again.",
    }

    def _video_row(d: StateDB, video_id: str):
        row = d.conn.execute("SELECT video_id FROM videos WHERE video_id = ?", (video_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "no such video")
        return row

    @app.get("/videos/{video_id}/remake")
    def remake_preview(video_id: str):
        """What a Make clips again of this video starts from: the last run's
        options, whether its source can be used, how many of its clips would
        be replaced and kept (and why), and whether it can be queued now."""
        from core import remake

        d = db()
        try:
            _video_row(d, video_id)
            options, from_job = remake.last_options(d, video_id)
            src = remake.source(d, video_id, data_dir / "downloads")
            lane = _lane_clips()
            judged = remake.classify(d, video_id, busy=lane, data_dir=data_dir)
            live = d.job_for_video(video_id, queue.LIVE)
            busy = remake.busy_clips(d, video_id, lane)
            full = queue.capacity(d) <= 0
        finally:
            d.close()
        if live is not None:
            blocked = "running" if live["status"] == "running" else "queued"
        elif not src["usable"]:
            blocked = "source_gone"
        elif busy:
            blocked = "busy"
        elif full:
            blocked = "queue_full"
        else:
            blocked = None
        return {
            "video_id": video_id,
            "options": options,
            "from_job": from_job,
            "source": {k: src[k] for k in ("kind", "downloaded", "link", "usable")},
            "counts": remake.counts(judged),
            "clips": judged,
            "queued_job": {"job_id": live["id"], "status": live["status"]} if live is not None else None,
            "blocked": blocked,
        }

    @app.post("/videos/{video_id}/remake")
    def remake_video(video_id: str, body: RemakeIn):
        """Queue the video's clips to be made again with these options. A
        process job like any other (forced, as Process again is), plus
        `replace_untouched`: once it has made its clips, the old ones nobody
        used are replaced. Checked as POST /jobs checks its options."""
        from core import remake

        if body.longform:
            raise HTTPException(400, "Make clips again makes the 9:16 clips again, so Longform can't be on "
                                     "here. Turn Longform off, or add the video again for 16:9 clips.")
        d = db()
        try:
            _video_row(d, video_id)
            src = remake.source(d, video_id, data_dir / "downloads")
            if not src["usable"]:
                raise HTTPException(400, _GONE[src["kind"]])
            payload = _process_options(body, {"url": src["url"], "force": True}, data_dir=data_dir)
            _pin_then(d, payload, data_dir)
            payload["replace_untouched"] = True
            payload.update(automation.made_again(d, video_id))      # a campaign's clips keep their "Ad"
            if queue.duplicate_of(d, video_id) is not None:
                raise HTTPException(409, "This video is already waiting or being made. Let that finish "
                                         "first, or remove it from the queue.")
            # Not while a clip of it is being published or exported: its file
            # moves as the run starts (core/remake.py busy_clips).
            if remake.busy_clips(d, video_id, _lane_clips()):
                raise HTTPException(409, remake.BUSY)
            if queue.capacity(d) <= 0:
                raise HTTPException(
                    409,
                    f"the queue is full ({queue.MAX_ACTIVE} videos) — let one finish or remove one first",
                )
            job_id = d.add_job("process", json.dumps(payload), video_id=video_id)
        finally:
            d.close()
        worker.notify()
        broadcaster.publish({"type": "queue"})
        return {"job_id": job_id, "video_id": video_id}

    @app.patch("/clips/{clip_id}")
    def patch_clip(clip_id: int, body: ClipPatch):
        # Held from before it reads the clip until its change is saved:
        # Make clips again can't delete it or make it again meanwhile
        # (core/in_use.py), so a new title is never lost.
        with in_use.holding([clip_id]):
            return _patch_clip(clip_id, body)

    def _patch_clip(clip_id: int, body: ClipPatch):
        d = db()
        try:
            row = d.get_clip(clip_id)
            if row is None:
                raise HTTPException(404, "no such clip")
            fields = {}
            if body.title is not None:
                fields["title"] = body.title.strip()[:100]
            if body.description is not None:
                fields["description"] = body.description.strip()
            if body.hashtags is not None:
                fields["hashtags"] = json.dumps(body.hashtags)
            # The clip's star, set by hand. Starring again keeps the first time,
            # and it is not logged as feedback: only a real export says "keep
            # this style".
            from core.state import _now

            if body.exported is False:
                fields["exported_at"] = ""
            elif body.exported and not row["exported_at"]:
                fields["exported_at"] = _now()
            if body.suggestion is not None:
                fields["scores"] = _suggestion_state(row, body.suggestion)
            # A person changed the clip's words: Make clips again keeps it
            # (core/remake.py). The same words saved again change nothing.
            if (("title" in fields and fields["title"] != (row["title"] or ""))
                    or ("description" in fields and fields["description"] != (row["description"] or ""))
                    or (body.hashtags is not None and body.hashtags != _hashtag_list(row["hashtags"]))):
                fields["edited_at"] = _now()
            if fields:
                d.set_clip(clip_id, **fields)
            return _clip_json(d.get_clip(clip_id))
        finally:
            d.close()

    def _clip_language(row) -> str:
        """The language a clip's captions are burned in (the rerender's
        detected_language); English when it cannot be told."""
        try:
            from transcription.transcriber import detected_language

            return detected_language(row["video_id"], data_dir / "transcripts")
        except Exception:
            return "en"

    def _clip_captions(row, as_burned: bool = False) -> list[dict]:
        """Current caption lines for a clip: the user-corrected override when
        one exists, otherwise regenerated from the transcript.

        `as_burned` is for a caller that will SAVE the lines it is given (the
        AI edit). On a clip with the second speaker's colour on, the render
        ends a line where the speaker changes; saved lines keep their
        grouping and are coloured whole, so saving the plain grouping would
        put two people's words in one caption and one colour."""
        opts = json.loads(row["render_opts"]) if row["render_opts"] else {}
        if opts.get("caption_lines"):
            return opts["caption_lines"]

        from core.models import ClipCandidate, Segment
        from video.captions import DEFAULT_STYLE, build_caption_lines, line_fit

        transcript_path = data_dir / "transcripts" / f"{row['video_id']}.json"
        if not transcript_path.exists():
            return []
        transcript = json.loads(transcript_path.read_text(encoding="utf-8"))
        segments = [Segment(**s) for s in transcript["segments"]]
        candidate = ClipCandidate(start=row["start_s"], end=row["end_s"], score=row["score"])
        words = opts.get("caption_style", {}).get(
            "words_per_caption", DEFAULT_STYLE["words_per_caption"]
        )
        # One line per caption, in the box the burn and the editor's titles
        # draw it in (the render's style, canvas and language).
        fit = line_fit(opts.get("caption_style") or (config.get("clips") or {}).get("caption_style"),
                       (1920, 1080) if opts.get("profile") else (1080, 1920), _clip_language(row))
        if as_burned:
            from core.pipeline import _wants_second_speaker
            from video.captions import paint_turns

            if _wants_second_speaker(config, opts):
                said = paint_turns(opts.get("speaker_turns"), opts.get("speaker_edits"))
                # Who says a line is worked out afresh at every render.
                return [
                    {k: v for k, v in line.items() if k != "speaker"}
                    for line in build_caption_lines(segments, candidate, words, said, fit=fit)
                ]
        return build_caption_lines(segments, candidate, words, fit=fit)

    @app.get("/clips/{clip_id}/captions")
    def get_captions(clip_id: int):
        d = db()
        try:
            row = d.get_clip(clip_id)
        finally:
            d.close()
        if row is None:
            raise HTTPException(404, "no such clip")
        return {"lines": _clip_captions(row)}

    @app.put("/clips/{clip_id}/captions")
    def put_captions(clip_id: int, body: CaptionsIn):
        """Save corrected caption text and queue a re-render burning it in."""
        # Held until its render job is queued (core/in_use.py).
        with in_use.holding([clip_id]):
            return _put_captions(clip_id, body)

    def _put_captions(clip_id: int, body: CaptionsIn):
        d = db()
        try:
            row = d.get_clip(clip_id)
            if row is None:
                raise HTTPException(404, "no such clip")
            lines = [
                {"start": float(l["start"]), "end": float(l["end"]), "text": str(l.get("text", ""))}
                for l in body.lines
                if "start" in l and "end" in l
            ]
            # A render from the clip's own settings, as Apply's (K2, E5).
            project_edits_kept(d, clip_id, body.replace_project_edits)
            payload = {"clip_id": clip_id, "render_opts": {"caption_lines": lines}}
            if body.replace_project_edits:
                payload["replace_project_edits"] = True     # the person chose to (jobs.py)
            job_id = d.add_job("render", json.dumps(payload))
            # The typed lines are only in the job until its render works:
            # Make clips again keeps the clip meanwhile, and after (StateDB.mark_edited).
            d.mark_edited(clip_id)
            _log_feedback(d, row, "captions_edited")
        finally:
            d.close()
        worker.notify()
        return {"job_id": job_id}

    @app.post("/clips/{clip_id}/tighten")
    def tighten_clip(clip_id: int, body: TightenIn):
        """Propose cuts removing dead air and filler words. Returns keep
        ranges for the editor to draw — nothing is rendered or saved."""
        from analysis import tighten

        d = db()
        try:
            row = d.get_clip(clip_id)
            if row is None:
                raise HTTPException(404, "no such clip")
        finally:
            d.close()

        path = Path(row["path"]) if row["path"] else None
        if path is None or not path.exists():
            raise HTTPException(404, "clip file missing")

        # Word timings for this clip's window, made clip-relative.
        words: list[dict] = []
        tpath = data_dir / "transcripts" / f"{row['video_id']}.json"
        if tpath.exists():
            transcript = json.loads(tpath.read_text(encoding="utf-8"))
            for seg in transcript["segments"]:
                for w in seg.get("words") or []:
                    if w["end"] > row["start_s"] and w["start"] < row["end_s"]:
                        words.append({
                            "start": w["start"] - row["start_s"],
                            "end": w["end"] - row["start_s"],
                            "word": w.get("word", ""),
                        })

        return tighten.propose(
            path,
            words,
            duration=float(row["end_s"]) - float(row["start_s"]),
            drop_silence=body.silence,
            drop_fillers=body.fillers,
        )

    @app.post("/clips/{clip_id}/ai-edit")
    def ai_edit(clip_id: int, body: AiEditIn):
        """Chat-driven editing: plain language in, validated edit + re-render out."""
        # Held while the AI works out the edit, until its render job is
        # queued: Make clips again can't delete the clip meanwhile.
        with in_use.holding([clip_id]):
            return _ai_edit(clip_id, body)

    def _ai_edit(clip_id: int, body: AiEditIn):
        from analysis.clip_edit import interpret_edit
        from core.pipeline import _with_usable_model
        from llm.registry import create_backend

        d = db()
        try:
            row = d.get_clip(clip_id)
            if row is None:
                raise HTTPException(404, "no such clip")
            project_edits_kept(d, clip_id, body.replace_project_edits)

            opts = json.loads(row["render_opts"]) if row["render_opts"] else {}
            caption_lines = _clip_captions(row, as_burned=True)
            transcript_path = data_dir / "transcripts" / f"{row['video_id']}.json"
            source_duration = 0.0
            if transcript_path.exists():
                transcript = json.loads(transcript_path.read_text(encoding="utf-8"))
                if transcript["segments"]:
                    source_duration = float(transcript["segments"][-1]["end"])

            clip_state = {
                "start": row["start_s"],
                "end": row["end_s"],
                "duration": round(row["end_s"] - row["start_s"], 1),
                "crop": opts.get("crop", "track"),
                "captions_enabled": opts.get("captions", opts.get("job_captions", True)),
                "caption_style": opts.get("caption_style", {}),
            }

            result = interpret_edit(
                body.message,
                clip_state=clip_state,
                caption_lines=caption_lines,
                source_duration=source_duration,
                llm=create_backend(_with_usable_model(config["llm"])),  # one that's installed (#118)
            )

            job_id = None
            if result["needs_render"]:
                payload: dict = {"clip_id": clip_id}
                if result["start"] is not None:
                    payload["start"] = result["start"]
                if result["end"] is not None:
                    payload["end"] = result["end"]
                if result["render_opts"]:
                    payload["render_opts"] = result["render_opts"]
                if body.replace_project_edits:
                    payload["replace_project_edits"] = True     # the person chose to (jobs.py)
                job_id = d.add_job("render", json.dumps(payload))
                d.mark_edited(clip_id)   # Make clips again keeps it, the render failing too
                _log_feedback(
                    d, row,
                    "timestamps_adjusted"
                    if (result["start"] is not None or result["end"] is not None)
                    else "rerendered",
                )
        finally:
            d.close()

        if job_id is not None:
            worker.notify()
        return {"reply": result["reply"], "job_id": job_id}

    @app.post("/clips/{clip_id}/render")
    def rerender_clip(clip_id: int, body: RenderIn):
        # Held until its render job is queued (core/in_use.py).
        with in_use.holding([clip_id]):
            return _rerender_clip(clip_id, body)

    def _rerender_clip(clip_id: int, body: RenderIn):
        d = db()
        try:
            row = d.get_clip(clip_id)
            if row is None:
                raise HTTPException(404, "no such clip")
            project_edits_kept(d, clip_id, body.replace_project_edits)
            payload = {"clip_id": clip_id}
            if body.start is not None:
                payload["start"] = body.start
            if body.end is not None:
                payload["end"] = body.end
            if body.render_opts:
                payload["render_opts"] = _clean_render_gaming(dict(body.render_opts))
            if body.suggestions is not None:
                payload["suggestions"] = used_suggestions(body.suggestions)
            if body.replace_project_edits:
                payload["replace_project_edits"] = True     # the person chose to (jobs.py)
            job_id = d.add_job("render", json.dumps(payload))
            d.mark_edited(clip_id)   # Make clips again keeps it, the render failing too
            _log_feedback(
                d, row,
                "timestamps_adjusted"
                if (body.start is not None or body.end is not None)
                else "rerendered",
            )
        finally:
            d.close()
        worker.notify()
        return {"job_id": job_id}

    @app.post("/clips/{clip_id}/preview")
    def preview_clip(clip_id: int, body: PreviewIn):
        """Render this clip with every pending edit applied — into a preview
        file, through the REAL render path (face tracking, letterbox,
        captions, hook, music, speed), so the preview's framing and zoom are
        exactly what Apply will produce. Slower than a rough draft, but
        what you see is what you export."""
        # Held while its draft is made (core/in_use.py): a person is working
        # on this clip, so Make clips again keeps it meanwhile.
        # A request thread, beside the video being processed: that video's
        # Cancel must not stop this draft partway (#364).
        with in_use.holding([clip_id]), cancel.not_the_active_video():
            return _preview_clip(clip_id, body)

    def _preview_clip(clip_id: int, body: PreviewIn):
        d = db()
        try:
            row = d.get_clip(clip_id)
        finally:
            d.close()
        if row is None:
            raise HTTPException(404, "no such clip")
        source = data_dir / "downloads" / f"{row['video_id']}.mp4"
        if not source.exists():
            raise HTTPException(404, "source video missing — cannot preview-render")

        segments = []
        tpath = data_dir / "transcripts" / f"{row['video_id']}.json"
        if tpath.exists():
            from core.models import Segment

            tdata = json.loads(tpath.read_text(encoding="utf-8"))
            segments = [Segment(**s) for s in tdata["segments"]]

        from core.models import ClipCandidate
        from core.pipeline import _render_files

        opts = json.loads(row["render_opts"]) if row["render_opts"] else {}
        opts["edit"] = body.edit  # pending edit (None = cleared)
        if body.caption_lines is not None:
            opts["caption_lines"] = body.caption_lines
        if body.crop:
            opts["crop"] = body.crop
        if body.caption_style:
            opts["caption_style"] = {**(opts.get("caption_style") or {}), **body.caption_style}
        if body.watermark is not None:
            # {} clears the watermark for this clip; a dict sets it.
            opts["watermark"] = body.watermark or None
        if body.normalize_audio is not None:
            opts["normalize_audio"] = body.normalize_audio
        if body.gaming_off:
            opts["gaming"] = None
        elif body.gaming is not None:
            opts["gaming"] = _clean_render_gaming({"gaming": body.gaming})["gaming"]
        if body.speaker_edits is not None:
            opts["speaker_edits"] = body.speaker_edits
        if body.captions is not None:
            opts["captions"] = body.captions

        candidate = ClipCandidate(
            start=row["start_s"], end=row["end_s"],
            score=row["score"] or 0, hook=row["hook"] or "",
        )
        prev_dir = data_dir / "previews"
        prev_dir.mkdir(parents=True, exist_ok=True)
        # clip_id is a number, so this is always inside previews/; checked as
        # a path all the same, since the file is overwritten in place below.
        named = os.path.normpath(os.path.join(prev_dir, f"clip_{int(clip_id)}.mp4"))
        if not named.startswith(os.path.join(os.path.normpath(prev_dir), "")):
            raise HTTPException(400, "not a clip")
        out = Path(named)
        try:
            from transcription.transcriber import detected_language

            content_lang = detected_language(row["video_id"], data_dir / "transcripts")
            rendered, _ = _render_files(
                source, candidate, segments, prev_dir, config, opts, content_lang
            )
            # The last preview may still be playing in the editor: Windows
            # refuses deleting or renaming over it (#137), so put the new one
            # in its place the way the end card does.
            from video.outro import _replace_with_retry

            if not _replace_with_retry(rendered, out, label="Preview"):
                raise RuntimeError(f"{out.name} is open elsewhere and could not be written")
            # Moved into place, or written into it with the old draft still
            # playing: what is left is scratch, and on Windows deleting a file
            # something still holds raises, which would fail a good preview.
            discard(rendered)
        except Exception as e:
            raise HTTPException(500, f"preview render failed: {str(e)[:400]}")
        import time as _time

        return {"url": f"/media/preview/{clip_id}?v={int(_time.time())}"}

    def _video_frame(at: float, url: str, path: str) -> Path:
        """A frame of a video that hasn't been processed yet (a link or a file
        on this computer), cached (sources/preview_frames.py)."""
        from sources import preview_frames

        cache = data_dir / "previews" / "source_frames"
        try:
            if path:
                picked = picked_file(path, _VIDEO_SUFFIXES)
                if picked is None:
                    raise HTTPException(400, "not a video file on this computer")
                return preview_frames.frame(cache, at, path=picked[0])
            if url:
                return preview_frames.frame(cache, at, url=url.strip())
            raise HTTPException(400, "give a url or a path")
        except preview_frames.NotFrameable as e:
            raise HTTPException(422, str(e)) from e

    def _people(image: Path) -> dict:
        """Everyone on a frame, for the layout editor's face check. The person
        detector runs here only when the editor asks."""
        try:
            from gaming import detect
        except ImportError as e:              # a build without the vision stack
            raise HTTPException(503, "person detection isn't available in this build") from e
        return detect.people_on(image, config["tracking"]["detector"])

    @app.get("/sources/frame")
    def source_frame(at: float = 0.5, url: str = "", path: str = ""):
        """A frame of a video that hasn't been processed yet, `at` (0-1) of the
        way through: a YouTube/Twitch/Kick link (nothing is downloaded) or a
        file on this computer. For setting up a Gaming / Reaction layout on the
        real picture before processing."""
        out = _video_frame(at, url, path)
        return FileResponse(out, media_type="image/jpeg", headers={"Cache-Control": "no-store"})

    @app.get("/sources/people")
    def source_people(at: float = 0.5, url: str = "", path: str = ""):
        """Who is on that frame, and where their heads are (normalized)."""
        return _people(_video_frame(at, url, path))

    def _panels(frames: list) -> list:
        """The stream's solid panels (a black chat bar, a splits timer) on
        these frames, which the game crop keeps out (gaming/panels.py)."""
        try:
            from gaming import panels
        except ImportError:
            return []
        return panels.panels_in_images(frames)

    @app.get("/sources/suggest")
    def source_suggest(url: str = "", path: str = ""):
        """A starting webcam box for the layout editor, from frames spread over
        the video: the same person in the same place, inside an overlay's own
        border (gaming/detect.suggest_cam). None when there isn't a clear one;
        the webcam is then found by who is talking, when processing. With it,
        the stream's solid panels."""
        frames = [_video_frame(at, url, path) for at in (0.1, 0.3, 0.5, 0.7, 0.9)]
        try:
            from gaming import detect
        except ImportError:
            return {"cam": None, "panels": []}
        return {"cam": detect.suggest_cam(frames, config["tracking"]["detector"]), "panels": _panels(frames)}

    SETUP_FRAMES = (0.1, 0.3, 0.5, 0.7, 0.9)   # the editor's five frames, spread over the video

    def _snap(frames: list, box: str) -> dict:
        """A drawn webcam box snapped onto the overlay's own border, over the
        editor's frames (gaming/detect.snap_details)."""
        try:
            parts = [float(v) for v in box.split(",")]
        except ValueError as e:
            raise HTTPException(400, "box must be x,y,w,h") from e
        from core.modes import _unit_box

        unit = _unit_box(parts)
        if unit is None:
            raise HTTPException(400, "box must be x,y,w,h within the frame")
        try:
            import cv2

            from gaming import detect
        except ImportError as e:
            raise HTTPException(503, "border snapping isn't available in this build") from e
        stills = []
        for f in frames:
            img = cv2.imread(str(f), cv2.IMREAD_GRAYSCALE)
            if img is not None:
                h, w = img.shape[:2]        # ultralytics' own cv2.imread adds a third, of 1
                img = img.reshape(h, w)
                stills.append(cv2.resize(img, (detect.STILLS_WIDTH, round(h * detect.STILLS_WIDTH / w))))
        snapped, bordered = detect.snap_details(tuple(unit), stills)
        return {"box": [round(v, 4) for v in snapped], "bordered": bordered}

    @app.get("/sources/snap")
    def source_snap(box: str, url: str = "", path: str = ""):
        """A webcam box drawn in the layout editor, snapped to its border."""
        return _snap([_video_frame(at, url, path) for at in SETUP_FRAMES], box)

    def _clip_frame(clip_id: int, at: float) -> Path:
        """A frame of a clip's SOURCE video, `at` (0-1) of the way through the
        clip, cached."""
        import subprocess as sp

        d = db()
        try:
            row = d.get_clip(clip_id)
        finally:
            d.close()
        if row is None:
            raise HTTPException(404, "no such clip")
        source = data_dir / "downloads" / f"{row['video_id']}.mp4"
        if not source.exists():
            raise HTTPException(404, "the source video is no longer on disk")
        start, end = float(row["start_s"]), float(row["end_s"])
        when = start + min(max(at, 0.0), 1.0) * max(0.0, end - start)
        # One file per moment, written aside and swapped in: the editor asks
        # for several frames at once, and one shared file was overwritten
        # while it was being served (a truncated image).
        from sources.preview_frames import made_once
        from video.colours import still

        def make(part: Path) -> None:
            r = sp.run(
                [ffmpeg(), "-y", "-v", "error", "-ss", f"{when:.2f}", "-i", str(source),
                 "-frames:v", "1", "-vf", still(source), "-q:v", "3", str(part)],
                capture_output=True, text=True,
            )
            if r.returncode != 0 or not part.exists():
                raise HTTPException(500, "could not read a frame from the source video")

        return made_once(data_dir / "previews", f"frame_{clip_id}_{round(when * 10)}.jpg", make)

    @app.get("/clips/{clip_id}/source-frame")
    def clip_source_frame(clip_id: int, at: float = 0.5):
        """A frame of the SOURCE video (not the rendered clip), `at` of the
        way through the clip, to draw the Gaming / Reaction webcam and game
        area on: the boxes are in the source's own layout."""
        return FileResponse(_clip_frame(clip_id, at), media_type="image/jpeg",
                            headers={"Cache-Control": "no-store"})

    @app.get("/clips/{clip_id}/snap")
    def clip_snap(clip_id: int, box: str):
        """A webcam box drawn for this clip, snapped to its border."""
        return _snap([_clip_frame(clip_id, at) for at in SETUP_FRAMES], box)

    @app.get("/clips/{clip_id}/panels")
    def clip_panels(clip_id: int):
        """The solid panels on the clip's source, over the editor's frames."""
        return {"panels": _panels([_clip_frame(clip_id, at) for at in SETUP_FRAMES])}

    @app.get("/clips/{clip_id}/people")
    def clip_people(clip_id: int, at: float = 0.5):
        """Who is on that frame of the clip's source, and where their heads are."""
        return _people(_clip_frame(clip_id, at))

    @app.get("/clips/{clip_id}/creator-gaming-layout")
    def get_creator_gaming_layout(clip_id: int):
        """The Gaming / Reaction layout remembered for this clip's creator."""
        d = db()
        try:
            row = d.get_clip(clip_id)
            if row is None:
                raise HTTPException(404, "no such clip")
            creator_id = d.creator_of_video(row["video_id"])
            layout = d.creator_gaming_layout(creator_id) if creator_id is not None else None
        finally:
            d.close()
        return {"creator_id": creator_id, "layout": layout}

    @app.put("/clips/{clip_id}/creator-gaming-layout")
    def put_creator_gaming_layout(clip_id: int, body: CreatorGamingLayoutIn):
        """Remember this layout for the clip's creator, so their next videos
        with Gaming / Reaction on start from it (null forgets it)."""
        # Held while it reads the clip and saves (core/in_use.py).
        with in_use.holding([clip_id]):
            return _put_creator_gaming_layout(clip_id, body)

    def _put_creator_gaming_layout(clip_id: int, body: CreatorGamingLayoutIn):
        from core.modes import clean_gaming

        layout = None
        if body.layout is not None:
            try:
                layout = {k: v for k, v in clean_gaming(body.layout).items() if k != "by"}
            except ValueError as e:
                raise HTTPException(400, str(e)) from e
        d = db()
        try:
            row = d.get_clip(clip_id)
            if row is None:
                raise HTTPException(404, "no such clip")
            creator_id = d.creator_of_video(row["video_id"])
            if creator_id is None:
                raise HTTPException(409, "This video isn't linked to a creator, so there is "
                                         "nobody to remember the layout for.")
            d.set_creator_gaming_layout(creator_id, layout)
        finally:
            d.close()
        return {"creator_id": creator_id, "layout": layout}

    @app.get("/media/preview/{clip_id}")
    def media_preview(clip_id: int):
        # Named from the clip's id as the database has it rather than from
        # the request's: the same number, but a path built from the request
        # is one code scanning has to take on trust.
        d = db()
        try:
            row = d.get_clip(clip_id)
        finally:
            d.close()
        if row is None:
            raise HTTPException(404, "no such clip")
        path = (data_dir / "previews" / f"clip_{int(row['id'])}.mp4").resolve()
        if not path.exists():
            raise HTTPException(404, "no draft preview")
        # Never from the cache: every draft of a clip is written to the same
        # file, so a cached one is the draft before (#147).
        return FileResponse(path, media_type="video/mp4", headers={"Cache-Control": "no-store"})

    @app.get("/clips/{clip_id}/words")
    def clip_words(clip_id: int):
        """Word-level Whisper timestamps within this clip (clip-relative
        seconds) — powers the editor's clickable transcript."""
        d = db()
        try:
            row = d.get_clip(clip_id)
        finally:
            d.close()
        if row is None:
            raise HTTPException(404, "no such clip")
        tpath = data_dir / "transcripts" / f"{row['video_id']}.json"
        if not tpath.exists():
            return {"words": []}
        from video.captions import clip_words as words_in_clip

        data = json.loads(tpath.read_text(encoding="utf-8"))
        every = (w for seg in data.get("segments", []) for w in seg.get("words") or [])
        return {"words": words_in_clip(every, row["start_s"], row["end_s"])}

    @app.get("/media/{clip_id}")
    def media(clip_id: int):
        d = db()
        try:
            row = d.get_clip(clip_id)
        finally:
            d.close()
        if row is None or not row["path"]:
            raise HTTPException(404, "no such clip")
        path = Path(row["path"]).resolve()
        if not path.exists() or data_dir not in path.parents:
            raise HTTPException(404, "clip file missing")
        # Never from the cache, like the frames: a clip's file can be written
        # again in place (an end card added later), and what the editor shows
        # must be the file as it is now (#147).
        return FileResponse(path, media_type="video/mp4", headers={"Cache-Control": "no-store"})

    # ---- multilingual publishing (separate pipeline; see multilingual/) ----

    @app.get("/languages")
    def list_languages():
        from multilingual.languages import LANGUAGES
        from video.captions import caption_font_for
        from voice import can_dub, dubbing_available

        return {
            "languages": [
                {
                    "code": c,
                    "name": n,
                    "native": nat,
                    # Whether a voice can speak it: the built-in ones, or the
                    # person's own voice app when one is chosen (voice/).
                    "can_dub": can_dub(data_dir, c),
                    # The font a burn would actually use — non-Latin scripts
                    # get swapped to one that has the glyphs. None means the
                    # clip's own caption font is fine. The editor preview
                    # needs this or it shows tofu boxes for Hindi/Thai/etc.
                    "caption_font": caption_font_for(c, None),
                }
                for c, (n, nat, _p) in LANGUAGES.items()
            ],
            # Dubbing needs a voice; everything else works without one.
            "dubbing_available": dubbing_available(data_dir),
        }

    @app.get("/voices")
    def list_voices(language: str):
        """Every dubbing voice available for a language, so the creator can
        choose one that matches the person on screen. Through the voice layer
        (voice/): the built-in voices, or the voices of the person's own
        voice app when one is chosen in Settings → Voice. `message` is a
        plain line when that app is closed."""
        from voice import voices as layer_voices

        got = layer_voices(data_dir, language)
        return {
            "voices": got["voices"],
            "default": got["default"],
            "engine": got["engine"],
            "message": got["message"],
        }

    @app.get("/voices/preview")
    def preview_voice(request: Request, language: str, voice: str | None = None):
        """A spoken sample of one voice. GET so the player can point at it
        directly — the app's CSP allows media from this API, not blobs."""
        from voice import VoiceError, paid_service, preview

        # Through the voice layer (voice/__init__.py preview): spoken IN the
        # language being auditioned, and written under previews/ by a name
        # that is never built from the raw `voice` parameter (a Piper voice's
        # name as resolve() validated it, any other voice's as a digest).
        # This older route has no session guard (the player points at it), so
        # it only reaches a voice app the person chose in Settings → Voice:
        # a voice of any other app is refused without contacting it.
        from voice import settings as voice_settings
        from voice.base import split

        owner = split(voice)[0]
        if owner not in ("", "piper", "kokoro") and owner != voice_settings.load(data_dir)["engine"]:
            raise HTTPException(400, "That voice belongs to a voice app that is not chosen in Settings.")
        # A paid voice's sample is a paid call. An <audio> tag on any web page
        # can point here with no CORS check, so such a voice is spoken only for
        # the app itself (its Settings player uses the guarded GET
        # /voice/preview); anyone else gets a plain refusal and nothing is sent.
        service = paid_service(data_dir, language, voice)
        if service == "openrouter" and not _from_app(request):
            raise HTTPException(403, "OpenRouter uses your own account, so its samples play only in the Clips "
                                     "Kitty app's Settings. Nothing was sent to OpenRouter.")
        if service and not _from_app(request):
            raise HTTPException(403, "ElevenLabs is a paid service on your own account, so its samples play only "
                                     "in the Clips Kitty app's Settings. Nothing was sent to ElevenLabs.")
        try:
            out = preview(data_dir, language, voice)
        except VoiceError as e:
            raise HTTPException(500 if e.code == "failed" else 400, str(e)) from None
        return FileResponse(out, media_type="audio/wav", headers={"Cache-Control": "no-store"})

    @app.post("/translate")
    def translate_clips(body: TranslateIn, request: Request):
        """Queue translation or export. Runs on finished clips only — the
        clips themselves are never modified.

        stage='translate' only produces text for review; stage='export'
        writes the files using whatever text has been reviewed."""
        from multilingual.languages import is_supported

        langs = [c for c in body.languages if is_supported(c)]
        if not langs:
            raise HTTPException(400, "pick at least one supported language")
        if not body.clip_ids:
            raise HTTPException(400, "no clips selected")
        stage = body.stage if body.stage in ("translate", "export") else "export"
        if stage == "export" and not body.folder:
            raise HTTPException(400, "choose an export folder")
        if stage == "export" and body.dub and not _from_app(request):
            # A dub in a paid voice (ElevenLabs, OpenRouter) is a paid call for every
            # sentence. This route is open to scripts and plugins, so such a
            # dub is started only from the app itself, where the person picks
            # it; the job log says how many characters it sent (review round 3).
            from voice import paid_dub

            services = paid_dub(data_dir, {"dub": True, "languages": langs, "voices": body.voices})
            if "openrouter" in services:
                raise HTTPException(403, "OpenRouter uses your own account, so a dub in an OpenRouter voice can only "
                                         "be started in the Clips Kitty app. Nothing was queued.")
            if "elevenlabs" in services:
                raise HTTPException(403, "ElevenLabs is a paid service on your own account, so a dub in an "
                                         "ElevenLabs voice can only be started in the Clips Kitty app. Nothing "
                                         "was queued.")
        if stage == "export" and (body.burn or body.dub or body.subtitles):
            # Burned subtitles and a dub are made from the clip's own window:
            # ask first for a clip whose file is an editor export (K2, E5).
            # Subtitle files alone are made from the clip's caption lines at
            # their own times: asked too, unless the clip's last editor
            # export kept every caption in place (KC, subtitles_follow).
            d = db()
            try:
                project_edits_left_out(d, body.clip_ids[:50], body.without_project_edits,
                                       files_only=not (body.burn or body.dub))
            finally:
                d.close()
        # Held until the job naming them is queued (core/in_use.py).
        with in_use.holding(body.clip_ids[:50]):
            job_id = _queue_translation(body, langs, stage)
        worker.notify()
        return {"job_id": job_id, "languages": langs, "clips": len(body.clip_ids)}

    def _queue_translation(body: TranslateIn, langs: list[str], stage: str) -> int:
        d = db()
        try:
            return d.add_job("translate", json.dumps({
                "clip_ids": body.clip_ids[:50],
                "languages": langs,
                "stage": stage,
                "folder": body.folder,
                "include_video": body.include_video,
                "burn": body.burn,
                "dub": body.dub,
                "subtitles": body.subtitles,
                "post_text": body.post_text,
                "voices": body.voices or {},
                "style": body.style or {},
                # Only when chosen, so every other job's payload is as before.
                **({"without_project_edits": True} if body.without_project_edits else {}),
            }))
        finally:
            d.close()

    @app.get("/clips/{clip_id}/translations")
    def clip_translations(clip_id: int):
        """The translated caption text held for review, per language, with
        the original lines beside it so the two can be compared."""
        d = db()
        try:
            clip = d.get_clip(clip_id)
            if clip is None:
                raise HTTPException(404, "clip not found")
            return {
                "source": _clip_captions(clip),
                "translations": [
                    {
                        "language": r["language"],
                        "lines": json.loads(r["lines"]),
                        "post": json.loads(r["post"] or "{}"),
                        "edited": bool(r["edited"]),
                        "updated_at": r["updated_at"],
                    }
                    for r in d.translations_for(clip_id)
                ],
            }
        finally:
            d.close()

    @app.put("/clips/{clip_id}/translations/{language}")
    def save_clip_translation(clip_id: int, language: str, body: TranslationPatch):
        """Store a creator's corrections. Marked `edited`, which stops a
        later re-translation from overwriting them."""
        from multilingual.languages import is_supported

        if not is_supported(language):
            raise HTTPException(400, f"unsupported language {language!r}")
        # Held from before it reads the clip until the text is saved
        # (core/in_use.py): Make clips again keeps it meanwhile.
        with in_use.holding([clip_id]):
            return _save_clip_translation(clip_id, language, body)

    def _save_clip_translation(clip_id: int, language: str, body: TranslationPatch):
        d = db()
        try:
            if d.get_clip(clip_id) is None:
                raise HTTPException(404, "clip not found")
            existing = d.get_translation(clip_id, language)
            post = body.post if body.post is not None else (
                json.loads(existing["post"] or "{}") if existing else {}
            )
            d.save_translation(
                clip_id, language,
                json.dumps([dict(line) for line in body.lines], ensure_ascii=False),
                json.dumps(post, ensure_ascii=False),
                edited=True,
            )
        finally:
            d.close()
        return {"saved": language, "lines": len(body.lines)}

    def _creator_of(d, clip) -> int | None:
        row = d.conn.execute(
            "SELECT creator_id FROM videos WHERE video_id = ?", (clip["video_id"],)
        ).fetchone()
        return row["creator_id"] if row else None

    @app.get("/clips/{clip_id}/glossary")
    def clip_glossary(clip_id: int):
        """Words kept out of translation for this clip's creator: the list
        actually in force, plus anything explicitly ruled out."""
        from multilingual import glossary

        d = db()
        try:
            clip = d.get_clip(clip_id)
            if clip is None:
                raise HTTPException(404, "clip not found")
            creator_id = _creator_of(d, clip)
            vrow = d.conn.execute(
                "SELECT title FROM videos WHERE video_id = ?", (clip["video_id"],)
            ).fetchone()
            rules = {r["term"]: r["rule"] for r in d.terms_for(creator_id)}
            return {
                "protected": glossary.build(d, creator_id, vrow["title"] if vrow else ""),
                "ignored": [t for t, r in rules.items() if r == "ignore"],
                "mine": [t for t, r in rules.items() if r == "protect"],
            }
        finally:
            d.close()

    @app.post("/clips/{clip_id}/glossary")
    def rule_clip_term(clip_id: int, body: TermIn):
        """protect = keep this word as written; ignore = translate it
        normally even if detected; auto = forget the ruling."""
        term = body.term.strip()
        if not term:
            raise HTTPException(400, "empty term")
        if body.rule not in ("protect", "ignore", "auto"):
            raise HTTPException(400, "rule must be protect, ignore or auto")
        # Held while it reads the clip and saves (core/in_use.py).
        with in_use.holding([clip_id]):
            return _rule_clip_term(clip_id, body, term)

    def _rule_clip_term(clip_id: int, body: TermIn, term: str):
        d = db()
        try:
            clip = d.get_clip(clip_id)
            if clip is None:
                raise HTTPException(404, "clip not found")
            creator_id = _creator_of(d, clip)
            if body.rule == "auto":
                d.clear_term(creator_id, term)
            else:
                d.set_term(creator_id, term, body.rule)
        finally:
            d.close()
        return {"term": term, "rule": body.rule}

    @app.delete("/clips/{clip_id}/translations/{language}")
    def discard_clip_translation(clip_id: int, language: str):
        """Throw away a stored translation so the next Translate run redoes
        it — the way out once corrections are no longer wanted."""
        d = db()
        try:
            d.delete_translation(clip_id, language)
        finally:
            d.close()
        return {"discarded": language}

    @app.post("/clips/{clip_id}/export")
    def export_clip(clip_id: int, body: ExportIn, request: Request):
        preset = _export_preset(body.preset)
        if preset is None:  # Original: the copy, exactly as it always was
            return {"exported": _export([clip_id], Path(body.folder))}
        _require_session(request)
        return _queue_exports([clip_id], Path(body.folder), preset)

    @app.post("/export/batch")
    def export_batch(body: BatchExportIn, request: Request):
        preset = _export_preset(body.preset)
        if preset is None:
            return {"exported": _export(body.clip_ids, Path(body.folder))}
        _require_session(request)
        return _queue_exports(body.clip_ids, Path(body.folder), preset)

    # ---- export presets (video/export_presets.py) and the editor lane ---------
    #
    # Original is the copy above. Any other preset is an encode of the finished
    # clip on the editor lane (server/editor_lane.py): the route answers at once
    # with the queued jobs, and progress arrives as "export" events on /ws.

    def _saved_export() -> dict:
        """The default export preset from Settings → Export: Original until
        one is saved, and Original again if what is stored can't be read. One
        saved with a size the app no longer offers (under 720p) loads at 720p
        (export_presets.from_saved)."""
        d = db()
        try:
            raw = d.get_flag(EXPORT_SETTING, "")
        finally:
            d.close()
        try:
            return export_presets.from_saved(json.loads(raw) if raw else None)
        except (ValueError, TypeError):
            return export_presets.normalize(None)

    def _read_preset(raw) -> dict:
        """A request's preset, normalised: an object, "default" (the saved
        one) or "original" / null. 400 for anything else."""
        if raw is None or raw == "original":
            return export_presets.normalize(None)
        if raw == "default":
            return _saved_export()
        if not isinstance(raw, dict):
            raise HTTPException(400, 'preset is an object of export settings, "default" or "original"')
        try:
            return export_presets.normalize(raw)
        except export_presets.PresetError as e:
            raise HTTPException(400, str(e)) from e

    def _export_preset(raw) -> dict | None:
        """The preset an export request asks for, or None for the copy."""
        preset = _read_preset(raw)
        return None if preset["kind"] == "original" else preset

    def _check_encodable(preset: dict) -> None:
        """400 when this PC can't encode what the preset asks for at all: AV1
        without a graphics card that makes it, or a graphics card asked for
        that isn't there. Probes on first use (video/encoding.py)."""
        if preset["kind"] == "original":
            return
        codec, pref = preset["codec"], preset["encoder"]
        if codec == "av1" and encoding.encoder_for("av1", pref) is None:
            raise HTTPException(400, "This PC can't make AV1 videos: that needs a graphics card that encodes AV1.")
        if pref == "gpu" and encoding.encoder_for(codec, "gpu") is None:
            raise HTTPException(400, f"This PC has no working graphics card that can make "
                                     f"{export_presets.CODEC_NAMES[codec]} videos. Set Made on to Automatic "
                                     "or Processor.")

    def _exported(job: dict) -> None:
        """A lane export finished: mark the clip exported, as the copy does."""
        d = db()
        try:
            row = d.get_clip(job["clip_id"]) if job.get("clip_id") is not None else None
            if row is not None:
                # Export all skips it from now on, and Make clips again keeps it,
                # the star cleared or the learning erased since (StateDB.mark_exported).
                d.mark_exported(row["id"])
                _log_feedback(d, row, "exported")
        finally:
            d.close()

    def _queue_exports(clip_ids: list[int], folder: Path, preset: dict) -> dict:
        _check_encodable(preset)
        try:
            folder = folder.resolve()
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            raise HTTPException(400, f"Clips Kitty can't save into that folder: {e}") from e
        jobs, skipped = [], []
        # Held from before they're read until each is on the lane, whose jobs
        # Make clips again sees from then on (core/in_use.py).
        with in_use.holding(clip_ids):
            d = db()
            try:
                for cid in clip_ids:
                    # An id beyond any row is skipped like a missing clip: SQLite
                    # can't even take one outside 64 bits (OverflowError, a 500).
                    row = d.get_clip(cid) if 0 < cid < 2**63 else None
                    if row is None or not row["path"] or not Path(row["path"]).exists():
                        skipped.append(cid)
                        continue
                    name = _slugify(row["title"] or row["hook"] or Path(row["path"]).stem)
                    jobs.append(editor_lane.submit_export(source=row["path"], folder=folder, name=name,
                                                          preset=preset, clip_id=cid, on_done=_exported))
            finally:
                d.close()
        return {"exported": [], "jobs": jobs, "skipped": skipped}

    @app.get("/export/presets")
    def list_export_presets():
        """The saved default, Original, the custom preset's starting values,
        and every allowed value. Probes nothing."""
        return {
            "default": _saved_export(),
            "original": export_presets.normalize(None),
            "custom": dict(export_presets.CUSTOM_DEFAULTS),
            "choices": export_presets.choices(),
            "limits": {key: [low, high] for key, (low, high) in export_presets.LIMITS.items()},
        }

    @app.get("/export/codecs")
    def list_export_codecs():
        """What this PC can encode an export as. The first call probes each
        encoder with a test encode (under a second where the drivers answer
        at once); later calls answer from memory."""
        found = encoding.export_codecs()
        return {"codecs": [{"codec": codec, **found[codec]} for codec in export_presets.CODECS if codec in found]}

    @app.post("/export/estimate")
    def estimate_export(body: EstimateIn):
        preset = _read_preset(body.preset)
        source = None
        seconds = 60.0 if body.seconds is None else min(6 * 3600.0, max(1.0, float(body.seconds)))
        if body.clip_id is not None and not 0 < body.clip_id < 2**63:
            raise HTTPException(404, "no such clip")   # beyond any row id; SQLite can't even take it
        if body.clip_id is not None:
            d = db()
            try:
                row = d.get_clip(body.clip_id)
            finally:
                d.close()
            if row is None:
                raise HTTPException(404, "no such clip")
            if not row["path"] or not Path(row["path"]).exists():
                raise HTTPException(400, "This clip has no video file yet.")
            try:
                source = export_presets.probe(row["path"])
            except export_presets.ExportError as e:
                raise HTTPException(400, str(e)) from e
            seconds = source.duration
        encoder = None
        if preset["kind"] == "custom":
            codec = preset["codec"]
            encoder = encoding.encoder_for(codec, preset["encoder"])
            if encoder is None and codec != "av1":
                encoder = encoding.encoder_for(codec, "cpu")
        out = export_presets.estimate(seconds, preset, source=source, encoder=encoder)
        out["available"] = preset["kind"] == "original" or encoder is not None
        out["clip_id"] = body.clip_id
        return out

    @app.get("/export/jobs")
    def list_export_jobs():
        return {"jobs": editor_lane.jobs()}

    @app.get("/export/jobs/{export_id}")
    def get_export_job(export_id: int):
        job = editor_lane.get(export_id)
        if job is None:
            raise HTTPException(404, "no such export")
        return job

    @app.post("/export/jobs/{export_id}/cancel")
    def cancel_export_job(export_id: int, request: Request):
        _require_session(request)
        job = editor_lane.cancel(export_id)
        if job is None:
            raise HTTPException(404, "no such export")
        return job

    def _export(clip_ids: list[int], folder: Path) -> list[str]:
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            raise HTTPException(400, _cant_save_message(e)) from e
        exported = []
        # Held from before they're read until each copy is marked exported:
        # Make clips again can't delete one mid-copy (core/in_use.py).
        with in_use.holding(clip_ids):
            d = db()
            try:
                for cid in clip_ids:
                    row = d.get_clip(cid)
                    if row is None or not row["path"] or not Path(row["path"]).exists():
                        continue
                    name = _slugify(row["title"] or row["hook"] or Path(row["path"]).stem)
                    target = _unique_path(folder, name)
                    try:
                        shutil.copy2(row["path"], target)
                    except OSError as e:
                        # Windows refused the write (Controlled folder access, an
                        # antivirus, the folder's permissions): say why, not a bare
                        # 500, and leave no partial file. The name was new.
                        try:
                            target.unlink(missing_ok=True)
                        except OSError:
                            pass
                        raise HTTPException(400, _cant_save_message(e)) from e
                    exported.append(str(target))
                    own_files.note(target)
                    # Export all skips it from now on, and Make clips again keeps it,
                    # the star cleared or the learning erased since (StateDB.mark_exported).
                    d.mark_exported(cid)
                    _log_feedback(d, row, "exported")  # exports = strongest "keep" signal
            finally:
                d.close()
        return exported

    # ---- watermark & branding ------------------------------------------------

    @app.get("/branding")
    def list_branding():
        d = db()
        try:
            rows = d.list_branding()
        finally:
            d.close()
        return [{"id": r["id"], "name": r["name"], "config": json.loads(r["config"])} for r in rows]

    @app.post("/branding")
    def create_branding(body: BrandingIn):
        d = db()
        try:
            pid = d.add_branding(body.name.strip() or "Branding", json.dumps(body.config))
        finally:
            d.close()
        return {"id": pid}

    @app.put("/branding/{profile_id}")
    def update_branding(profile_id: int, body: BrandingIn):
        d = db()
        try:
            if d.get_branding(profile_id) is None:
                raise HTTPException(404, "no such branding profile")
            d.update_branding(profile_id, body.name.strip() or "Branding", json.dumps(body.config))
        finally:
            d.close()
        return {"id": profile_id}

    @app.delete("/branding/{profile_id}")
    def delete_branding(profile_id: int):
        d = db()
        try:
            d.delete_branding(profile_id)
        finally:
            d.close()
        return {"deleted": profile_id}

    @app.post("/branding/asset")
    def upload_branding_asset(body: BrandingAssetIn):
        """Import a logo file from this computer into the branding assets
        folder, deduped by content hash. Returns the stored asset filename to
        put in a profile's config.image_asset."""
        import hashlib

        # The suffix check lives in picked_file() so the path is validated
        # before it is read, not after — this used to load up to 20 MB off any
        # path the request named and only then decide it was the wrong type.
        picked = picked_file(body.path, _IMAGE_SUFFIXES)
        if picked is None:
            raise HTTPException(400, "use a PNG (transparent preferred), JPG or WebP")
        src, suffix, _st = picked

        # Reading the file the user picked is the feature; code scanning flags
        # it as py/path-injection and it is dismissed there.
        data = src.read_bytes()
        if len(data) > 20 * 1024 * 1024:
            raise HTTPException(400, "image too large (max 20 MB)")
        # `suffix` is the constant that matched out of _IMAGE_SUFFIXES, not the
        # text on the end of the filename, so the name written into the assets
        # folder can only ever end in one of the four extensions above.
        name = hashlib.sha256(data).hexdigest()[:16] + suffix
        assets = data_dir / "branding" / "assets"
        assets.mkdir(parents=True, exist_ok=True)
        dest = assets / name
        if not dest.exists():  # dedup: identical content is stored once
            dest.write_bytes(data)
        return {"asset": name}

    @app.get("/branding/asset/{name}")
    def get_branding_asset(name: str):
        # Found by listing the folder rather than by joining the name onto
        # it, so the served file can only ever be one that is genuinely in
        # there. The previous version resolved the path and then checked its
        # parents, which was correct but relied on getting that check right;
        # this cannot construct a path outside the folder in the first place.
        assets = data_dir / "branding" / "assets"
        if safe_name(name) is None:
            raise HTTPException(404, "no such asset")
        try:
            match = next((p for p in assets.iterdir() if p.name == name and p.is_file()), None)
        except OSError:
            match = None
        if match is None:
            raise HTTPException(404, "no such asset")
        return FileResponse(match)

    # ---- creator profiles (creator intelligence) -----------------------------

    @app.get("/creators/gaming-layout")
    def creator_gaming_layout_by_name(name: str):
        """The Gaming / Reaction layout remembered for the creator an uploaded
        file is filed under (`name`, as typed under "Creator profile"), which
        it gets unless another is picked. `layout` is null when there is none."""
        from creator import identity

        d = db()
        try:
            # The profile /videos/local files it under: the same name on
            # Twitch or Kick is another profile until the two are merged.
            creator_id = identity.find(d, LocalVideoIn.model_fields["platform"].default, name)
            layout = d.creator_gaming_layout(creator_id) if creator_id is not None else None
        finally:
            d.close()
        return {"layout": {**layout, "by": "creator"} if layout else None}

    @app.get("/creators")
    def creators():
        """All creator profiles with library stats, plus possible same-person
        matches across platforms (suggestions only — merging is a user action)."""
        from creator.identity import suggestions

        d = db()
        try:
            rows = d.conn.execute(
                """SELECT c.creator_id, c.display_name, c.aliases, c.learning_enabled, c.description,
                          COUNT(DISTINCT v.video_id) AS videos,
                          COUNT(cl.id) AS clips,
                          ROUND(AVG(cl.score), 1) AS avg_score
                   FROM creators c
                   LEFT JOIN videos v ON v.creator_id = c.creator_id
                   LEFT JOIN clips cl ON cl.video_id = v.video_id
                   GROUP BY c.creator_id
                   ORDER BY videos DESC, c.display_name"""
            ).fetchall()
            accounts = d.conn.execute("SELECT * FROM platform_accounts").fetchall()
            sugg = suggestions(d)
            # Profiles a watched channel learns into, marked so they are easy
            # to find among the rest.
            from server.automation import watch_creator

            watched = {watch_creator(d, w) for w in d.list_watches()}
        finally:
            d.close()
        by_creator: dict[int, list] = {}
        for a in accounts:
            by_creator.setdefault(a["creator_id"], []).append(
                {"account_id": a["account_id"], "platform": a["platform"], "username": a["username"]}
            )
        return {
            "creators": [
                {
                    **dict(r),
                    "aliases": json.loads(r["aliases"] or "[]"),
                    "accounts": by_creator.get(r["creator_id"], []),
                    "watched": r["creator_id"] in watched,
                }
                for r in rows
            ],
            "suggestions": sugg,
        }

    @app.get("/creators/{creator_id}")
    def creator_detail(creator_id: int):
        """Everything learned about one creator: knowledge, events, feedback."""
        d = db()
        try:
            c = d.conn.execute(
                "SELECT * FROM creators WHERE creator_id = ?", (creator_id,)
            ).fetchone()
            if c is None:
                raise HTTPException(404, "no such creator")
            knowledge = d.conn.execute(
                "SELECT * FROM creator_knowledge WHERE creator_id = ?"
                " ORDER BY knowledge_type, times_seen DESC, created_at DESC",
                (creator_id,),
            ).fetchall()
            # Say WHY each fact is or isn't being used, using the same rules
            # scoring does, so the page never shows a catchphrase as if it
            # were in play when it's still waiting to be heard again.
            from creator.models import (
                DORMANT_DAYS,
                DORMANT_VIDEOS,
                MIN_PHRASE_REPEATS,
                PHRASE_TYPES,
            )
            from creator.retrieval import dormant_before

            cutoff = dormant_before(d, creator_id, DORMANT_DAYS, DORMANT_VIDEOS)

            def knowledge_state(k) -> str:
                heard = k["last_seen"] or k["created_at"]
                if cutoff is not None and heard < cutoff:
                    return "dormant"
                if k["knowledge_type"] in PHRASE_TYPES and (k["times_seen"] or 1) < MIN_PHRASE_REPEATS:
                    return "candidate"
                return "active"

            events = d.conn.execute(
                "SELECT * FROM creator_events WHERE creator_id = ? ORDER BY detected_date DESC",
                (creator_id,),
            ).fetchall()
            feedback = d.conn.execute(
                "SELECT action, COUNT(*) AS n FROM clip_feedback WHERE creator_id = ?"
                " GROUP BY action",
                (creator_id,),
            ).fetchall()
            accounts = d.conn.execute(
                "SELECT account_id, platform, username FROM platform_accounts WHERE creator_id = ?",
                (creator_id,),
            ).fetchall()
            from creator.learning import preferences

            prefs = preferences(d, creator_id)
        finally:
            d.close()
        return {
            **dict(c),
            "aliases": json.loads(c["aliases"] or "[]"),
            "accounts": [dict(a) for a in accounts],
            "knowledge": [{**dict(k), "state": knowledge_state(k)} for k in knowledge],
            "events": [dict(e) for e in events],
            "feedback": {f["action"]: f["n"] for f in feedback},
            "preferences": prefs,
        }

    @app.post("/creators/{creator_id}/accounts")
    def add_creator_account(creator_id: int, body: AccountIn):
        """Manually attach a channel the automatic matcher didn't connect.
        Future videos from that channel resolve straight to this profile."""
        from creator.identity import add_account

        d = db()
        try:
            account_id = add_account(d, creator_id, body.platform, body.channel)
        except ValueError as e:
            raise HTTPException(400, str(e))
        finally:
            d.close()
        return {"account_id": account_id, "creator_id": creator_id}

    @app.post("/creators/merge")
    def merge_creators(body: MergeIn):
        """Fold one profile into another (same person on two platforms)."""
        from creator.identity import merge

        d = db()
        try:
            merge(d, body.from_id, body.into_id)
        except ValueError as e:
            raise HTTPException(404, str(e))
        finally:
            d.close()
        return {"merged": body.from_id, "into": body.into_id}

    @app.post("/creators/split/{account_id}")
    def split_creator_account(account_id: int):
        """Detach one platform account into its own profile (undo a merge)."""
        from creator.identity import split_account

        d = db()
        try:
            new_id = split_account(d, account_id)
        except ValueError as e:
            raise HTTPException(404, str(e))
        finally:
            d.close()
        return {"new_creator_id": new_id}

    @app.delete("/creators/{creator_id}/knowledge/{knowledge_id}")
    def delete_knowledge(creator_id: int, knowledge_id: int):
        """Remove one learned fact the user says is wrong."""
        d = db()
        try:
            d.conn.execute(
                "DELETE FROM creator_knowledge WHERE creator_id = ? AND knowledge_id = ?",
                (creator_id, knowledge_id),
            )
            d.conn.commit()
        finally:
            d.close()
        return {"deleted": knowledge_id}

    @app.delete("/creators/{creator_id}/knowledge")
    def clear_unused_knowledge(creator_id: int):
        """Drop everything that isn't in play — unconfirmed catchphrases and
        dormant facts.

        Profiles learned before repetition was tracked are full of phrases the
        creator said exactly once. They already score nothing, but they're
        still wrong to look at, and this clears them in one go without
        touching the facts that earned their place."""
        from creator.models import DORMANT_DAYS, DORMANT_VIDEOS, MIN_PHRASE_REPEATS, PHRASE_TYPES
        from creator.retrieval import dormant_before

        d = db()
        try:
            cutoff = dormant_before(d, creator_id, DORMANT_DAYS, DORMANT_VIDEOS)
            slots = ",".join("?" * len(PHRASE_TYPES))
            cur = d.conn.execute(
                "DELETE FROM creator_knowledge WHERE creator_id = ? AND ("
                f"  (knowledge_type IN ({slots}) AND times_seen < ?)"
                "  OR (? IS NOT NULL AND COALESCE(last_seen, created_at) < ?))",
                (creator_id, *PHRASE_TYPES, MIN_PHRASE_REPEATS, cutoff, cutoff),
            )
            d.conn.commit()
            deleted = cur.rowcount
        finally:
            d.close()
        return {"deleted": deleted}

    @app.delete("/creators/{creator_id}/memory")
    def wipe_creator_memory(creator_id: int):
        """Erase everything LEARNED about a creator — knowledge, storyline
        events, and feedback history — from this computer. The profile, its
        channels, videos and clips stay; only the intelligence data goes.
        "About this creator" stays too: the person wrote it, nothing learned it."""
        d = db()
        try:
            wiped = 0
            for table in ("creator_knowledge", "creator_events", "clip_feedback"):
                cur = d.conn.execute(f"DELETE FROM {table} WHERE creator_id = ?", (creator_id,))
                wiped += cur.rowcount
            d.conn.commit()
        finally:
            d.close()
        return {"creator_id": creator_id, "wiped": wiped}

    @app.delete("/creators/{creator_id}")
    def delete_creator(creator_id: int):
        """Remove a creator profile entirely — channels, knowledge, events,
        feedback and glossary rulings.

        Videos and clips are kept and simply unlinked, so tidying the list
        can never cost footage. A video left behind is unattributed until a
        creator is detected for it again."""
        d = db()
        try:
            row = d.conn.execute(
                "SELECT display_name FROM creators WHERE creator_id = ?", (creator_id,)
            ).fetchone()
            if row is None:
                raise HTTPException(404, "no such creator")
            counts = d.delete_creator(creator_id)
        finally:
            d.close()
        return {"deleted": creator_id, "name": row["display_name"], **counts}

    @app.post("/creators/{creator_id}/learning")
    def set_learning(creator_id: int, body: LearningIn):
        """Enable/disable knowledge learning for one creator."""
        d = db()
        try:
            d.conn.execute(
                "UPDATE creators SET learning_enabled = ? WHERE creator_id = ?",
                (1 if body.enabled else 0, creator_id),
            )
            d.conn.commit()
        finally:
            d.close()
        return {"creator_id": creator_id, "learning_enabled": body.enabled}

    @app.post("/creators/{creator_id}/description")
    def set_creator_description(creator_id: int, body: CreatorDescriptionIn):
        """Save "About this creator": the person's own note about who this
        creator is and what moments matter, given to the AI as background
        (creator/retrieval.py). Tidied and cut to 600 characters, never
        refused; an empty one clears it. Returns what was saved."""
        d = db()
        try:
            if d.conn.execute(
                "SELECT 1 FROM creators WHERE creator_id = ?", (creator_id,)
            ).fetchone() is None:
                raise HTTPException(404, "no such creator")
            saved = d.set_creator_description(creator_id, body.description)
        finally:
            d.close()
        return {"creator_id": creator_id, "description": saved}

    @app.post("/creators/{creator_id}/branding")
    def set_creator_branding(creator_id: int, body: CreatorBrandingIn):
        """Set this creator's DEFAULT branding profile — auto-applied to their
        videos when a job doesn't pick one. For clippers who make videos for
        several creators, each gets their own logo without re-picking."""
        d = db()
        try:
            d.conn.execute(
                "UPDATE creators SET default_branding_id = ? WHERE creator_id = ?",
                (body.branding_id, creator_id),
            )
            d.conn.commit()
        finally:
            d.close()
        return {"creator_id": creator_id, "default_branding_id": body.branding_id}

    # ---- the assistant -----------------------------------------------------

    from server.agent_box import Box

    agent_box = Box(
        config=config, db=db, data_dir=data_dir,
        ollama_host=config["llm"].get("ollama_host", "http://localhost:11434"),
        list_models=lambda provider_id: app.state.ai_text_models(provider_id),
        vram_gb=_sizing_vram_gb,
    )

    @app.get("/agent/status")
    def agent_status(model: str = ""):
        """Whether the box can work, and which model it would use.

        The app's default clip-scoring model cannot call tools, so this is a
        real question rather than a formality, and the answer belongs in the
        window instead of arriving as a confusing reply. `model` asks about one
        model from the box's picker; without it, the box's current model.
        """
        return agent_box.check(model)

    @app.get("/agent/models")
    def agent_models():
        """The box's model picker: Ollama, then OpenRouter, then the direct
        providers and plan sign-ins, each model marked with whether it can
        use tools. The box's choice and the app's model are separate."""
        return agent_box.listing()

    @app.put("/agent/model")
    def agent_choose_model(body: AgentModelIn):
        """Remember the box's model. Only the box's: the model that picks
        clips (llm.backend) and the sidebar switcher are left as they are."""
        from llm.spec import parse_spec

        spec = body.model.strip()
        if spec and not parse_spec(spec)[1]:
            raise HTTPException(400, "Choose a model in the list.")
        return {"chosen": agent_box.choose(spec), **agent_box.check()}

    def clip_facts(context: str) -> str:
        """One system line for AI Chat when the place line names a clip (N2):
        its length and its animation layers, so "throughout the whole video"
        has a number and "is it there?" has an answer. Read-only; any failure
        leaves the line out."""
        from kitty_editor import animations as _anims
        from server.agent import _OPEN_CLIP, _OPEN_PROJECT

        try:
            opened = _OPEN_CLIP.search(context or "")
            if opened is None:
                return ""
            clip_id = int(opened.group(1))
            shown = _OPEN_PROJECT.search(context or "")
            d = db()
            try:
                row = d.get_clip(clip_id)
            finally:
                d.close()
            if row is None:
                return ""
            target = _anims.project_for(data_dir, row, shown.group(1) if shown else None)
            length = (_anims.length_of(target) if target else 0.0) or max(
                0.0, float(row["end_s"] or 0) - float(row["start_s"] or 0))
            hook = row["hook"] if "hook" in row.keys() else ""
            title = " ".join(str((target or {}).get("name") or hook or "").split())[:80]
            named = f'Clip {clip_id} ("{title}")' if title else f"Clip {clip_id}"
            line = f"{named} is {round(length, 1):g} seconds long."
            if target is None:
                return line
            layers = _anims.layers_of(target)
            if not layers:
                return line + " It has no animation layers."
            parts = [f"{str(la['name']).removeprefix('Animation: ')} {round(la['start'], 1):g}-"
                     f"{round(la['start'] + la['duration'], 1):g} s" for la in layers]
            return line + " Its animation layers: " + "; ".join(parts) + "."
        except Exception:
            return ""

    @app.post("/agent/attachment")
    def agent_attachment(body: AttachmentCheckIn):
        """AI Chat's "Attach a video": the file just attached, checked with
        Add videos' limits (server/attachments.py), for the chip. Its name,
        length and shape, or 400 with the reason in plain words. Internal:
        the panel's own; /agent/chat checks the file again when it is sent."""
        from server.attachments import AttachRefused, check_attachment

        try:
            return check_attachment(body.path).public()
        except AttachRefused as e:
            raise HTTPException(400, e.reason) from None

    @app.post("/agent/dictate")
    async def agent_dictate(request: Request):
        """AI Chat's microphone: the recording in the request body (WebM or
        Ogg with Opus, or a WAV; at most two minutes) turned into text by
        this PC's own Whisper (server/dictation.py), in the language the person
        speaks, always detected (the content language is the streams' language,
        not theirs). Answers {"text"}; the window puts it in the message box
        and never sends it by itself. Nothing is kept: the sound is decoded
        in memory and goes nowhere. Internal, and guarded like the voice
        routes: the session header and an Origin that is the app's own."""
        from starlette.concurrency import run_in_threadpool

        from server import dictation
        from server.projects_api import local_origin

        _require_session(request)
        if not local_origin(request.headers.get("origin"), request.headers.get("host")):
            raise HTTPException(403, "The microphone can only be used from the Clips Kitty app on this PC.")
        declared = request.headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > dictation.MAX_BYTES:
            raise HTTPException(413, {"message": "That recording is too big. Keep it under two minutes.",
                                      "code": "too_big"})
        data = bytearray()
        async for chunk in request.stream():
            data += chunk
            if len(data) > dictation.MAX_BYTES:
                raise HTTPException(413, {"message": "That recording is too big. Keep it under two minutes.",
                                          "code": "too_big"})
        whisper = config.get("whisper") or {}
        try:
            text = await run_in_threadpool(
                dictation.text_from_audio, bytes(data), language=None,
                device=str(whisper.get("device") or "auto"), config=config)
        except dictation.DictationError as e:
            raise HTTPException(413 if e.code == "too_big" else 400,
                                {"message": str(e), "code": e.code}) from None
        except Exception as e:
            print(f"  Dictation failed: {e.__class__.__name__}: {str(e)[:160]}")
            raise HTTPException(500, {"message": "The words could not be worked out. Try again.",
                                      "code": "failed"}) from None
        finally:
            data.clear()
        return {"text": text}

    def shorts_count(video_id: str) -> int:
        """The Shorts a video has: its clips, less the 16:9 ones a Longform
        run made (their render options carry a profile, StateDB.shorts_made)."""
        d = db()
        try:
            return int(d.conn.execute(
                """SELECT COUNT(*) FROM clips WHERE video_id = ?
                   AND COALESCE(render_opts, '') NOT LIKE '%"profile"%'""", (video_id,)).fetchone()[0])
        finally:
            d.close()

    def earlier_video_facts(video_id: str) -> str:
        """The facts line for "these clips" in a later ask: the video attached
        earlier in the chat and its clips, best first. Nothing for an id the
        library doesn't have."""
        from server.attachments import earlier_video_line

        video_id = (video_id or "").strip()
        if not video_id or safe_name(video_id) is None:
            return ""
        d = db()
        try:
            row = d.conn.execute("SELECT title FROM videos WHERE video_id = ?", (video_id,)).fetchone()
            if row is None:
                return ""
            ids = [int(r["id"]) for r in d.clips_for_video(video_id) if r["path"]]
        finally:
            d.close()
        return earlier_video_line(row["title"] or "", video_id, ids)

    def resume_queue_if_paused() -> None:
        """What Add videos does right after adding (and POST /queue/resume):
        a stopped queue starts, so a video attached in the chat is made."""
        d = db()
        try:
            if not queue.is_paused(d):
                return
            queue.set_paused(d, False)
        finally:
            d.close()
        worker.notify()
        broadcaster.publish({"type": "queue"})

    from kitty_editor import chat_tools

    edit_desk = chat_tools.Desk()

    def editor_edits(body: AgentIn, log_dir: Path):
        """The editor's own tools for one AI Chat message, and what the model
        is told about them: only from the Editor page, for the project the
        editor shows. (None, "") anywhere else: nothing starts and the prompt
        is as it was. A failure costs the tools, never the chat."""
        from core import binaries
        from server.agent import _OPEN_CLIP, editor_project, names_another_clip

        try:
            bridge = getattr(app.state, "live_bridge", None)
            shown = ((bridge.status().get("shown") or {}) if bridge is not None else {}).get("project_id")
            project = editor_project(body.context or "", shown)
            if project is None:
                return None, ""
            if names_another_clip(body.context or "", body.message):
                opened = _OPEN_CLIP.search(body.context or "")
                return None, chat_tools.OTHER_CLIP.format(open=f", clip {opened.group(1)}" if opened else "")
            edits, note = edit_desk.open(bridge, data_dir, project, binaries.editor_exe(),
                                         log_dir / "editor-chat.log")
            return edits, edits.facts if edits is not None else note
        except Exception:
            traceback.print_exc()
            return None, ""

    @app.post("/agent/chat")
    def agent_chat(body: AgentIn):
        """One exchange with the assistant."""
        from llm.spec import is_local, parse_spec
        from server import attachments as att
        from server.agent import (
            ATTACHED_NUDGE,
            NO_CLIP_CHOSEN,
            OPEN_ATTACHED,
            PLAN_LINE,
            READ_ONLY,
            added_before,
            aim_at_open_clip,
            animation_failure,
            apart_from_plans,
            box_tools,
            changed_something,
            clip_unchosen,
            guarded_call,
            no_video_open,
            plan_note,
            refusal_text,
            run,
            run_cloud,
            with_defaults,
        )
        from server.mcp import TOOLS

        # An empty message is fine with a video attached: it means "Clip this
        # video" (the placeholder says the words are optional).
        if not body.message.strip() and body.attachment is None:
            raise HTTPException(400, "Say what you would like done.")

        # Checked before a run, every time: a model that can't use tools fails
        # by inventing an answer, so it is named and the run never starts.
        checked = agent_box.check(body.model.strip())
        if not checked["ready"]:
            raise HTTPException(400, checked["reason"] or "Choose a model in the list.")
        box_spec = checked["model"]
        cloud = not is_local(box_spec)
        model = "" if cloud else parse_spec(box_spec)[1]
        # The model this exchange runs on, as a backend spec (add_animation).
        box_model = box_spec

        # The attached video (server/attachments.py), checked again here: the
        # window is not the authority, and the file may have changed or gone
        # since it was attached. A refusal is an answer, not an error, and no
        # model is asked.
        attached = None
        if body.attachment is not None:
            try:
                attached = att.check_attachment(body.attachment.path)
            except att.AttachRefused as e:
                return {"reply": "", "steps": [], "plan": None, "model": box_spec,
                        "attachment": {"state": "refused", "name": att.name_of(body.attachment.path),
                                       "seconds": 0, "reason": e.reason}}
        # What happened to it in this exchange, and the job it became.
        held: dict = {"outcome": None, "job": None, "open": None, "voiceover": None, "line": ""}
        # The editor's own tools, for the project open on the Editor page
        # (kitty_editor/chat_tools.py); None everywhere else.
        edits = None

        # The plan tool's structured items go to the window, which turns them
        # into a Confirm button; the model only needs to describe the plan.
        def call_tool(name: str, arguments: dict):
            if edits is not None and name in edits.names:
                if held["line"]:
                    # "Getting it ready" is an animation's line.
                    anim_runs.settle(held["line"])
                return edits.call(name, arguments)
            if edits is not None and name not in READ_ONLY:
                text, structured = app_tool(name, arguments)
                edits.window.own_tool_ran(changed_something([{"tool": name, "result": text}]), name)
                return text, structured
            return app_tool(name, arguments)

        def app_tool(name: str, arguments: dict):
            if name == OPEN_ATTACHED:
                # The window opens it (lib/editor.ts openInEditor, the Editor
                # page's own "Edit a file"): the engine can't show the editor.
                if attached is None:
                    return att.NOT_ATTACHED, None
                shape = arguments.get("shape")
                held["open"] = shape if shape in att.EDITOR_SHAPES else "source"
                return "Opening it in Clips Kitty Editor on the Editor page.", None
            if name != "queue_local_file":
                return run_tool(name, arguments)
            # In AI Chat a file on this PC is clipped only when it was
            # attached, and it is always the attached one, whatever path the
            # model wrote: no other file can be read or queued from here.
            if attached is None:
                return att.NOT_ATTACHED, None
            if held["job"] is not None:
                return att.ONCE.format(job=held["job"]), None
            # The same file sent again while its run is waiting or going:
            # nothing is queued, the line says it is in the queue.
            waiting = unfinished_job(attached.path)
            if waiting is not None:
                held["job"] = waiting["job_id"]
                held["outcome"] = {"state": "inqueue", **waiting}
                return att.IN_QUEUE.format(job=waiting["job_id"]), None
            arguments["path"] = str(attached.path)
            try:
                text, structured = run_tool(name, arguments)
            finally:
                # The steps the window gets carry no path.
                arguments.pop("path", None)
            text = str(text).replace(str(attached.path), attached.name)
            got = att.read_queue_result(text)
            if got["state"] == "importing":
                # The import ran past the wait: the engine still adds the
                # job when it is done. Its job, when it is there already;
                # never a second import in this reply either way.
                got = importing_job(attached.path)
                held["job"] = got.get("job_id", "importing")
                held["outcome"] = got
                return text, structured
            if got["state"] == "queued":
                held["job"] = got["job_id"]
                held["outcome"] = got
            elif got["state"] == "already":
                count = shorts_count(got["video_id"])
                held["outcome"] = {**got, "clips": count}
                text = att.already_text(count)
            elif held["outcome"] is None or held["outcome"].get("state") == "refused":
                held["outcome"] = got
            return text, structured

        def unfinished_job(path: Path) -> dict | None:
            """The newest queued or running job of this file's video id (the
            id /videos/local gives it, as /jobs lists it), or None."""
            try:
                vid = _local_video_id(path, path.stat())
                d = db()
                try:
                    rows = d.list_jobs(statuses=("queued", "running"))
                finally:
                    d.close()
                for row in rows:
                    if row["video_id"] == vid:
                        return {"job_id": int(row["id"]), "video_id": vid}
            except Exception:
                traceback.print_exc()
            return None

        def importing_job(path: Path) -> dict:
            """The job of a file whose import ran past AI Chat's wait: the
            newest unfinished job of its video id, else a line that it is
            still being added (not a refusal: nothing is to be retried)."""
            found = unfinished_job(path)
            if found is not None:
                return {"state": "queued", **found}
            return {"state": "refused", "reason": att.IMPORTING_LINE}

        def run_tool(name: str, arguments: dict):
            tool = next((x for x in TOOLS if x["name"] == name), None)
            if tool is None:
                return f"There is no tool called {name}.", None
            if name in ("queue_video", "queue_local_file"):
                # Only where the model said nothing: an explicit "no captions"
                # in the sentence still beats the bar above it. A file on this
                # PC follows the bar's switches just as a link does.
                with_defaults(arguments, body.defaults)
            # Only the panel's own id, never one the model wrote (review:anim 13).
            arguments.pop("progress_id", None)
            if name in ("add_animation", "change_animation"):
                # A request the engine writes is written by the model this box
                # runs on, through the app's own providers (OpenRouter's
                # attribution headers included), never a different one.
                arguments["model"] = box_model
                # Written html skips the frame review (review:anim R9): AI
                # Chat's models pick an effect or send a request.
                arguments.pop("html", None)
                if body.run:
                    # Not in the tool's schema: the model never sees or fills it.
                    arguments["progress_id"] = body.run
            aimed = ""
            if name == "make_voiceover" and held["voiceover"] is not None:
                # Once per reply, made or refused: a model's second call would
                # speak (and with ElevenLabs, pay for) it all again (C7).
                return ("Not done: a voice-over was already asked for in this reply, so it was not asked "
                        "for again."), None
            if name in ("add_animation", "remove_animations", "change_animation", "make_voiceover") and clip_unchosen(
                    body.context or "", body.message):
                # On the Editor page with no clip open and none named: never a
                # clip the model chose by itself (it re-renders that clip).
                return NO_CLIP_CHOSEN, None
            if name in ("add_animation", "remove_animations", "change_animation", "make_voiceover"):
                # The clip open on the Editor page (its place line,
                # lib/editorPlace.ts) unless the person typed a clip number:
                # the animation is a layer of that clip's project (HF-L). Left
                # alone, a model reuses the last clip the chat named.
                from kitty_editor.animations import project_exists

                aimed = aim_at_open_clip(arguments, body.context or "", body.message,
                                         lambda pid: project_exists(data_dir, pid))
                if name == "make_voiceover":
                    # Not in its schema: the routes take no in_editor.
                    arguments.pop("in_editor", None)
                    held["voiceover"] = "asked"
            kept_layer = ""
            structured = None
            if name == "add_animation" and arguments.get("replace_last") and not added_before(
                    body.history, arguments.get("clip_id")):
                # gemma4:e4b set replace_last on a fresh add, which would have
                # replaced the clip's rain with no undo (check:anim S6): only
                # an add this chat made can be replaced this way.
                arguments.pop("replace_last", None)
                kept_layer = (" Its other layers were kept: this chat had added no animation to that clip "
                              "to replace.")
            try:
                if name == "schedule_clips_plan":
                    # The same plan for the model's words and for the window's
                    # card. With several channels connected on a platform the
                    # card has a tick box for each (channel_rule "card"): the
                    # person chooses there, nothing is read out of the chat.
                    from server.mcp import plan_clips

                    text, structured = plan_clips(arguments, "card")
                else:
                    text = tool["handler"](arguments)
                if not str(text).startswith("Added"):
                    kept_layer = ""
                # After the tool's own words, so a refusal still reads as one
                # (agent._NOTHING_CHANGED, the window's historyFor).
                if aimed or kept_layer:
                    text = f"{text}{kept_layer} {aimed}".rstrip()
            except urllib.error.HTTPError as e:
                # Hand back WHY. "400 Bad Request" tells the model nothing and
                # it cannot correct itself; "that time is in the past" it can.
                try:
                    detail = json.loads(e.read() or b"{}").get("detail", "")
                except Exception:
                    detail = ""
                return refusal_text(detail or e.reason), None
            except (TimeoutError, urllib.error.URLError) as e:
                timed_out = isinstance(e, TimeoutError) or isinstance(getattr(e, "reason", None), TimeoutError)
                if name == "queue_local_file" and timed_out:
                    # The engine is still importing the file: not a failure,
                    # and never queued again (call_tool finds its job).
                    return att.IMPORTING_TEXT, None
                traceback.print_exc()
                return "That did not work: something failed inside the app.", None
            except Exception:  # a tool failing is news, not a crash
                # Unlike the refusal above, this is an unexpected internal
                # failure rather than our own API saying no. Its text can
                # carry absolute paths and internal names, it goes into the
                # steps the window shows, and the model cannot correct itself
                # from it anyway. The console gets the whole thing.
                traceback.print_exc()
                return "That did not work: something failed inside the app.", None
            if name == "publish_plan":
                # Same call the tool just made, for the items rather than the
                # prose. Through server.mcp's own client so there is one place
                # that knows where the engine listens. The tool refuses a plan
                # with a channel, so no card either: its button would upload
                # to the default channel instead of the chosen one.
                from publish import targets
                from server.mcp import _request as _api

                try:
                    if targets.choice_from_args(arguments) is None:
                        structured = _api(
                            "POST",
                            "/publish/plan",
                            {k: v for k, v in arguments.items() if v is not None},
                        )
                        yt = _api("GET", "/youtube/status") or {}
                        title = (yt.get("channel") or {}).get("title")
                        if title and len(yt.get("accounts") or ()) > 1:
                            # This card has no channel to choose: it says where it goes.
                            structured["warnings"] = [
                                *(structured.get("warnings") or []),
                                f"This goes to {title}, your default YouTube channel."]
                except Exception:
                    structured = None
            return text, structured

        def finish(answer: dict) -> dict:
            """The answer, with what happened to the attached video (none
            sent: unchanged), and a stopped queue started for it, as Add
            videos does right after adding. An animation that was asked for
            and not made carries the app's own reason (`animation_failed`),
            which the window shows under the reply."""
            plan = answer.get("plan") or {}
            if plan.get("provider") == "woopsocial" and plan.get("items"):
                # Sent back with the next message (historyFor's `plan`).
                d = db()
                try:
                    clips = {i["clip_id"]: d.get_clip(i["clip_id"]) for i in plan["items"]}
                finally:
                    d.close()
                answer["plan_note"] = plan_note(plan, {k: c["video_id"] for k, c in clips.items() if c})
            if plan.get("items") and (plan.get("channels") or plan.get("accounts_read") is False):
                # The card says where the posts go, and the person can change
                # it there: the model's own sentence could name a channel that
                # isn't ticked. So the app writes this line (the window in its
                # own language), after what else the reply did.
                done = apart_from_plans(answer.get("steps") or [])
                answer["plan_line"] = {"before": done}
                answer["reply"] = "\n\n".join(x for x in (done, PLAN_LINE) if x)
            failed = animation_failure(answer.get("steps") or [])
            if failed:
                answer["animation_failed"] = failed
            if edits is not None and edits.steps() and any(
                    s.get("tool") in edits.names or s.get("tool") == "remove_animations" for s in answer.get("steps") or ()):
                # The window says it, in its own language: Ctrl+Z, this often.
                answer["edit_line"] = {"steps": edits.steps()}
            for step in answer.get("steps") or ():
                if step.get("tool") == "queue_local_file" and isinstance(step.get("arguments"), dict):
                    step["arguments"].pop("path", None)
            if attached is None:
                return answer
            outcome = held["outcome"]
            if outcome is None:
                outcome = {"state": "edit", "shape": held["open"]} if held["open"] else {"state": "unused"}
            elif held["open"]:
                # Clipped and opened in the same reply: the window does both.
                outcome = {**outcome, "open": held["open"]}
            if outcome.get("state") == "queued":
                resume_queue_if_paused()
            answer["attachment"] = {**outcome, "name": attached.name, "seconds": round(attached.seconds, 2)}
            return answer

        if attached is not None and not body.message.strip():
            # Nothing typed: "Clip this video", by code, with no model and no
            # focus. Every other message goes to the model, as a link does.
            args: dict = {"force": True} if body.attachment.force else {}
            text, _ = guarded_call("queue_local_file", args, call_tool)
            return finish({"reply": "", "plan": None, "model": box_spec,
                           "steps": [{"tool": "queue_local_file", "arguments": args, "result": text[:400]}]})

        facts = "\n".join(x for x in (
            clip_facts(body.context or ""),
            att.attached_line(attached.name, attached.seconds)
            if attached is not None else "",
            att.queue_now_line((unfinished_job(attached.path) or {}).get("job_id"))
            if attached is not None else "",
            earlier_video_facts(body.attached_video),
        ) if x)
        tools = box_tools(TOOLS, attached is not None)
        act_nudge = ATTACHED_NUDGE if attached is not None else ""
        log_dir = Path(config["paths"]["data_dir"]) / "logs"
        # An ask for an animation shows "Getting it ready" and the time left
        # from now, while the model picks the effect (N7), not only once the
        # make starts. Never for other asks; gone again when the reply comes.
        from server import animations_api as _anim_api
        from server.agent import asked_for_change

        animation_ask = asked_for_change(body.message, body.history)
        if animation_ask and attached is None:
            # The editor shows the open clip with one of its windows open
            # (Save, Settings ...): said at once, the window named, before
            # the model picks anything (fix-1205b, desktop T4: it took about
            # 15 s of "Getting it ready" to hear it). The tool checks again.
            from kitty_editor import live
            from server.agent import open_clip_project, window_refused

            aimed_at = open_clip_project(body.context or "", body.message)
            if aimed_at is not None:
                try:
                    live.ready(getattr(app.state, "live_bridge", None), data_dir, aimed_at[1])
                except live.Refused as e:
                    if e.code in live.WINDOW_REFUSALS:
                        return finish({**window_refused(body.message, aimed_at[0], str(e)), "model": box_spec})
                except Exception:  # the probe failing never stops the ask
                    traceback.print_exc()
        pick_run = _anim_api.run_id(body.run) if body.run else ""
        anim_runs = getattr(app.state, "animation_runs", None)
        if not (pick_run and anim_runs is not None and animation_ask):
            pick_run = ""
        if pick_run:
            try:
                length = re.search(r" is ([\d.]+) seconds long\.", facts)
                anim_runs.asked(pick_run, *_anim_api.ask_estimate(
                    float(length.group(1)) if length else None, _anim_api.read_timings(Path(data_dir))))
            except Exception:  # only the line is lost, never the ask
                traceback.print_exc()
                pick_run = ""
        held["line"] = pick_run
        editing: dict = {}
        from core import binaries

        try:
            if attached is None:
                edits, note = editor_edits(body, log_dir)
                if edits is not None:
                    tools, editing = [*tools, *edits.tools], {"editing": edits}
                elif not note and no_video_open(body.context or "") and binaries.editor_exe():
                    editing = {"shut": True}
                facts = "\n".join(x for x in (facts, note) if x)
            if cloud:
                from llm.registry import create_backend

                # The app's AI settings with only the model swapped for the
                # box's, never written back: the pipeline keeps its own.
                return finish(run_cloud(body.message, body.history, tools, call_tool,
                                        create_backend(agent_box.backend_config(box_spec)),
                                        context=body.context, facts=facts, log_dir=log_dir,
                                        act_nudge=act_nudge, **editing))
            return finish(run(
                body.message, body.history, tools, call_tool, agent_box.ollama_host, model,
                # Never below 16K: the tool list alone fills most of Ollama's 4K default.
                num_ctx=max(16384, int(config["llm"].get("num_ctx") or 0)),
                context=body.context, facts=facts, log_dir=log_dir, act_nudge=act_nudge, **editing,
            ))
        except Exception as e:
            from llm.providers.base import LLMError

            if isinstance(e, LLMError):
                # A provider's failure is already in plain words and carries
                # no key: say it, rather than "see the log".
                why, status = e.message, 400
            else:
                # The detail goes to the backend console rather than the reply.
                # The renderer prints whatever comes back straight into the chat,
                # and an exception's text can carry absolute paths and internals.
                # The case worth naming — no usable model — is already reported
                # by /agent/status, which is what the panel checks before it will
                # let you type.
                traceback.print_exc()
                why, status = "The assistant could not run. The backend log has the details.", 500
            if attached is not None and (held["outcome"] is not None or held["open"]):
                # The attached video was already queued (or opened) before the
                # model failed: the answer still carries it, so the panel shows
                # the run's line and its Stop button, and a resend finds the
                # job instead of queueing a second one.
                steps = ([{"tool": "queue_local_file", "arguments": {},
                           "result": f"Queued as job {held['job']}."}]
                         if isinstance(held["job"], int) else [])
                return finish({"reply": why, "steps": steps, "plan": None, "model": box_spec})
            raise HTTPException(status, why) from e
        finally:
            if edits is not None:
                edits.close()
            if pick_run:
                anim_runs.settle(pick_run)

    # ---- models ------------------------------------------------------------

    ollama_host = config["llm"].get("ollama_host", "http://localhost:11434").rstrip("/")

    @app.get("/models")
    def models():
        from llm.manager import (
            OTHER_MODELS,
            RECOMMENDATIONS,
            download_gb,
            installed_models,
            recommend_for,
        )

        try:
            installed = installed_models(ollama_host)
        except Exception:
            raise HTTPException(503, "Ollama is not reachable — is it running?")

        # Pick the model for THIS machine server-side, so the setup wizard and
        # the Models page can never give contradictory advice.
        vram_gb, card = _gpu_sizing()
        recommended = recommend_for(
            vram_gb,
            vendor=card.vendor if card else None,
            card_name=card.name if card else None,
            built_in=bool(card and card.integrated),
        )

        return {
            "active": config["llm"]["backend"],
            "installed": installed,
            "recommendations": [
                {"hardware": h, "model": m, "note": n} for h, m, n, _gb in RECOMMENDATIONS
            ],
            # Kept separate rather than appended: these are chosen for a
            # purpose, not for how much VRAM you have, and mixing the two put
            # "Multilingual" under a "Your hardware" heading.
            "other_models": [
                {"purpose": p, "model": m, "note": n} for p, m, n in OTHER_MODELS
            ],
            # size_gb: what setup downloads on this PC, which on an AMD or
            # Intel card is first_pull rather than the model itself.
            "recommended": {**recommended, "size_gb": download_gb(
                recommended.get("first_pull") or recommended["model"])},
        }

    @app.post("/models/activate")
    def activate_model(body: ModelIn):
        from llm.manager import installed_models, switch_model

        if body.tag.strip().startswith("local_server/"):
            # Only the Local server switch in Advanced settings turns it on.
            raise HTTPException(400, "Turn the local server on in Settings > Advanced settings.")

        try:
            installed = {m["name"] for m in installed_models(ollama_host)}
        except Exception:
            installed = set()
        if installed and body.tag not in installed:
            raise HTTPException(400, f"'{body.tag}' is not pulled yet")
        spec = switch_model(settings_path, body.tag)
        config["llm"]["backend"] = spec  # live config follows the file
        return {"active": spec}

    # Each download's latest state, by tag. The WebSocket events are the live
    # view, but a window can miss the one that matters: the broadcaster drops
    # events for a client whose queue is full, and a reconnect leaves a gap.
    # With nothing to catch up from, a download that had finished or failed
    # sat at 100% for good (#148, #150). A finished one is kept for a while so
    # a window can still read how it ended, then forgotten.
    pulls: dict[str, dict] = {}
    pulls_lock = threading.Lock()
    pull_kept_seconds = 600

    def _pull_event(event: dict) -> None:
        """Send a model_pull event, and keep it as that download's state."""
        with pulls_lock:
            state = pulls.get(event["tag"])
            if state is not None:
                state["status"] = event["status"]
                state["completed"] = event.get("completed")
                state["total"] = event.get("total")
                if event["status"] in ("done", "error"):
                    state["done"] = True
                    state["error"] = event.get("error")
                    state["ended"] = time.monotonic()
        broadcaster.publish(event)

    @app.get("/models/pulls")
    def model_pulls():
        """Downloads running now, and how the recent ones ended."""
        now = time.monotonic()
        with pulls_lock:
            for tag in [t for t, s in pulls.items() if s["done"] and now - s["ended"] > pull_kept_seconds]:
                del pulls[tag]
            return {"pulls": [{k: v for k, v in s.items() if k != "ended"} for s in pulls.values()]}

    @app.post("/models/pull")
    def pull_model(body: ModelIn):
        from llm import pulls as running_pulls

        tag = body.tag
        with pulls_lock:
            running = pulls.get(tag)
            if running is not None and not running["done"]:
                # A second click, or setup and the Models page both asking for
                # the model: a second thread would only fetch the same files
                # again alongside the first.
                return {"started": tag, "already": True}
            pulls[tag] = {
                "tag": tag, "status": "starting", "completed": None, "total": None,
                "error": None, "done": False,
            }

        def _pull():
            last = ""
            moved, moved_at = None, time.monotonic()
            try:
                try:
                    with _requests.post(
                        f"{ollama_host}/api/pull", json={"model": tag}, stream=True, timeout=3600
                    ) as resp:
                        for line in resp.iter_lines():
                            if not line:
                                continue
                            info = json.loads(line)
                            # Ollama reports a failed pull (no such model, no
                            # network, disk full) as a line carrying "error", on
                            # a stream that then simply ends. Unchecked, the
                            # download was announced as done with nothing on disk.
                            if info.get("error"):
                                raise RuntimeError(info["error"])
                            last = info.get("status") or last
                            _pull_event(
                                {
                                    "type": "model_pull",
                                    "tag": tag,
                                    "status": info.get("status", ""),
                                    "completed": info.get("completed"),
                                    "total": info.get("total"),
                                }
                            )
                            now = time.monotonic()
                            if (info.get("status"), info.get("completed")) != moved:
                                moved, moved_at = (info.get("status"), info.get("completed")), now
                            elif str(moved[0] or "").startswith("pulling") and now - moved_at > PULL_STALL_SECONDS:
                                done, total = info.get("completed"), info.get("total")
                                where = f" at {int(done * 100 / total)}%" if done and total else ""
                                raise RuntimeError(
                                    f"The download stopped moving{where} for "
                                    f"{max(1, round(PULL_STALL_SECONDS / 60))} minutes. Try again; it carries "
                                    "on where it stopped. If it stops again, close and reopen Clips Kitty first."
                                )
                except _requests.exceptions.RequestException as e:
                    # Ollama quitting or crashing part-way (while it checks a
                    # big download, say), or the connection dropping, cuts the
                    # stream off, and requests raises from iter_lines. Its own
                    # words ("Response ended prematurely") don't say that
                    # trying again carries on rather than starting over.
                    raise RuntimeError(
                        f"The download didn't finish (last step: {last or 'connecting to Ollama'}). "
                        "Try again; it carries on where it stopped."
                    ) from e
                # Ollama ends a pull that worked with "success". A stream that
                # ends cleanly before it is not a download either, however far
                # the percentage got.
                if last != "success":
                    step = f"last step: {last}" if last else "Ollama sent nothing back"
                    raise RuntimeError(
                        f"The download didn't finish ({step}). Try again; it carries on where it stopped."
                    )
                if not _listed(tag):
                    raise RuntimeError(
                        f"Ollama said the download finished, but {tag} isn't in its list of models. Try again."
                    )
                _select_if_nothing_usable(tag)
                _pull_event({"type": "model_pull", "tag": tag, "status": "done"})
            except Exception as e:
                _pull_event({"type": "model_pull", "tag": tag, "status": "error", "error": str(e) or type(e).__name__})
            finally:
                running_pulls.finished(tag)

        def _listed(tag: str) -> bool:
            """Whether Ollama now lists the model. Checked before the download
            is called done, because a tag that isn't there, once selected,
            fails every job with a 404 from Ollama."""
            from llm.manager import installed_models, model_is_installed

            try:
                names = [m["name"] for m in installed_models(ollama_host)]
            except Exception:
                return False
            # model_is_installed drops everything up to the last "/", which is
            # right for "ollama/gemma:7b" but not for a tag such as
            # "hf.co/user/repo:Q4_K_M", which Ollama lists in full.
            return tag in names or f"{tag}:latest" in names or model_is_installed(tag, names)

        def _select_if_nothing_usable(tag: str) -> None:
            """Make the download count as a choice when nothing else can run.

            Setup pulls the model it recommends for the hardware, which on a
            machine with no graphics card is not the one settings.yaml ships
            with. Downloading it and leaving the old one selected is what left
            a Store reviewer looking at a finished download and a red error.

            Only when the current selection is unusable, though: someone on
            gemma:7b pulling gemma3:27b to try later must not be switched out
            from under them.
            """
            try:
                from llm.manager import installed_models, model_is_installed, switch_model
                from llm.spec import is_local

                current = config["llm"]["backend"]
                if not is_local(current):
                    return  # a cloud model was chosen on purpose; a download is not a vote against it
                installed = [m["name"] for m in installed_models(ollama_host)]
                if model_is_installed(current, installed):
                    return
                config["llm"]["backend"] = switch_model(settings_path, tag)
            except Exception:
                # Never fail a completed download over bookkeeping — the model
                # is on disk either way, and the Models page can still select it.
                pass

        # Recorded before the thread starts, not in it: a job queued the moment
        # this returns (setup says to carry on while the model downloads) must
        # already see that its model is on the way.
        running_pulls.started(tag)
        threading.Thread(target=_pull, daemon=True).start()
        return {"started": tag}

    # The speech model AMD and Intel cards use (Whisper on DirectML), downloaded
    # on the person's click: transcription/dml_whisper_download.py. NVIDIA and
    # CPU-only PCs get offered: false and a refused download.
    @app.get("/models/gpu-speech")
    def gpu_speech_status():
        from transcription import dml_whisper_download

        return dml_whisper_download.status(config)

    @app.post("/models/gpu-speech/download")
    def gpu_speech_download():
        from transcription import dml_whisper_download

        try:
            return dml_whisper_download.start(config)
        except dml_whisper_download.DownloadError as e:
            raise HTTPException(409, str(e)) from e

    @app.post("/models/gpu-speech/cancel")
    def gpu_speech_cancel():
        from transcription import dml_whisper_download

        return {"cancelled": dml_whisper_download.JOB.cancel()}

    @app.delete("/models/{tag:path}")
    def delete_model(tag: str):
        resp = _requests.delete(f"{ollama_host}/api/delete", json={"model": tag}, timeout=60)
        if resp.status_code != 200:
            raise HTTPException(400, f"Ollama refused: {resp.text[:200]}")
        return {"deleted": tag}

    # ---- settings (quick-setup keys only) -----------------------------------

    @app.get("/sports")
    def list_sports():
        """The sports the Sports toggle offers, with their highlight and period
        choices. Empty when the sports package isn't installed."""
        try:
            import sports
        except ImportError:
            return []
        return sports.available()

    @app.get("/settings")
    def get_settings():
        from video.outro import enabled as outro_enabled

        return {
            "model": config["llm"]["backend"].split("/", 1)[-1],
            "channel": config.get("channel", ""),
            "auto_upload": config.get("upload", {}).get("enabled", False),
            "privacy": config.get("upload", {}).get("privacy", "public"),
            "content_language": config.get("content_language", "auto"),
            "translation_model": config.get("llm", {}).get("translation_model", ""),
            # Absent counts as OFF, matching how the pipeline reads it
            # (video.outro.enabled), so the toggle shows what clips will get.
            "outro": outro_enabled(config),
            "min_score": int(config.get("clips", {}).get("min_score", 55)),
            "youtube_cookies": ytdlp_common.cookies(),  # as the engine uses it: "", "firefox" or "file"
            # Settings → Export: the preset the Export button uses (Original
            # until one is saved). Kept in the database, not settings.yaml.
            "export": _saved_export(),
        }

    @app.patch("/settings")
    def patch_settings(body: SettingsPatch, request: Request):
        saved_export = None
        if body.export is not None:
            # First, so a refused one changes nothing else either.
            _require_session(request)
            saved_export = _read_preset(body.export)
            _check_encodable(saved_export)
            d = db()
            try:
                d.set_flag(EXPORT_SETTING, json.dumps(saved_export))
            finally:
                d.close()
            if not (body.model_fields_set - {"export"}):
                return {"ok": True, "export": saved_export}
        text = settings_path.read_text(encoding="utf-8")
        if body.translation_model is not None:
            # Nested under llm:, so patch it in place rather than via the
            # flat top-level key rewrite below.
            text = settings_path.read_text(encoding="utf-8")
            text, n = re.subn(r'(?m)^(\s*translation_model:\s*).*$',
                              rf'\g<1>"{body.translation_model}"', text, count=1)
            if n:
                settings_path.write_text(text, encoding="utf-8")
                config.setdefault("llm", {})["translation_model"] = body.translation_model
        if body.content_language is not None and not re.fullmatch(
            r"auto|[a-z]{2,3}", body.content_language
        ):
            raise HTTPException(400, "content_language must be 'auto' or an ISO code")
        if body.outro is not None:
            # clips.outro is NESTED under `clips:`, so the flat rewrite below --
            # which is anchored at column 0 -- can never match its indented
            # line. Same shape as translation_model above, plus an insert: no
            # existing user's settings.yaml has an `outro:` line, so without
            # the insert this would 400 for exactly the people turning it off.
            value = "true" if body.outro else "false"
            text, n = re.subn(r"(?m)^(\s*outro:\s*)\S*", rf"\g<1>{value}",
                              text, count=1)
            if n == 0:
                text, n = re.subn(r"(?m)^(clips:[^\S\n]*$)",
                                  rf"\g<1>\n  outro: {value}", text, count=1)
            if n == 0:
                raise HTTPException(400, "no 'clips:' section in settings.yaml")
            config.setdefault("clips", {})["outro"] = body.outro
        if body.min_score is not None:
            # Nested under `clips:` like outro. The "no clips" message sends
            # people to change it in Settings (#111), where it wasn't. The
            # line's comment is kept.
            if not 0 <= body.min_score <= 100:
                raise HTTPException(400, "min_score must be between 0 and 100")
            text, n = re.subn(r"(?m)^([^\S\n]+min_score:[^\S\n]*)\d+", rf"\g<1>{body.min_score}",
                              text, count=1)
            if n == 0:
                text, n = re.subn(r"(?m)^(clips:[^\S\n]*$)",
                                  rf"\g<1>\n  min_score: {body.min_score}", text, count=1)
            if n == 0:
                raise HTTPException(400, "no 'clips:' section in settings.yaml")
            config.setdefault("clips", {})["min_score"] = body.min_score
        if body.youtube_cookies is not None or body.youtube_cookies_text is not None:
            from sources import ytdlp_common

            # The file is always the data folder's own copy, never a path the
            # request names: it keeps working if the original is moved.
            jar = Path(config["paths"]["data_dir"]) / ytdlp_common.COOKIES_FILE
            if body.youtube_cookies_text is not None:
                if not ytdlp_common.cookies_text_ok(body.youtube_cookies_text):
                    raise HTTPException(400, "That file isn't a cookies.txt: export one with a "
                                             "cookies.txt extension from a browser signed in to YouTube.")
                jar.parent.mkdir(parents=True, exist_ok=True)
                jar.write_text(body.youtube_cookies_text.lstrip("﻿"), encoding="utf-8",
                               newline="")  # as exported, less a byte-order mark yt-dlp would trip on
                value = "file"
            else:
                value = body.youtube_cookies.strip().lower()
                if value not in ("", "firefox"):
                    raise HTTPException(400, "youtube_cookies must be '' or 'firefox'")
                discard(jar)        # a sign-in is not kept once it's turned off
            line = f"youtube_cookies: '{value}'"
            text, n = re.subn(r"(?m)^youtube_cookies:.*$", lambda _m: line, text, count=1)
            if n == 0:
                text = text.rstrip("\n") + "\n" + line + "\n"
            config["youtube_cookies"] = value
            ytdlp_common.set_cookies(value, config["paths"]["data_dir"])

        edits = {
            "model": body.model,
            "channel": f'"{body.channel}"' if body.channel is not None else None,
            "auto_upload": str(body.auto_upload).lower() if body.auto_upload is not None else None,
            "privacy": body.privacy,
            "content_language": body.content_language,
        }
        for key, value in edits.items():
            if value is None:
                continue
            text, n = re.subn(rf"(?m)^({key}:\s*)\S*", rf"\g<1>{value}", text, count=1)
            if n == 0:
                raise HTTPException(400, f"no '{key}:' line in settings.yaml")
        settings_path.write_text(text, encoding="utf-8")
        if body.content_language is not None:
            # Applies to the NEXT processed video — no restart needed.
            config["content_language"] = body.content_language
        if saved_export is not None:
            return {"ok": True, "note": "restart serve to apply pipeline-level changes", "export": saved_export}
        return {"ok": True, "note": "restart serve to apply pipeline-level changes"}

    return app


# ---- helpers --------------------------------------------------------------------


def used_suggestions(value) -> dict:
    """A render's `suggestions` (RenderIn; RenderFirst in server/youtube_api.py),
    checked by plugins/edit_marks.py: 400 with what is wrong."""
    from plugins import edit_marks

    try:
        return edit_marks.clean_used(value)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


def _suggestion_state(row, value) -> str:
    """PATCH /clips/{id} `suggestion`: the clip's scores with that suggested
    edit hidden, or shown again. Nothing renders. A used one whose parts the
    clip's saved edit still holds is refused: it would lose its Take it back
    while the clip keeps them."""
    from plugins import edit_marks

    try:
        sid, state = edit_marks.clean_state(value)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    try:
        scores = json.loads(row["scores"]) if row["scores"] else {}
    except ValueError:
        scores = {}
    scores = scores if isinstance(scores, dict) else {}
    entries = edit_marks.set_state(scores.get("plugin_edits"), sid, state)
    if entries is None:
        raise HTTPException(404, "no such suggestion on this clip")
    try:
        saved = json.loads(row["render_opts"]) if row["render_opts"] else {}
    except ValueError:
        saved = {}
    if edit_marks.still_held(scores.get("plugin_edits"), sid, saved, (row["start_s"], row["end_s"])):
        raise HTTPException(409, "suggestion: some of it is still in the clip's saved edit. Take it back and "
                                 "apply your edits, and Clips Kitty hides it then")
    return json.dumps({**scores, "plugin_edits": entries})


def _hashtag_list(raw) -> list:
    """A clip's saved hashtags as a list; [] when there are none or they
    can't be read."""
    try:
        tags = json.loads(raw) if raw else []
    except (TypeError, ValueError):
        return []
    return tags if isinstance(tags, list) else []


def _clip_json(row) -> dict:
    d = dict(row)
    # Make clips again's own records of what a run made (core/state.py as_made)
    # and of the clip's first export (StateDB.mark_exported), not something a
    # screen shows: the star is exported_at.
    d.pop("as_made", None)
    d.pop("first_exported_at", None)
    d["hashtags"] = json.loads(d["hashtags"]) if d.get("hashtags") else []
    d["scores"] = json.loads(d["scores"]) if d.get("scores") else {}
    d["render_opts"] = json.loads(d["render_opts"]) if d.get("render_opts") else {}
    d["media_version"] = _media_version(d.get("path"))
    return d


def _with_editor_exports(clips: list[dict], data_dir: Path) -> list[dict]:
    """Each clip whose file is an export of Clips Kitty Editor gains
    `editor_export`: {"seconds": the file's real length, "project_id": the
    project it came from, or ""} (editor suite step K2). The clip's own start
    and end still describe the AI's window. A clip the editor never exported
    is given back untouched, and the editor's package is not loaded for it."""
    from core.state import in_project_exports

    mine = [c for c in clips if in_project_exports(c.get("path"), data_dir)]
    if not mine:
        return clips
    from kitty_editor import registry

    known = registry.exports_for(data_dir, [c["path"] for c in mine])
    for clip in mine:
        clip["editor_export"] = known.get(clip["path"]) or {"seconds": 0.0, "project_id": ""}
    return clips


def project_edits_kept(d, clip_id: int, replace: bool) -> None:
    """Refuse a render of a clip whose file is an export of Clips Kitty
    Editor, made from the clip's own (older) settings, unless the person
    chose to replace it (editor suite step K2, E5). Every route that queues
    such a render asks this first: Apply (POST /clips/{id}/render), the chat
    edit, PUT /clips/{id}/captions and "Apply edits & upload"
    (server/youtube_api.py, render_first). A clip with no such export renders
    exactly as before.

    The clip's file is told to be an export by the file itself, so a deleted
    project still asks: then `project_id` is null and there is no project to
    open."""
    if replace or d.project_export_of(clip_id) is None:
        return
    message = ("This clip was changed in the editor. Applying changes here starts again from the clip as "
               "it was before, so those changes would be lost.")
    raise HTTPException(409, {"message": message, "reason": "project_export",
                              "project_id": _editor_project_of(d, clip_id)})


def project_edits_left_out(d, clip_ids, go_ahead: bool, files_only: bool = False) -> None:
    """Refuse to make a SEPARATE file (burned subtitles, a dub, subtitle
    files) from the clip's own window or caption lines when the clip's file
    is an editor export, unless the person chose "Make it anyway" (editor
    suite step K2, E5). `files_only` (subtitle files, nothing burned or
    dubbed): a clip whose last editor export kept every caption in place
    is not asked about, since its caption lines fit the export (KC,
    kitty_editor.intake.subtitles_follow).
    project_edits_kept's sibling: that one guards renders that replace the
    clip's file; this one guards new files made beside it, which would be
    the clip as the AI made it, without the editor's changes. A batch is
    asked about once, naming every clip it affects (`clip_ids`, `count` of
    `total`); `project_id` is there only when one clip is affected and its
    project still exists, so the app can offer to open it. A batch with no
    such clip goes ahead exactly as before."""
    if go_ahead:
        return
    ids = list(clip_ids or [])
    found = d.project_export_clips(ids)
    if files_only:
        from kitty_editor.intake import captions_moved

        found = captions_moved(d, found)
    if not found:
        return
    if len(found) == 1:
        message = ("This clip was changed in the editor. The new files are made from the clip as the AI "
                   "made it, without the editor's changes.")
    else:
        message = (f"{len(found)} of these clips were changed in the editor. The new files are made from "
                   "those clips as the AI made them, without the editor's changes.")
    only = _editor_project_of(d, next(iter(found))) if len(found) == 1 else None
    raise HTTPException(409, {"message": message, "reason": "project_export", "separate_file": True,
                              "clip_ids": list(found), "count": len(found), "total": len(ids),
                              "project_id": only})


def _editor_project_of(d, clip_id) -> str | None:
    """The editor project whose export this clip's file is, when that
    project is still there; None otherwise. Only asked for a clip already
    known to be an editor export."""
    try:
        from kitty_editor import registry

        row = d.get_clip(int(clip_id))
        return registry.project_of_export(row["path"], d.data_dir()) or None if row is not None else None
    except Exception:
        return None


def _media_version(path) -> str:
    """Changes whenever the clip's file does (when it was written, and its
    size), "" with no file. The app puts it on the clip's /media/<id> URL,
    so a player shows the file as it is now: a clip Make clips again made
    again in place keeps its id and its file name."""
    if not path:
        return ""
    try:
        st = os.stat(path)
    except OSError:
        return ""
    return f"{st.st_mtime_ns:x}-{st.st_size:x}"


def _slugify(text: str) -> str:
    slug = re.sub(r"[^\w\s-]", "", text.lower()).strip()
    slug = re.sub(r"[\s_]+", "-", slug)[:60].strip("-")
    return slug or "clip"


def _cant_save_message(e: OSError) -> str:
    reason = e.strerror or str(e)
    return (
        f"Clips Kitty can't save into that folder: {reason}. If Windows Security's"
        " Controlled folder access is on, allow Clips Kitty there or pick another folder."
    )


def _unique_path(folder: Path, name: str) -> Path:
    target = folder / f"{name}.mp4"
    i = 2
    while target.exists():
        target = folder / f"{name}-{i}.mp4"
        i += 1
    return target


def _gpu_stats() -> dict | None:
    try:
        import pynvml

        pynvml.nvmlInit()
        handle = pynvml.nvmlDeviceGetHandleByIndex(0)
        mem = pynvml.nvmlDeviceGetMemoryInfo(handle)
        util = pynvml.nvmlDeviceGetUtilizationRates(handle)
        return {
            "name": pynvml.nvmlDeviceGetName(handle),
            "vram_used": mem.used,
            "vram_total": mem.total,
            "gpu_percent": util.gpu,
        }
    except Exception:
        pass  # no NVIDIA GPU / driver; try Intel XPU below

    try:
        import torch

        from core.gpu import gpu_status

        if gpu_status()[0] != "xpu":
            raise LookupError("no XPU")  # try the Windows adapter list below
        name = torch.xpu.get_device_name(0)
        total = torch.xpu.get_device_properties(0).total_memory
        try:
            free, _ = torch.xpu.mem_get_info()
            used = total - free
        except Exception:
            used = 0
        try:
            percent = int(torch.xpu.utilization())
        except Exception:
            percent = 0
        return {"name": name, "vram_used": used, "vram_total": total,
                "gpu_percent": percent}
    except Exception:
        pass  # no XPU; an AMD or Intel card Windows can see, below

    # AMD and Intel cards (issues #296, #227): neither library above sees
    # them. Windows' own adapter list and Task Manager's GPU counters do.
    # Never reached by an NVIDIA PC: amd_intel_card() is None when the best
    # real adapter is NVIDIA, even with pynvml failing.
    try:
        from core.display_adapters import amd_intel_card, card_stats

        card = amd_intel_card()
        return card_stats(card) if card else None
    except Exception:
        return None  # no usable accelerator — the UI shows CPU-only mode


def _built_in_graphics() -> dict | None:
    """AMD/Intel graphics built into the processor, for the dashboard."""
    try:
        from core.display_adapters import built_in_graphics

        a = built_in_graphics()
        if a is None:
            return None
        return {"name": a.name, "vendor": a.vendor, "vram_total": a.dedicated_bytes,
                "integrated": True}
    except Exception:
        return None


def _nvidia_vram_gb() -> float | None:
    """The first NVIDIA card's memory in GB, or None with no card or driver."""
    try:
        import pynvml

        pynvml.nvmlInit()
        handle = pynvml.nvmlDeviceGetHandleByIndex(0)
        total = pynvml.nvmlDeviceGetMemoryInfo(handle).total
        pynvml.nvmlShutdown()
        return total / 1e9
    except Exception:
        return None  # no NVIDIA GPU, or the library isn't available


def _gpu_vram_gb() -> float | None:
    """The first usable accelerator's memory in GB, CUDA or Intel XPU.

    Model advice is sized by this one figure, so the Models page, the setup
    wizard and the assistant's install offer cannot disagree about the card.
    """
    nvidia = _nvidia_vram_gb()
    if nvidia is not None:
        return nvidia
    from core.gpu import gpu_status, total_vram_gb

    device, _ = gpu_status()
    if device != "cpu":
        return total_vram_gb(device)
    try:
        from core.display_adapters import amd_intel_card

        card = amd_intel_card()  # never an NVIDIA card: see _gpu_stats
        return card.vram_gb if card else None
    except Exception:
        return None


def _gpu_sizing():
    """(memory in GB, adapter) for model advice.

    The adapter is set only for an AMD/Intel card, or for AMD/Intel graphics
    built into the processor (memory None), so recommend_for can apply the
    Vulkan margin and name the card. NVIDIA and XPU give (figure, None),
    exactly the advice they had before.
    """
    vram = _gpu_vram_gb()
    try:
        from core.display_adapters import amd_intel_card, built_in_graphics

        card = amd_intel_card()
        if vram is not None and card is not None and abs(card.vram_gb - vram) < 1e-6:
            return vram, card
        if vram is None:
            return None, built_in_graphics()
    except Exception:
        pass
    return vram, None


def _sizing_vram_gb() -> float | None:
    """The memory figure tier choices use: the card's own on NVIDIA and XPU,
    with the Vulkan margin on AMD/Intel (llm.manager.sizing_gb)."""
    from llm.manager import sizing_gb

    vram, card = _gpu_sizing()
    return sizing_gb(vram, card.vendor if card else None)
