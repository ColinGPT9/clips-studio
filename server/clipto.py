"""Clipto Mining: from a watched channel's new video to its paid campaign.

One switch on a watched channel. For each new video this finds the creator's
open campaign, joins it, has the video clipped and posted as the channel is
set up, and ends it when the campaign ends or the switch goes off. The links
go in by themselves (server/clipto_links.py).

Two threads share the work. The channel watcher (server/automation.py) queues
and posts, as for every video, and asks here at a few places. The deciding
thread (`Runner`) does what can take minutes: reading pages and joining.

`watch_items.clipto_state`: '' (not ours), looking, campaign, normal (goes
the channel's own way), skipped, ended (its campaign is over for this video).
Every change is one UPDATE that also looks at what the item was, so a person's
Skip or Clip this always wins. What is about to happen is written down first:
an engine that ended in the middle goes on from there, and joins, queues and
posts once.

The site judges, the app does the work. A campaign's rules are the person's:
nothing here checks or enforces them, on the clips, the channel or the pay.
Nothing asks and nothing waits for a person: a campaign that can't be joined
is skipped with a plain reason, or tried again later.
"""

from __future__ import annotations

import contextlib
import copy
import dataclasses
import functools
import hashlib
import json
import shutil
import threading
import time
import traceback
from datetime import datetime, timezone

from campaigns import lookup, rules, sites, vyro
from campaigns import queue as submissions
from campaigns.model import json_field
from core import queue, storage_hold
from core.state import StateDB
from server import automation, clipto_links, clipto_vyro, unfinished
from server.clipto_bridge import BrowserError

EVERY_S = 10.0
VYRO = sites.VYRO

#: A page that can't be told now is looked at again after these, then hourly.
AGAIN_S = (600, 1200, 2400, 3600)
SOON_S = 60                     # what is over in a moment: a browser in use, a sign-in window
#: How long a video waits for an answer, by what the channel does without one.
WAITS_S = {"normal": 2 * 3600, "nothing": 48 * 3600}
JOINS_A_DAY = 3
READ_EVERY_S = 3600             # the page of a campaign that has clips to post
SURE_AFTER_S = 600              # a campaign is over when two looks this far apart say so
FRESH_S = 2 * 3600              # nothing is posted on an older look than this
SIGN_IN_EVERY_S = 3600          # a sign-in that ended is looked at again by itself
REFUSED_S = 86400               # and so is a campaign that couldn't be done
HOLD_S = 3600                   # a post that needs a person's hand is tried again after this
NEW_S = 86400                   # a video this new is decided once more when a list was older than it
ROOM = 20 * 1024 ** 3
A_TURN_S = 60                   # how long reading the lists may take before other work gets a turn

# Each is said of the site it is about (sites.about).
LOOKING = "Looking for a campaign…"
READING = "Reading the list of campaigns. The first time takes about 15 minutes."
UNREACHABLE = "Can't reach Content Rewards."
SIGNED_OUT = "Content Rewards signed you out."
ROBOT = "Content Rewards wants to see that a person is there. You can join the campaign yourself on its page."
ROBOT_PAGE = "Content Rewards wants to see that a person is there."     # before the page is even shown: joining by hand changes nothing
CHANGED = "The campaign's page looks different."
NOT_JOINED = "Joining didn't go through. You can join the campaign yourself on its page."
NO_BROWSER = "The background browser can't start."
WINDOW_OPEN = "Close the sign-in window to go on."
NO_PLACES = "Choose where this channel's clips go first, under Publishing."
NO_ROOM = "Waiting for space on the disk."

ENDED = "The campaign ended."
TURNED_OFF = "Clipto Mining was turned off."
STOPPED = "You stopped these."
STARTED = "You already started this video yourself."
TWIN = "The same video already went to this campaign."
TOO_LONG = "Content Rewards couldn't be asked in time."
NOT_MADE = "The clips couldn't be made."
TAKEN_OUT = "This video was taken out of the queue."
TOO_LATE = "The campaign ends before these clips could go out."

_BROWSER_SAYS = {"signed_out": SIGNED_OUT, "robot_check": ROBOT, "resting": ROBOT, "changed": CHANGED,
                 "signin_open": WINDOW_OPEN, "no_browser": NO_BROWSER, "blocked": NO_BROWSER, "no_app": NO_BROWSER,
                 "not_allowed": NO_BROWSER, "refused": ROBOT_PAGE}       # the last one is a page the lists couldn't read
#: What the browser says about itself: no other campaign fares better now.
_EVERY_CAMPAIGN = frozenset({"signin_open", "no_browser", "blocked", "no_app", "not_allowed", "busy"})
#: And about a whole site: no other campaign of that site does.
_EVERY_OF_SITE = frozenset({"signed_out", "offline"})
_SOON = frozenset({WINDOW_OPEN, NO_BROWSER, SIGNED_OUT, sites.about(VYRO, SIGNED_OUT), LOOKING})

_CHECKED = frozenset(sites.about(site, text) for site in sites.NAMES for text in (ROBOT, ROBOT_PAGE))
_NOT_JOINED = frozenset(sites.about(site, NOT_JOINED) for site in sites.NAMES)

#: Said of one campaign's page, which the fold then names and opens.
_ITS_PAGE = frozenset(sites.about(site, text) for site in sites.NAMES for text in (ROBOT, ROBOT_PAGE, CHANGED, NOT_JOINED))

_IN_TIME = ("queued", "processing", "sending", "waiting_space")
_POSTED = ("queued", "processing", "published", "sending", "removed", "waiting_space")
#: `publish_state` of a video whose clips are still to be posted.
_TO_POST = ("", "publishing")

# The items whose posts are being sent at this moment. An end waits for them.
_lock = threading.Lock()
_sending: set[int] = set()


def _facts(campaign) -> dict:
    return json_field(campaign["facts"], {}) if campaign is not None else {}


def _over(campaign) -> bool:
    return campaign is None or bool(campaign["ended_at"]) or bool(campaign["archived"]) or not campaign["enabled"]


def goes_on(d: StateDB, item, watch) -> bool:
    """Whether a campaign's video still goes to it: the switch on, the campaign open."""
    return (watch is not None and watch["clipto"] == "on" and item["clipto_state"] == "campaign"
            and not _over(d.get_campaign(item["clipto_campaign_id"])))


def _not_yet(at: float, now: float, longest: float) -> bool:
    """Whether a planned time is still to come. One further off than it was
    ever planned doesn't count: the PC's clock was ahead then."""
    return now < at <= now + longest


def _came_out(item) -> float:
    """When a video came out, or was found where its site doesn't say."""
    return item["published_at"] or item["detected_at"]


def _posts(d: StateDB, item, *states: str) -> list:
    return submissions.campaign_posts(d, item, states)


def _unsent(d: StateDB, item) -> bool:
    return any(p["state"] != "failed" or p["retry_at"] for p in _posts(d, item, *_IN_TIME, "failed"))


# ---- the job and the post (called by server/jobs.py and server/automation.py) ---------------


def tick(watcher, d: StateDB) -> None:
    """The watcher's round, while a switch is on or something is left."""
    _keep_running(watcher)
    if not automation.is_enabled(d):
        return
    for item in reversed(d.watch_items(states=("waiting",))):
        if item["clipto_state"] == "campaign":
            _queue(watcher, d, item)


def _keep_running(watcher) -> None:
    home = watcher.clipto
    if home is None:
        return
    with _lock:
        if home.runner is None or not home.runner.alive():
            home.runner = Runner(watcher)
            home.runner.start()


def _queue(watcher, d: StateDB, item) -> None:
    """A campaign's video into the queue, once, marked as the campaign's."""
    watch = d.get_watch(item["watch_id"])
    if watch is None or not watch["enabled"] or not goes_on(d, item, watch):
        return
    if watcher._downloads is not None and _free(watcher._downloads) < ROOM:
        if item["reason"] != NO_ROOM:
            d.move_clipto(item["id"], "campaign", "campaign", "waiting", reason=NO_ROOM)
        return
    title = item["title"] or f"{watch['name'] or watch['channel_key']} video"
    ours = _mark(item)
    job_id = d.clipto_job(item["video_id"])
    if not job_id:
        payload = {**automation.job_payload(watch, item["url"]), "clipto": ours}
        outcome, job_id = queue.enqueue_once(d, item["video_id"], payload, title=title, extra=1)
        if outcome == "done":
            why = "Already clipped in Clips Kitty."
            d.move_clipto(item["id"], "campaign", "skipped", "waiting", state="skipped", reason=why, clipto_note=why)
            return
        if outcome == "full":
            d.move_clipto(item["id"], "campaign", "campaign", "waiting",
                          reason=f"Waiting for room in the queue ({queue.MAX_ACTIVE} videos at most).")
            return
        if outcome == "existing":
            job = d.get_job(job_id)
            if job is not None and job["status"] == "running":
                without(d, item, STARTED)
                return
            if job is None or not d.change_waiting_job(job_id, job["payload"], {**json.loads(job["payload"]), "clipto": ours}):
                return          # it started or went away just now: the next round sees which
    watcher._tag_creator(d, watch, item["video_id"], title)
    _go(d, job_id)
    if d.move_clipto(item["id"], "campaign", "campaign", "waiting", state="queued", job_id=job_id, reason=""):
        watcher._say(f"Queued {automation._quoted(title)} for clipping", "queued", item["url"])
        watcher._worker.notify()
        watcher._broadcaster.publish({"type": "queue"})
        watcher._broadcaster.publish({"type": "automation"})


def _mark(item) -> dict:
    """`clipto` in the options of a job whose clips go to this video's campaign."""
    return {"campaign_id": int(item["clipto_campaign_id"])}


def made_again(d: StateDB, video_id: str) -> dict:
    """What a second job for a video carries: the campaign's mark while the
    clips it makes would still be posted for the campaign, else nothing."""
    for item in d.clipto_items("campaign"):
        if (item["video_id"] == video_id and item["state"] == "queued" and item["publish_state"] in _TO_POST
                and goes_on(d, item, d.get_watch(item["watch_id"])) and _picks(d, item)):
            return {"clipto": _mark(item)}
    return {}


def _go(d: StateDB, job_id: int) -> None:
    """Run this job, also when other videos wait in a stopped queue, which
    stays stopped then."""
    if queue.stopping(d) or not queue.start_if_alone(d, job_id):
        queue.allow_solo(d, job_id)


def again(d: StateDB, item) -> None:
    """A failed job of a campaign's video was put back into the queue."""
    if item["clipto_state"] == "campaign":
        _go(d, item["job_id"])


def _free(folder) -> int:
    folder = next((p for p in (folder, *folder.parents) if p.exists()), folder)
    try:
        return shutil.disk_usage(folder).free
    except OSError:
        return ROOM


def without(d: StateDB, item, why: str, again: float = 0) -> bool:
    """No campaign for this video: what the channel does then. The item is
    still `waiting`, so nothing of it was downloaded for this. `again`: when a
    skipped one is decided once more (Runner._once_more)."""
    watch = d.get_watch(item["watch_id"])
    if watch is not None and watch["clipto_without"] == "normal":
        return d.move_clipto(item["id"], item["clipto_state"], "normal", "waiting", clipto_note=why, clipto_next_at=0, reason="")
    return d.move_clipto(item["id"], item["clipto_state"], "skipped", "waiting", state="skipped", reason=why,
                         clipto_note=why, clipto_next_at=again)


def hold(item, now: float) -> dict:
    """Where another channel would ask the person: a campaign's video waits an
    hour and is tried again, with the reason beside it."""
    return {"publish_state": "publishing", "publish_retry_at": now + HOLD_S} if item["clipto_state"] == "campaign" else {}


def _picks(d: StateDB, item) -> bool:
    """Whether the next send picks from the clips there are then. Once
    something is out, only what was picked with it still goes."""
    return not item["chosen_clips"] or not _posts(d, item, *_POSTED)


def publish(watcher, d: StateDB, item, watch) -> dict:
    """Post a campaign's clips, by themselves, whatever the channel does with others."""
    campaign, now = d.get_campaign(item["clipto_campaign_id"]), watcher._clock()
    facts = _facts(campaign)
    if not goes_on(d, item, watch) or facts.get("over") or not 0 <= now - campaign["checked_at"] < FRESH_S:
        return {}               # the deciding thread ends it, or reads the campaign's page first
    with _lock:
        if item["id"] in _sending or not d.move_clipto(
                item["id"], "campaign", "campaign", "queued", match={"publish_state": _TO_POST},
                publish_state="publishing", publish_retry_at=0):
            return {}
        _sending.add(item["id"])
    try:
        if _picks(d, item):
            settings, most = automation.publish_settings(watch), None
            if campaign["site"] == VYRO:        # its place was kept for it: one at least
                most = max(1, clipto_vyro.clips(d, campaign, now, settings.platforms, item["id"])[0])
            picked, why = pick(d, item, settings, facts, now, most)
            if not picked and why == TOO_LATE and normally(d, item, watch, why):
                watcher._say(f"{automation._quoted(item['title'])}: {why} Its clips go out as normal clips.", "info")
                watcher.wake()
                return {}
            if not picked:
                d.move_clipto(item["id"], "campaign", "ended", "queued", publish_state="off", publish_error=why, clipto_note=why)
                watcher._say(f"Nothing to post from {automation._quoted(item['title'])}: {why}", "info")
                return {}
            d.set_watch_item(item["id"], chosen_clips=json.dumps([list(automation._window(c)) for c in picked]))
        return watcher._publish(d, d.get_watch_item(item["id"]), watch)
    finally:
        with _lock:
            _sending.discard(item["id"])


def normally(d: StateDB, item, watch, why: str) -> bool:
    """With "Post normally", clips that are ready too late for the campaign are
    like those of any other video of the channel: posted, asked about or left
    alone, as it is set up. Nothing of the campaign is in those posts, and no
    link goes in. Only while the switch is on: off, nothing new goes out."""
    return watch is not None and watch["clipto"] == "on" and watch["clipto_without"] == "normal" and d.move_clipto(
        item["id"], "campaign", "normal", "queued", match={"publish_state": ("", "publishing")}, publish_state="",
        publish_retry_at=0, publish_attempts=0, publish_error="", chosen_clips="", clipto_note=why)


def pick(d: StateDB, item, settings, facts: dict, now: float, most: int | None = None) -> tuple[list, str]:
    """The clips that go to the campaign, the best first, or why none does: as
    many as the channel posts and its site takes (`most`), and only what goes
    out before it ends. The others stay in the Library."""
    clips = d.clips_for_video(item["video_id"])
    if not clips:
        return [], automation._no_clips_error(d.get_outcome(item["video_id"]))
    fits = (clips[:settings.max_posts] if settings.max_posts else clips)[:most]
    if end := facts.get("ends_at"):
        from server import woopsocial_service as woop

        times = woop.schedule_times(d, len(fits), per_day=settings.per_day, gap_hours=settings.gap_hours,
                                    day_start=settings.day_start) if settings.spread else [None] * len(fits)
        fits = [c for c, at in zip(fits, times) if (now if at is None else datetime.fromisoformat(at.replace("Z", "+00:00")).timestamp()) < end]
        if not fits:
            return [], TOO_LATE
    return fits, ""


def post_args(d: StateDB, item, args: dict) -> dict:
    """What a campaign's posts have over the channel's others. Nothing of it
    is saved to the channel."""
    facts = _facts(d.get_campaign(item["clipto_campaign_id"]))
    footer, mention = args.get("footer") or "", facts.get("mention") or ""
    if mention and mention.casefold() not in footer.casefold():
        footer = f"{footer}\n{mention}".strip()
    overrides = copy.deepcopy(args.get("overrides") or {})
    overrides["youtube"] = {**(overrides.get("youtube") or {}), "privacy": "public"}
    overrides["tiktok"] = {**(overrides.get("tiktok") or {}), "privacyLevel": "PUBLIC_TO_EVERYONE", "isBrandedContent": True}
    return {**args, "campaign_id": int(item["clipto_campaign_id"]), "caption_lead": "#ad",
            "lead_hashtags": [*(facts.get("hashtags") or []), *args["lead_hashtags"]],
            "footer": footer, "overrides": overrides}


def all_out(d: StateDB, item) -> bool:
    """Whether a campaign's video has a post out and none left to send: its
    download isn't needed any more."""
    return bool(_posts(d, item, "published")) and not _unsent(d, item)


# ---- the page (called by server/clipto_page.py) ---------------------------------------------------


def switch_off(d: StateDB, watch) -> None:
    """Nothing is looked up, joined or made any more. The deciding thread
    settles what there is, and takes the 1 back when nothing is left."""
    d.set_watch(watch["id"], clipto="", clipto_stopping=1)
    # Nor decided once more, also when it is turned on again soon.
    d._write("UPDATE watch_items SET clipto_next_at = 0 WHERE watch_id = ? AND clipto_state = 'skipped'", (int(watch["id"]),))


def look_again(d: StateDB, campaign) -> None:
    """One that couldn't be done is taken up as if it were being joined: its
    page is read, and Join is pressed only if it still shows not joined."""
    d.set_campaign(campaign["id"], join_state="joining")


def stop_these(d: StateDB, watch) -> None:
    """After it was turned off: what still waits doesn't go out either."""
    d.set_watch(watch["id"], clipto_stopping=2)


def _rest(d: StateDB, item, watch, why: str, now: float, bridge) -> float:
    """For how many seconds the campaign a video waits for isn't tried,
    whatever is looked at before: after a robot check, after three joins, and
    while Vyro's day is full. 0 when the next look tries it."""
    row = d.get_campaign(item["clipto_campaign_id"]) if item["clipto_campaign_id"] else None
    if row is None:
        return 0.0
    if why in _CHECKED and bridge is not None:
        return bridge.rest_left(row["site"], row["site_id"])
    if why in _NOT_JOINED:
        tries = [t for t in _facts(row).get("tries") or [] if 0 <= now - t < 86400]
        return min(tries[-JOINS_A_DAY:]) + 86400 - now if len(tries) >= JOINS_A_DAY else 0.0
    if why == clipto_vyro.FULL_TODAY:
        return clipto_vyro.room_in(d, row, now, automation.publish_settings(watch).platforms, item["id"])
    return 0.0


def doing(d: StateDB, watch, now: float, bridge=None) -> dict:
    """The fold's one line: {"text", "at"}: `at` is when it tries again, 0 for
    no time. {"campaign", "address"} too when it is about one campaign's page."""
    # One that waits comes first: a newer video may be done already.
    for item in sorted(d.watch_items(watch_id=watch["id"], limit=50),
                       key=lambda i: i["state"] != "waiting" or i["clipto_state"] not in ("looking", "campaign")):
        if item["state"] == "waiting" and item["clipto_state"] == "looking":
            at = item["clipto_next_at"] if _not_yet(item["clipto_next_at"], now, AGAIN_S[-1]) else 0
            if (left := _rest(d, item, watch, item["clipto_note"], now, bridge)) > max(0.0, at - now):
                # A look before then doesn't try it. With "Post normally" the video may not wait that long.
                at = 0 if watch["clipto_without"] == "normal" and left > WAITS_S["normal"] else now + left
            row = d.get_campaign(item["clipto_campaign_id"]) if item["clipto_note"] in _ITS_PAGE else None
            page = {"campaign": row["name"], "address": sites.campaign_address(row["site_id"])} if row is not None else {}
            return {"text": item["clipto_note"] or LOOKING, "at": at, **page}
        if item["state"] == "waiting" and item["clipto_state"] == "campaign":
            return {"text": item["reason"], "at": 0}
        if item["clipto_state"]:
            none = item["clipto_state"] in ("skipped", "normal") and item["clipto_note"] == rules.REASONS["none"]
            return {"text": item["clipto_note"] if none else "", "at": 0}
    return {"text": "", "at": 0}


def links_left(d: StateDB) -> bool:
    """Whether any link still has to go in, also of a channel that is paused
    or gone."""
    for row in d.site_submissions(*clipto_links.WAITING, "ready", "sending"):
        post = clipto_links.urls.provider_row(d, dict(row))
        if row["status"] not in clipto_links.WAITING or (post is not None and (
                post["state"] in (*_IN_TIME, "published") or (post["state"] == "failed" and post["retry_at"]))):
            return True
    return False


# ---- the deciding thread -----------------------------------------------------------------------------


class _Later(Exception):
    """It can't be told or done now. `site`: whose page it is about. `every`:
    no other campaign fares better; `all_there`: no other of that site."""

    def __init__(self, why: str, site: str = sites.CONTENT_REWARDS, *, every: bool = False, all_there: bool = False, pressed: bool = False):
        super().__init__(why)
        self.pressed = pressed      # Join may have been, and nobody saw what came of it
        self.why, self.site, self.every, self.all_there = sites.about(site, why), site, every, all_there


class _Shut(Exception):
    """A campaign that can't be joined. `why`: a key of rules.REASONS."""

    def __init__(self, why: str):
        super().__init__(why)
        self.why = why


@dataclasses.dataclass
class _Waiting:
    """How often and how long a video was tried since the app started."""

    tries: int = 0
    seconds: float = 0.0
    last: float = 0.0


class Runner:
    """One at a time, for the whole app (`_keep_running`). It ends by itself
    when every switch is off and nothing is left."""

    def __init__(self, watcher):
        self.watcher, self.home, self.clock = watcher, watcher.clipto, watcher._clock
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._waiting: dict[int, _Waiting] = {}
        self._read_again: dict[int, float] = {}      # a campaign's page that couldn't be read
        self._list_again = 0.0
        self._lists_again = 0.0
        self._sign_in_again: dict[str, float] = {}

    # ---- the thread -------------------------------------------------------------------------

    def alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, daemon=True, name="clipto")
        self._thread.start()

    def stop(self, wait: float = 5.0) -> None:
        self._stop.set()
        clipto_links.stop(wait)
        if self._thread is not None:
            self._thread.join(wait)

    def _run(self) -> None:
        d = self.watcher._db()
        try:
            clipto_links.start(d.file(), d.file().parent, bridge=lambda: self.home.bridge,
                               emit=self.watcher._broadcaster.publish)
            while not self._stop.is_set():
                if not storage_hold.held():
                    try:
                        self.look(d)
                    except Exception:
                        traceback.print_exc()   # it must outlive any one failure
                    if not automation.clipto_active(d):
                        break
                self._stop.wait(EVERY_S)
        finally:
            clipto_links.stop()
            d.close()

    def _tell(self) -> None:
        self.watcher._broadcaster.publish({"type": "clipto"})
        self.watcher._broadcaster.publish({"type": "automation"})

    # ---- one look ------------------------------------------------------------------------------

    def look(self, d: StateDB) -> None:
        self._sign_in_back(d)
        self._read_campaigns(d)
        for item in d.clipto_items_to_settle():
            self._settle(d, item)
        self._once_more(d)
        for item in d.clipto_items("looking"):
            if self._stop.is_set():
                return
            self._decide(d, item)
        self._stopping(d)

    def _sign_in_back(self, d: StateDB) -> None:
        """While a sign-in in the browser is gone, that site's page is looked at
        now and then: nobody may be there, and it may have been read wrong."""
        now, signin = self.clock(), d.clipto_signin()
        used = sites.used(signin)
        for site, half in ((sites.CONTENT_REWARDS, "site"), (VYRO, "vyro")):
            if site not in used or signin[half] == "ok" or _not_yet(self._sign_in_again.get(site, 0), now, SIGN_IN_EVERY_S):
                continue
            self._sign_in_again[site], browser = now + SIGN_IN_EVERY_S, d.clipto_browser()
            try:
                here = self.home.bridge.call("check_sign_in", browser or "chrome", wait=120, **_of(site))["signed_in"]
            except BrowserError:
                self._sign_in_again[site] = now + SURE_AFTER_S
                continue
            if here and d.clipto_browser() == browser and d.set_clipto_signin(half, "ok"):
                self._tell()

    # ---- is there a campaign -----------------------------------------------------------------------

    def _decide(self, d: StateDB, item) -> None:
        if item["state"] != "waiting":
            return              # the person skipped it
        watch, now = d.get_watch(item["watch_id"]), self.clock()
        if watch is None:
            return
        if watch["clipto"] != "on":
            self._no_campaign(d, item, TURNED_OFF)
            return
        if not watch["enabled"] or not automation.is_enabled(d) or _not_yet(item["clipto_next_at"], now, AGAIN_S[-1]):
            return
        try:
            self._find_and_join(d, item, watch)
        except _Later as e:
            self._later(d, item, watch, e)

    def _find_and_join(self, d: StateDB, item, watch) -> None:
        job = queue.duplicate_of(d, item["video_id"])
        if d.video_status(item["video_id"]) == "done":
            d.move_clipto(item["id"], "looking", "normal", "waiting")       # the watcher says it is clipped already
            return
        if job and d.get_job(job)["status"] == "running" and not d.clipto_job(item["video_id"]):
            self._no_campaign(d, item, STARTED)
            return
        if self._twin(d, item, watch):
            self._no_campaign(d, item, TWIN)
            return
        places = automation.publish_settings(watch).platforms
        if not places:
            raise _Later(NO_PLACES)
        found = self._find(d, item, watch, places)
        if found is None:
            return
        if found.state == "later":
            if (one := found.late) is not None and found.reason in ("robot_check", "resting", "changed", "refused"):
                # The one it waits for is the one it names, with a link to its page.
                if (row := d.site_campaign(found.site, one.uuid)) is None:
                    self._keep(d, item, one)
                else:
                    d.move_clipto(item["id"], "looking", "looking", "waiting", clipto_campaign_id=row["id"])
            raise _Later(LOOKING if found.reason == "busy" else _BROWSER_SAYS.get(found.reason, UNREACHABLE), found.site)
        # One that was being joined, or was chosen for this video, is taken up again.
        fits = sorted(found.fits, key=lambda one: not self._begun(d, item, one))
        reason, wait, stuck, shut = "", None, 0, set()
        for one in fits:
            if sites.site_of(one.uuid) in shut:
                continue
            try:
                reason = self._join(d, item, watch, one, places)
            except _Later as e:
                if e.every:
                    raise
                if e.all_there:
                    shut.add(e.site)
                if wait is None or e.all_there:
                    wait, stuck = e, d.get_watch_item(item["id"])["clipto_campaign_id"]
                continue
            if not reason:
                return
        if wait is not None:        # the one it waits for is the one it names
            d.move_clipto(item["id"], "looking", "looking", "waiting", clipto_campaign_id=stuck)
            raise wait
        if found.skipped:       # named in the list, with a link to its page
            self._keep(d, item, found.skipped[0])
        why = rules.REASONS[found.reason or reason or "none"]
        old = self._older_lists(d, item) if why == rules.REASONS["none"] and self.clock() - _came_out(item) < NEW_S else []
        asked = d.clipto_lists()
        self._no_campaign(d, item, why, max(asked.get(which, 0) for which in old) + lookup.LIST_EVERY if old else 0)

    @staticmethod
    def _older_lists(d: StateDB, item) -> list[str]:
        """The lists last read before this video came out: a campaign that
        opened for it isn't on them."""
        asked, used = d.clipto_lists(), sites.used(d.clipto_signin())
        return [which for which, site in lookup.LISTS if site in used
                and max(asked.get(f"{which}_read", 0), asked.get(f"{which}_odd", 0)) < _came_out(item)]

    def _once_more(self, d: StateDB) -> None:
        """A new video that was skipped on lists older than itself is decided
        once more when those were read again: then none of them is older."""
        now = self.clock()
        if _not_yet(self._lists_again, now, SURE_AFTER_S):
            return
        self._lists_again, tried = 0.0, set()
        for item in d.conn.execute(
                "SELECT i.* FROM watch_items i JOIN watches w ON w.id = i.watch_id WHERE i.clipto_state = 'skipped' AND i.state = 'skipped' "
                "AND i.clipto_next_at > 0 AND w.clipto = 'on' AND w.clipto_without != 'normal' AND w.enabled "
                "AND COALESCE(NULLIF(i.published_at, 0), i.detected_at) > ? "       # _came_out
                "AND NOT EXISTS (SELECT 1 FROM jobs j WHERE j.video_id = i.video_id) ORDER BY i.id", (now - NEW_S,)).fetchall():
            if (_not_yet(item["clipto_next_at"], now, lookup.LIST_EVERY)
                    or not automation.is_enabled(d) or d.video_status(item["video_id"]) == "done"):
                continue
            if old := self._older_lists(d, item):
                if new := [which for which in old if which not in tried]:   # one out of reach is asked for once
                    tried.update(new)
                    self.home.look.refresh(d, only=new)
                if self._older_lists(d, item):
                    self._lists_again = now + SURE_AFTER_S
                    continue
            d.move_clipto(item["id"], "skipped", "looking", "skipped", state="waiting", reason="", clipto_note="", clipto_next_at=0)

    def _find(self, d: StateDB, item, watch, places) -> lookup.Answer | None:
        """The answer of the lists, or None while they are still being read."""
        look, end = self.home.look, time.monotonic() + A_TURN_S

        def off() -> bool:
            row = d.get_watch(watch["id"])
            return self._stop.is_set() or row is None or row["clipto"] != "on"

        who, llm, inside = look.who(d, watch, item["url"]), self._llm(d), self._inside(d)
        # A hit ends the reading at once. Is it over or somebody else's, the
        # rest is read after all.
        said = look.refresh(d, stop=lambda: off() or time.monotonic() > end or bool(look.hits(d, who)))
        found = look.find(d, who, places, llm, inside)
        if found.state != "campaign" and said == "stopped":
            said = look.refresh(d, stop=lambda: off() or time.monotonic() > end)
            found = look.find(d, who, places, llm, inside)
            if found.state != "campaign" and said == "stopped":
                self._note(d, item, READING)
                return None
        return found

    def _inside(self, d: StateDB):
        """How a Vyro brief is read: signed in, in the background browser.
        What is wrong with the browser or the whole site is found out once."""
        shut: list[str] = []

        def read(uuid: str, name: str) -> dict:
            if not shut and d.clipto_signin().get("vyro") != "ok":
                shut.append("signed_out")
            if not shut:
                try:
                    return self._call(d, "read", uuid, name)
                except BrowserError as e:
                    if e.reason not in _EVERY_CAMPAIGN | _EVERY_OF_SITE:
                        raise lookup.Unreachable("gone" if e.reason == "ended" else e.reason) from None
                    shut.append(e.reason)
            raise lookup.Unreachable(shut[0])

        return read

    def _twin(self, d: StateDB, item, watch) -> bool:
        """The same stream from another site, already in a campaign."""
        if not item["published_at"] or not item["source_duration"]:
            return False
        creator, name = automation.watch_creator(d, watch), automation.creator_name(watch).casefold()
        for other in d.clipto_items("campaign"):
            if (other["id"] != item["id"] and other["platform"] != item["platform"] and other["published_at"]
                    and abs(other["published_at"] - item["published_at"]) <= 2 * 86400
                    and other["source_duration"] and abs(other["source_duration"] - item["source_duration"]) <= 60
                    and (theirs := d.get_watch(other["watch_id"])) is not None
                    and ((creator is not None and automation.watch_creator(d, theirs) == creator)
                         or (name and automation.creator_name(theirs).casefold() == name))):
                return True
        return False

    def _llm(self, d: StateDB):
        """The app's chosen AI for work nobody watches, or None."""
        config = getattr(self.watcher._worker, "config", None)
        if not config or not (config.get("llm") or {}).get("backend"):
            return None
        try:
            from core.pipeline import _with_usable_model
            from llm.registry import create_backend
            from llm.signin import catalog as signin

            cfg = {**config["llm"], "unattended": True}
            if (plan := signin.for_backend(cfg)) is not None:
                cfg["plan_automation"] = d.get_flag(signin.AUTOMATION_FLAG + plan.id) == "1"
                plan.check_job(cfg)
            return create_backend(_with_usable_model(cfg))
        except Exception as e:
            print(f"  Clipto Mining: reading campaigns without the AI ({type(e).__name__}).")
            return None

    # ---- joining -----------------------------------------------------------------------------------

    @staticmethod
    def _begun(d: StateDB, item, one) -> bool:
        row = d.site_campaign(sites.site_of(one.uuid), one.uuid)
        return row is not None and (row["join_state"] == "joining" or row["id"] == item["clipto_campaign_id"])

    @staticmethod
    def _wanted(d: StateDB, item) -> bool:
        """Whether the video is still to be given a campaign, as it is now."""
        watch, item = d.get_watch(item["watch_id"]), d.get_watch_item(item["id"])
        return (watch is not None and watch["clipto"] == "on" and bool(watch["enabled"]) and automation.is_enabled(d)
                and item is not None and item["state"] == "waiting" and item["clipto_state"] == "looking"
                and not storage_hold.held())        # the library is about to move: nothing new begins

    def _keep(self, d: StateDB, item, one, **fields):
        """The campaign's row, and the video beside it."""
        if not one.uuid:
            return None
        site = sites.site_of(one.uuid)
        facts = _facts(d.site_campaign(site, one.uuid))
        _add(one.rules, rules.Rules(**facts.get("added") or {}))
        facts.update(one.facts() if one.campaign else {})
        facts.pop("over", None)
        cid = d.keep_site_campaign(site, one.uuid, one.name, method="browser" if site == VYRO else site)
        # Without the places its site refused there (server/clipto_vyro.py).
        places = [p for p in facts.get("platforms") or [] if p not in facts.get("not_on", ())]
        fields = {"name": one.name, "facts": facts, "platforms": places, "ended_at": "",
                  "checked_at": self.clock(), **fields}
        d.set_campaign(cid, **fields)
        d.move_clipto(item["id"], "looking", "looking", "waiting", clipto_campaign_id=cid)
        return d.get_campaign(cid)

    def _join(self, d: StateDB, item, watch, one, places) -> str:
        """Join a campaign and give it the video: '' when that is done, else
        why it can't be, a key of rules.REASONS. Also '' when the video isn't
        for a campaign any more: the next look settles it. Raises _Later."""
        if not self._wanted(d, item):
            return ""
        site = sites.site_of(one.uuid)
        row = d.site_campaign(site, one.uuid)
        if row is not None and row["join_state"] == "refused":
            if 0 <= self.clock() - row["checked_at"] < REFUSED_S:
                return _facts(row).get("reason") or "none"
            look_again(d, row)
        if site not in sites.signed_in(d.clipto_signin()):
            raise _Later(SIGNED_OUT, site, all_there=True)
        row = self._keep(d, item, one)
        cid, facts = int(row["id"]), _facts(row)
        if site == VYRO:
            if facts.get("not_on") and not set(json_field(row["platforms"], [])) & set(places):
                return "places"
            if full := clipto_vyro.clips(d, row, self.clock(), places, item["id"])[1]:
                raise _Later(full, site)
        joining = functools.partial(unfinished.during, "campaign_join", title=one.name, after="joins_next")
        try:
            # After a join that was cut off, this look says whether it went through.
            with joining() if row["join_state"] == "joining" else contextlib.nullcontext():
                page = self._browser(d, "read", one)
        except _Shut as e:
            return self._refuse(d, cid, e.why, join_state=row["join_state"])
        if page["joined"] is None:
            raise _Later(CHANGED, site)
        before = None
        if page["joined"]:
            if row["join_state"] == "joining":      # ended after the press: what showed before it was kept
                before = facts.get("before")
        else:
            if facts.pop("pressed", None):      # it didn't take
                d.set_campaign(cid, facts=facts)
            now = self.clock()
            tries = [t for t in facts.get("tries") or [] if 0 <= now - t < 86400]
            if len(tries) >= JOINS_A_DAY:
                raise _Later(NOT_JOINED, site)
            with joining():
                # Reading took a while, and joining can't be taken back.
                if not self._wanted(d, item):
                    return ""
                before = [_print(line) for line in page.get("lines") or []]
                facts.update(tries=[*tries, now], before=before, pressed=now)
                facts.pop("added", None)
                d.set_campaign(cid, join_state="joining", facts=facts)
                try:
                    self._browser(d, "join", one)
                except _Later as e:
                    if not e.pressed:
                        facts.pop("pressed")
                        d.set_campaign(cid, facts=facts)
                    raise
                except _Shut as e:
                    return self._refuse(d, cid, e.why, join_state="" if e.why == "none" else "refused")
                try:
                    page = self._browser(d, "read", one)
                except _Shut as e:      # it closed in between
                    return self._refuse(d, cid, e.why, join_state="")
            if not page["joined"]:
                facts.pop("pressed")
                d.set_campaign(cid, facts=facts)
                raise _Later(NOT_JOINED, site)
            self.watcher._say(f"Joined the campaign {automation._quoted(one.name)}", "info")
        # Some of its words show only to those who joined.
        try:
            seen = vyro.campaign(one.uuid, one.name, {}, page) if site == VYRO else sites.campaign_from(page.get("campaign") or {}, one.uuid)
        except ValueError:
            raise _Later(CHANGED, site) from None
        if seen.status not in (None, "active"):
            return self._refuse(d, cid, "none", join_state="joined")
        one.campaign = dataclasses.replace(one.campaign, rules=list(dict.fromkeys([*one.campaign.rules, *seen.rules])),
                                           settings={**one.campaign.settings, **{k: v for k, v in seen.settings.items() if v}})
        one.rules = rules.read(one.campaign, one.reach, name=watch["name"])
        if before is not None:
            new = [line for line in page.get("lines") or [] if _print(line) not in before]
            facts["added"] = dataclasses.asdict(rules.read(sites.Campaign(one.uuid), name=watch["name"], more=new))
        _add(one.rules, rules.Rules(**facts.get("added") or {}))
        facts.update(one.facts())
        facts.pop("before", None)
        # The row is older than that: it was made at the first try. A join
        # nobody saw go through counts from the press, one by hand from now.
        if (pressed := facts.pop("pressed", 0)) or row["join_state"] != "joined":
            facts["joined_at"] = pressed or facts.get("joined_at") or self.clock()
        d.set_campaign(cid, join_state="joined", facts=facts, checked_at=self.clock())
        if d.move_clipto(item["id"], "looking", "campaign", "waiting", clipto_campaign_id=cid, clipto_note="",
                         clipto_next_at=0, reason=""):
            self._waiting.pop(item["id"], None)
            self.watcher._say(f"{automation._quoted(item['title'])} goes to the campaign {automation._quoted(one.name)}", "info")
            self._tell()
            self.watcher.wake()
        return ""

    def _refuse(self, d: StateDB, cid: int, reason: str, *, join_state: str = "refused") -> str:
        facts = {**_facts(d.get_campaign(cid)), "reason": reason}
        if join_state in ("", "refused"):       # so a press didn't take, and who gets in later joined later
            facts.pop("pressed", None)
        d.set_campaign(cid, join_state=join_state, facts=facts)
        return reason

    def _call(self, d: StateDB, job: str, uuid: str, name: str) -> dict:
        """One job in the background browser. Raises BrowserError."""
        site = sites.site_of(uuid)
        if site == VYRO and clipto_vyro.hurry(d, self.clock(), form=True):
            raise BrowserError("busy")      # a link for Content Rewards goes first
        try:
            return self.home.bridge.call(job, d.clipto_browser() or "chrome", wait=120, uuid=uuid, **_of(site),
                                         **({"name": name} if job == "join" or site == VYRO else {}))
        except BrowserError as e:
            half = "vyro" if site == VYRO else "site"
            if e.reason == "signed_out" and d.set_clipto_signin(half, "ended"):
                self.watcher._broadcaster.publish({"type": "clipto", "signed_out": half})
            raise

    def _browser(self, d: StateDB, job: str, one) -> dict:
        site = sites.site_of(one.uuid)
        try:
            return self._call(d, job, one.uuid, one.name)
        except BrowserError as e:
            if e.reason in ("ended", "gone", "apply", "invite", "region") and (job == "join" or site == VYRO):
                raise _Shut("none" if e.reason in ("ended", "gone") else e.reason) from None
            if e.reason == "changed" and job == "join":     # it asks for more, say
                raise _Later(NOT_JOINED, site) from None
            # Join may have been pressed: this one is read again before another is tried.
            pressed = job == "join" and e.reason in ("timeout", "crashed")
            raise _Later(LOOKING if e.reason == "busy" else _BROWSER_SAYS.get(e.reason, UNREACHABLE), site,
                         every=pressed or e.reason in _EVERY_CAMPAIGN, all_there=e.reason in _EVERY_OF_SITE, pressed=pressed) from None

    # ---- not now, or not at all ------------------------------------------------------------------------

    def _note(self, d: StateDB, item, text: str, at: float = 0) -> None:
        if (item["clipto_note"], item["clipto_next_at"]) != (text, at):
            d.move_clipto(item["id"], "looking", "looking", "waiting", clipto_note=text, clipto_next_at=at)
            self._tell()

    def _later(self, d: StateDB, item, watch, late: _Later) -> None:
        """Look again later. How long that goes on counts from the first try
        since the app started; a night the PC slept counts as one hour."""
        why, now, w = late.why, self.clock(), self._waiting.setdefault(item["id"], _Waiting())
        if w.tries:
            w.seconds += min(max(0.0, now - w.last), AGAIN_S[-1])
        if w.tries and w.seconds >= WAITS_S["normal" if watch["clipto_without"] == "normal" else "nothing"]:
            self._no_campaign(d, item, why if why in (clipto_vyro.FULL, clipto_vyro.FULL_TODAY) else sites.about(late.site, TOO_LONG))
            return
        after = SOON_S if why in _SOON else AGAIN_S[min(w.tries, len(AGAIN_S) - 1)]
        if left := _rest(d, d.get_watch_item(item["id"]), watch, why, now, self.home.bridge):
            after = min(after, left + 1)        # when the rest is over, not up to an hour later
        w.tries, w.last = w.tries + (why not in _SOON or not w.tries), now
        self._note(d, item, why, now + after)

    def _no_campaign(self, d: StateDB, item, why: str, again: float = 0) -> None:
        self._waiting.pop(item["id"], None)
        if without(d, item, why, again):
            self.watcher._say(f"{automation._quoted(item['title'])}: {why}", "info")
            self._tell()
            self.watcher.wake()

    # ---- a campaign's page, every hour ---------------------------------------------------------------------

    def _read_campaigns(self, d: StateDB) -> None:
        now = self.clock()
        if not _not_yet(self._list_again, now, SURE_AFTER_S) and clipto_vyro.needs_list(d, now):
            self._list_again = now + SURE_AFTER_S
            self.home.look.refresh(d, only=("vyro",))       # asks at most once an hour
        for row in d.clipto_campaigns_to_read():
            if self._stop.is_set():
                return
            over, asked = _facts(row).get("over") or 0, float(row["checked_at"] or 0)
            if _not_yet(self._read_again.get(row["id"], 0), now, SURE_AFTER_S) or (over and 0 <= now - over < SURE_AFTER_S):
                continue
            if over or not asked or not 0 <= now - asked < READ_EVERY_S:
                try:
                    self._read_campaign(d, row, over, now)
                except Exception as e:
                    print(f"  Clipto Mining: a campaign's page couldn't be read ({type(e).__name__}).")
                    self._read_again[row["id"]] = now + SURE_AFTER_S

    def _read_campaign(self, d: StateDB, row, over: float, now: float) -> None:
        """Is it still open? Asked before its time (`checked_at` 0) when the
        site refused a link: then the answer is also for the link thread."""
        cid, facts, asked = int(row["id"]), _facts(row), bool(row["checked_at"])
        self._read_again[cid] = now + SURE_AFTER_S
        if row["site"] == VYRO:
            self._read_board(d, row, facts, over, now)
            return
        one = lookup.Found(row["site_id"])
        try:
            self.home.look.read(one, facts.get("reach") or "", fresh=True)
            closed = rules.can_join(one.campaign, one.reach, json_field(row["platforms"], []), now) == ("no", "none")
        except lookup.Unreachable as e:
            if e.why != "gone":
                if asked:
                    d.set_campaign(cid, checked_at=now)      # a try counts too
                return
            closed = True
        if closed and over:
            self._ended(d, row, now)
        elif closed:
            d.set_campaign(cid, facts={**facts, "over": now}, **({"checked_at": now} if asked else {}))
        else:
            facts.pop("over", None)
            facts["ends_at"] = rules.ends_at(one.campaign, one.reach)
            d.set_campaign(cid, facts=facts, checked_at=now, **({} if asked else {"join_state": ""}))

    def _read_board(self, d: StateDB, row, facts: dict, over: float, now: float) -> None:
        """Vyro's own list says which campaigns are open, to anybody. It is
        over when two different readings, an hour apart, say so."""
        cid = int(row["id"])
        self.home.look.refresh(d, only=("vyro",))
        read_at, address = d.clipto_lists().get("vyro_read", 0), sites.campaign_address(row["site_id"])
        if not 0 <= now - read_at < READ_EVERY_S + SURE_AFTER_S:
            d.set_campaign(cid, checked_at=now)      # nothing new was heard, and a try counts too
        elif any(p["address"] == address and json_field(p["facts"], {}).get("open", True) for p in d.clipto_pages(VYRO)):
            facts.pop("over", None)
            d.set_campaign(cid, facts=facts, checked_at=now)
        elif not over:
            d.set_campaign(cid, facts={**facts, "over": read_at}, checked_at=now)
        elif read_at - over >= READ_EVERY_S - SURE_AFTER_S:    # a person who looks for a campaign has the list read in between
            self._ended(d, row, now)

    def _ended(self, d: StateDB, row, now: float) -> None:
        d.set_campaign(row["id"], ended_at=datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="seconds"), checked_at=now)
        self.watcher._say(f"The campaign {automation._quoted(row['name'])} ended", "info")
        self._tell()

    # ---- a campaign's video that ends early -------------------------------------------------------------------

    def _settle(self, d: StateDB, item) -> None:
        """What becomes of a campaign's video when the campaign is over, the
        switch went off, or its clips will never be there."""
        watch = d.get_watch(item["watch_id"])
        if watch is None:
            return
        over, off = _over(d.get_campaign(item["clipto_campaign_id"])), watch["clipto"] != "on"
        why = ENDED if over else TURNED_OFF if off else ""
        if item["state"] == "waiting":
            if why:
                self._no_campaign(d, item, why)
            return
        if item["state"] != "queued" or (item["publish_state"] == "done" and not over):
            return
        status = automation._job_status(d, item)
        if item["publish_state"] == "" and why and status in ("queued", "cancelled") and self._unqueue(d, item, watch, why):
            self._tell()
            return
        if status in ("cancelled", None) or (status == "failed" and item["retries"] >= len(automation.PROCESS_RETRY_DELAYS)):
            self._end(d, item, why or (NOT_MADE if status == "failed" else TAKEN_OUT))
        elif over and (item["publish_state"] != "done" or _unsent(d, item)):
            with _lock:     # not in the middle of a send
                mine = item["id"] not in _sending and not _posts(d, item, *_POSTED) and normally(d, item, watch, why)
            if mine:
                self._tell()
                self.watcher.wake()
                return
            self._end(d, item, why, take_off=watch["clipto_without"] != "normal")
        elif off and item["publish_state"] in ("", "publishing"):
            self._end(d, item, why)

    def _unqueue(self, d: StateDB, item, watch, why: str) -> bool:
        """Its job hasn't started: it goes on as any other video of the
        channel, or doesn't run at all."""
        job = d.get_job(item["job_id"])
        if watch["clipto_without"] != "normal":
            if job is not None and job["status"] == "queued" and not d.drop_waiting_job(job["id"]):
                return False    # it started just now
            return d.move_clipto(item["id"], "campaign", "skipped", "queued", state="skipped", reason=why, clipto_note=why, job_id=0)
        if job is None or job["status"] != "queued":
            return False
        payload = json.loads(job["payload"])
        if payload.pop("clipto", None) is not None and not d.change_waiting_job(job["id"], job["payload"], payload):
            return False
        return d.move_clipto(item["id"], "campaign", "normal", "queued", clipto_note=why)

    def _end(self, d: StateDB, item, why: str, *, take_off: bool | None = None) -> None:
        """No more clips of this video go to the campaign. `take_off`: the
        campaign is over: its waiting posts come off the schedule, or go out
        without their links (False). None: what is planned goes out and its
        links go in."""
        with _lock:
            if item["id"] in _sending:
                return          # a send is on its way: after it
            out = _posts(d, item, *_POSTED)
            # From here on the watcher sends nothing more of it.
            state = "done" if out or item["publish_state"] == "done" else "off"
            if out and take_off is None:
                moved = d.move_clipto(item["id"], "campaign", "campaign", "queued", publish_state=state, publish_retry_at=0,
                                      clipto_note=why)
            elif not out:
                moved = d.move_clipto(item["id"], "campaign", "ended", "queued", publish_state=state, publish_retry_at=0,
                                      clipto_note=why)
            else:
                moved = d.move_clipto(item["id"], "campaign", "campaign", "queued", publish_state=state, publish_retry_at=0)
        if not moved:
            return
        if out and take_off is not None:
            if take_off and clipto_links.take_off(d, item["id"], why):
                return          # some couldn't be taken off yet: asked again on the next look
            if not take_off:
                clipto_links.cancel_links(d, item["id"], why)
            d.move_clipto(item["id"], "campaign", "ended", "queued", clipto_note=why)
        self._tell()

    # ---- after a switch went off ---------------------------------------------------------------------------------

    def _stopping(self, d: StateDB) -> None:
        for watch in d.list_watches():
            if not watch["clipto_stopping"]:
                continue
            if watch["clipto"] == "on":
                d.set_watch(watch["id"], clipto_stopping=0)
                continue
            left = clipto_links.left(d, watch["id"])
            if watch["clipto_stopping"] == 2 and any(left.values()):
                for item in d.clipto_items("campaign", "ended", watch_id=watch["id"]):
                    if item["state"] == "queued" and not clipto_links.take_off(d, item["id"], STOPPED):
                        d.move_clipto(item["id"], "campaign", "ended", "queued", clipto_note=STOPPED)
                left = clipto_links.left(d, watch["id"])
            busy = [i for i in d.clipto_items("looking", "campaign", watch_id=watch["id"])
                    if i["state"] == "waiting" or (i["state"] == "queued" and i["publish_state"] in ("", "publishing"))]
            if not busy and not any(left.values()):
                d.stop_clipto(watch["id"], watch["clipto_stopping"])
                self._tell()


def _of(site: str) -> dict:
    """The site of a browser's job, left out for Content Rewards."""
    return {"site": site} if site == VYRO else {}


def _print(line: str) -> str:
    """A line of a signed-in page as it is kept: only to know it again."""
    return hashlib.sha256(str(line).encode("utf-8", "replace")).hexdigest()[:12]


def _add(to: rules.Rules, more: rules.Rules) -> None:
    """What showed only after joining, on top of what everybody sees. Vyro's
    own hashtag doesn't count toward the five."""
    to.hashtags = list(dict.fromkeys([*to.hashtags, *more.hashtags]))[:5 + (vyro.HASHTAG in to.hashtags)]
    to.mention = to.mention or more.mention
