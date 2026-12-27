"""An MCP server for Clips Kitty, spoken over stdio.

Lets Claude, ChatGPT, Cursor or any MCP client drive the engine in plain
language: queue a stream, watch the job, read back the clips it chose, export
one. It is a translation layer over the local HTTP API documented in
docs/API.md, which is the same API the desktop app and the OBS plugin use.

Two deliberate choices.

**No dependency.** MCP's stdio transport is newline-delimited JSON-RPC, which
the standard library already does. requirements.txt is a pinned list where
every line has a reason, and an SDK would also mean a new hidden import in
clips-studio.spec and a re-frozen backend, all for about 150 lines of
protocol. So this imports nothing that is not in Python.

**No second engine.** Every tool asks the running engine over
127.0.0.1:8765 rather than importing the pipeline. An agent that imported it
would start renders in a process with no queue, no database discipline and no
window showing the user what is happening.

Run it:

    python main.py mcp                 # from a source checkout
    api.exe mcp                        # inside an installed build

The engine has to be running: open Clips Kitty, or `python main.py serve`.
"""

import io
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

from publish import targets
from publish.errors import PublishError

# The version this server prefers. A client asking for an older one gets that
# version back if we know it, per the spec's version negotiation.
PROTOCOL_VERSION = "2025-06-18"
KNOWN_PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")

# JSON-RPC error codes (the ones this server can produce).
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602

NOT_RUNNING = (
    "Clips Kitty is not answering on {base}. Open the app, or start the engine "
    "on its own with: python main.py serve"
)


def api_base() -> str:
    """Where the engine is listening. `CLIPS_STUDIO_API` overrides it, matching
    the other CLIPS_STUDIO_* overrides in core/binaries.py."""
    return (os.environ.get("CLIPS_STUDIO_API") or "http://127.0.0.1:8765").rstrip("/")


def _app_version() -> str:
    try:
        from server.feedback import _app_version as version_of_app

        return str(version_of_app().get("app", "unknown"))
    except Exception:
        return "unknown"


def _request(method: str, path: str, body: dict | None = None, timeout: float | None = 60.0):
    """One call to the local API. Raises urllib errors; callers turn those into
    tool errors rather than protocol errors, because a stopped engine is a
    situation to explain, not a malformed request."""
    req = urllib.request.Request(
        api_base() + path,
        method=method,
        data=json.dumps(body).encode("utf-8") if body is not None else None,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as response:
        raw = response.read()
    return json.loads(raw) if raw else {}


# ---- the tools ---------------------------------------------------------------
#
# Every description carries the trap that goes with it, because an agent only
# ever sees these words. docs/API.md documents the same traps for humans.


def _caption_presets() -> list[tuple[str, str]]:
    """(id, name) of every caption look: Clips Kitty Editor's text presets,
    config/caption_presets.json (video/caption_presets.py). Read here with
    the standard library, as mcp.py stays stdlib-only."""
    import json
    from pathlib import Path

    try:
        data = json.loads((Path(__file__).resolve().parent.parent / "config" / "caption_presets.json")
                          .read_text(encoding="utf-8"))
        found = [(str(p["id"]), str(p.get("name") or p["id"])) for p in data.get("presets") or ()
                 if isinstance(p, dict) and p.get("id")]
    except (OSError, ValueError, AttributeError, KeyError):
        found = []
    return found or [("concat.bold-caption", "Bold caption")]


CAPTION_PRESETS = _caption_presets()
CAPTION_SIZES = ("small", "medium", "large")
CAPTION_POSITIONS = ("bottom", "middle", "top")
# Kept in step with video/caption_presets.py SAFE_ZONE_CHOICES.
CAPTION_SAFE_ZONES = ("off", "tiktok", "reels", "shorts")


def _caption_style(raw: dict) -> dict:
    """Validate what the model asked for against what the renderer accepts.

    Wrong values here are not obvious later: an unknown look falls back
    silently, so every clip of a stream renders in the wrong one. Saying no now
    lets the model correct itself, which it cannot do once the clips exist.
    """
    if not isinstance(raw, dict):
        raise ValueError("caption_style must be an object.")
    style: dict = {}

    if raw.get("preset") is not None:
        wanted = str(raw["preset"]).strip().casefold()
        match = next((i for i, n in CAPTION_PRESETS if wanted in (i.casefold(), n.casefold())), None)
        if match is None:
            raise ValueError(
                f"No caption look called {raw['preset']!r}. Choose one of: "
                f"{', '.join(i for i, _ in CAPTION_PRESETS)}."
            )
        style["preset"] = match

    if raw.get("size") is not None:
        size = str(raw["size"]).strip().casefold()
        if size not in CAPTION_SIZES:
            raise ValueError(f"Caption size {raw['size']!r} is not one of: {', '.join(CAPTION_SIZES)}.")
        style["size"] = size

    if raw.get("position") is not None:
        pos = str(raw["position"]).strip().casefold()
        pos = {"center": "middle", "centre": "middle"}.get(pos, pos)
        if pos not in CAPTION_POSITIONS:
            raise ValueError(
                f"Caption position {raw['position']!r} is not one of: "
                f"{', '.join(CAPTION_POSITIONS)}."
            )
        style["position"] = pos

    if raw.get("words_per_caption") is not None:
        style["words_per_caption"] = max(1, min(6, int(raw["words_per_caption"])))

    for key in ("x", "y"):
        if raw.get(key) is not None:
            value = raw[key]
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 1:
                raise ValueError(f"Caption {key} {value!r} is not a number from 0 to 1.")
            style[key] = round(float(value), 4)

    if raw.get("safe_zone") is not None:
        zone = str(raw["safe_zone"]).strip().casefold()
        zone = {"none": "off", "youtube": "shorts", "instagram": "reels"}.get(zone, zone)
        if zone not in CAPTION_SAFE_ZONES:
            raise ValueError(
                f"Caption safe zone {raw['safe_zone']!r} is not one of: "
                f"{', '.join(CAPTION_SAFE_ZONES)}."
            )
        style["safe_zone"] = zone
    return style


def _branding_id(name: str) -> int:
    """Turn a watermark profile's name into its id.

    A model cannot know the id, and guessing one would brand every clip of a
    stream with the wrong logo. An unknown name lists the real ones instead,
    so the next attempt can be right rather than another guess.
    """
    profiles = _request("GET", "/branding") or []
    wanted = name.strip().casefold()
    for row in profiles:
        if str(row.get("name", "")).strip().casefold() == wanted:
            return int(row["id"])
    for row in profiles:
        if wanted and wanted in str(row.get("name", "")).casefold():
            return int(row["id"])
    names = ", ".join(repr(str(r.get("name", ""))) for r in profiles)
    raise ValueError(
        f"No watermark called {name!r}. "
        + (f"Saved profiles: {names}." if names else "None are saved yet.")
    )


# What the person wants the clips to be about (analysis/intent.py). It only
# adds points, so it is described as a direction, never as a filter.
FOCUS_PARAM = {
    "type": "string",
    "description": (
        "What the person wants the clips to be about or to include, in their own words: "
        "a topic they talk about, a moment that happened, a time range (\"1:35-1:55\", "
        "\"near the end\"), or a style (funny moments, laughing, hype, reactions). Pass "
        "their sentence as written, keeping words like \"make sure\" and \"at least two\": "
        "those make it a must-have. It adds weight to those moments and never removes "
        "others, so \"avoid X\" is not something it can do."
    ),
}

# The Sports toggle (docs/SPORTS.md). The choices are the engine's (GET
# /sports); a wrong one comes back as a 400 that lists the right ones.
SPORT_PARAM = {
    "type": "object",
    "description": (
        "The video is a match or a game: its moments (soccer: goals, saves, cards; basketball: "
        "dunks, threes, blocks, game winners, and the crowd, bench and courtside reactions) are "
        "found from the crowd, the commentary and the scoreboard, one clip per moment with its "
        "build-up and reaction, framed to follow the play. Not with gaming or podcast."
    ),
    "properties": {
        "name": {"type": "string", "description": "The sport: soccer or basketball"},
        "highlights": {
            "type": "string",
            "description": (
                "Which moments become clips. Soccer: best (default), goals, goals_celebrations, saves, "
                "chances, attacking, cards, penalties, or custom (with request). Basketball: best "
                "(default), plays_reactions (the plays with the reactions after them), scoring, dunks, "
                "threes, blocks, steals, assists, clutch, fan_reactions, celebrity_reactions, "
                "crowd_reactions, bench_reactions (any reactions choice can take a request: \"fans "
                "reacting to the dunks\" is fan_reactions with request \"the dunks\"), or custom "
                "(with request)"
            ),
        },
        "period": {
            "type": "string",
            "description": (
                "Soccer only: full (default), first_half, second_half or extra_time. Basketball "
                "always clips the whole game"
            ),
        },
        "teams": {
            "type": "string",
            "description": (
                "Teams or players to favour, as the person named them (\"Lakers\", \"Curry\"; never "
                "guess or complete a name)"
            ),
        },
        "request": {
            "type": "string",
            "description": (
                "With highlights=custom or a basketball reactions choice: the moments wanted, in the "
                "person's words"
            ),
        },
        # The app's Sport row has no box for these: they're said here instead.
        "events": {
            "type": "string",
            "description": (
                "The match's events exactly as the person typed them, one per line, each a time and "
                "what happened (\"18:16 Goal Player A\", \"45+2' yellow card\", \"09:22 Kick off\"): each "
                "becomes a clip. Only what they wrote; never invent or complete any"
            ),
        },
        "screen": {
            "type": "string",
            "enum": ["safe", "full"],
            "description": (
                "Basketball only, the Crop: safe (default) keeps the game between the apps' top bar and "
                "the caption at the bottom, with a blurred band above and below; full fills the whole "
                "phone screen. Only full when the person asks for full screen"
            ),
        },
        "reels": {
            "type": "array",
            "items": {"type": "string", "enum": ["recap", "teams", "players"]},
            "description": (
                "Story reels joined from the match's clips, only when the person asks for them: recap "
                "(every goal, card and save in one video), teams (a video per team), players (a video "
                "per player named in two moments or more)"
            ),
        },
    },
    "required": ["name"],
}


PIPELINE_PARAM = {
    "type": "object",
    "description": "An installed, enabled SDK pipeline. For a Gaming detector also set gaming=true. Use its actual id, never guess.",
    "properties": {"id": {"type": "string"}, "settings": {"type": "object"}},
    "required": ["id"],
    "additionalProperties": False,
}

TWO_PEOPLE_PARAM = {
    "type": "boolean",
    "description": (
        "Keeps both people on screen, one above the other, instead of moving to whoever talks. "
        "Only when the user asks for it. Parts with one person, or two too close together, are framed as usual. "
        "Not with gaming, sport, vertical_live or longform."
    ),
}

GAMING_LAYOUT_PARAM = {
    "type": "object",
    "description": (
        "The existing Gaming layout and webcam/game boxes, validated by the engine. "
        "Omit to use Gaming's automatic layout detector. Set only from the user's chosen layout."
    ),
}


def _queue_video(args: dict) -> str:
    body: dict = {"url": args["url"]}
    for key in ("force", "min_score", "max_clips", "podcast", "two_people", "vertical_live", "gaming", "long_clips",
                "captions", "focus", "sport", "pipeline", "gaming_layout", "gaming_scoring"):
        if args.get(key) is not None:
            body[key] = args[key]
    if args.get("watermark"):
        body["watermark_profile_id"] = _branding_id(args["watermark"])
    elif args.get("watermark_profile_id"):
        # The Generate bar's branding (the box fills it in, agent.with_defaults).
        body["watermark_profile_id"] = int(args["watermark_profile_id"])
    # The model names a mode; the bar sends {"mode": ..., "shorts": ...} as is.
    if isinstance(args.get("longform"), dict):
        body["longform"] = args["longform"]
    elif args.get("longform"):
        body["longform"] = {"mode": args["longform"]}
    if args.get("caption_style"):
        body["caption_style"] = _caption_style(args["caption_style"])
    # Passed through as written. Normalising happens once, in the pipeline's
    # own _clean_hashtags, rather than in a second copy of the same rules here.
    tags = [str(h).strip() for h in (args.get("hashtags") or []) if str(h).strip()]
    if tags:
        body["hashtags"] = tags
    # "Process this and publish them" cannot be one step: queueing returns in a
    # second and the clips appear an hour later. The job carries the second
    # half so it survives the wait (server/jobs.py runs it on completion).
    if args.get("publish_when_done"):
        try:
            platforms = targets.read_platforms(args["publish_when_done"])
            choice = targets.read_accounts(targets.choice_from_args(args))
            if "" in choice:
                choice = targets.keep_choice(choice, platforms)
            targets.settle_platforms(platforms, choice, default="")
            _refuse_open_channels(args, platforms)
        except PublishError as e:
            return f"That was refused, and nothing was queued: {e.message}"
        body["then"] = {"action": "publish", "platforms": platforms,
                        **({"accounts": choice} if choice else {})}
    try:
        out = _request("POST", "/jobs", body)
    except urllib.error.HTTPError as e:
        # The engine keeps the exact channels from now on, and refuses one
        # that isn't connected: said, never queued without it.
        if e.code != 400 or "then" not in body:
            raise
        try:
            detail = str(json.loads(e.read() or b"{}").get("detail") or "")
        except (ValueError, AttributeError):
            detail = ""
        return f"That was refused, and nothing was queued: {detail.removeprefix('then: ')}"
    if out.get("job_id") is None:
        if out.get("already_processed"):
            return (
                f"Not queued: {out.get('video_id')} was processed before, and doing it "
                "again would cost an hour and produce duplicate clips. Use list_clips to "
                "read what it already produced, or pass force=true to mean it."
            )
        if out.get("already_queued"):
            return f"Not queued: it is already waiting as job {out.get('queued_job_id')}."
        return f"Not queued: {json.dumps(out)}"
    return (
        f"Queued as job {out['job_id']}. A long stream takes a while, so poll job_status "
        "rather than waiting on this call."
    )


def _refuse_open_channels(args: dict, platforms: list[str]) -> None:
    """"Publish when done" posts with no card, so on a platform with several
    connected channels the call has to say which, or "all"."""
    said = targets.read_accounts(targets.choice_from_args(args), keep_all=True)
    if said.get("") or all(p in said for p in platforms):
        return
    status = _request("GET", "/woopsocial/status") or {}
    if not (status.get("enabled") and status.get("has_key")):
        return   # nothing to post through yet: said when the job is done
    try:
        rows = (_request("GET", "/woopsocial/connections") or {}).get("accounts") or []
    except Exception:
        raise targets.AccountChoiceError(
            "The channels connected to WoopSocial could not be read. Try again in a moment.") from None
    still = targets.left_open(said, rows, platforms, said)
    if still:
        raise targets.ask_which(still)


def _queue_local_file(args: dict) -> str:
    body = {"path": args["path"]}
    # podcast, long_clips and gaming_scoring come from the app's Generate bar
    # (the box fills them in, server/agent.py with_defaults), as with a link.
    for key in ("force", "min_score", "max_clips", "captions", "pipeline", "gaming_layout",
                "podcast", "two_people", "long_clips", "gaming_scoring"):
        if args.get(key) is not None:
            body[key] = args[key]
    if args.get("caption_style"):
        body["caption_style"] = _caption_style(args["caption_style"])
    if isinstance(args.get("longform"), dict):
        body["longform"] = args["longform"]
    elif args.get("longform"):
        body["longform"] = {"mode": args["longform"]}
    if args.get("watermark_profile_id"):
        body["watermark_profile_id"] = int(args["watermark_profile_id"])
    if args.get("title"):
        body["title"] = args["title"]
    # Worth passing: creator profiles key off the channel, so an empty one means
    # catchphrase learning and preference history quietly skip this video.
    if args.get("channel"):
        body["channel"] = args["channel"]
    if args.get("vertical_live"):
        body["vertical_live"] = True
    if args.get("gaming"):
        body["gaming"] = True
    if args.get("focus"):
        body["focus"] = args["focus"]
    if args.get("sport"):
        body["sport"] = args["sport"]
    # Where the file came from (a downloaded live's page), only when known.
    if args.get("source_url"):
        body["source_url"] = args["source_url"]
    # No timeout, as Add videos has none: /videos/local imports the whole
    # file inside the request (a remux, or a full convert for WMV, ProRes,
    # MPEG-2 and old AVI), which takes minutes on a multi-GB VOD. Cut off at
    # 60 s, the engine still finished the import and added the job, but the
    # caller was told it failed, and a retry queued a second full run.
    out = _request("POST", "/videos/local", body, timeout=None)
    if out.get("job_id") is None:
        return f"Not queued: {json.dumps(out)}"
    return f"Queued as job {out['job_id']} (video {out.get('video_id')})."


def _job_status(args: dict) -> str:
    job = _request("GET", f"/jobs/{int(args['job_id'])}")
    line = (
        f"Job {job.get('id')}: {job.get('status')} | video {job.get('video_id') or '?'} "
        f"| {job.get('title') or 'title not known yet'}"
    )
    if job.get("error"):
        line += f"\nerror: {job['error']}"
    if job.get("status") == "done" and job.get("video_id"):
        line += f"\nRead the clips with list_clips on video_id {job['video_id']}."
    return line


def _queue_status(_args: dict) -> str:
    queue = _request("GET", "/queue")
    counts = {k: len(queue.get(k) or []) for k in ("processing", "queued", "completed", "failed")}
    text = (
        f"processing {counts['processing']}, waiting {counts['queued']}, "
        f"done {counts['completed']}, failed {counts['failed']}, "
        f"room for {queue.get('capacity')} more"
    )
    if queue.get("paused"):
        # A paused queue that nobody un-paused looks exactly like a broken app.
        text += (
            "\nThe queue is PAUSED, so nothing new will start until it is resumed: "
            "start_queue resumes it."
        )
    estimate = queue.get("estimate") or {}
    if estimate.get("confident"):
        text += f"\nRoughly {int(estimate.get('queued_seconds', 0) / 60)} minutes of work waiting."
    return text


def _start_queue(_args: dict) -> str:
    """The Queue page's Start queue button.

    The queue starts paused and POST /jobs does not start it, so a job queued
    from here waits until someone presses Start. This presses it.
    """
    _request("POST", "/queue/resume")
    queue = _request("GET", "/queue")
    running = len(queue.get("processing") or [])
    waiting = len(queue.get("queued") or [])
    if not running and not waiting:
        # "Nothing to change" (server/agent.py _NOTHING_CHANGED): the chat must
        # not read this as a run that started (bb X1: "send" got "I've started").
        return "Nothing to change: nothing is waiting in the queue, so no run started. Queue a video first."
    if running:
        return (
            f"The queue is running: {running} processing now, {waiting} waiting. "
            "Follow it with job_status."
        )
    return (
        f"The queue is running: {waiting} waiting; the first starts now. "
        "Follow it with job_status."
    )


def _utc_time(value: str) -> str:
    """'2026-11-22T15:00:00Z' as '2026-11-22 15:00 UTC'; anything unreadable as given."""
    try:
        moment = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except ValueError:
        return str(value)
    if moment.tzinfo is not None:
        moment = moment.astimezone(timezone.utc)
    return moment.strftime("%Y-%m-%d %H:%M UTC")


def _post_line(post: dict) -> str:
    """One post of a clip, in the words clip_posts promises."""
    where = f"{post.get('platform') or '?'} ({post.get('provider') or '?'})"
    state = str(post.get("state") or "")
    if post.get("live") and post.get("post_url"):
        return f"{where}: LIVE {post['post_url']}"
    if state == "published":
        return f"{where}: published, link not known yet (links arrive within minutes; check again)"
    if state in ("failed", "rejected"):
        return f"{where}: failed: {post.get('error') or 'no reason given'}"
    # A direct YouTube upload keeps its publish time after that time has
    # passed, so the time is shown only while the post is still waiting.
    if state in POST_STATES_WAITING and post.get("scheduled_for"):
        return f"{where}: scheduled for {_utc_time(post['scheduled_for'])}"
    if state == "private":
        return f"{where}: private on YouTube (not public, so there is no link to share)"
    if state == "checking":
        return f"{where}: its time has passed; checking whether it went live (check again in a few minutes)"
    return f"{where}: {state or 'unknown'}"


POST_STATES_WAITING = ("scheduled", "queued", "processing")


class ToolError(Exception):
    """A tool's own answer that is an error, with words meant for the agent."""


ENGINE_TOO_OLD = (
    "This Clips Kitty engine is too old for clip_posts: it has no way to read a "
    "clip's posts. Update Clips Kitty to the latest version, then ask again."
)


# server/agent.py cuts a tool's output at 4,000 characters; this stays under it.
CLIP_POSTS_MAX_LINES = 40
CLIP_POSTS_MAX_CHARS = 3500


def _posts_of(clip_id: int) -> list:
    try:
        out = _request("GET", f"/clips/{int(clip_id)}/posts")
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
        # The engine says "no such clip" for a clip it does not have. Any
        # other 404 (FastAPI's own "Not Found") means the route itself is
        # missing: an engine from before GET /clips/{id}/posts.
        try:
            detail = json.loads(e.read().decode("utf-8", "replace") or "{}").get("detail")
        except (ValueError, AttributeError, OSError):
            detail = None
        if detail == "no such clip":
            raise LookupError(f"No clip with id {int(clip_id)}. list_clips shows the ids.") from None
        raise ToolError(ENGINE_TOO_OLD) from None
    return list(out.get("posts") or [])


def _clip_posts(args: dict) -> str:
    """Where clips were posted and whether each post is live, with its link.
    Read-only: it never posts or changes anything."""
    has_clip = args.get("clip_id") not in (None, "")
    has_video = args.get("video_id") not in (None, "")
    if has_clip == has_video:
        return "Give exactly one: clip_id for one clip, or video_id for every clip of a video."

    try:
        if has_clip:
            clip_id = int(args["clip_id"])
            found = _posts_of(clip_id)
            if not found:
                return f"Clip {clip_id} has not been posted anywhere."
            return "\n".join([f"Clip {clip_id}:"] + [f"  {_post_line(p)}" for p in found])

        video_id = str(args["video_id"]).strip()
        # Quoted: a space or an emoji in a mistyped id would otherwise be an
        # invalid URL, which urllib raises past every handler here.
        clips = _request("GET", f"/videos/{urllib.parse.quote(video_id, safe='')}/clips") or []
        if not clips:
            return (
                f"No clips for {video_id}. Either it produced none, or the id is wrong: "
                "list_videos shows the ids that exist."
            )
        lines: list[str] = []
        not_posted = 0
        for clip in clips:
            found = _posts_of(int(clip["id"]))
            if not found:
                not_posted += 1
                continue
            lines.append(f"Clip {clip['id']}:")
            lines += [f"  {_post_line(p)}" for p in found]
    except LookupError as e:
        return str(e)

    if not lines:
        return f"None of the {len(clips)} clips of {video_id} has been posted anywhere."
    shown: list[str] = []
    for line in lines:
        if len(shown) >= CLIP_POSTS_MAX_LINES or sum(len(s) + 1 for s in shown) + len(line) > CLIP_POSTS_MAX_CHARS:
            break
        shown.append(line)
    left_out = len(lines) - len(shown)
    if left_out:
        shown.append(f"... {left_out} more line(s) left out; ask about one clip with clip_id.")
    if not_posted:
        shown.append(f"{not_posted} clip{'' if not_posted == 1 else 's'} not posted anywhere.")
    return "\n".join(shown)


def _list_videos(_args: dict) -> str:
    videos = _request("GET", "/videos")
    if not videos:
        return "No videos processed yet."
    lines = [
        f"{v['video_id']}  {v.get('clip_count', 0):>3} clips  {v.get('status')}  "
        f"{(v.get('title') or '').strip()[:70]}"
        for v in videos[:40]
    ]
    return "\n".join(lines)


def _mp4_seconds(path) -> float | None:
    """A clip file's length from its MP4 header (moov/mvhd), or None.

    Read rather than run through FFprobe: list_clips can show a dozen clips,
    and this costs a few small reads each. The file includes the end card, so
    it can be longer than the clip's window in the video.
    """
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            end = f.tell()
            return _box_seconds(f, 0, end, inside_moov=False)
    except (OSError, TypeError, ValueError):
        return None


def _box_seconds(f, start: int, end: int, inside_moov: bool) -> float | None:
    pos = start
    while pos + 8 <= end:
        f.seek(pos)
        header = f.read(8)
        if len(header) < 8:
            return None
        size, kind = int.from_bytes(header[:4], "big"), header[4:8]
        body = pos + 8
        if size == 1:
            size = int.from_bytes(f.read(8), "big")
            body = pos + 16
        elif size == 0:
            size = end - pos
        if size < 8:
            return None
        if not inside_moov and kind == b"moov":
            return _box_seconds(f, body, pos + size, inside_moov=True)
        if inside_moov and kind == b"mvhd":
            f.seek(body)
            version = f.read(1)
            if not version:
                return None
            f.read(3)  # flags
            if version[0] == 1:
                f.read(16)  # creation and modification times
                scale = int.from_bytes(f.read(4), "big")
                length = int.from_bytes(f.read(8), "big")
            else:
                f.read(8)
                scale = int.from_bytes(f.read(4), "big")
                length = int.from_bytes(f.read(4), "big")
            return length / scale if scale else None
        pos += size
    return None


def _list_clips(args: dict) -> str:
    video_id = str(args["video_id"])
    clips = _request("GET", f"/videos/{video_id}/clips")
    if not clips:
        # An unknown id returns 200 [], so a typo looks like a video with no clips.
        return (
            f"No clips for {video_id}. Either it produced none, or the id is wrong: "
            "list_videos shows the ids that exist."
        )
    lines = []
    for clip in clips:
        start, end = clip.get("start_s", 0), clip.get("end_s", 0)
        start_minutes, start_seconds = divmod(round(start), 60)
        end_minutes, end_seconds = divmod(round(end), 60)
        exported = " (exported)" if clip.get("exported_at") else ""
        # The file's own length, so "the last 3 seconds" can be worked out.
        seconds = _mp4_seconds(clip["path"]) if clip.get("path") else None
        length = f"file {seconds:.1f}s  " if seconds else ""
        lines.append(
            f"[{clip['id']}] score {clip.get('score', 0):>3}  "
            f"{start_minutes}m{start_seconds:02d}s-{end_minutes}m{end_seconds:02d}s  {length}"
            f"{(clip.get('title') or clip.get('hook') or '').strip()[:70]}{exported}"
        )
    return "\n".join(lines)


def _clip_captions(args: dict) -> str:
    out = _request("GET", f"/clips/{int(args['clip_id'])}/captions")
    lines = out.get("lines") or []
    if not lines:
        return "No captions for that clip."
    return "\n".join(f"{ln['start']:>6.2f}  {ln['text']}" for ln in lines)


def _set_clip_text(args: dict) -> str:
    """A clip's title, description and hashtags, through PATCH /clips/{id}:
    the same call the Clips page's text boxes make. Only what was passed is
    sent, so a new title leaves the description alone."""
    clip_id = int(args["clip_id"])
    body: dict = {}
    for key in ("title", "description"):
        if args.get(key) is not None:
            body[key] = str(args[key])
    if args.get("hashtags") is not None:
        raw = args["hashtags"]
        if isinstance(raw, str):
            raw = raw.replace(",", " ").split()
        body["hashtags"] = [str(h).strip() for h in raw if str(h).strip()]
    if not body:
        return "Nothing changed: pass a title, a description or hashtags."
    if not body.get("title", "x").strip():
        return "Nothing changed: a clip's name can't be empty. This is its name in the Library, not a title shown in the video."
    try:
        clip = _request("PATCH", f"/clips/{clip_id}", body)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return f"There is no clip {clip_id}. list_clips shows the ids that exist."
        raise
    tags = " ".join(f"#{str(h).lstrip('#')}" for h in clip.get("hashtags") or [])
    lines = [f"Clip {clip_id} updated."]
    if "title" in body:
        lines.append(f"Title: {clip.get('title', '')}")
    if "description" in body:
        lines.append(f"Description: {clip.get('description', '')}")
    if "hashtags" in body:
        lines.append(f"Hashtags: {tags or '(none)'}")
    return "\n".join(lines)


def _export_clip(args: dict) -> str:
    out = _request(
        "POST", f"/clips/{int(args['clip_id'])}/export", {"folder": args["folder"]}
    )
    exported = out.get("exported") or []
    if not exported:
        # 200 with an empty list is what a missing clip looks like here.
        return "Nothing was exported. Check the clip id with list_clips and the folder path."
    return "Exported:\n" + "\n".join(str(p) for p in exported)


def _engine_status(_args: dict) -> str:
    health = _request("GET", "/health", timeout=10.0)
    return (
        f"Clips Kitty {health.get('app_version', '?')} is running at {api_base()} "
        f"(API v{health.get('api_version', '?')})."
    )


def _youtube_status(_args: dict) -> str:
    status = _request("GET", "/youtube/status")
    if not status.get("enabled"):
        return (
            "YouTube publishing is switched off. Open Clips Kitty, go to Settings, and "
            "turn on Publish to YouTube. It needs the user's own Google key, so this is "
            "not something to work around from here."
        )
    if not status.get("connected"):
        return "YouTube is on but no channel is connected. Connect one in Settings."
    channel = (status.get("channel") or {}).get("title") or "a channel"
    quota = status.get("quota") or {}
    return (
        f"Connected to {channel}. "
        f"{quota.get('remaining', '?')} of {quota.get('uploads_limit', '?')} uploads left today."
    )


def _uploadpost_status(_args: dict) -> str:
    status = _request("GET", "/uploadpost/status")
    if not status.get("enabled"):
        return (
            "Multi-platform publishing is switched off. Open Clips Kitty, go to Settings, "
            "and turn on Publish to several platforms. It needs the user's own Upload-Post "
            "API key, so this is not something to work around from here."
        )
    if not status.get("has_key"):
        return (
            "Multi-platform publishing is on but no Upload-Post API key is saved. The user "
            "adds theirs in Settings; it cannot be supplied from here."
        )
    platforms = status.get("platforms") or []
    last = f" Last used: {', '.join(platforms)}." if platforms else ""
    return (
        f"Upload-Post is connected on profile '{status.get('profile') or '?'}'.{last} "
        "Use uploadpost_publish to send a clip to several platforms at once."
    )


def _uploadpost_publish(args: dict) -> str:
    """Kept out of the model's hands — see HUMAN_ONLY in server/agent.py.

    Registered anyway so the MCP server can offer it to a client where a
    human is the one clicking, which is the same arrangement
    publish_plan_execute has.
    """
    clip_id = args.get("clip_id")
    if not clip_id:
        return "Which clip? Give clip_id."
    platforms = args.get("platforms") or []
    if not platforms:
        return "Which platforms? Give a list, e.g. ['youtube', 'tiktok']."

    body = {"platforms": platforms, "title": args.get("title") or ""}
    for key in ("description", "first_comment", "scheduled_date", "timezone"):
        if args.get(key):
            body[key] = args[key]
    if args.get("add_to_queue"):
        body["add_to_queue"] = True
    try:
        body["platforms"] = targets.read_platforms(platforms)
        wanted = targets.read_profile(targets.choice_from_args(args))
    except PublishError as e:
        return f"That was refused: {e.message}"
    if wanted:
        body["profile"] = wanted

    out = _request("POST", f"/uploadpost/clips/{int(clip_id)}/publish", body)
    rows = out.get("platforms") or []
    lines = [f"Started. Reference {out.get('request_id') or '?'}."]
    for row in rows:
        lines.append(f"  {row.get('platform')}: {row.get('state')}")
    return chr(10).join(lines)


def _uploadpost_result(args: dict) -> str:
    clip_id = args.get("clip_id")
    if not clip_id:
        return "Which clip? Give clip_id."
    out = _request("GET", f"/uploadpost/clips/{int(clip_id)}")
    rows = out.get("platforms") or []
    if not rows:
        return "That clip has not been published through Upload-Post."
    lines = []
    for row in rows:
        where = f" {row.get('post_url')}" if row.get("post_url") else ""
        why = f" ({row.get('error')})" if row.get("error") else ""
        lines.append(f"{row.get('platform')}: {row.get('state')}{where}{why}")
    return chr(10).join(lines)


def _woopsocial_status(_args: dict) -> str:
    status = _request("GET", "/woopsocial/status")
    if not status.get("enabled"):
        return (
            "Publishing through WoopSocial is switched off. The person turns it on in "
            "Settings and adds their own API key; it cannot be done from here."
        )
    if not status.get("has_key"):
        return "WoopSocial is on but no API key is saved. The person adds theirs in Settings."
    platforms = status.get("platforms") or []
    last = f" Last used: {', '.join(platforms)}." if platforms else ""
    # The connected accounts by name, so a request like "on my second YouTube
    # channel" can be passed to schedule_clips_plan as accounts.
    names = ""
    try:
        got = _request("GET", "/woopsocial/connections")
        accounts = [f"{a.get('platform')}: {a.get('username') or a.get('id')}"
                    for a in got.get("accounts") or []]
        if accounts:
            names = " Connected accounts: " + "; ".join(accounts) + "."
    except Exception:
        names = ""
    return f"WoopSocial is connected.{last}{names}"


def _schedule_clips_plan(args: dict) -> str:
    return plan_clips(args, "named")[0]


def plan_clips(args: dict, channel_rule: str) -> tuple[str, dict | None]:
    """Work out a posting schedule: (the words for the model, the plan or
    None). Creates nothing and publishes nothing. `channel_rule` is the batch
    routes': "named" refuses a plan that leaves several channels open, "card"
    is AI Chat, where the person ticks them.

    The half of batch publishing a model is allowed to run. Turning a
    video's clips into a month of posts is exactly the sort of thing worth
    asking for in a sentence, but it ends in dozens of public posts that
    cannot be taken back — so this describes the schedule and a person
    presses the button.
    """
    clip_ids = list(args.get("clip_ids") or [])
    video_id = str(args.get("video_id") or "")

    if not clip_ids and video_id:
        clips = _request("GET", f"/videos/{video_id}/clips") or []
        clip_ids = [c["id"] for c in clips if c.get("path")]
    if not clip_ids:
        return (
            "Which clips? Give clip_ids, or a video_id to take every rendered clip "
            "from that video."
        ), None

    try:
        body = {**schedule_body(args, clip_ids), "channel_rule": channel_rule}
    except PublishError as e:
        return f"That was refused: {e.message}", None
    out = _request("POST", "/woopsocial/batch/plan", body)
    items = out.get("items") or []
    if not items:
        return "Nothing to schedule: " + (
            "; ".join(out.get("warnings") or []) or "no rendered clips."
        ), out

    labels = out.get("account_labels") or {}
    boxes = out.get("channels") or {}
    where = ", ".join(
        f"{p} ({labels[p]})" if labels.get(p) else f"{p} (no channel ticked yet)" if p in boxes else p
        for p in (out.get("platforms") or [])
    )
    every = out.get("every_hours") or 0
    per_day = out.get("per_day") or 0
    if per_day:
        gap = out.get("gap_hours") or 1
        spacing = (
            f"{per_day} a day, {gap:g} hour{'s' if gap != 1 else ''} apart, "
            "after what is already scheduled"
        )
    elif every:
        spacing = f"one every {every:g} hours"
    else:
        spacing = "all at once"
    lines = [
        f"This is the plan. NOTHING has been posted yet. {len(items)} clip(s) to "
        f"{where}, {spacing}.",
        "",
    ]
    for item in items[:20]:
        when = item.get("publish_at") or "as soon as it uploads"
        lines.append(f"  clip {item['clip_id']}: {item['title'][:60]}  ->  {when}")
    if len(items) > 20:
        lines.append(f"  … and {len(items) - 20} more")
    tags = out.get("hashtags") or []
    if tags:
        lines.append("")
        lines.append("  adding to every one: " + " ".join("#" + t for t in tags))
    for warning in out.get("warnings") or []:
        lines.append(f"  warning: {warning}")
    if boxes:
        lines += ["", "The person ticks the channels on the plan card and presses its button. "
                      "Say the card is ready, and don't say which channel it goes to."]
    else:
        lines += [
            "",
            "Show this to the person and get a clear yes before anything is posted. "
            + "Posts cannot be taken back, and they go to their real accounts.",
        ]
        if out.get("accounts") and out.get("accounts_read") is not False:
            # The exact channels of this plan, so a channel connected or
            # swapped before the yes never gets these posts.
            lines.append("When it is agreed, call schedule_clips_execute with the same clips and "
                         f"accounts {json.dumps(out['accounts'])}.")
    return chr(10).join(lines), out


def schedule_body(args: dict, clip_ids: list) -> dict:
    """What the batch routes are sent for a tool call, one reading of it for
    the plan, its card (server/api.py) and the send. The channel is read in
    any form a model writes it (publish/targets.py) and refused with a
    PublishError when it can't be, never left out. "all" goes along as it is:
    every account said out loud is not the same as none said."""
    choice = targets.read_accounts(targets.choice_from_args(args), keep_all=True)
    platforms = targets.read_platforms(args.get("platforms"))
    if platforms:
        targets.settle_platforms(platforms, targets.without_all(choice))
        choice = {p: names for p, names in choice.items() if not p or p in platforms}
    else:
        platforms = targets.settle_platforms([], choice)
    hashtags = args.get("hashtags") or []
    body = {
        "clip_ids": clip_ids,
        "platforms": platforms,
        "hashtags": [h for h in (hashtags.split() if isinstance(hashtags, str) else hashtags) if h],
        **_spacing(args),
    }
    if args.get("start_at"):
        body["start_at"] = args["start_at"]
    if choice:
        by_platform = {p: names[0] if len(names) == 1 else names for p, names in choice.items()}
        # Names without a platform: the engine looks up whose they are.
        loose = by_platform.pop("", None)
        if loose is None:
            body["accounts"] = by_platform
        elif by_platform:
            raise targets.AccountChoiceError(f"Say which platform each channel is on. {targets.HOW}")
        else:
            body["accounts"] = {platforms[0]: loose} if len(platforms) == 1 else loose
    return body


def _spacing(args: dict) -> dict:
    """How far apart the posts go, as the batch routes take it.

    A daily budget unless told otherwise. A flat every_hours still works when
    given, but "all at once" is never the default: WoopSocial allows about five
    YouTube posts a day and rejects the rest, which is how 32 of 37 were lost.
    """
    from server.woopsocial_service import DEFAULT_PER_DAY

    every_hours = float(args.get("every_hours") or 0)
    per_day = int(args.get("per_day") or 0)
    if not every_hours and not per_day:
        per_day = DEFAULT_PER_DAY
    out: dict = {"every_hours": every_hours}
    if per_day:
        out["per_day"] = per_day
        out["gap_hours"] = float(args.get("gap_hours") or 1)
    return out


def _schedule_clips_execute(args: dict) -> str:
    """Carry out a schedule. Offered to the model since 2026-09-22 (HUMAN_ONLY
    in server/agent.py is empty on purpose), so the tool description asks for
    the plan and a clear yes first."""
    try:
        body = {**schedule_body(args, list(args.get("clip_ids") or [])), "channel_rule": "named"}
    except PublishError as e:
        return f"That was refused: {e.message}"
    out = _request("POST", "/woopsocial/batch", body)
    started = out.get("started") or []
    skipped = out.get("skipped") or []
    lines = [f"Scheduled {len(started)} clip(s)."]
    for row in out.get("waiting") or []:
        # In the schedule, and sent by the app itself: not to be sent again.
        lines.append(f"  clip {row['clip_id']} not sent yet, it is in Schedule: {row['reason']}")
    for row in skipped:
        lines.append(f"  clip {row['clip_id']} skipped: {row['reason']}")
    return chr(10).join(lines)


def _publish_plan(args: dict) -> str:
    try:
        wanted = targets.choice_from_args(args)
    except PublishError as e:
        return f"That was refused: {e.message}"
    if wanted is not None:
        # The direct upload has one channel, the default one in Settings.
        return ("That was refused: this plan always posts to the default YouTube channel, so it can't take a "
                "channel. youtube_status names that channel. If it is the one asked for, call publish_plan again "
                "without the channel. If not, use schedule_clips_plan with accounts, or ask the person to change "
                "the default channel in Settings.")
    body = {"clip_ids": list(args.get("clip_ids") or [])}
    for key in ("start_at", "every_hours", "privacy"):
        if args.get(key) is not None:
            body[key] = args[key]
    out = _request("POST", "/publish/plan", body)
    items = out.get("items") or []
    if not items:
        return "Nothing to publish: " + ("; ".join(out.get("warnings") or []) or "no usable clips.")
    lines = ["This is the plan. NOTHING has been uploaded yet.", ""]
    for item in items:
        when = item.get("publish_at") or "as soon as it uploads"
        lines.append(f"  clip {item['clip_id']}: {item['title'][:60]}  ->  {when}")
    for warning in out.get("warnings") or []:
        lines.append(f"  warning: {warning}")
    lines += [
        "",
        "Show this to the person and get a clear yes before calling publish_plan_execute. "
        + "Uploads cannot be taken back, and each one spends their daily quota.",
    ]
    return "\n".join(lines)


def _publish_plan_execute(args: dict) -> str:
    items = args.get("items") or []
    if not items:
        return "No items were given, so nothing was published."
    out = _request("POST", "/publish/plan/execute", {"items": items})
    started, skipped = out.get("started") or [], out.get("skipped") or []
    lines = [f"Started {len(started)} upload(s)."]
    for row in skipped:
        lines.append(f"  clip {row['clip_id']} skipped: {row['reason']}")
    if started:
        lines.append("Follow them with publish_status. Uploading takes a few minutes each.")
    return "\n".join(lines)


def _publish_status(args: dict) -> str:
    clip_id = args.get("clip_id")
    if clip_id is not None:
        out = _request("GET", f"/clips/{int(clip_id)}/publish")
        upload, job = out.get("upload"), out.get("job")
        if job:
            return f"Clip {clip_id}: {job.get('status')} ({job.get('error') or 'in progress'})"
        if upload:
            return (
                f"Clip {clip_id} is on YouTube as {upload.get('youtube_id')}, "
                f"{upload.get('actual_privacy') or upload.get('privacy')}."
            )
        return f"Clip {clip_id} has not been published."
    uploads = _request("GET", "/youtube/uploads")
    rows = uploads if isinstance(uploads, list) else uploads.get("uploads") or []
    if not rows:
        return "Nothing has been published yet."
    return "\n".join(
        f"  clip {r.get('clip_id')}: {r.get('youtube_id')} "
        f"({r.get('actual_privacy') or r.get('privacy')})"
        for r in rows[:20]
    )


# ---- animations (HyperFrames, video/hyperframes.py) ----------------------------

# How long add_animation and remove_animations wait for the re-render, which
# runs in the engine's queue, before answering with the job id instead.
RENDER_WAIT_SECONDS = 240
RENDER_POLL_SECONDS = 3
_sleep = time.sleep  # replaced in tests


def _effect_length(item: dict | None) -> str:
    if not item:
        return ""
    if item.get("default_length") == "whole":
        return "Default length: the whole clip."
    if isinstance(item.get("duration"), (int, float)):
        return f"Default length: {float(item['duration']):g} s."
    return ""


def _hyperframes_catalog(args: dict) -> str:
    from video.hyperframes import PAGE_CHARS, page_lines

    name = str(args.get("effect") or args.get("block") or "").strip()
    if name:
        out = _request("GET", "/animations/catalog?" + urllib.parse.urlencode({"effect": name}), timeout=300)
        variables = out.get("variables") or []
        length = _effect_length(out.get("effect"))
        if out.get("effect") and out["effect"].get("addable") is False:
            return f"{name} can't go on a clip as a layer: it is {out['effect'].get('reason')}."
        if not variables:
            return (f"{name} has no settings: it plays as designed. {length} Use add_animation with "
                    f"effect {name!r}.").replace("  ", " ")
        lines = [f"{name} settings (pass them as add_animation's variables). {length}".strip()]
        for v in variables:
            extra = ""
            if v.get("options"):
                extra = " one of " + ", ".join(str(o.get("value")) for o in v["options"] if isinstance(o, dict))
            elif v.get("type") == "number" and (v.get("min") is not None or v.get("max") is not None):
                extra = f" {v.get('min')} to {v.get('max')}"
            lines.append(f"  {v.get('id')} ({v.get('type', 'string')}{extra}): {v.get('label') or ''}, "
                         f"default {v.get('default')!r}")
        return "\n".join(lines)
    query = str(args.get("query") or "").strip()
    try:
        page = int(args.get("page") or 1)
    except (TypeError, ValueError):
        page = 1
    # Every match in one listing; the page is cut here to fit AI Chat's tool
    # limit (server/agent.py TOOL_OUTPUT_LIMIT), previews left out.
    path = "/animations/catalog?" + urllib.parse.urlencode({"query": query, "per_page": 100})
    items = _request("GET", path, timeout=120).get("items") or []
    lines, pages = page_lines(items, page, PAGE_CHARS - 200)
    if not lines:
        return (f'No ready-made effect matches "{query}". Try other words, or ask without words for the '
                "list.")
    page = max(1, min(page, pages))
    tail = (f"Page {page} of {pages}. Ask with page {page + 1} for more. " if page < pages else
            f"Page {page} of {pages}. " if pages > 1 else "")
    return "\n".join([*lines, tail + "Give effect to see one effect's settings."])


def _hyperframes_guide(_args: dict) -> str:
    return _request("GET", "/animations/guide", timeout=60).get("guide") or ""


def _after_render(job_id: int, made: dict, done_words: str) -> str:
    """Wait a while for the re-render, then say where the clip is now. A
    re-rendered clip gets a new id; the old one is gone."""
    waited = 0.0
    while waited < RENDER_WAIT_SECONDS:
        job = _request("GET", f"/jobs/{job_id}", timeout=30)
        status = job.get("status")
        if status == "done":
            clips = _request("GET", f"/videos/{made['video_id']}/clips", timeout=30) or []
            new = next((c for c in clips if abs(float(c.get("start_s", -1)) - float(made["start_s"])) < 0.01
                        and abs(float(c.get("end_s", -1)) - float(made["end_s"])) < 0.01), None)
            if new:
                return f"{done_words} The clip's new id is {new['id']} (the old id is gone)."
            return f"{done_words} list_clips on video {made['video_id']} shows its new id."
        if status in ("failed", "cancelled"):
            raise ToolError(f"The re-render (job {job_id}) {status}: {job.get('error') or 'no reason given'}")
        if status == "queued" and _request("GET", "/queue", timeout=30).get("paused"):
            return (f"Queued as job {job_id}, but the queue is stopped: start it with start_queue. "
                    f"The clip gets a new id when the job is done (list_clips on video {made['video_id']}).")
        _sleep(RENDER_POLL_SECONDS)
        waited += RENDER_POLL_SECONDS
    return (f"Still rendering as job {job_id}. Follow it with job_status; the clip gets a new id when "
            f"it is done (list_clips on video {made['video_id']}).")


# What the animation tools say when the clip's file is an export of Clips
# Kitty Editor: a re-render starts again from the clip as the AI made it, so
# the engine refuses it (409, reason "project_export") rather than undo the
# editor's changes. One plain sentence instead of the engine's JSON, for the
# app's box and for outside agents alike (server/agent.py refusal_text).
EDITOR_EXPORT_KEPT = ("This clip was changed in Clips Kitty Editor, so it was not made again: that "
                      "would undo the editor's changes. Open it in the Editor to change it there.")


def _project_export_refusal(e: urllib.error.HTTPError) -> bool:
    """Whether this HTTP error is the engine keeping an editor export."""
    if e.code != 409:
        return False
    try:
        detail = json.loads(e.read() or b"{}").get("detail")
    except (ValueError, AttributeError):
        return False
    return isinstance(detail, dict) and detail.get("reason") == "project_export"


def _rerender(clip_id: int, overlays: list) -> dict | None:
    """Queue the clip's re-render with these overlays; None when the engine
    refused because the clip's file is an editor export."""
    try:
        return _request("POST", f"/clips/{clip_id}/render", {"render_opts": {"overlays": overlays}})
    except urllib.error.HTTPError as e:
        if _project_export_refusal(e):
            return None
        raise


# What the tools say when the clip's file came from Clips Kitty Editor and
# that project was deleted (the engine's 409, reason "project_deleted").
def _refused_detail(e: urllib.error.HTTPError) -> dict:
    try:
        detail = json.loads(e.read() or b"{}").get("detail")
    except (ValueError, AttributeError):
        return {}
    return detail if isinstance(detail, dict) else {}


# The editor reopens the project to put a change in while its window holds it.
_IN_EDITOR = {
    "applied": "",
    "held": " The editor reopens with it in a moment.",
    "later": " It goes in the next time the project opens in the Editor.",
}


def _clip_named(clip_id: int, reply: dict) -> str:
    """A clip as the person knows it: 'clip 28 ("Agony Debate")'."""
    title = str(reply.get("clip_title") or "").strip()
    return f'clip {clip_id} ("{title}")' if title else f"clip {clip_id}"


def _seconds(value) -> str:
    try:
        return f"{round(float(value), 1):g}"
    except (TypeError, ValueError):
        return "0"


def _layers_line(layers) -> str:
    """ "Layers now: Rain on the lens 0-21.5 s." from the engine's layers, so
    the next turn knows what the clip has."""
    if not isinstance(layers, list):
        return ""
    if not layers:
        return " Layers now: none."
    parts = []
    for layer in layers:
        name = str(layer.get("name") or "Animation").removeprefix("Animation: ")
        start = float(layer.get("start") or 0)
        parts.append(f"{name} {_seconds(start)}-{_seconds(start + float(layer.get('duration') or 0))} s")
    return " Layers now: " + "; ".join(parts) + "."


# Shows now (N5): an editor layer is in the preview at once; the editor's Save
# (its Export, for a clip project: fix-1205) is only for the clip's video, to
# post it. Held: the window reopens with it. Later: no editor here.
_SHOWS = {
    "applied": " It shows in the editor's preview now: press play or move the playhead into that time. "
               "Saving in the editor is only needed to update the clip's video for posting.",
    "held": " It shows in the preview in a moment, when the editor reopens with it. Saving in the editor "
            "is only needed to update the clip's video for posting.",
    "later": " It shows the next time the project opens on the Editor page.",
}
_GONE = {"applied": " It is gone from the preview now.", "held": " It goes from the preview in a moment, "
         "when the editor reopens.", "later": " It goes the next time the project opens on the Editor page."}
_CHANGED = {"applied": " The preview shows the change now.", "held": " The preview shows the change in a "
            "moment, when the editor reopens.", "later": " The change shows the next time the project opens."}

# The clip is open in the editor but its project can't take a layer: said
# plainly, never a re-render of the clip's file (check:anim r4).
NOT_IN_EDITOR = ("Nothing was changed: the clip open in the editor can't take a layer right now. Close and "
                 "reopen the clip on the Editor page, then ask again.")

# What a model on this PC gets for a request: it picks, it doesn't write.
SUGGEST = ("The AI model on this PC picks ready-made effects and does not write new ones. Nothing was added "
           "yet. Effects that match \"{words}\": {names}. Call add_animation again with effect set to the best "
           "one.")
NO_MATCH = ("Nothing was added. No ready-made effect matches \"{words}\". Ask with other words, or choose a "
            "stronger model in AI Chat's model list to have a new one written.")


def _span(made: dict, overlay: dict) -> str:
    start = float(overlay.get("start") or 0)
    end = start + float(overlay.get("duration") or 0)
    whole = made.get("length") and start < 0.05 and abs(end - float(made["length"])) < 0.05
    return f"from {_seconds(start)} s to {_seconds(end)} s" + (" (the whole clip)" if whole else "")


def _looped(made: dict) -> str:
    """The plain line for a one-beat effect played again and again."""
    beat = (made.get("loop") or {}).get("beat")
    return (f" It is a {_seconds(float(beat))} s effect, so it plays again and again over that span."
            if beat else "")


def _add_animation(args: dict) -> str:
    clip_id = int(args["clip_id"])
    # progress_id: AI Chat's id for its time-left line (server/api.py
    # call_tool fills it in). Not in the tool's inputSchema, and dropped from
    # what an outside MCP client sends (_call_tool).
    if args.get("block") and not args.get("effect"):
        args = {**args, "effect": args["block"]}
    body = {k: args[k] for k in ("html", "effect", "variables", "request", "start", "duration", "until_end",
                                 "model", "project_id", "progress_id", "in_editor")
            if args.get(k) not in (None, "", {})}
    if args.get("replace_last"):
        body["replace"] = "last"
    if "request" in body and ("effect" in body or "html" in body):
        # An effect sent with the person's words as request (fix:s4,
        # gemma4:e4b on "a lower third that says GG"): the effect is the
        # pick, the words go in its variables, which its checks ask for.
        del body["request"]
    given = [k for k in ("html", "effect", "request") if k in body]
    if len(given) != 1:
        raise ToolError("Give exactly one of: effect (from hyperframes_catalog), html (a HyperFrames "
                        "composition), or request (what the animation should be).")
    try:
        made = _request("POST", f"/clips/{clip_id}/animations", body, timeout=1800)
    except urllib.error.HTTPError as e:
        if e.code != 409:
            raise
        # The body is read here, so every 409 is answered here: a deleted
        # project, an id that names no project, or a clip open in the editor
        # that can't take a layer (never a silent re-render, check:anim r4).
        detail = _refused_detail(e)
        if detail.get("reason") == "project_deleted":
            return str(detail.get("message"))
        if detail.get("message"):
            # As change_animation's and remove_animations' refusals read.
            return f"That was refused: {detail['message']}"
        raise
    if "suggest" in made:
        words = " ".join(str(made.get("request") or args.get("request") or "").split())[:80]
        found = made.get("suggest") or []
        if not found:
            return NO_MATCH.format(words=words)
        names = ", ".join(f"{s['name']} ({s.get('title') or s['name']})" for s in found)
        return SUGGEST.format(words=words, names=names)
    if made.get("mode") == "same":
        name = str(made.get("layer") or "the animation").removeprefix("Animation: ")
        return (f'Nothing to change: "{name}" on {_clip_named(clip_id, made)} already runs {_span(made, made)}, '
                "so no second one was added. It shows in the editor's preview now; to change it, use "
                f"change_animation.{_layers_line(made.get('layers'))}")
    overlay = made.get("overlay") or {}
    title = made.get("title") or overlay.get("label")
    # The real time, so a reply repeats a true number instead of a guess.
    took = _took(made.get("total_s"))
    capped = " It covers the first 120 seconds (the longest an animation can be)." if made.get("capped") else ""
    capped += _looped(made)
    if made.get("editor"):
        # A layer of the clip's editor project (step HF-L): nothing re-renders.
        verb = (f'Replaced "{str(made["replaced"]).removeprefix("Animation: ")}" with "{title}" on'
                if made.get("replaced") else f'Added "{title}" to')
        where = " in its place" if made.get("replaced") else " as its own layer on the Editor page"
        return (f"{verb} {_clip_named(clip_id, made)}{where}, {_span(made, overlay)}.{capped}"
                f"{_SHOWS.get(made.get('applied'), '')}{took}{_layers_line(made.get('layers'))}")
    if args.get("in_editor"):
        # The clip is open in the editor: a layer there or nothing, never a
        # re-render of its file (the engine refuses first; this is the guard).
        return NOT_IN_EDITOR
    words = (f'Added "{title}" to {_clip_named(clip_id, made)} {_span(made, overlay)}.{capped}')
    job = _rerender(clip_id, made["overlays"])
    if job is None:
        return EDITOR_EXPORT_KEPT
    return _after_render(int(job["job_id"]), made, words + took)


def _change_animation(args: dict) -> str:
    clip_id = int(args["clip_id"])
    body = {k: args[k] for k in ("which", "start", "duration", "until_end", "variables", "model", "project_id",
                                 "progress_id", "in_editor")
            if args.get(k) not in (None, "", {})}
    made = _request("PATCH", f"/clips/{clip_id}/animations", body, timeout=1800)
    name = str(made.get("layer") or "the animation").removeprefix("Animation: ")
    span = _span(made, made)
    layers = _layers_line(made.get("layers"))
    if made.get("mode") == "same":
        return f'Nothing to change: "{name}" on {_clip_named(clip_id, made)} already runs {span}.{layers}'
    capped = " It covers the first 120 seconds (the longest an animation can be)." if made.get("capped") else ""
    capped += _looped(made)
    how = "made it again" if made.get("mode") == "remake" else "changed it"
    return (f'Changed "{name}" on {_clip_named(clip_id, made)}: it runs {span}, still one layer ({how}).'
            f"{capped}{_CHANGED.get(made.get('applied'), '')}{_took(made.get('total_s'))}{layers}")


# ---- the voice-over tool ------------------------------------------------------

# Speaking a long script line by line takes a while on a slow PC.
VOICEOVER_TIMEOUT_S = 1800


def _voice_refusal(e: urllib.error.HTTPError, done: str) -> str:
    """The engine's plain sentence for a refused voice-over, as it is ("Open
    Voicebox to use it."), after the words that say nothing changed."""
    detail = _refused_detail(e)
    message = str(detail.get("message") or "").strip()
    if not message:
        raise e
    return f"{done} {message}"


def _voice_named(got: dict) -> str:
    name = str(got.get("voice_name") or "").strip()
    engine = str(got.get("engine_name") or "the voice")
    return f"{name} ({engine})" if name else engine


def _shows(applied: str) -> str:
    if applied == "live":
        return " It shows in the editor now: press play to hear it. One undo there takes it back."
    return " It shows the next time the project opens on the Editor page."


def _make_voiceover(args: dict) -> str:
    script = str(args["script"])
    project_id = str(args.get("project_id") or "").strip()
    clip_id = args.get("clip_id")
    line = str(args.get("line") or "").strip()
    body = {k: args[k] for k in ("voice", "language", "start", "captions", "speed")
            if args.get(k) not in (None, "")}
    if clip_id is None and not project_id:
        raise ToolError("Give clip_id (from list_clips), or the project_id of the clip open on the Editor page.")
    try:
        if clip_id is not None:
            sent = {**body, "script": script, **({"project_id": project_id} if project_id else {}),
                    **({"line": line} if line else {})}
            got = _request("POST", f"/clips/{int(clip_id)}/voiceover", sent, timeout=VOICEOVER_TIMEOUT_S)
        elif line:
            # agent: the paid-voice limits for apps (ElevenLabs or OpenRouter only
            # when it is the chosen voice, 5,000 characters a call). The clip route
            # applies them by itself.
            sent = {"text": script, "agent": True,
                    **{k: body[k] for k in ("voice", "language", "speed") if k in body}}
            got = _request("POST", f"/editor/{project_id}/voiceover/{line}/redo", sent, timeout=VOICEOVER_TIMEOUT_S)
        else:
            got = _request("POST", f"/editor/{project_id}/voiceover", {**body, "script": script, "agent": True},
                           timeout=VOICEOVER_TIMEOUT_S)
    except urllib.error.HTTPError as e:
        # 502 is ElevenLabs or OpenRouter refusing the request (a voice that is gone, a
        # text it won't take): its plain sentence, like the 4xx ones.
        if e.code >= 500 and e.code != 502:
            raise
        return _voice_refusal(e, "Nothing was changed." if line else "Nothing was added.")
    where = _clip_named(int(got["clip_id"]), got) if got.get("clip_id") is not None else "the editor project"
    notes = "".join(f" {n}" for n in got.get("notes") or ())
    if line:
        moved = got.get("moved") or 0
        later = (f" The {moved} later line{'s' if moved != 1 else ''} of this voice-over moved to make room."
                 if moved else "")
        return (f'Redid one line of the voice-over on {where}: "{got.get("text")}", spoken by {_voice_named(got)} '
                f"({_seconds(got.get('duration'))} s long, line {got.get('line')}).{later}{notes}"
                f"{_shows(str(got.get('applied')))}")
    lines = got.get("lines") or []
    listed = " ".join(f'{n} "{x.get("text")}" (line {x.get("line")}).' for n, x in enumerate(lines, 1))
    count = f"{len(lines)}-line" if len(lines) != 1 else "one-line"
    captions = "with captions timed to the words" if got.get("captions") else "without captions"
    # An app's voice-over always goes on the clip's own tab, never on a
    # language tab (ux:voice-2): the answer says so, and when the editor was
    # turned to that tab from another one.
    tab = " on the clip's own tab" if got.get("own_tab") else ""
    turned = " The editor now shows the clip's own tab." if got.get("switched") else ""
    return (f"Added a {count} voice-over to {where} at {_seconds(got.get('start'))} s "
            f"({_seconds(got.get('length'))} s long) on its own voice track{tab}, spoken by {_voice_named(got)}, "
            f"{captions}.{notes}{turned}{_shows(str(got.get('applied')))} Lines: {listed}")


def _took(total_s) -> str:
    """The line that says how long the make took, from the engine's total (none without one)."""
    try:
        seconds = float(total_s)
    except (TypeError, ValueError):
        return ""
    if seconds <= 0:
        return ""
    return f" It took about {max(1, round(seconds))} seconds to make."


def _remove_animations(args: dict) -> str:
    clip_id = int(args["clip_id"])
    named = str(args.get("project_id") or "")
    which = str(args.get("which") or "all")
    params = {k: v for k, v in (("project_id", named), ("which", which if which != "all" else ""),
                                ("in_editor", "true" if args.get("in_editor") else "")) if v}
    query = "?" + urllib.parse.urlencode(params) if params else ""
    editor = _request("DELETE", f"/clips/{clip_id}/animations{query}", timeout=600)
    if not editor.get("editor") and args.get("in_editor"):
        return NOT_IN_EDITOR
    if editor.get("editor"):
        count = int(editor.get("count") or 0)
        if count:
            names = [str(n).removeprefix("Animation: ") for n in editor.get("names") or ()]
            what = (f'"{names[0]}"' if len(names) == 1 and which != "all" else
                    f'the animation "{names[0]}"' if len(names) == 1 else
                    f"{count} animations ({', '.join(names)})" if names else f"{count} animation(s)")
            return (f"Removed {what} from the editor project of {_clip_named(clip_id, editor)}."
                    f"{_GONE.get(editor.get('applied'), '')} The clip's video loses it the next time you "
                    f"save in the editor.{_layers_line(editor.get('layers'))}")
        if editor.get("in_picture"):
            return ("The animations in this clip came with its video from an earlier export, so they can't "
                    "be taken off here. Delete them in a new project from the clip's original, or ask to "
                    "make the clip again.")
        return f"Clip {clip_id} has no animations."
    now = _request("GET", f"/clips/{clip_id}/animations", timeout=30)
    if not now.get("overlays"):
        return f"Clip {clip_id} has no animations."
    job = _rerender(clip_id, [])
    if job is None:
        return EDITOR_EXPORT_KEPT
    return _after_render(int(job["job_id"]), now,
                         f"Removed {len(now['overlays'])} animation(s) from {_clip_named(clip_id, now)}.")


TOOLS: list[dict] = [
    {
        "name": "youtube_status",
        "title": "Is YouTube connected",
        "description": (
            "Whether Clips Kitty can publish to YouTube right now, which channel, and how "
            "many uploads are left today. Check this before planning a batch."
        ),
        "inputSchema": {"type": "object", "properties": {}},
        "handler": _youtube_status,
    },
    {
        "name": "woopsocial_status",
        "title": "Is WoopSocial publishing ready",
        "description": (
            "Whether Clips Kitty can post to social platforms through the person's "
            "WoopSocial account. Check this before offering to schedule anything."
        ),
        "inputSchema": {"type": "object", "properties": {}},
        "handler": _woopsocial_status,
    },
    {
        "name": "schedule_clips_plan",
        "title": "Plan a posting schedule",
        "description": (
            "Work out what posting a set of clips would do: which clips, which "
            "platforms, and the exact time each one would go out. Creates nothing and "
            "posts nothing. Give video_id to take every rendered clip from a video, or "
            "clip_ids for specific ones. Spacing: per_day for a daily budget (\"5 a "
            "day\" is per_day 5, the default when no spacing is given, because "
            "WoopSocial allows about 5 YouTube posts a day), or every_hours for a flat "
            "gap (24 is one a day). Always show the result and get a clear yes — the "
            "person confirms in the app."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "video_id": {
                    "type": "string",
                    "description": "Take every rendered clip from this video.",
                },
                "clip_ids": {"type": "array", "items": {"type": "integer"}},
                "platforms": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Defaults to youtube. e.g. ['youtube', 'tiktok'].",
                },
                "per_day": {
                    "type": "integer",
                    "description": "Posts a day, queued behind what is already "
                    "scheduled. Defaults to 5 when no spacing is given.",
                },
                "gap_hours": {
                    "type": "number",
                    "description": "Hours between a day's posts. Defaults to 1.",
                },
                "every_hours": {
                    "type": "number",
                    "description": "A flat gap instead of a daily budget. 1 is hourly, "
                    "24 is daily.",
                },
                "start_at": {
                    "type": "string",
                    "description": "RFC 3339 WITH offset. Defaults to now.",
                },
                "hashtags": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Added to every clip in the run. The # is optional.",
                },
                "accounts": {
                    "type": "object",
                    "additionalProperties": {"type": "string"},
                    "description": "Which account each platform posts to, by username or id, "
                    "e.g. {\"youtube\": \"mysecondchannel\"}, commas between several. Always set "
                    "it when the person names a channel, and write \"all\" when they want every "
                    "connected account of a platform. If they didn't say, leave it out, never "
                    "guess. woopsocial_status lists the accounts.",
                },
            },
        },
        "handler": _schedule_clips_plan,
    },
    {
        "name": "schedule_clips_execute",
        "title": "Carry out a posting schedule",
        "description": (
            "Actually schedule the posts worked out by schedule_clips_plan. Only call this "
            "after the person has agreed to the plan. This posts publicly and cannot be undone."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "clip_ids": {"type": "array", "items": {"type": "integer"}},
                "platforms": {"type": "array", "items": {"type": "string"}},
                "per_day": {"type": "integer"},
                "gap_hours": {"type": "number"},
                "every_hours": {"type": "number"},
                "start_at": {"type": "string"},
                "hashtags": {"type": "array", "items": {"type": "string"}},
                "accounts": {
                    "type": "object",
                    "additionalProperties": {"type": "string"},
                    "description": "Which account each platform posts to, by username or id, "
                    "e.g. {\"youtube\": \"mysecondchannel\"}, commas between several. Always set "
                    "it when the person names a channel, and write \"all\" when they want every "
                    "connected account of a platform. If they didn't say, leave it out, never "
                    "guess. woopsocial_status lists the accounts.",
                },
            },
            "required": ["clip_ids"],
        },
        "handler": _schedule_clips_execute,
    },
    {
        "name": "uploadpost_status",
        "title": "Is multi-platform publishing ready",
        "description": (
            "Whether Clips Kitty can publish to several platforms at once through the "
            "user's Upload-Post account, and which profile. Check this before offering to "
            "publish anywhere other than YouTube."
        ),
        "inputSchema": {"type": "object", "properties": {}},
        "handler": _uploadpost_status,
    },
    {
        "name": "uploadpost_publish",
        "title": "Publish a clip to several platforms",
        "description": (
            "Send one clip to several platforms in a single upload: YouTube, TikTok, "
            "Instagram, Facebook, X, Threads, LinkedIn, Pinterest, Bluesky. The same "
            "title and description go everywhere unless the person asks otherwise. "
            "Uploads cannot be taken back, so get a clear yes first."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "clip_id": {"type": "integer", "description": "Which clip to publish."},
                "platforms": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "e.g. ['youtube', 'tiktok', 'instagram'].",
                },
                "title": {"type": "string"},
                "description": {"type": "string"},
                "first_comment": {"type": "string"},
                "scheduled_date": {
                    "type": "string",
                    "description": "RFC 3339 WITH offset. Leave out to publish now.",
                },
                "timezone": {"type": "string", "description": "IANA name, e.g. America/Toronto."},
                "add_to_queue": {
                    "type": "boolean",
                    "description": "Next free slot of their queue. Cannot be used with scheduled_date.",
                },
                "profile": {
                    "type": "string",
                    "description": "Which Upload-Post profile to post from. Leave out for the one "
                    "in Settings. It must already exist.",
                },
            },
            "required": ["clip_id", "platforms"],
        },
        "handler": _uploadpost_publish,
    },
    {
        "name": "uploadpost_result",
        "title": "Where a clip ended up",
        "description": (
            "Per-platform state and links for a clip published through Upload-Post: which "
            "platforms went out, which failed and why."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"clip_id": {"type": "integer"}},
            "required": ["clip_id"],
        },
        "handler": _uploadpost_result,
    },
    {
        "name": "publish_plan",
        "title": "Plan a batch of uploads",
        "description": (
            "Work out what publishing these clips would do: final titles, descriptions and "
            "publish times. Creates nothing. Give start_at (with a timezone offset) and "
            "every_hours to space them out, or neither to upload as soon as each is ready. "
            "ALWAYS show the plan and get a yes before executing it."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "clip_ids": {
                    "type": "array", "items": {"type": "integer"},
                    "description": "Clips to publish, from list_clips",
                },
                "start_at": {
                    "type": "string",
                    "description": "When the first goes out, RFC 3339 with an offset, e.g. 2026-09-18T12:00:00-05:00",
                },
                "every_hours": {
                    "type": "number", "description": "Hours between videos, e.g. 1 or 0.5",
                },
                "privacy": {
                    "type": "string",
                    "description": "public, unlisted or private. Scheduled videos are private until their time.",
                },
            },
            "required": ["clip_ids"],
        },
        "handler": _publish_plan,
    },
    {
        "name": "publish_plan_execute",
        "title": "Carry out a publishing plan",
        "description": (
            "Upload the clips in a plan, one job each, so one failure does not stop the "
            "rest. Only call this after the person has agreed to the plan. Uploads cannot "
            "be undone and each one spends their daily quota."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "items": {
                    "type": "array",
                    "description": "The plan's items, as publish_plan returned them",
                    "items": {
                        "type": "object",
                        "properties": {
                            "clip_id": {"type": "integer"},
                            "title": {"type": "string"},
                            "publish_at": {"type": "string"},
                            "privacy": {"type": "string"},
                        },
                        "required": ["clip_id"],
                    },
                },
            },
            "required": ["items"],
        },
        "handler": _publish_plan_execute,
    },
    {
        "name": "publish_status",
        "title": "How an upload is going",
        "description": (
            "Where a clip's upload has got to, or the recent uploads when no clip is named."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"clip_id": {"type": "integer"}},
        },
        "handler": _publish_status,
    },
    {
        "name": "queue_video",
        "title": "Clip a video or stream",
        "description": (
            "Hand Clips Kitty a YouTube, Twitch or Kick link and it finds the moments worth "
            "posting, crops them to vertical and captions them, all on this computer. "
            "Returns a job id; processing a long stream takes a while."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "YouTube, Twitch or Kick link"},
                "force": {
                    "type": "boolean",
                    "description": "Process again even if this video was done before",
                },
                "min_score": {"type": "integer", "description": "Quality bar, 0-100"},
                "max_clips": {"type": "integer", "description": "Cap clips from this video (1-50): only the highest-scoring are made"},
                "focus": FOCUS_PARAM,
                "sport": SPORT_PARAM,
                "pipeline": PIPELINE_PARAM,
                "gaming_layout": GAMING_LAYOUT_PARAM,
                "podcast": {
                    "type": "boolean",
                    "description": "Multi-camera podcast footage: framing cuts per shot",
                },
                "two_people": TWO_PEOPLE_PARAM,
                "vertical_live": {
                    "type": "boolean",
                    "description": (
                        "The video is a livestream that was already vertical (9:16) when "
                        "streamed: keep its own layout, no face tracking or reframing. "
                        "Refused if the video is not 9:16. Not with podcast or longform."
                    ),
                },
                "gaming": {
                    "type": "boolean",
                    "description": (
                        "A game stream: the streamer's webcam in one half and the game in the "
                        "other, or the game filling the screen when there is no webcam. The "
                        "streamer is whoever speaks in sync with the audio, never the biggest "
                        "face. Not with vertical_live, podcast or longform."
                    ),
                },
                "long_clips": {
                    "type": "boolean",
                    "description": (
                        "61-180s vertical clips instead of 10-60s. Still 9:16 for "
                        "TikTok and Shorts. For a wide 16:9 video use longform."
                    ),
                },
                "captions": {
                    "type": "boolean",
                    "description": (
                        "Burn captions into the clips. On unless set to false."
                    ),
                },
                "hashtags": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        "Hashtags every clip from this video must carry, in its "
                        "title line and description. Use when they name a tag "
                        "they want on all of them; do not set metadata clip by "
                        "clip afterwards instead."
                    ),
                },
                "publish_when_done": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        "Platforms to publish every clip to as soon as "
                        "processing finishes, e.g. [\"youtube\"]. Use this when "
                        "they ask you to process a video AND publish it: the "
                        "clips do not exist yet while you are replying, so "
                        "there is nothing to publish until the job completes."
                    ),
                },
                "accounts": {
                    "type": "object",
                    "additionalProperties": {"type": "string"},
                    "description": (
                        "With publish_when_done: which account each platform posts to, by "
                        "username or id, e.g. {\"youtube\": \"mysecondchannel\"}, or \"all\". "
                        "Needed when several accounts of a platform are connected."
                    ),
                },
                "watermark": {
                    "type": "string",
                    "description": (
                        "Name of a saved branding profile to put on every clip. "
                        "Names are matched loosely; a wrong one lists the real ones."
                    ),
                },
                "longform": {
                    "type": "string",
                    "enum": ["short_clips", "clips_140", "highlights", "edited_stream"],
                    "description": (
                        "Make horizontal 1920x1080 video instead of vertical clips. "
                        "short_clips = up to 60s. clips_140 = up to 140s, for X. "
                        "highlights = one best-of video, 8-20 min. edited_stream = "
                        "the whole stream with the downtime removed. "
                        "Leave unset for normal vertical clips."
                    ),
                },
                "caption_style": {
                    "type": "object",
                    "description": (
                        "How the burned-in captions look. Set only what was asked "
                        "for; anything left out keeps the saved setting."
                    ),
                    "properties": {
                        "preset": {
                            "type": "string",
                            "enum": [i for i, _ in CAPTION_PRESETS],
                            "description": (
                                "The caption look: one of Clips Kitty Editor's text presets. "
                                "concat.bold-caption is the default."
                            ),
                        },
                        "size": {"type": "string", "enum": list(CAPTION_SIZES),
                                 "description": "medium is the default."},
                        "position": {"type": "string", "enum": list(CAPTION_POSITIONS)},
                        "x": {
                            "type": "number", "minimum": 0, "maximum": 1,
                            "description": (
                                "Where the captions' centre sits across the frame, 0 (left edge) to "
                                "1 (right edge). Leave out for the middle."
                            ),
                        },
                        "y": {
                            "type": "number", "minimum": 0, "maximum": 1,
                            "description": (
                                "Where the captions' centre sits down the frame, 0 (top) to 1 (bottom). "
                                "Takes the place of position. Kept clear of the safe zone."
                            ),
                        },
                        "words_per_caption": {
                            "type": "integer",
                            "description": "1-6 words on screen at once. 3 is default.",
                        },
                        "safe_zone": {
                            "type": "string",
                            "enum": list(CAPTION_SAFE_ZONES),
                            "description": (
                                "Keep captions clear of that app's own buttons and text. off is the default."
                            ),
                        },
                    },
                },
            },
            "required": ["url"],
        },
        "handler": _queue_video,
    },
    {
        "name": "queue_local_file",
        "title": "Clip a file on this computer",
        "description": (
            "Same pipeline for a video already on disk. Nothing is uploaded. Set channel "
            "when you know it: creator learning keys off it."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Full path to the video file"},
                "title": {"type": "string", "description": "Defaults to the filename"},
                "channel": {"type": "string", "description": "Whose channel this is"},
                "two_people": TWO_PEOPLE_PARAM,
                "vertical_live": {
                    "type": "boolean",
                    "description": (
                        "The video is a livestream that was already vertical (9:16) when "
                        "streamed: keep its own layout, no face tracking or reframing. "
                        "Refused if the video is not 9:16. Not with podcast or longform."
                    ),
                },
                "gaming": {
                    "type": "boolean",
                    "description": (
                        "A game stream: the streamer's webcam in one half and the game in the "
                        "other, or the game filling the screen when there is no webcam. The "
                        "streamer is whoever speaks in sync with the audio, never the biggest "
                        "face. Not with vertical_live, podcast or longform."
                    ),
                },
                "source_url": {
                    "type": "string",
                    "description": "Where the video was originally streamed, if known (never guess)",
                },
                "focus": FOCUS_PARAM,
                "sport": SPORT_PARAM,
                "pipeline": PIPELINE_PARAM,
                "gaming_layout": GAMING_LAYOUT_PARAM,
                "force": {"type": "boolean", "description": "Process this file again for an intentional comparison."},
                "min_score": {"type": "integer", "description": "Quality bar, 0-100"},
                "max_clips": {"type": "integer", "description": "Cap clips from this video (1-50): only the highest-scoring are made"},
                "captions": {"type": "boolean", "description": "Burn captions into the clips."},
            },
            "required": ["path"],
        },
        "handler": _queue_local_file,
    },
    {
        "name": "job_status",
        "title": "Check a processing job",
        "description": "Where a job has got to: queued, running, done, failed or cancelled.",
        "inputSchema": {
            "type": "object",
            "properties": {"job_id": {"type": "integer"}},
            "required": ["job_id"],
        },
        "handler": _job_status,
    },
    {
        "name": "queue_status",
        "title": "Check the queue",
        "description": (
            "What the queue is doing, how much room is left, and whether it is paused. "
            "Check this before reporting that nothing is happening."
        ),
        "inputSchema": {"type": "object", "properties": {}},
        "handler": _queue_status,
    },
    {
        "name": "start_queue",
        "title": "Start the queue",
        "description": (
            "The Queue page's Start queue button. queue_video and queue_local_file only add "
            "to the queue; it stays stopped until someone starts it. Call this when the "
            "person wants the video processed now; queue_status shows anything else waiting."
        ),
        "inputSchema": {"type": "object", "properties": {}},
        "handler": _start_queue,
    },
    {
        "name": "clip_posts",
        "title": "Where a clip was posted",
        "description": (
            "Where clips were posted and whether each post is live, with its link. Give "
            "clip_id for one clip, or video_id for every clip of a video. Read-only: posts "
            "nothing. A post can show as published a few minutes before its link is known; "
            "check again then."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "clip_id": {"type": "integer", "description": "One clip, from list_clips"},
                "video_id": {"type": "string", "description": "Every clip of this video"},
            },
        },
        "handler": _clip_posts,
    },
    {
        "name": "list_videos",
        "title": "List processed videos",
        "description": "Videos Clips Kitty has processed, newest first, with clip counts.",
        "inputSchema": {"type": "object", "properties": {}},
        "handler": _list_videos,
    },
    {
        "name": "list_clips",
        "title": "List a video's clips",
        "description": (
            "The clips from one video: id, score, timestamps in the video, the clip "
            "file's length in seconds (it includes the end card, so it can be longer than "
            "the timestamps; use it for 'the last 3 seconds') and title. Scores are the "
            "model's ranking, 0-100."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"video_id": {"type": "string"}},
            "required": ["video_id"],
        },
        "handler": _list_clips,
    },
    {
        "name": "clip_captions",
        "title": "Read a clip's captions",
        "description": "The transcript of one clip, as burned-in caption lines with times.",
        "inputSchema": {
            "type": "object",
            "properties": {"clip_id": {"type": "integer"}},
            "required": ["clip_id"],
        },
        "handler": _clip_captions,
    },
    {
        "name": "set_clip_text",
        "title": "Set a clip's title, description or hashtags",
        "description": (
            "Change the title, description or hashtags of one clip, as the clip "
            "editor's text boxes do. Only what you pass changes. Titles are cut "
            "at 100 characters. Hashtags replace the clip's current list. This "
            "never posts anything."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "clip_id": {"type": "integer", "description": "One clip, from list_clips"},
                "title": {"type": "string"},
                "description": {"type": "string"},
                "hashtags": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "The clip's whole hashtag list, e.g. [\"gaming\", \"gta6\"]",
                },
            },
            "required": ["clip_id"],
        },
        "handler": _set_clip_text,
    },
    {
        "name": "export_clip",
        "title": "Export a clip to a folder",
        "description": "Copy a finished clip out to a folder, with its final filename.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "clip_id": {"type": "integer"},
                "folder": {"type": "string", "description": "Destination folder"},
            },
            "required": ["clip_id", "folder"],
        },
        "handler": _export_clip,
    },
    {
        "name": "engine_status",
        "title": "Is Clips Kitty running",
        "description": "Whether the engine is up, and which version it is.",
        "inputSchema": {"type": "object", "properties": {}},
        "handler": _engine_status,
    },
    {
        "name": "hyperframes_catalog",
        "title": "Animation effects",
        "description": (
            "The ready-made animation effects: Clips Kitty's own (rain on the lens, falling rain) and "
            "HyperFrames' catalog (weather, light leaks, lower thirds, follow and subscribe cards, "
            "titles). With no arguments: the ones made to sit over a video. query searches them "
            "all. effect gives one effect's settings, the text, colours and amounts add_animation "
            "can set. [whole clip] marks effects that cover the whole clip by default; [text: ...] marks "
            "the ones that show the person's own words, set in those variables."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search words, e.g. 'rain' or 'lower third'."},
                "effect": {"type": "string", "description": "One effect's name, for its settings."},
                "block": {"type": "string", "description": "The same as effect (older name)."},
                "page": {"type": "integer", "description": "The page of the list, from 1."},
            },
        },
        "handler": _hyperframes_catalog,
    },
    {
        "name": "hyperframes_guide",
        "title": "How to write an animation",
        "description": (
            "A short guide, from HyperFrames' own docs, to writing an animation as HTML in "
            "their format: the root, a transparent background, one paused GSAP timeline. "
            "Read it before passing html to add_animation."
        ),
        "inputSchema": {"type": "object", "properties": {}},
        "handler": _hyperframes_guide,
    },
    {
        "name": "add_animation",
        "title": "Add an animation to a clip",
        "description": (
            "Put an animation on a clip as its own layer on the Editor page (or re-render the clip when "
            "it has no editor project; a re-rendered clip gets a NEW id). Pick effect from "
            "hyperframes_catalog and set only the variables it lists. Leave duration out: full-frame "
            "effects cover the whole clip, cards keep their own length. start is seconds into the clip. "
            "Set replace_last to change the animation you added last instead of adding another. The "
            "layer shows in the editor's preview right away; no save or export is needed to see it. html (a "
            "full HyperFrames composition) or request (plain words, written only by a cloud model) "
            "instead of effect. Making it takes a minute or more."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "clip_id": {"type": "integer", "description": "From list_clips"},
                "effect": {"type": "string", "description": "An effect name from hyperframes_catalog"},
                "block": {"type": "string", "description": "The same as effect (older name)"},
                "variables": {"type": "object", "description": "The effect's settings, named exactly as "
                              "hyperframes_catalog with effect lists them, e.g. {\"amount\": \"heavy\"}"},
                "html": {"type": "string", "description": "A complete HyperFrames index.html"},
                "request": {"type": "string", "description": "What the animation should be, in plain words"},
                "start": {"type": "number", "description": "Seconds into the clip. Default 0."},
                "duration": {"type": "number", "description": "Seconds. Leave it out for the default length."},
                "until_end": {"type": "boolean", "description": "Run from start to the clip's end."},
                "replace_last": {"type": "boolean", "description": "Replace the animation added last "
                                 "(same lane) instead of adding another."},
                "project_id": {"type": "string", "description": "The Clips Kitty Editor project open on "
                               "the Editor page, if any: the animation becomes a layer there"},
            },
            "required": ["clip_id"],
        },
        "handler": _add_animation,
    },
    {
        "name": "change_animation",
        "title": "Change an animation on a clip",
        "description": (
            "Change an animation already on the clip: its start, its length (until_end for the rest "
            "of the clip) or its settings. A longer length or new settings make it again, which takes "
            "a minute or more; it stays one layer."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "clip_id": {"type": "integer", "description": "From list_clips"},
                "which": {"type": "string", "description": "\"last\" (default), or the layer's name"},
                "start": {"type": "number", "description": "New start, seconds into the clip"},
                "duration": {"type": "number", "description": "New length in seconds"},
                "until_end": {"type": "boolean", "description": "Run from its start to the clip's end"},
                "variables": {"type": "object", "description": "New settings, e.g. {\"amount\": \"heavy\"}"},
                "project_id": {"type": "string", "description": "The Clips Kitty Editor project open on "
                               "the Editor page, if any"},
            },
            "required": ["clip_id"],
        },
        "handler": _change_animation,
    },
    {
        "name": "remove_animations",
        "title": "Remove a clip's animations",
        "description": (
            "Take animations off a clip: every one (which \"all\", the default), the newest (\"last\") or "
            "one by its name. On the Editor page their layers go from the preview at once; without an "
            "editor project the clip is re-rendered without them and gets a NEW id when it is done."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "clip_id": {"type": "integer", "description": "From list_clips"},
                "which": {"type": "string", "description": "\"all\" (default), \"last\" or a layer's name"},
                "project_id": {"type": "string", "description": "The Clips Kitty Editor project open on "
                               "the Editor page, if any"},
            },
            "required": ["clip_id"],
        },
        "handler": _remove_animations,
    },
    {
        "name": "make_voiceover",
        "title": "Make a voice-over",
        "description": (
            "Speak a script as a voice-over on a clip's Editor project: its own voice track on the clip's own "
            "tab (never a language tab), with captions timed to the words. Each line of the script becomes its own piece. To redo just one line, set "
            "line (an id from an earlier answer) and put that line's new words in script. Uses the person's "
            "chosen voice (Settings > Voice) unless voice is given: leave voice out unless they named one. "
            "It never switches voice on its own: a closed voice app or an ElevenLabs or OpenRouter problem is "
            "reported. ElevenLabs and OpenRouter use the person's own account: each is used only when it is their "
            "chosen voice, "
            "at most 5,000 characters a call, and the answer says how many characters were sent. Asked to "
            "write or draft the script: read the clip with clip_captions and write it yourself (about 2.5 "
            "words a second), one sentence per line. Never call this again in the same reply after it was "
            "refused."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "clip_id": {"type": "integer", "description": "From list_clips"},
                "project_id": {"type": "string", "description": "The Clips Kitty Editor project open on the "
                               "Editor page, if any"},
                "script": {"type": "string", "description": "The words to speak. Each line becomes its own piece."},
                "voice": {"type": "string", "description": "A voice id (kokoro:af_heart, voicebox:<id>, "
                          "voicestudio:<id>, elevenlabs:<id>, openrouter:<model>|<voice>) or a voice's name. Leave it out for the person's "
                          "default."},
                "language": {"type": "string", "description": "Two-letter code. Default en (for a redo: the "
                             "line's own)."},
                "start": {"type": "number", "description": "Seconds into the clip. Default: the editor's "
                          "playhead when the clip is open there, else 0."},
                "captions": {"type": "boolean", "description": "Captions timed to the words. Default true."},
                "speed": {"type": "number", "description": "0.5 to 2. Default 1."},
                "line": {"type": "string", "description": "A line id from an earlier make_voiceover answer: "
                         "redo only that line, with script as its new words."},
            },
            "required": ["script"],
        },
        "handler": _make_voiceover,
    },
]

INSTRUCTIONS = (
    "Clips Kitty turns long videos into short vertical clips, entirely on this computer. "
    "Queue work with queue_video or queue_local_file, start the queue with start_queue (it "
    "stays stopped until started), follow it with job_status, then read the results with "
    "list_clips and export_clip. Processing a long stream takes tens of minutes, so never "
    "block on it: queue, then check back. clip_posts tells where a clip was posted and "
    "gives the link once the post is live."
)


# ---- protocol ----------------------------------------------------------------


def _result(msg_id, result: dict) -> dict:
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _error(msg_id, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def _tool_text(text: str, is_error: bool = False) -> dict:
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


def _call_tool(params: dict) -> dict:
    name = params.get("name")
    tool = next((t for t in TOOLS if t["name"] == name), None)
    if tool is None:
        return _tool_text(f"Unknown tool: {name}", is_error=True)
    # progress_id is AI Chat's own (server/api.py call_tool sets it): never
    # taken from an outside client, which could name another run's id.
    args = {k: v for k, v in (params.get("arguments") or {}).items() if k != "progress_id"}
    try:
        return _tool_text(tool["handler"](args))
    except KeyError as e:
        return _tool_text(f"Missing argument: {e}", is_error=True)
    except ToolError as e:
        return _tool_text(str(e), is_error=True)
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:400]
        return _tool_text(f"The engine refused that ({e.code}): {detail}", is_error=True)
    except urllib.error.URLError:
        return _tool_text(NOT_RUNNING.format(base=api_base()), is_error=True)
    except (OSError, ValueError) as e:
        return _tool_text(f"Could not reach the engine: {e}", is_error=True)


def handle(message: dict) -> dict | None:
    """One JSON-RPC message in, one response out. None for a notification,
    which by definition is never answered."""
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        return _error(None, INVALID_REQUEST, "not a JSON-RPC 2.0 message")

    method = message.get("method")
    msg_id = message.get("id")
    if method is None:
        return _error(msg_id, INVALID_REQUEST, "no method")
    if msg_id is None:  # a notification: initialized, cancelled, anything else
        return None

    if method == "initialize":
        asked = (message.get("params") or {}).get("protocolVersion")
        return _result(msg_id, {
            # Same version back when we know it, ours when we do not.
            "protocolVersion": asked if asked in KNOWN_PROTOCOLS else PROTOCOL_VERSION,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {
                "name": "clips-kitty",
                "title": "Clips Kitty",
                "version": _app_version(),
            },
            "instructions": INSTRUCTIONS,
        })

    if method == "ping":
        return _result(msg_id, {})

    if method == "tools/list":
        return _result(msg_id, {
            "tools": [{k: v for k, v in tool.items() if k != "handler"} for tool in TOOLS]
        })

    if method == "tools/call":
        params = message.get("params") or {}
        if not any(t["name"] == params.get("name") for t in TOOLS):
            # An unknown tool is the client's mistake, so it is a protocol
            # error. A tool that runs and fails is isError instead.
            return _error(msg_id, INVALID_PARAMS, f"Unknown tool: {params.get('name')}")
        return _result(msg_id, _call_tool(params))

    return _error(msg_id, METHOD_NOT_FOUND, f"Unknown method: {method}")


def serve(stdin=None, stdout=None) -> int:
    """Read messages until stdin closes. Nothing but MCP messages may go to
    stdout, which is why anything worth saying goes to stderr."""
    source = stdin if stdin is not None else _utf8_stdin()
    sink = stdout if stdout is not None else sys.stdout
    for raw in source:
        line = raw.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            _write(sink, _error(None, PARSE_ERROR, "invalid JSON"))
            continue
        response = handle(message)
        if response is not None:
            _write(sink, response)
    return 0


def _utf8_stdin():
    """stdin read as UTF-8, which MCP messages always are.

    A Windows pipe defaults to the ANSI code page (cp1252), so an emoji in a
    tool's arguments came through garbled, and one whose bytes cp1252 lacks could
    raise UnicodeDecodeError and end the server.
    """
    buffer = getattr(sys.stdin, "buffer", None)
    if buffer is None:
        return sys.stdin
    return io.TextIOWrapper(buffer, encoding="utf-8", errors="replace", newline="")


def _write(sink, message: dict) -> None:
    # One message per line, and json.dumps escapes any newline inside a string,
    # so a message can never be split across lines.
    sink.write(json.dumps(message, ensure_ascii=False) + "\n")
    sink.flush()
