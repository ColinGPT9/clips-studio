"""Watched channels: a creator posts, Clips Kitty clips it, nobody pastes a link.

This is orchestration only. Detection is sources/channel_feed.py, processing is
the ordinary queue and worker, and publishing is woopsocial_service. What lives
here is the part that joins them without a person in between: noticing a new
video once, waiting until it can be downloaded, queueing it once, and deciding
what happens to its clips.

Built the way server/integrations.py is. Only the detection facts and the
publish decision are stored; once a video has a job, the job row and
clip_publishes are the truth about it, read live, so there is no second copy of
state to drift.

Off unless switched on. Nothing in this app starts processing on its own
(core/queue.is_paused), so turning automation on, and each watch, is the
standing go-ahead for exactly those videos and no others.

Supported API, documented in docs/API.md.
"""

import json
import threading
import time
import traceback
from collections import deque
from collections.abc import Callable
from contextlib import contextmanager
from datetime import datetime
from typing import Literal

from fastapi import HTTPException, Request
from pydantic import BaseModel, Field

from core import in_use, queue, storage_hold
from core.state import StateDB
from server import folders, unfinished

ENABLED_KEY = "automation_enabled"
DELETE_SOURCES_KEY = "automation_delete_sources"

PLATFORM_NAMES = {"youtube": "YouTube", "twitch": "Twitch", "twitch_clips": "Twitch", "kick": "Kick",
                  folders.PLATFORM: ""}

WATCH_TICK_SECONDS = 30
DEFAULT_INTERVAL_MINUTES = 15
# A look every few minutes is plenty for videos that take an hour to process,
# and each look is a request to someone else's platform.
MIN_INTERVAL_MINUTES = 5
# How soon to look again at a video that is live, premiering or processing.
RECHECK_SECONDS = 15 * 60
# A premiere can be scheduled days ahead; past a week it is not coming.
GIVE_UP_SECONDS = 7 * 24 * 60 * 60
# The "last 24 hours" catch-up policy.
DAY_SECONDS = 24 * 60 * 60

BACKLOG = ("all", "newest", "day", "none")

# How many recent steps the page's live panel can show.
ACTIVITY_KEEP = 30

# A hands-off channel (publishing set to Automatic) runs on a PC nobody is
# watching, so a failure that might pass is tried again instead of waiting for
# a person. Each list is the wait before each successive try; when it runs out,
# the video stays as it is with the reason showing.
#   - A download or processing run that failed: a dropped connection, a 403
#     from YouTube. Twice, half an hour and then three hours later.
PROCESS_RETRY_DELAYS = (30 * 60, 3 * 60 * 60)
#   - A publish that could not start because WoopSocial was unreachable, busy
#     or rate limiting. Every 15 minutes, six times, then ask.
PUBLISH_RETRY_SECONDS = 15 * 60
PUBLISH_START_ATTEMPTS = 6
#   - Posts the platform rejected, typically a daily cap that other posts
#     already used. Only the rejected ones are sent again, 6 and 24 hours on.
DELIVERY_RETRY_DELAYS = (6 * 60 * 60, 24 * 60 * 60)

_MISSED = "Posted while Clips Kitty wasn't watching."
_BASELINE = "Posted before you started watching this channel."
_KICK_SEEN = "Already seen before Kick changed its video links."
_KICK_RELINKED = "Kick changed this video's link. The new link is checked instead."
# The old and new Kick listings give one stream about the same start time, but
# nobody has compared them on a real watch's rows. Streams on one channel start
# hours apart, so half an hour of slack still tells them apart.
_KICK_SAME_START = 30 * 60

_JOB_STATES = {
    "queued": "queued",
    "running": "processing",
    "done": "complete",
    "failed": "failed",
    "cancelled": "cancelled",
}


# ---- request bodies ---------------------------------------------------------


class PublishSettings(BaseModel):
    """What to do with a watched video's clips. Configured once per channel."""

    mode: Literal["off", "ask", "auto"] = "ask"
    platforms: list[str] = []
    # How many of each video's clips to post, best first. 0 posts every clip
    # the run makes; the rest stay in the library either way.
    max_posts: int = Field(default=0, ge=0, le=100)
    # False: post each clip the moment it is made, as the Publish dialog does
    # with "Space them out" unticked. True spreads them on the budget below.
    spread: bool = True
    # A daily budget, not a flat gap: WoopSocial allows about five YouTube posts
    # a day, and a burst past that is rejected (see woopsocial_service).
    per_day: int = Field(default=5, ge=1, le=50)
    gap_hours: float = Field(default=1, ge=0.25, le=24)
    # Local "HH:MM" for each day's first post, or "" to start as soon as the
    # scheduler allows.
    day_start: str = Field(default="", pattern=r"^$|^([01]\d|2[0-3]):[0-5]\d$")
    # The creator's own, set once ("#creatorname #twitch"). They lead every
    # caption so nothing trims them off.
    hashtags: list[str] = []
    # False: only the hashtags above, none of the ones the model chose.
    ai_hashtags: bool = True
    footer: str = Field(default="", max_length=1000)
    # Per platform, the fields WoopSocial's build_post reads: youtube.privacy,
    # tiktok.privacyLevel / allowComment / allowDuet / allowStitch /
    # isYourBrand / isBrandedContent, instagram|facebook.postType,
    # pinterest.pinterestBoardId.
    overrides: dict = {}
    discord_destination_id: int | None = Field(default=None, ge=1)
    # "Post to": {platform: WoopSocial account id, or several}. Saved as the
    # exact ids (pin_watch_accounts): "All" is every account connected when it
    # was saved, never one connected later. [] means it couldn't be read when
    # saved: the one connected account, or the person chooses. A platform
    # left out, or "", is how older versions saved "every account": kept as
    # the ones connected the first time it is read.
    accounts: dict[str, str | list[str]] = {}


class AutomationPatch(BaseModel):
    enabled: bool | None = None
    # Delete a watched video's download once its clips are published, so an
    # always-on PC does not fill its disk with multi-gigabyte sources.
    delete_sources: bool | None = None


class WatchIn(BaseModel):
    platform: Literal["youtube", "twitch", "twitch_clips", "kick"]
    min_views: int = Field(default=0, ge=0, le=10_000_000)
    lookback_days: int = Field(default=7, ge=1, le=90)
    backfill: bool = False
    max_pending: int = Field(default=5, ge=1, le=100)
    channel: str = Field(min_length=1, max_length=300)
    # What happens to its clips, chosen when the channel is added, so a
    # hands-off channel is one step to set up rather than two.
    publish: PublishSettings | None = None
    # How its clips are made, as the Generate bar sends them (captions,
    # podcast, caption style...). Without these a watched video got the app's
    # defaults, captions and all, whatever the person had chosen.
    options: dict | None = None
    preset: str | None = None
    # False: on the list, but switched off.
    enabled: bool = True


class WatchPatch(BaseModel):
    min_views: int | None = Field(default=None, ge=0, le=10_000_000)
    lookback_days: int | None = Field(default=None, ge=1, le=90)
    backfill: bool | None = None
    max_pending: int | None = Field(default=None, ge=1, le=100)
    enabled: bool | None = None
    name: str | None = Field(default=None, max_length=100)
    preset: str | None = None
    options: dict | None = None
    publish: PublishSettings | None = None
    backlog: Literal["all", "newest", "day", "none"] | None = None
    min_minutes: float | None = Field(default=None, ge=0, le=600)


# ---- reading state ----------------------------------------------------------


def is_enabled(d: StateDB) -> bool:
    return d.get_flag(ENABLED_KEY, "0") == "1"


def clipto_active(d: StateDB) -> bool:
    """Whether Clipto Mining (server/clipto.py) has anything to do: a channel
    with it on, or posts or links left. Two looks at the library; nothing of
    it is imported while it was never used."""
    return bool(d.conn.execute("SELECT 1 FROM watches WHERE clipto = 'on' OR clipto_stopping != 0 LIMIT 1").fetchone()) \
        or _clipto_links_left(d)


def _of_campaign(item) -> bool:
    """Whether a video's clips go to a campaign (server/clipto.py)."""
    return "clipto_state" in item.keys() and item["clipto_state"] == "campaign"


def made_again(d: StateDB, video_id: str) -> dict:
    """What a job that makes a video's clips a second time carries over from
    its first one: the campaign, while the new clips go to it too."""
    if not video_id or not d.clipto_items("campaign"):
        return {}
    from server import clipto

    return clipto.made_again(d, video_id)


def _clipto_links_left(d: StateDB) -> bool:
    if not d.site_submissions("waiting_publication", "waiting_url", "ready", "sending"):
        return False
    from server import clipto

    return clipto.links_left(d)


def publish_settings(watch) -> PublishSettings:
    try:
        settings = PublishSettings(**json.loads(watch["publish"] or "{}"))
    except Exception:
        settings = PublishSettings()
    # The one place a watched folder is kept away from campaigns.
    return folders.own_settings(settings) if folders.is_folder(watch) else settings


#: How often a watch saved by an older version ("every account") is checked
#: so its accounts can be kept as ids, seconds.
PIN_EVERY_SECONDS = 15 * 60


def _ids(value) -> list[str]:
    if isinstance(value, str):
        return [] if value in ("", "all") else [value]
    return [str(v) for v in value or [] if str(v) not in ("", "all")]


def _one_or_list(ids: list[str]) -> str | list[str]:
    return ids[0] if len(ids) == 1 else list(ids)


def pin_watch_accounts(settings: PublishSettings, rows: list[dict] | None) -> PublishSettings:
    """A watch's settings as they are saved: "All" (or nothing chosen) on each
    of its platforms is the ids connected now, so a channel connected later
    never gets its clips. `rows` None (couldn't be read): [] there instead,
    to be settled when it publishes (watch_accounts)."""
    accounts = dict(settings.accounts)
    for platform in settings.platforms:
        if _ids(accounts.get(platform)):
            continue
        group = [a["id"] for a in rows or [] if a.get("platform") == platform]
        accounts[platform] = _one_or_list(group) if rows is not None and group else []
    return settings.model_copy(update={"accounts": accounts})


class WatchChannelError(RuntimeError):
    """A watch's clips can't go out until a person chooses a channel."""

    retryable = False


def watch_accounts(settings: PublishSettings, rows: list[dict]) -> tuple[dict, dict | None, list[str]]:
    """The exact accounts one publish of a watch goes to: ({platform: ids} to
    send, the watch's accounts to save when they changed, notes). Raises
    WatchChannelError when a platform's channel isn't known or is gone.

    - Saved ids: the ones still connected. Some gone: the rest, said so. All
      gone: nothing, a person chooses.
    - [] (couldn't be read when saved): the one connected account, kept from
      now on; with several, a person chooses.
    - Left out or "" (an older version's "every account"): every one connected
      now, kept from now on, as it posted before."""
    from publish import targets

    kept = dict(settings.accounts)
    save = dict(kept)
    send: dict[str, list[str]] = {}
    notes: list[str] = []
    problems: list[str] = []
    for platform in settings.platforms:
        group = [a for a in rows if a.get("platform") == platform]
        now = [a["id"] for a in group]
        value = kept.get(platform)
        label = targets.platform_label(platform)
        if value is None or value in ("", "all"):
            if now:
                send[platform] = now
                save[platform] = _one_or_list(now)
            continue
        want = _ids(value)
        if not want:
            if len(now) == 1:
                send[platform] = now
                save[platform] = now[0]
            elif len(now) > 1:
                problems.append(f"More than one {label} channel is connected. Choose which in this channel's "
                                "publish settings.")
            continue
        live = [a for a in want if a in now]
        if live:
            send[platform] = live
            if len(live) < len(want):
                notes.append(f"A {label} account chosen for this channel isn't connected any more, so it "
                             "got nothing.")
        elif now:
            problems.append(f"The {label} account chosen for this channel isn't connected any more. Choose "
                            "one in this channel's publish settings.")
    if problems:
        raise WatchChannelError(" ".join(problems))
    return send, (save if save != kept else None), notes


def _validate_discord_destination(d: StateDB, settings: PublishSettings) -> None:
    from campaigns import post_links

    try:
        post_links.validate_destination(d, settings.discord_destination_id)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


def watch_options(watch) -> dict:
    try:
        options = json.loads(watch["options"] or "{}")
    except ValueError:
        options = {}
    return options if isinstance(options, dict) else {}


def _initial_clip_ids(d: StateDB, watch, videos: list) -> set[str]:
    """Keep first-look qualification separate from queue admission and restarts.

    A busy channel can have more backfill than its upcoming limit. Only IDs
    are retained here: these clips still get re-read before being admitted.
    Bind the snapshot to the watch's identity in case a deleted ID is reused.
    """
    key = f"clip_watch_initial:{watch['id']}"
    identity = {"channel": watch["channel_key"], "created_at": watch["created_at"]}
    if not watch["last_ok_poll_at"]:
        ids = {video.video_id for video in videos}
        d.set_flag(key, json.dumps({**identity, "ids": sorted(ids)}))
        return ids
    try:
        saved = json.loads(d.get_flag(key, "{}"))
    except (TypeError, ValueError):
        return set()
    if not isinstance(saved, dict) or any(saved.get(k) != v for k, v in identity.items()):
        return set()
    ids = saved.get("ids", [])
    return {value for value in ids if isinstance(value, str)} if isinstance(ids, list) else set()


def job_payload(watch, url: str, origin: str = "watch") -> dict:
    """What the queue is given for one of this watch's videos: the preset, then
    the watch's own options on top, exactly as a pasted link would carry them.
    `origin` is "watch" for a video the watch queued by itself, "manual" for one
    a person pressed Clip this on: a signed-in AI plan only runs unattended jobs
    when the user has allowed it (llm/signin/)."""
    from server.integrations import PRESETS

    options = watch_options(watch)
    preset = PRESETS.get(options.pop("preset", "standard")) or PRESETS["standard"]
    payload = {"url": url, **preset["options"], **options, "origin": origin}
    if dict(watch).get("platform") == "twitch_clips":
        for key in ("longform", "long_clips", "sport", "pipeline", "max_clips", "min_score", "focus",
                    "podcast", "two_people", "vertical_live", "gaming_scoring", "rate", "edit"):
            payload.pop(key, None)
        payload.update(whole=True, gaming=True)
    if payload.get("gaming") and any(payload.get(k) for k in ("vertical_live", "podcast", "longform")):
        # The watch settings never offer Gaming with these; a watch that has
        # both anyway (made by hand, or by an older version) keeps the other
        # mode rather than being refused on every video it finds.
        payload.pop("gaming")
    if payload.get("gaming_scoring") and any(payload.get(k) for k in ("podcast", "longform")):
        payload.pop("gaming_scoring")  # the same, for gaming stream scoring
    if payload.get("sport") and any(payload.get(k) for k in ("gaming", "gaming_scoring", "podcast")):
        payload.pop("sport")  # and a sport set beside a mode it can't share
    if payload.get("two_people") and any(payload.get(k) for k in ("gaming", "sport", "vertical_live", "longform",
                                                                  "whole")):
        payload.pop("two_people")  # and Two people beside a mode that lays out the frame its own way
    if payload.get("pipeline") and any(payload.get(k) for k in ("sport", "gaming_scoring", "longform")):
        payload.pop("pipeline")  # and a plugin pipeline beside a mode that picks moments its own way
    if payload.get("longform"):
        # Rate & understand work on a Shorts run's moments, and Suggest edits
        # on its clips; Longform has no such step: they stay in the options
        # for a preset that has one.
        payload.pop("rate", None)
        payload.pop("understand", None)
        payload.pop("edit", None)
    return payload


def render_footer(template: str, item, watch) -> str:
    """Fill the source placeholders. Plain replacement, not str.format, so any
    other braces a person typed stay exactly as they typed them."""
    values = {
        "{clipper}": dict(item).get("clipper", ""),
        "{source_url}": item["url"] or "",
        "{source_title}": item["title"] or "",
        "{source_channel}": watch["name"] or watch["channel_key"],
        "{source_platform}": PLATFORM_NAMES.get(watch["platform"], watch["platform"]),
    }
    if folders.is_folder(watch):
        values.update(folders.footer_values(watch))
    for placeholder, value in values.items():
        template = template.replace(placeholder, value)
    return template.strip()


def _job_status(d: StateDB, item) -> str | None:
    """The item's job status, or None when it has no job. A job row cleared
    from the queue's history still counts as done if its video finished."""
    if not item["job_id"]:
        return None
    job = d.get_job(item["job_id"])
    if job is not None:
        return job["status"]
    return "done" if d.video_status(item["video_id"]) == "done" else "cancelled"


def _steps_failed(d: StateDB, item, watch) -> list[str]:
    """The names of the plugins this item's job chose to rate or understand
    its moments (plugins/steps.py) that didn't run, from the video's outcome.
    [] for a job that chose none, whatever an earlier run of the video left
    in the outcome: only a job that named a step is held for one."""
    job = d.get_job(item["job_id"]) if item["job_id"] else None
    payload: dict = {}
    if job is not None:
        try:
            payload = json.loads(job["payload"] or "{}")
        except (TypeError, ValueError):
            payload = {}
    else:
        payload = job_payload(watch, item["url"])  # the job row was cleared from the history
    if not isinstance(payload, dict) or not (payload.get("rate") or payload.get("understand")):
        return []
    from core.outcome import failed_steps

    return failed_steps(d.get_outcome(item["video_id"]))


def _window(clip) -> tuple[float, float]:
    """A clip's lasting identity, its window in the video: a re-render or a
    forced re-run gives it a new score or id, never a new window."""
    return round(float(clip["start_s"]), 2), round(float(clip["end_s"]), 2)


def _chosen_windows(item) -> set[tuple[float, float]] | None:
    """The windows of the clips the item's first publish chose, or None when
    none were kept yet (before its first publish, and for an item published
    before they were kept): then the best N are chosen now."""
    try:
        saved = json.loads(item["chosen_clips"] or "null")
    except (IndexError, KeyError, TypeError, ValueError):
        return None
    if not isinstance(saved, list):
        return None
    try:
        return {(round(float(start), 2), round(float(end), 2)) for start, end in saved}
    except (TypeError, ValueError):
        return None


def _nothing_to_ask(d: StateDB, item) -> bool:
    """A finished video on "ask first" that has no clips, made none or lost
    them all. The page has no buttons for it, so nothing waits for an answer.
    Unless its clips are being made again right now."""
    return (item["publish_state"] == "ask" and _job_status(d, item) == "done"
            and not d.clips_for_video(item["video_id"])
            and d.job_for_video(item["video_id"], ("queued", "running")) is None)


def _no_clips_error(outcome: dict) -> str:
    """Why a finished video had no clips to publish, for the item."""
    from core.outcome import rated_out_names

    if (outcome or {}).get("cause") == "render_failed":
        return (f"Every clip failed while being made ({outcome.get('render_error') or 'unknown error'}), "
                "so there were no clips to publish.")
    names = rated_out_names(outcome) if (outcome or {}).get("cause") == "rated_out" else []
    if names:
        return (f"{', '.join(names)} rated every moment under the minimum score ({outcome.get('min_score')}), "
                "so there were no clips to publish.")
    return "The run made no clips to publish."


def _deliveries(d: StateDB, video_id: str) -> list[dict]:
    rows = d.conn.execute(
        "SELECT p.clip_id, p.platform, p.state, p.post_url, p.scheduled_for, p.error "
        "FROM clip_publishes p WHERE p.video_id = ? ORDER BY p.clip_id, p.platform",
        (video_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def _queued(d: StateDB) -> list:
    """The items whose job is watched over: the newest 200 of the channels, and
    every recording of a watched folder. One that was already there got its
    row when the folder was added, however late it is clipped."""
    return [*d.watch_items(states=("queued",), folders=False),
            *d.watch_items(states=("queued",), folders=True, limit=-1)]


def view_item(d: StateDB, item, worker) -> dict:
    out = {
        key: item[key]
        for key in (
            "id", "watch_id", "platform", "video_id", "url", "title", "published_at",
            "detected_at", "state", "reason", "job_id", "publish_state", "publish_error",
            "retries", "retry_at", "publish_attempts", "publish_retry_at", "delivery_retries",
            "source_freed",
            "views", "reached_at", "clipper",
        )
    }
    status = {
        "baseline": "earlier",
        "new": "waiting_for_video",
        "not_ready": "waiting_for_video",
        "waiting": "waiting_for_queue",
        "skipped": "skipped",
        "error": "error",
    }.get(item["state"], "queued")
    job_status = _job_status(d, item) if item["state"] == "queued" else None
    if job_status is not None:
        status = _JOB_STATES.get(job_status, "queued")
        if job_status == "queued":
            out["waiting_behind"] = queue.waiting_ahead(d, item["job_id"])
            out["queue_paused"] = queue.is_paused(d) and item["job_id"] not in queue.solo(d)
        elif job_status == "running":
            out["progress"] = worker.progress_snapshot(item["job_id"])
        elif job_status == "failed":
            job = d.get_job(item["job_id"])
            out["details"] = ((job["error"] if job is not None else "") or "")[:500]
    out["status"] = status
    if item["clipto_state"] in ("looking", "campaign"):
        out["clipto"] = item["clipto_state"]
        if status == "waiting_for_queue" and item["clipto_state"] == "looking":
            from server import clipto

            # The line above the list is about one video: each says its own reason.
            out["reason"] = item["clipto_note"] if item["clipto_note"] != clipto.LOOKING else ""
    if folders.is_folder(item):
        folders.view_recording(out, item, held=status == "queued" and item["job_id"] in worker.held_jobs(d))
    if status == "complete":
        out["clips"] = d.conn.execute(
            "SELECT COUNT(*) FROM clips WHERE video_id = ?", (item["video_id"],)
        ).fetchone()[0]
        out["deliveries"] = _deliveries(d, item["video_id"])
    return out


def view_watch(d: StateDB, watch) -> dict:
    counts = {
        r["state"]: r["n"]
        for r in d.conn.execute(
            "SELECT state, COUNT(*) AS n FROM watch_items WHERE watch_id = ? GROUP BY state",
            (watch["id"],),
        )
    }
    options = watch_options(watch)
    return {
        "id": watch["id"],
        "platform": watch["platform"],
        "channel_key": watch["channel_key"],
        "name": watch["name"],
        "enabled": bool(watch["enabled"]),
        "preset": options.pop("preset", "standard"),
        "options": options,
        "publish": publish_settings(watch).model_dump(),
        "backlog": watch["backlog"],
        "min_minutes": watch["min_minutes"],
        "min_views": watch["min_views"],
        "lookback_days": watch["lookback_days"],
        "backfill": bool(watch["backfill"]),
        "max_pending": watch["max_pending"],
        "last_ok_poll_at": watch["last_ok_poll_at"],
        "next_poll_at": watch["next_poll_at"],
        "last_error": watch["last_error"],
        "counts": counts,
        "clipto": watch["clipto"] == "on",
        "clipto_stopping": bool(watch["clipto_stopping"]),
        "creator": creator_summary(d, watch),
    }


# ---- the creator it learns about --------------------------------------------


def creator_platform(d: StateDB, watch) -> str:
    """The platform a watch's creator profile is kept under."""
    if folders.is_folder(watch):
        return folders.creator_platform(d, watch["name"])
    return "twitch" if watch["platform"] == "twitch_clips" else watch["platform"]


def creator_name(watch) -> str:
    """The channel name a watch's creator profile goes by, or "" when there
    is no real one. A YouTube channel whose name could not be read is known
    only by its UC id, and a profile called that would help nobody."""
    name = (watch["name"] or "").strip()
    if watch["platform"] == "youtube" and name == watch["channel_key"]:
        return ""
    return name


def watch_creator(d: StateDB, watch, *, create: bool = False) -> int | None:
    """The creator profile a watch's videos learn into.

    Found the way the pipeline finds one, by platform and channel name, so a
    video of the channel clipped by hand lands on the same profile. Not
    stored on the watch, so merging or splitting profiles in the Creators tab
    is followed. `create` makes it on first sight, which is how a channel is
    in Creators from the moment it is watched."""
    name = creator_name(watch)
    if not name:
        return None
    if create:
        from creator import identity

        return identity.resolve(d, "", name, platform=creator_platform(d, watch))
    row = d.conn.execute(
        "SELECT creator_id FROM platform_accounts"
        " WHERE platform = ? AND platform_account_id = ? COLLATE NOCASE"
        " ORDER BY platform_account_id = ? DESC LIMIT 1",
        (creator_platform(d, watch), name, name),
    ).fetchone()
    return row["creator_id"] if row else None


def creator_summary(d: StateDB, watch) -> dict | None:
    """What the watch card shows about its creator: who, and how much the
    app has learned about them so far."""
    creator_id = watch_creator(d, watch)
    if creator_id is None:
        return None
    row = d.conn.execute(
        "SELECT display_name, learning_enabled FROM creators WHERE creator_id = ?",
        (creator_id,),
    ).fetchone()
    if row is None:
        return None
    def count(sql: str) -> int:
        return d.conn.execute(sql, (creator_id,)).fetchone()[0]

    return {
        "id": creator_id,
        "name": row["display_name"],
        "learning": bool(row["learning_enabled"]),
        "videos": count("SELECT COUNT(*) FROM videos WHERE creator_id = ? AND status = 'done'"),
        "facts": count("SELECT COUNT(*) FROM creator_knowledge WHERE creator_id = ?")
        + count("SELECT COUNT(*) FROM creator_events WHERE creator_id = ?"),
    }


def learned_from(d: StateDB, video_id: str) -> tuple[str, int] | None:
    """The creator a video was learned into, and how many new facts and
    storyline events it gave: (name, count), or None when it has no creator."""
    row = d.conn.execute(
        "SELECT c.creator_id, c.display_name FROM videos v"
        " JOIN creators c ON c.creator_id = v.creator_id WHERE v.video_id = ?",
        (video_id,),
    ).fetchone()
    if row is None:
        return None
    n = sum(
        d.conn.execute(
            f"SELECT COUNT(*) FROM {table} WHERE creator_id = ? AND source_video = ?",
            (row["creator_id"], video_id),
        ).fetchone()[0]
        for table in ("creator_knowledge", "creator_events")
    )
    return row["display_name"], n


# ---- the watcher ------------------------------------------------------------


def approve_item(d, item, *, where='app'):
    from server import text_updates

    if item['state'] != 'queued' or _job_status(d, item) != 'done':
        raise ValueError("This video's clips aren't ready yet.")
    with d.transaction():
        request = text_updates.event_row(d, item['id'])
        if request and request['state'] != 'baseline':
            if where == 'app':
                if not text_updates.claim(d, item['id'], 'approve', where, time.time()):
                    return False
            elif request['answer'] != 'approve' or request['answered_where'] != 'discord':
                return False
        if item['publish_state'] != 'publishing' or item['publish_retry_at']:
            # One whose campaign is over goes out the channel's own way when a person asks for it.
            d._write("UPDATE watch_items SET publish_state='publishing',publish_error='',publish_retry_at=0,publish_attempts=0,"
                     "clipto_state=CASE clipto_state WHEN 'ended' THEN 'normal' ELSE clipto_state END WHERE id=?",
                     (item['id'],))
    return True


def decline_item(d, item, *, where='app'):
    from server import text_updates

    with d.transaction():
        request = text_updates.event_row(d, item['id'])
        if request and request['state'] != 'baseline':
            if where == 'app':
                if not text_updates.claim(d, item['id'], 'deny', where, time.time()):
                    return False
            elif request['answer'] != 'deny' or request['answered_where'] != 'discord':
                return False
        if item['state'] in ('new', 'not_ready', 'waiting'):
            d._write("UPDATE watch_items SET state='skipped',reason='Skipped by you.' WHERE id=?", (item['id'],))
        elif item['publish_state'] == 'ask':
            d._write("UPDATE watch_items SET publish_state='off' WHERE id=?", (item['id'],))
    return True


class ChannelWatcher(threading.Thread):
    """Looks at each watched channel every few minutes and moves what it finds
    along: detected, ready, queued, published or waiting to be asked.

    Every step reads its state from the database and writes it back before the
    next, so a restart at any point carries on from where it stopped. A video is
    one row keyed by its id, which is what keeps it to one job however many
    times, or by however many watches, it is seen."""

    def __init__(
        self,
        db: Callable[[], StateDB],
        *,
        feed,
        worker,
        broadcaster,
        publisher: Callable[..., dict] | None = None,
        interval_minutes: float = DEFAULT_INTERVAL_MINUTES,
        downloads=None,
        clock=time.time,
        texts=None,
        channels: Callable[[StateDB], list[dict] | None] | None = None,
    ):
        super().__init__(daemon=True, name="channel-watcher")
        self._downloads = downloads
        self._db = db
        self._feed = feed
        self._worker = worker
        self._broadcaster = broadcaster
        self._publisher = publisher
        self._texts = texts
        # The connected accounts, read from WoopSocial (None: switched off);
        # raises PublishError when it can't be read. None: not checked here
        # (a publisher supplied for tests).
        self._channels = channels
        self._pinned_at = float("-inf")
        self._interval = max(MIN_INTERVAL_MINUTES, float(interval_minutes)) * 60
        self._clock = clock
        self._wake = threading.Event()
        self._stop = threading.Event()
        # What it is doing right now, and the last few things it did, for the
        # page's live panel. In memory only: it is a window onto the work, and
        # the work itself is all in the database.
        self._activity: deque[dict] = deque(maxlen=ACTIVITY_KEEP)
        self._activity_lock = threading.Lock()
        self._doing = ""
        self._published_seen: set[tuple] | None = None
        # Clipto Mining's parts (server/clipto_api.py), once the engine has them.
        self.clipto = None
        # Watched folders are looked at by a thread of their own
        # (server/folders.py, set by install): it starts and stops with this one.
        self.folders: folders.FolderWatcher | None = None

    @property
    def interval_seconds(self) -> float:
        return self._interval

    def activity(self) -> dict:
        with self._activity_lock:
            return {"doing": self._doing, "events": list(self._activity)}

    def note(self, text: str, kind: str = "info") -> None:
        """A line from elsewhere in the app worth keeping in this panel (for
        example the freed-space line of server/woopsocial_space.py)."""
        self._say(text, kind)

    def _say(self, text: str, kind: str = "info", url: str = "") -> None:
        """One step worth seeing: in the page's live panel, and the log. `url`
        is the video found, or the post that went live, so the panel can link
        straight to it."""
        event = {"at": self._clock(), "text": text, "kind": kind}
        if url.startswith(("http://", "https://")):  # a recording's is not a link
            event["url"] = url
        with self._activity_lock:
            self._activity.appendleft(event)
        print(f"Watch: {text}")
        self._broadcaster.publish({"type": "automation", "activity": event})

    @contextmanager
    def _busy(self, text: str):
        """What it is doing for as long as it takes, shown live on the page."""
        with self._activity_lock:
            self._doing = text
        self._broadcaster.publish({"type": "automation", "doing": text})
        try:
            yield
        finally:
            with self._activity_lock:
                self._doing = ""
            self._broadcaster.publish({"type": "automation", "doing": ""})

    def wake(self) -> None:
        self._wake.set()

    def start(self) -> None:
        super().start()
        if self.folders is not None:
            self.folders.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self.clipto is not None:
            self.clipto.stop()
        if self.folders is not None:
            self.folders.stop()

    def run(self) -> None:
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception:
                traceback.print_exc()  # the watcher must outlive any one failure
            self._wake.wait(timeout=WATCH_TICK_SECONDS)
            self._wake.clear()

    def tick(self) -> None:
        # Moving the data folder (core/storage_hold.py): no watch run or post
        # starts until it is done or called off.
        if storage_hold.held():
            return
        now = self._clock()
        d = self._db()
        try:
            if self._texts is not None:
                try:
                    self._texts.apply(d, self, approve=approve_item, decline=decline_item)
                except Exception:
                    print('Clip updates could not apply a reply.')
            if clipto_active(d):
                from server import clipto

                clipto.tick(self, d)
            if not is_enabled(d):
                # Watching is off, but a publish someone asked for, or one a
                # restart interrupted, still goes out.
                self._decide_publishing(d, new=False)
                self._attach_discord_links(d, now)
                folders.carry_on(self, d, now)  # each has its own On/Off
                return
            for watch in d.watches_due(now):
                if not folders.is_folder(watch):
                    self._poll(d, watch, now)
            self._check_readiness(d, now)
            self._queue_waiting(d)
            self._retry_failed_runs(d, now)
            self._retry_rejected_posts(d, now)
            self._pin_old_watches(d, now)
            self._decide_publishing(d)
            self._attach_discord_links(d, now)
            self._free_disk(d)
            self._notice_posts(d)
        finally:
            if self._texts is not None:
                try:
                    self._texts.tick(d, self)
                except Exception:
                    print('Clip updates could not refresh.')
            d.close()

    def _attach_discord_links(self, d: StateDB, now: float) -> None:
        """Recover attachments from saved posts, including interrupted publishes."""
        from campaigns import post_links
        from campaigns import queue as campaign_queue

        for watch in d.list_watches():
            destination_id = publish_settings(watch).discord_destination_id
            if destination_id is None or d.get_destination(destination_id) is None:
                continue
            items = d.conn.execute(
                "SELECT * FROM watch_items WHERE watch_id = ? AND state = 'queued' "
                "AND (publish_state IN ('publishing', 'done') OR chosen_clips != '') "
                "AND EXISTS (SELECT 1 FROM clip_publishes WHERE video_id = watch_items.video_id)",
                (watch["id"],),
            ).fetchall()
            if not items:
                continue
            with d.transaction():
                campaign_id = post_links.campaign_for_destination(d, destination_id)
                for item in items:
                    campaign_queue.attach_for_watch(
                        d, watch=watch, item=item, campaign_ids=[campaign_id], now=now,
                    )

    # -- 1. look at the channel -----------------------------------------------

    def _poll(self, d: StateDB, watch, now: float) -> None:
        name = watch["name"] or watch["channel_key"]
        try:
            with self._busy(f"Checking {name} for new videos"):
                if watch["platform"] == "twitch_clips":
                    videos = self._feed.clips(watch["channel_key"], min_views=watch["min_views"],
                                             lookback_days=watch["lookback_days"], now=now)
                else:
                    videos = self._feed.latest(watch["platform"], watch["channel_key"])
        except Exception as e:
            self._say(f"Couldn't check {name}: {_short(e)}", "error")
            d.set_watch(watch["id"], last_error=_short(e), next_poll_at=now + self._interval)
            return
        # Shorts are not watched at all: nothing to clip, so not worth a row.
        videos = [v for v in videos if not getattr(v, "short", False)]
        initial_clip_ids = set()
        if watch["platform"] == "twitch_clips":
            videos = sorted((v for v in videos if v.views >= watch["min_views"]),
                            key=lambda v: v.published_at, reverse=True)
            initial_clip_ids = _initial_clip_ids(d, watch, videos)
        known = d.watch_item_ids()
        fresh, seen = [], set()
        for video in videos:
            if video.video_id and video.video_id not in known and video.video_id not in seen:
                fresh.append(video)
                seen.add(video.video_id)

        if watch["platform"] == "kick" and watch["last_ok_poll_at"]:
            fresh = self._kick_relinked(d, watch, fresh, now)

        if not watch["last_ok_poll_at"] and not (watch["platform"] == "twitch_clips" and watch["backfill"]):
            # The first look records what is already there, so adding a channel
            # never queues its back catalogue. Listed, so any of it can still be
            # clipped with one click.
            for video in fresh:
                self._insert(d, watch, video, now, "baseline", _BASELINE)
            self._say(f"Now watching {name}. {len(fresh)} earlier videos noted, none clipped.",
                      "info")
        else:
            take, hold = fresh, []
            missed = now - watch["last_ok_poll_at"] > 2 * self._interval
            if missed and len(fresh) > 1:
                take, hold = self._catch_up(watch["backlog"], fresh, now)
            if watch["platform"] == "twitch_clips":
                take = self._admit_clips(d, watch, take, now)
            for video in take:
                backfilled = video.video_id in initial_clip_ids
                message = (f"{_quoted(video.title)} {'already has' if backfilled else 'reached'} {video.views:,} views (target {watch['min_views']:,})"
                           if watch["platform"] == "twitch_clips" else f"New video on {name}: {_quoted(video.title)}")
                self._insert(d, watch, video, now, "new", message if watch["platform"] == "twitch_clips" else "",
                             backfilled=backfilled)
                self._say(message, "found", video.url)
            for video in hold:
                self._insert(d, watch, video, now, "skipped", _MISSED)
            if hold:
                self._say(f"{len(hold)} older video(s) on {name} were posted while Clips "
                          "Kitty wasn't watching. Set aside, one click to clip.", "info")
            if not fresh:
                # Worth a line too: a panel that only speaks when something is
                # found looks, for hours at a time, exactly like one that died.
                self._say(f"Checked {name}: nothing new", "info")
        d.set_watch(watch["id"], last_ok_poll_at=now, next_poll_at=now + self._interval,
                    last_error="")
        if fresh:
            self._broadcaster.publish({"type": "automation"})

    def _kick_relinked(self, d: StateDB, watch, fresh: list, now: float) -> list:
        """Kick gave every video a new id (December 2026), and the listing now
        reads the new ones. Without this a Kick watch would take its whole
        listing for new videos and clip its last 15 streams at once.

        A found video is matched to what the watch already has by stream start
        time. Already seen: kept as "earlier", like a first look. Still waiting
        under its old link (which Kick no longer answers for): the old row is
        set aside and the new link carries on. Anything else older than the
        newest video seen before the change is also kept as "earlier"; only
        what started after it is new. Once the watch has written a new id, the
        move is done and this returns at once.
        """
        latest = d.watch_items(watch_id=watch["id"], limit=1)
        if not latest or not _kick_old_id(latest[0]["video_id"]):
            # No rows yet, or the watch already wrote a new id: the move is done.
            return fresh
        old = [r for r in d.watch_items(watch_id=watch["id"], limit=1000)
               if _kick_old_id(r["video_id"])]
        if not old:
            return fresh
        newest = max((r["published_at"] or 0) for r in old)
        keep = []
        for video in fresh:
            if _kick_old_id(video.video_id):
                keep.append(video)
                continue
            near = [r for r in old if video.published_at and r["published_at"]
                    and abs(r["published_at"] - video.published_at) <= _KICK_SAME_START]
            twin = min(near, key=lambda r: abs(r["published_at"] - video.published_at), default=None)
            if twin is not None and twin["state"] in ("new", "not_ready"):
                d.set_watch_item(twin["id"], state="skipped", reason=_KICK_RELINKED)
                keep.append(video)
            elif twin is not None or (video.published_at
                                      and video.published_at <= newest + _KICK_SAME_START):
                self._insert(d, watch, video, now, "baseline", _KICK_SEEN)
            else:
                keep.append(video)
        return keep

    def _insert(self, d: StateDB, watch, video, now: float, state: str, reason: str, *, backfilled: bool = False) -> None:
        d.insert_watch_item(
            video.video_id, watch_id=watch["id"], platform=watch["platform"], url=video.url,
            title=video.title, published_at=video.published_at, detected_at=now, state=state,
            reason=reason, next_check_at=now,
            views=getattr(video, "views", 0), clipper=getattr(video, "clipper", ""),
            reached_at=now if watch["platform"] == "twitch_clips" and state == "new" and watch["last_ok_poll_at"] and not backfilled else 0,
            source_video_id=getattr(video, "source_video_id", ""),
            vod_offset=getattr(video, "vod_offset", None), source_duration=getattr(video, "duration", 0),
        )

    def _admit_clips(self, d: StateDB, watch, fresh: list, now: float) -> list:
        """Bound work and scheduled posts, and keep one overlapping VOD moment.

        Excess clips remain unrecorded, so subsequent polls can reconsider
        them when a place opens. No title-based or guessed content dedupe.
        """
        existing = d.conn.execute(
            "SELECT * FROM watch_items WHERE watch_id = ? AND state IN ('new','not_ready','waiting','queued')",
            (watch["id"],),
        ).fetchall()
        pending = 0
        moments = []
        for item in existing:
            moments.append((item["source_video_id"], item["vod_offset"], item["source_duration"]))
            if _job_status(d, item) == "cancelled":
                continue
            deliveries = _deliveries(d, item["video_id"])
            if item["publish_state"] == "done" and (not deliveries or all(r["state"] == "published" for r in deliveries)):
                continue
            if item["publish_state"] == "off" and _job_status(d, item) == "done":
                continue
            if _nothing_to_ask(d, item):
                continue
            pending += 1
        available = max(0, watch["max_pending"] - pending)
        admitted, deferred = [], 0
        for clip in fresh:
            vod, start, duration = clip.source_video_id, clip.vod_offset, clip.duration
            same = False
            if vod and start is not None and duration > 0:
                for other_vod, other_start, other_duration in moments:
                    if other_vod != vod or other_start is None or other_duration <= 0:
                        continue
                    overlap = min(start + duration, other_start + other_duration) - max(start, other_start)
                    if overlap >= 0.5 * min(duration, other_duration):
                        same = True
                        break
            if same:
                self._insert(d, watch, clip, now, "skipped", "Another viewer clip already covers the same Twitch VOD moment.")
            elif len(admitted) < available:
                admitted.append(clip)
                moments.append((vod, start, duration))
            else:
                deferred += 1
        if deferred:
            self._say(f"{deferred} qualifying clips deferred: {watch['max_pending']} upcoming clips at most. Checking again after delivery.", "info")
        return admitted

    def _catch_up(self, policy: str, fresh: list, now: float) -> tuple[list, list]:
        """Several videos appeared while nobody was watching. Which to clip.

        Newest first throughout, because every listing is. Nothing is dropped:
        what is not taken is recorded as skipped, visible, one click from being
        clipped after all."""
        if policy == "all":
            return fresh, []
        if policy == "none":
            return [], fresh
        if policy == "day":
            take = []
            for index, video in enumerate(fresh):
                if not video.published_at:
                    # Twitch listings carry no dates; the video's own page does.
                    video.published_at = self._feed.readiness(video.url, 0).published_at
                if video.published_at and now - video.published_at > DAY_SECONDS:
                    return take, fresh[index:]
                take.append(video)
            return take, []
        return fresh[:1], fresh[1:]  # "newest", the default

    # -- 2. wait until it can be downloaded -----------------------------------

    def _check_readiness(self, d: StateDB, now: float) -> None:
        for item in reversed(d.watch_items(states=("new", "not_ready"), folders=False)):
            if item["next_check_at"] > now:
                continue
            watch = d.get_watch(item["watch_id"])
            if watch is None or not watch["enabled"]:
                continue
            if item["state"] == "not_ready" and now - item["detected_at"] > GIVE_UP_SECONDS:
                d.set_watch_item(item["id"], state="skipped",
                                 reason="It never became available to download.")
                continue
            with self._busy(f"Checking whether {_quoted(item['title'])} is ready"):
                found = self._feed.readiness(item["url"], float(watch["min_minutes"] or 0) * 60)
            facts = {}
            if found.title and not item["title"]:
                facts["title"] = found.title
            if found.published_at and not item["published_at"]:
                facts["published_at"] = found.published_at
            if getattr(found, "orientation", ""):
                facts["orientation"] = found.orientation
            if watch["clipto"] == "on" and getattr(found, "duration", 0):
                facts["source_duration"] = found.duration   # tells the same stream on two sites
            state, reason = found.state, found.reason
            if (state == "ready" and getattr(found, "orientation", "") == "horizontal"
                    and watch_options(watch).get("vertical_live")):
                # A Vertical Live watch clips vertical versions only. A video
                # that only comes landscape (the horizontal twin of a
                # Streamlabs "-vert" pair, say) is set aside, not clipped the
                # wrong way. Clip this still offers it.
                state, reason = "skip", "No vertical version (this channel is set to Vertical Live)."
            if state == "ready":
                d.set_watch_item(item["id"], state="waiting", reason="", **facts)
            elif state == "not_yet":
                if item["state"] == "new":
                    self._say(f"{_quoted(item['title'] or found.title)} isn't ready yet. "
                              "Looking again in 15 minutes.", "waiting")
                d.set_watch_item(item["id"], state="not_ready", reason=reason,
                                 next_check_at=now + RECHECK_SECONDS, **facts)
            else:
                self._say(f"Skipped {_quoted(item['title'] or found.title)}: {reason}",
                          "info")
                d.set_watch_item(item["id"], state="skipped", reason=reason, **facts)

    # -- 3. queue it, once ------------------------------------------------------

    def _queue_waiting(self, d: StateDB) -> None:
        queued_any = False
        for item in reversed(d.watch_items(states=("waiting",))):
            watch = d.get_watch(item["watch_id"])
            if watch is None or not (watch["enabled"] or folders.asked_for(item)):
                continue
            if folders.is_folder(item) and not self.folders.may_queue(d, watch, item):
                continue
            if watch["clipto"] == "on" and not item["requested"] and not item["clipto_state"]:
                d.move_clipto(item["id"], "", "looking", "waiting")
                continue
            if item["clipto_state"] in ("looking", "campaign"):
                continue   # Clipto Mining decides how it goes on, and queues it (server/clipto.py)
            title = item["title"] or f"{watch['name'] or watch['channel_key']} video"
            payload = job_payload(watch, item["url"], "manual" if item["requested"] else "watch")
            if item["orientation"] == "horizontal":
                # Only reachable through Clip this (a Vertical Live watch skips
                # these): the person asked for this landscape video, so it is
                # clipped the standard way rather than refused.
                payload.pop("vertical_live", None)
            outcome, job_id = queue.enqueue_once(
                d, item["video_id"],
                payload,
                title=title,
            )
            if outcome == "done":
                d.set_watch_item(item["id"], state="skipped",
                                 reason="Already clipped in Clips Kitty.")
                continue
            if outcome == "full":
                full = f"Waiting for room in the queue ({queue.MAX_ACTIVE} videos at most)."
                if item["reason"] != full:
                    self._say(f"{_quoted(title)} is waiting for room in the queue.", "waiting")
                d.set_watch_item(item["id"], reason=full)
                break  # nothing else fits either
            self._tag_creator(d, watch, item["video_id"], title)
            # The watch is the user's go-ahead for its own videos, not for
            # anything else they staged and have not started. Nor does it undo
            # a Stop that is still under way.
            if item["requested"] or not queue.stopping(d):
                queue.start_if_alone(d, job_id)
            d.set_watch_item(item["id"], state="queued", job_id=job_id, reason="")
            self._say(f"Queued {_quoted(title)} for clipping", "queued", item["url"])
            queued_any = True
        if queued_any:
            self._worker.notify()
            self._broadcaster.publish({"type": "queue"})
            self._broadcaster.publish({"type": "automation"})

    def _tag_creator(self, d: StateDB, watch, video_id: str, title: str) -> None:
        """Put the video on the watch's creator before it runs, the way the
        upload form does. The pipeline keeps a creator already set, so what it
        learns lands on this profile whatever the download calls the channel.
        Never in the way of queueing: without it the pipeline tags as before."""
        name = creator_name(watch)
        if not name:
            return
        try:
            from creator import identity

            d.upsert_video(video_id, title=title, channel_name=name)
            identity.tag_video(d, video_id, name, platform=creator_platform(d, watch))
        except Exception as e:
            print(f"Watch: couldn't link {video_id} to its creator: {e}")

    # -- 4. decide what happens to the clips ----------------------------------

    def _decide_publishing(self, d: StateDB, *, new: bool = True) -> None:
        """Once a video's clips exist: publish, ask, or leave them be.

        "publishing" is also what an approval sets and what a restart finds
        half done, and both simply run again: publish_clips(once=True) skips
        every clip already sent or on its way, so a repeat sends only what is
        missing or failed."""
        now = self._clock()
        for item in _queued(d):
            if item["publish_state"] not in ("", "publishing"):
                continue
            if (item["publish_state"] == "" and not new) or item["clipto_state"] == "ended":
                continue
            if item["publish_state"] == "publishing" and item["publish_retry_at"] > now:
                continue  # waiting out a failed start before trying again
            if _job_status(d, item) != "done":
                continue
            watch = d.get_watch(item["watch_id"])
            if watch is None:
                continue
            if item["publish_state"] == "":
                learned = learned_from(d, item["video_id"])
                if learned and learned[1]:
                    name, n = learned
                    self._say(f"Learned {n} new thing{'' if n == 1 else 's'} about {name} "
                              f"from {_quoted(item['title'])}", "learned")
            # A campaign's clips go out by themselves (server/clipto.py).
            campaign = item["clipto_state"] == "campaign"
            mode = "auto" if campaign else publish_settings(watch).mode
            # A plugin this job chose to rate or understand the moments didn't
            # run: the clips were made without it, so a person looks first.
            made = d.clips_for_video(item["video_id"])
            failed = (_steps_failed(d, item, watch)
                      if made and item["publish_state"] == "" and mode in ("auto", "ask") and not campaign else [])
            names = ", ".join(failed)
            if failed and mode == "auto":
                d.set_watch_item(
                    item["id"], publish_state="ask",
                    publish_error=f"Clips Kitty made these clips without {names}, so they weren't posted "
                                  "automatically. Check them and publish, or turn off Rate & understand in "
                                  "this channel's settings.")
                self._say(f"Clips of {_quoted(item['title'])} are ready, but Clips Kitty made them without "
                          f"{names}, so they weren't posted automatically.", "done")
                self._broadcaster.publish({"type": "automation"})
                continue
            away_from_desk = bool(self._texts is not None and not campaign and self._texts.away(d))
            if item["publish_state"] == "publishing" or (mode == "auto" and not away_from_desk):
                self.publish(d, item, watch)
            else:
                fields = {"publish_state": "off" if mode == "off" else "ask"}
                if failed:
                    fields["publish_error"] = (f"Clips Kitty made these clips without {names}. "
                                               "Check them before you publish.")
                d.set_watch_item(item["id"], **fields)
                self._say(
                    f"{_quoted(item['title'])} gave no clips." if not made else
                    f"Clips of {_quoted(item['title'])} are ready"
                    + (". Waiting for you to publish them." if mode != "off" else "."),
                    "done",
                )
            self._broadcaster.publish({"type": "automation"})

    def publish(self, d: StateDB, item, watch) -> dict:
        """Send a finished video's clips out with its watch's settings."""
        # Every clip of the video held from before they are read until the
        # choice is saved and the posts are sent (core/in_use.py): Make clips
        # again keeps them meanwhile, and can't start while it's sending.
        ids = [r[0] for r in d.conn.execute("SELECT id FROM clips WHERE video_id = ?", (item["video_id"],))]
        with in_use.holding(ids), unfinished.during("upload", ids, after="sends_rest"):
            if _of_campaign(item):
                from server import clipto

                return clipto.publish(self, d, item, watch)
            return self._publish(d, item, watch)

    def _publish(self, d: StateDB, item, watch) -> dict:
        settings = publish_settings(watch)
        # clips_for_video is ordered by score, so "the best N" is the first N.
        clips = list(d.clips_for_video(item["video_id"]))
        chosen = _chosen_windows(item)
        if chosen is None:
            # The first publish: the best N now. What it chose is kept below,
            # because a forced re-run can change the scores (a rater's) and
            # a re-send must not post a clip this one never chose.
            picked = clips[: settings.max_posts] if settings.max_posts else clips
        else:
            # A clip trimmed in the editor since keeps its place in the
            # choice (StateDB.follow_chosen_clip, from the re-render).
            picked = [c for c in clips if _window(c) in chosen]
        clip_ids = [int(c["id"]) for c in picked]
        if not clip_ids:
            if clips:
                error = ("The clips chosen when this video was first published aren't there any more, "
                         "so there was nothing to send.")
            else:
                error = _no_clips_error(d.get_outcome(item["video_id"]))
            d.set_watch_item(item["id"], publish_state="done", publish_error=error)
            return {}
        if not settings.platforms:
            d.set_watch_item(item["id"], **{"publish_state": "ask", **self._no_asking(item)},
                             publish_error="Choose where this channel's clips go.")
            return {}
        if self._publisher is None:
            d.set_watch_item(item["id"], **{"publish_state": "ask", **self._no_asking(item)},
                             publish_error="Publishing isn't available.")
            return {}
        keep = {} if chosen is not None else {"chosen_clips": json.dumps([list(_window(c)) for c in picked])}
        d.set_watch_item(item["id"], publish_state="publishing", publish_error="", **keep)
        where = ", ".join(_label(p) for p in settings.platforms)
        try:
            with self._busy(f"Sending clips of {_quoted(item['title'])} to {where}"):
                out = self._publish_now(d, item, watch, settings, clip_ids)
        except Exception as e:
            return self._publish_failed(d, item, settings, e)
        problems = sorted({
            s.get("reason", "") for s in out.get("skipped", [])
            if s.get("reason") and s.get("reason") != "already sent"
        })
        d.set_watch_item(item["id"], publish_state="done", publish_attempts=0,
                         publish_retry_at=0, publish_error="; ".join(problems)[:500])
        started = out.get("started", [])
        if started:
            first = _when(
                next((s.get("scheduled_for") for s in started if s.get("scheduled_for")), "")
            )
            if first:
                self._say(f"Scheduled {len(started)} clip(s) of {_quoted(item['title'])} "
                          f"for {where}, the first at {first}.", "posted")
            else:
                self._say(f"Sent {len(started)} clip(s) of {_quoted(item['title'])} "
                          f"to {where} now.", "posted")
        elif problems:
            self._say(f"Couldn't send the clips of {_quoted(item['title'])}: {problems[0]}",
                      "error")
        return out

    def _pin_old_watches(self, d: StateDB, now: float) -> None:
        """Keep the ids of a watch an older version saved as "every account"
        (or that couldn't be read when saved, with one channel), as soon as
        they can be read, so a channel connected after the update never
        gets its clips. At most every PIN_EVERY_SECONDS."""
        if self._channels is None or now - self._pinned_at < PIN_EVERY_SECONDS:
            return
        self._pinned_at = now
        old = []
        for watch in d.list_watches():
            settings = publish_settings(watch)
            if any(not _ids(settings.accounts.get(p)) for p in settings.platforms):
                old.append((watch, settings))
        if not old:
            return
        try:
            rows = self._channels(d)
        except Exception:
            return
        if rows is None:
            return
        for watch, settings in old:
            try:
                _, save, _ = watch_accounts(settings, rows)
            except WatchChannelError:
                continue   # said when it publishes
            if save is not None:
                d.set_watch(watch["id"], publish=settings.model_copy(update={"accounts": save})
                            .model_dump_json())

    def _accounts_for(self, d: StateDB, watch, settings) -> dict:
        """The exact accounts this publish goes to (watch_accounts), the
        watch's settings updated when they were settled now."""
        if self._channels is None:
            return {k: _one_or_list(_ids(v)) for k, v in settings.accounts.items() if _ids(v)}
        try:
            rows = self._channels(d)
        except Exception:
            if all(_ids(settings.accounts.get(p)) for p in settings.platforms):
                # Every platform has its ids: those are checked when sent.
                return {p: _one_or_list(_ids(settings.accounts[p])) for p in settings.platforms}
            raise
        if rows is None:
            return {k: _one_or_list(_ids(v)) for k, v in settings.accounts.items() if _ids(v)}
        send, save, notes = watch_accounts(settings, rows)
        if save is not None:
            d.set_watch(watch["id"], publish=settings.model_copy(update={"accounts": save})
                        .model_dump_json())
        for note in notes:
            self._say(note, "error")
        return {p: _one_or_list(ids) for p, ids in send.items()}

    def _publish_now(self, d: StateDB, item, watch, settings, clip_ids) -> dict:
        accounts = self._accounts_for(d, watch, settings)
        args = dict(
            clip_ids=clip_ids,  # best first, so the daily budget goes to them
            platforms=list(settings.platforms),
            lead_hashtags=list(settings.hashtags),
            ai_hashtags=settings.ai_hashtags,
            per_day=settings.per_day if settings.spread else 0,
            gap_hours=settings.gap_hours,
            day_start=settings.day_start if settings.spread else "",
            overrides=dict(settings.overrides),
            footer=render_footer(settings.footer, item, watch),
            **({"accounts": accounts} if accounts else {}),
        )
        if _of_campaign(item):
            from server import clipto

            args = clipto.post_args(d, item, args)
        return self._publisher(d, **args)

    def _no_asking(self, item) -> dict:
        """Nobody is asked about a campaign's clips: they are tried again later."""
        if not _of_campaign(item):
            return {}
        from server import clipto

        return clipto.hold(item, self._clock())

    def _publish_failed(self, d: StateDB, item, settings, e: Exception) -> dict:
        """A publish that did not start: try again later, or ask a person."""
        attempts = int(item["publish_attempts"] or 0)
        if (
            (settings.mode == "auto" or _of_campaign(item))
            and getattr(e, "retryable", False)
            and attempts < PUBLISH_START_ATTEMPTS
        ):
            # Unreachable, busy or rate limiting: likely to pass, and a
            # hands-off channel has nobody to press Publish later.
            d.set_watch_item(
                item["id"], publish_state="publishing", publish_attempts=attempts + 1,
                publish_retry_at=self._clock() + PUBLISH_RETRY_SECONDS,
                publish_error=_short(e),
            )
            self._say(f"WoopSocial couldn't take the clips of {_quoted(item['title'])} "
                      "just now. Trying again in 15 minutes.", "retry")
            return {}
        # Not set up, no account, a key refused, or out of tries: only a
        # person can fix these, so it waits in front of one.
        d.set_watch_item(item["id"], publish_error=_short(e),
                         **{"publish_state": "ask", "publish_retry_at": 0, **self._no_asking(item)})
        self._say(f"Couldn't publish the clips of {_quoted(item['title'])}: {_short(e)}", "error")
        return {}

    # -- 5. keep a hands-off channel going -------------------------------------

    def _hands_off(self, d: StateDB, item):
        """The item's watch if it is enabled and publishes automatically, else
        None. Only those retry: anywhere else a person is in the loop."""
        watch = d.get_watch(item["watch_id"])
        if item["clipto_state"] in ("campaign", "ended"):
            from server import clipto

            return watch if watch is not None and watch["enabled"] and clipto.goes_on(d, item, watch) else None
        if watch is None or not watch["enabled"] or publish_settings(watch).mode != "auto":
            return None
        return watch

    def _retry_failed_runs(self, d: StateDB, now: float) -> None:
        """A download or processing run that failed is queued again later."""
        started = False
        for item in _queued(d):
            tries = int(item["retries"] or 0)
            if item["publish_state"] != "" or tries >= len(PROCESS_RETRY_DELAYS):
                continue
            if _job_status(d, item) != "failed" or self._hands_off(d, item) is None:
                continue
            if not item["retry_at"]:
                d.set_watch_item(item["id"], retry_at=now + PROCESS_RETRY_DELAYS[tries])
                continue
            if item["retry_at"] > now or (folders.is_folder(item) and self.folders.hold()):
                continue
            if queue.retry(d, item["job_id"]) is None:
                continue
            if item["requested"] or not queue.stopping(d):
                queue.start_if_alone(d, item["job_id"])
            if item["clipto_state"] == "campaign":
                from server import clipto

                clipto.again(d, item)
            d.set_watch_item(item["id"], retries=tries + 1, retry_at=0)
            self._say(f"Trying {_quoted(item['title'])} again (retry {tries + 1} of "
                      f"{len(PROCESS_RETRY_DELAYS)})", "retry")
            started = True
        if started:
            self._worker.notify()
            self._broadcaster.publish({"type": "queue"})
            self._broadcaster.publish({"type": "automation"})

    def _retry_rejected_posts(self, d: StateDB, now: float) -> None:
        """Posts a platform rejected are sent again later, and only those.

        Rejections arrive after the publish, as the status refresh learns them,
        so this looks at finished items rather than at the publish itself. The
        re-send goes through publish(), where publish_clips(once=True) passes
        over every clip already published or on its way."""
        for item in _queued(d):
            tries = int(item["delivery_retries"] or 0)
            if item["publish_state"] != "done" or tries >= len(DELIVERY_RETRY_DELAYS):
                continue
            if self._hands_off(d, item) is None:
                continue
            rejected = d.conn.execute(
                "SELECT COUNT(*) FROM clip_publishes WHERE video_id = ? AND state = 'failed'",
                (item["video_id"],),
            ).fetchone()[0]
            if not rejected:
                continue
            if not item["publish_retry_at"]:
                d.set_watch_item(item["id"],
                                 publish_retry_at=now + DELIVERY_RETRY_DELAYS[tries])
                continue
            if item["publish_retry_at"] > now:
                continue
            d.set_watch_item(item["id"], publish_state="publishing", publish_retry_at=0,
                             publish_attempts=0, delivery_retries=tries + 1)
            self._say(f"Sending {rejected} rejected post(s) of {_quoted(item['title'])} again",
                      "retry")

    def _notice_posts(self, d: StateDB) -> None:
        """Say so when one of a watched video's posts goes live.

        The publish worker is what learns it, from WoopSocial. This only
        compares what it saw last time, so the panel can show each post
        landing. The first look just remembers what was already there.

        Keyed on the post's identity (video, window, platform), not the clip
        id: a re-render moves the row to the clip's new id, and the post it
        describes is the same one, so it is not announced again."""
        rows = d.conn.execute(
            "SELECT p.video_id, p.start_s, p.end_s, p.platform, p.post_url, c.title, c.hook "
            "FROM clip_publishes p "
            "JOIN watch_items w ON w.video_id = p.video_id "
            "LEFT JOIN clips c ON c.id = p.clip_id WHERE p.state = 'published'"
        ).fetchall()

        def key(r) -> tuple:
            return (r["video_id"], round(float(r["start_s"] or 0), 2),
                    round(float(r["end_s"] or 0), 2), r["platform"])

        seen = {key(r) for r in rows}
        if self._published_seen is not None:
            for r in rows:
                if key(r) not in self._published_seen:
                    self._say(f"Posted {_quoted(r['title'] or r['hook'] or '')} "
                              f"to {_label(r['platform'])}", "posted", r["post_url"] or "")
        self._published_seen = seen

    def _free_disk(self, d: StateDB) -> None:
        """Delete a watched video's download once its clips are published, when
        asked to. Clips, transcripts and the library entry stay; only the
        several-gigabyte source goes, which an always-on PC would otherwise
        pile up until the disk is full."""
        always = d.get_flag(DELETE_SOURCES_KEY, "0") == "1"
        # A campaign's download goes once its posts are out, whatever that says.
        if self._downloads is None or not (always or d.clipto_items("campaign", "ended")):
            return
        from core.paths import cached_source, discard

        projects = None
        for item in _queued(d):
            if item["source_freed"]:
                continue
            if item["publish_state"] not in ("done", "off") and not _nothing_to_ask(d, item):
                continue
            if _job_status(d, item) != "done":
                continue
            if not always:
                if item["clipto_state"] not in ("campaign", "ended"):
                    continue
                from server import clipto

                if not clipto.all_out(d, item):
                    continue
            source = cached_source(self._downloads, item["video_id"])
            if source is None:
                # Nothing on disk to free. Marked so the folder is not scanned
                # for it again, and told apart so nobody is told it was deleted.
                d.set_watch_item(item["id"], source_freed=2)
                continue
            from kitty_editor import registry

            data_dir = self._downloads.parent
            if projects is None:        # this look comes twice a minute, so they are read only now, and once
                projects = registry.list_all(data_dir)
            if registry.uses_file(data_dir, source, projects):
                continue    # an editor project plays it: it goes once none does
            if discard(source):
                d.set_watch_item(item["id"], source_freed=1)
                self._say(f"Deleted the download of {_quoted(item['title'])} to save space",
                          "info")


def woopsocial_channels(data_dir) -> Callable[[StateDB], list[dict] | None]:
    """The accounts connected to WoopSocial, None while it is switched off or
    has no key. Raises PublishError when it can't be read."""

    def read(d: StateDB) -> list[dict] | None:
        from server import woopsocial_service as woop

        if not woop.is_enabled(d) or not woop.has_key(data_dir):
            return None
        client = woop.make_client(data_dir)
        return woop.connected_rows(client, woop.resolve_project(d, client))

    return read


def woopsocial_publisher(data_dir) -> Callable[..., dict]:
    """Publishing for watched channels: WoopSocial, with the duplicate guard on
    and the publish dialog's remembered platforms left alone."""

    def publish(d: StateDB, **kwargs) -> dict:
        from server import woopsocial_service as woop

        if not woop.is_enabled(d) or not woop.has_key(data_dir):
            raise RuntimeError("WoopSocial isn't set up. Add your key in Settings to publish.")
        return woop.publish_clips(d, data_dir, once=True, remember=False, **kwargs)

    return publish


_OPEN, _CLOSE, _MORE = "\u201c", "\u201d", "\u2026"

PLATFORM_LABELS = {"youtube": "YouTube", "tiktok": "TikTok", "linkedin": "LinkedIn"}


def _kick_old_id(video_id: str) -> bool:
    """A Kick id from before Kick changed them: kick_<uuid> with a version 4
    uuid. The new ids are version 7."""
    return (isinstance(video_id, str) and video_id.startswith("kick_")
            and len(video_id) == 41 and video_id[19] == "4")


def _label(platform: str) -> str:
    return PLATFORM_LABELS.get(platform, platform.title())


def _quoted(title: str) -> str:
    """A video or clip title in curly quotes, trimmed for a one-line panel."""
    title = (title or "").strip() or "a new video"
    if len(title) > 70:
        title = title[:70] + _MORE
    return _OPEN + title + _CLOSE


def _when(iso: str) -> str:
    """'Thu 18:00' in this PC's time, for saying when a post goes out."""
    try:
        return datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone().strftime("%a %H:%M")
    except (ValueError, AttributeError):
        return ""


def _short(error) -> str:
    text = str(error).strip()
    return (text.splitlines()[0] if text else type(error).__name__).replace("ERROR: ", "")[:300]


# ---- routes -----------------------------------------------------------------


def install(
    app,
    *,
    db: Callable[[], StateDB],
    worker,
    broadcaster,
    options_from: Callable[[dict], dict],
    data_dir=None,
    interval_minutes: float = DEFAULT_INTERVAL_MINUTES,
    feed=None,
    publisher=None,
    clock=time.time,
    texts=None,
    session_secret: str = "",
) -> ChannelWatcher:
    """Add the automation routes to `app`. Returns the watcher for the caller
    to start and stop with the rest of the server.

    `options_from` turns a watch's processing options into the job payload the
    worker reads, through the same validation a queued job's options go
    through, so there is one set of rules for both."""
    if feed is None:
        from sources import channel_feed as feed

    from pathlib import Path

    from server.integrations import PRESETS

    channels = None
    if publisher is None and data_dir is not None:
        channels = woopsocial_channels(data_dir)
    if publisher is None and data_dir is not None:
        publisher = woopsocial_publisher(data_dir)
    watcher = ChannelWatcher(
        db, feed=feed, worker=worker, broadcaster=broadcaster, publisher=publisher,
        interval_minutes=interval_minutes, clock=clock, texts=texts,
        downloads=Path(data_dir) / "downloads" if data_dir is not None else None,
        channels=channels,
    )
    watcher.folders = folders.FolderWatcher(db, watcher, data_dir=data_dir, broadcaster=broadcaster, clock=clock)

    def pinned(d: StateDB, settings: PublishSettings) -> PublishSettings:
        """The settings as saved: exact ids (pin_watch_accounts)."""
        if not settings.platforms:
            return settings
        rows = None
        if channels is not None:
            try:
                rows = channels(d)
            except Exception:
                rows = None
        return pin_watch_accounts(settings, rows)
    # Freeing space on WoopSocial says so here too: the live event alone is
    # lost when no Activity view is open (a watched channel posting at night).
    from server import woopsocial_space

    woopsocial_space.set_activity_sink(watcher.note)

    def load_watch(d: StateDB, watch_id: int):
        row = d.get_watch(watch_id)
        if row is None:
            raise HTTPException(404, "no such watch")
        return row

    def load_item(d: StateDB, item_id: int):
        row = d.get_watch_item(item_id)
        if row is None:
            raise HTTPException(404, "no such video")
        return row

    def status(d: StateDB) -> dict:
        recording, watches = folders.split(d.list_watches())
        return {
            "enabled": is_enabled(d),
            "delete_sources": d.get_flag(DELETE_SOURCES_KEY, "0") == "1",
            "interval_minutes": watcher.interval_seconds / 60,
            "watches": len(watches),
            "watching": sum(1 for w in watches if w["enabled"]),
            # Watched folders, counted apart: each has its own On/Off.
            "folders": len(recording),
            "folders_watching": sum(1 for w in recording if w["enabled"]),
            "clipto": any(w["clipto_stopping"] or (w["clipto"] == "on" and w["enabled"] and is_enabled(d)) for w in watches)
            or _clipto_links_left(d),
            "presets": [{"id": key, **value} for key, value in PRESETS.items()],
        }

    @app.get("/automation")
    def get_automation():
        d = db()
        try:
            return status(d)
        finally:
            d.close()

    @app.patch("/automation")
    def patch_automation(body: AutomationPatch):
        d = db()
        try:
            if body.enabled is not None:
                d.set_flag(ENABLED_KEY, "1" if body.enabled else "0")
            if body.delete_sources is not None:
                d.set_flag(DELETE_SOURCES_KEY, "1" if body.delete_sources else "0")
            result = status(d)
        finally:
            d.close()
        watcher.wake()
        broadcaster.publish({"type": "automation"})
        return result

    @app.get("/automation/activity")
    def activity():
        """What the watcher is doing right now, and what it did last.

        For a live panel: "now" is one line to show big, "events" the recent
        steps, newest first. Processing is the worker's, so it is read from
        the job the way the history rows read it."""
        d = db()
        try:
            live = watcher.activity()
            on = is_enabled(d)
            recording, watches = (
                [w for w in some if w["enabled"]] for some in folders.split(d.list_watches()))
            now: dict
            if not on and not recording:
                now = {"state": "off", "text": "Not watching. Switch it on to start."}
            elif live["doing"]:
                now = {"state": "busy", "text": live["doing"]}
            else:
                now = {}
                for item in d.watch_items(states=("queued",), limit=50, folders=None if on else True):
                    status = _job_status(d, item)
                    if status == "running":
                        now = {"state": "busy",
                               "text": f"Making clips of {_quoted(item['title'])}",
                               "progress": worker.progress_snapshot(item["job_id"])}
                        break
                    if status == "queued" and not now:
                        now = {"state": "waiting",
                               "text": f"{_quoted(item['title'])} is waiting in the queue"}
                if not now:
                    count = len(watches) if on else 0
                    watched = [f"{n} {what}{'s' if n != 1 else ''}"
                               for n, what in ((count, "channel"), (len(recording), "folder")) if n]
                    now = {"state": "watching",
                           "text": f"Watching {' and '.join(watched)}" if watched else "No channels to watch yet"}
            next_checks = [w["next_poll_at"] for w in watches if w["next_poll_at"]]
            return {
                "now": now,
                "watching": len(watches) if on else 0,
                "folders_watching": len(recording),
                "next_check_at": min(next_checks) if on and next_checks else 0,
                "events": live["events"],
            }
        finally:
            d.close()

    @app.get("/automation/slots")
    def slots(per_day: int = 5, gap_hours: float = 1, day_start: str = "", count: int = 5):
        """When the next posts would go out with these settings, after
        everything already scheduled. For the preview beside the controls;
        it reserves nothing."""
        from publish.errors import PublishError
        from server import woopsocial_service as woop

        try:
            PublishSettings(per_day=per_day, gap_hours=gap_hours, day_start=day_start)
        except Exception as e:
            raise HTTPException(400, "Those schedule settings are not valid.") from e
        d = db()
        try:
            times = woop.schedule_times(
                d, max(1, min(20, count)), per_day=per_day, gap_hours=gap_hours,
                day_start=day_start,
            )
            return {"times": times, "already_scheduled": len(woop.committed_times(d))}
        except PublishError as e:
            raise HTTPException(400, e.message) from e
        finally:
            d.close()

    @app.get("/automation/watches")
    def list_watches():
        d = db()
        try:
            # Watched folders have their own list: GET /automation/folders.
            return [view_watch(d, w) for w in folders.split(d.list_watches())[1]]
        finally:
            d.close()

    @app.post("/automation/watches")
    def add_watch(body: WatchIn):
        try:
            channel = feed.resolve(body.platform, body.channel)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        d = db()
        try:
            existing = d.find_watch(channel.platform, channel.channel_key)
            if existing is not None:
                return {"created": False, **view_watch(d, existing)}
            options = options_from(body.options) if body.options else {}
            preset = body.preset or "standard"
            if preset not in PRESETS:
                raise HTTPException(400, f"unknown preset '{preset}'")
            options["preset"] = preset
            if body.publish is not None:
                _validate_discord_destination(d, body.publish)
            publishing = pinned(d, body.publish or PublishSettings())
            if channel.platform == "twitch_clips" and not publishing.footer:
                publishing = publishing.model_copy(update={"footer": "Clipped by {clipper} on twitch.tv/{source_channel}"})
            watch_id = d.insert_watch(
                channel.platform, channel.channel_key, name=channel.name,
                publish=publishing.model_dump_json(),
                options=json.dumps(options),
                min_views=body.min_views, lookback_days=body.lookback_days, backfill=int(body.backfill),
                max_pending=body.max_pending, enabled=int(body.enabled),
            )
            watch = load_watch(d, watch_id)
            # In Creators straight away, before the first video, so what it
            # learns has somewhere visible to go.
            try:
                watch_creator(d, watch, create=True)
            except Exception as e:
                print(f"Watch: couldn't make a creator profile for {channel.name}: {e}")
            result = {"created": True, **view_watch(d, watch)}
        finally:
            d.close()
        watcher.wake()
        broadcaster.publish({"type": "automation"})
        return result

    @app.patch("/automation/watches/{watch_id}")
    def patch_watch(watch_id: int, body: WatchPatch):
        d = db()
        try:
            watch = load_watch(d, watch_id)
            fields: dict = {}
            if folders.is_folder(watch):
                fields.update(folders.patched(body, watch))
            for key in ("min_views", "lookback_days", "backfill", "max_pending"):
                value = getattr(body, key)
                if value is not None:
                    fields[key] = int(value)
            if body.enabled is not None:
                fields["enabled"] = 1 if body.enabled else 0
            if body.name is not None and body.name.strip():
                fields["name"] = body.name.strip()
            if body.options is not None or body.preset is not None:
                options = watch_options(watch)
                preset = body.preset if body.preset is not None else options.get("preset", "standard")
                if preset not in PRESETS:
                    raise HTTPException(400, f"unknown preset '{preset}'")
                if body.options is not None:
                    options = options_from(body.options)
                options["preset"] = preset
                fields["options"] = json.dumps(options)
            if body.publish is not None:
                _validate_discord_destination(d, body.publish)
                fields["publish"] = pinned(d, body.publish).model_dump_json()
            if body.backlog is not None:
                fields["backlog"] = body.backlog
            if body.min_minutes is not None:
                fields["min_minutes"] = body.min_minutes
            d.set_watch(watch_id, **fields)
            if folders.is_folder(watch):
                watcher.folders.changed(d, watch, load_watch(d, watch_id))
            result = view_watch(d, load_watch(d, watch_id))
        finally:
            d.close()
        watcher.wake()
        broadcaster.publish({"type": "automation"})
        return result

    @app.delete("/automation/watches/{watch_id}")
    def delete_watch(watch_id: int):
        d = db()
        try:
            load_watch(d, watch_id)
            with watcher.folders.lock:  # never in the middle of a look at that folder
                d.delete_watch(watch_id)
        finally:
            d.close()
        broadcaster.publish({"type": "automation"})
        return {"deleted": True}

    @app.post("/automation/watches/{watch_id}/check")
    def check_now(watch_id: int):
        d = db()
        try:
            load_watch(d, watch_id)
            d.set_watch(watch_id, next_poll_at=0)
        finally:
            d.close()
        watcher.wake()
        watcher.folders.wake()
        return {"checking": True}

    @app.get("/automation/items")
    def list_items(watch_id: int | None = None, limit: int = 100):
        d = db()
        try:
            rows = d.watch_items(watch_id=watch_id, limit=max(1, min(500, limit)),
                                 folders=False if watch_id is None else None)
            return [view_item(d, r, worker) for r in rows]
        finally:
            d.close()

    @app.post("/automation/items/{item_id}/queue")
    def clip_this(item_id: int, request: Request):
        """Clip a video the watch set aside: back catalogue, missed while
        closed, too short, or anything else skipped. The person asking is the
        go-ahead, so the minimum length does not apply."""
        d = db()
        try:
            item = load_item(d, item_id)
            folders.refuse_web_page(item, request, session_secret)
            if item["state"] not in ("baseline", "skipped", "error"):
                return view_item(d, item, worker)
            if folders.is_folder(item):
                watcher.folders.clip_this(d, item)
                return view_item(d, load_item(d, item_id), worker)
            found = feed.readiness(item["url"], 0)
            if item["clipto_state"]:
                d.set_watch_item(item_id, clipto_state="normal")   # the channel's own way from here on
            if found.state == "ready":
                d.set_watch_item(item_id, state="waiting", reason="", requested=1)
            elif found.state == "not_yet":
                d.set_watch_item(item_id, state="not_ready", reason=found.reason, requested=1,
                                 detected_at=clock(), next_check_at=clock() + RECHECK_SECONDS)
            else:
                raise HTTPException(409, found.reason or "That video can't be clipped.")
            result = view_item(d, load_item(d, item_id), worker)
        finally:
            d.close()
        watcher.wake()
        return result

    @app.post("/automation/items/{item_id}/publish")
    def publish_item(item_id: int, request: Request):
        """Publish a finished video's clips with its watch's settings: the
        answer to "ask first", and the retry for any that failed. Only what is
        not already sent or on its way goes out. Runs on the watcher's thread,
        so the request returns at once and uploads never hold it open."""
        d = db()
        try:
            item = load_item(d, item_id)
            folders.refuse_web_page(item, request, session_secret)
            try:
                changed = approve_item(d, item)
                if changed and watcher._texts is not None and getattr(watcher._texts, 'enabled', lambda _: False)(d):
                    watcher._say(f"Approved in the app: {_quoted(item['title'])} (#{item_id})", 'info')
            except ValueError as error:
                raise HTTPException(409, str(error)) from None
            result = view_item(d, load_item(d, item_id), worker)
        finally:
            d.close()
        watcher.wake()
        broadcaster.publish({"type": "automation"})
        return result

    @app.post("/automation/items/{item_id}/skip")
    def skip_item(item_id: int):
        d = db()
        try:
            item = load_item(d, item_id)
            changed = decline_item(d, item)
            if changed and watcher._texts is not None and getattr(watcher._texts, 'enabled', lambda _: False)(d):
                watcher._say(f"Denied in the app: {_quoted(item['title'])} (#{item_id})", 'info')
            result = view_item(d, load_item(d, item_id), worker)
        finally:
            d.close()
        broadcaster.publish({"type": "automation"})
        return result

    folders.install(
        app, db=db, watcher=watcher, broadcaster=broadcaster, worker=worker, options_from=options_from,
        pinned=pinned, data_dir=data_dir,
    )
    return watcher
