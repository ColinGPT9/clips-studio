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

The site judges, the app does the work. Nothing here looks at who the person
is, how many views or followers they have, what it pays or what it is about.
Nothing asks and nothing waits for a person: what can't be done is skipped
with a plain reason, or tried again later.
"""

from __future__ import annotations

import copy
import dataclasses
import hashlib
import json
import shutil
import threading
import time
import traceback
from datetime import datetime, timezone

from campaigns import lookup, rules, sites
from campaigns import queue as submissions
from campaigns.model import json_field
from core import queue, storage_hold
from core.state import StateDB
from server import automation, clipto_links
from server.clipto_bridge import BrowserError

EVERY_S = 10.0
SITE = sites.CONTENT_REWARDS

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
ROOM = 20 * 1024 ** 3
A_TURN_S = 60                   # how long reading the lists may take before other work gets a turn

LOOKING = "Looking for a campaign…"
READING = "Reading the list of campaigns. The first time takes about 15 minutes."
UNREACHABLE = "Can't reach Content Rewards."
SIGNED_OUT = "Content Rewards signed you out."
ROBOT = "Content Rewards wants to see that a person is there."
CHANGED = "The campaign's page looks different."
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
WRONG_LENGTH = "No clip has the length this campaign asks for."
TOO_LATE = "The campaign ends before these clips could go out."

_BROWSER_SAYS = {"signed_out": SIGNED_OUT, "robot_check": ROBOT, "resting": ROBOT, "changed": CHANGED,
                 "signin_open": WINDOW_OPEN, "no_browser": NO_BROWSER, "blocked": NO_BROWSER, "no_app": NO_BROWSER,
                 "not_allowed": NO_BROWSER}
#: What the browser says about itself or the whole site: no other campaign fares better now.
_EVERY_CAMPAIGN = frozenset({"signed_out", "signin_open", "no_browser", "blocked", "no_app", "not_allowed", "busy", "offline"})
_SOON = frozenset({WINDOW_OPEN, NO_BROWSER, SIGNED_OUT, LOOKING})

_IN_TIME = ("queued", "processing", "sending", "waiting_space")
_POSTED = ("queued", "processing", "published", "sending", "removed", "waiting_space")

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


def _posts(d: StateDB, item, *states: str) -> list:
    return submissions.campaign_posts(d, item, states)


def _unsent(d: StateDB, item) -> bool:
    return any(p["state"] != "failed" or p["retry_at"] for p in _posts(d, item, *_IN_TIME, "failed"))


# ---- the job and the post (called by server/jobs.py and server/automation.py) ---------------


def for_job(cfg: dict, asked: dict) -> None:
    """A campaign's video: what its page asks of the clips, for this job only."""
    clips = cfg["clips"]
    clips["ad_label"] = True
    if asked.get("no_logo"):
        clips["watermark"] = None       # also instead of the creator's own branding
        clips["no_logo"] = True
        clips["outro"] = False          # a long video's too, which no clip's options reach
    # A clip runs a beat past its last word.
    low = max(float(clips.get("min_duration") or 0), float(asked.get("min_s") or 0))
    high = min(float(clips.get("max_duration") or 600), float(asked.get("max_s") or 601) - 1)
    if low < high:
        clips["min_duration"], clips["max_duration"] = low, high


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
    campaign = d.get_campaign(item["clipto_campaign_id"])
    facts, title = _facts(campaign), item["title"] or f"{watch['name'] or watch['channel_key']} video"
    asked = {"campaign_id": int(campaign["id"]), **{k: facts.get(k) or 0 for k in ("no_logo", "min_s", "max_s")}}
    job_id = d.clipto_job(item["video_id"])
    if not job_id:
        payload = {**automation.job_payload(watch, item["url"]), "clipto": asked}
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
            if job is None or not d.change_waiting_job(job_id, job["payload"], {**json.loads(job["payload"]), "clipto": asked}):
                return          # it started or went away just now: the next round sees which
    watcher._tag_creator(d, watch, item["video_id"], title)
    _go(d, job_id)
    if d.move_clipto(item["id"], "campaign", "campaign", "waiting", state="queued", job_id=job_id, reason=""):
        watcher._say(f"Queued {automation._quoted(title)} for clipping", "queued", item["url"])
        watcher._worker.notify()
        watcher._broadcaster.publish({"type": "queue"})
        watcher._broadcaster.publish({"type": "automation"})


def _go(d: StateDB, job_id: int) -> None:
    """Run this job, also when other videos wait in a stopped queue."""
    if not queue.start_if_alone(d, job_id):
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


def without(d: StateDB, item, why: str) -> bool:
    """No campaign for this video: what the channel does then. The item is
    still `waiting`, so nothing of it was downloaded for this."""
    watch = d.get_watch(item["watch_id"])
    if watch is not None and watch["clipto_without"] == "normal":
        return d.move_clipto(item["id"], item["clipto_state"], "normal", "waiting", clipto_note=why, clipto_next_at=0, reason="")
    return d.move_clipto(item["id"], item["clipto_state"], "skipped", "waiting", state="skipped", reason=why,
                         clipto_note=why, clipto_next_at=0)


def hold(item, now: float) -> dict:
    """Where another channel would ask the person: a campaign's video waits an
    hour and is tried again, with the reason beside it."""
    return {"publish_state": "publishing", "publish_retry_at": now + HOLD_S} if item["clipto_state"] == "campaign" else {}


def publish(watcher, d: StateDB, item, watch) -> dict:
    """Post a campaign's clips, by themselves, whatever the channel does with others."""
    campaign, now = d.get_campaign(item["clipto_campaign_id"]), watcher._clock()
    facts = _facts(campaign)
    if not goes_on(d, item, watch) or facts.get("over") or not 0 <= now - campaign["checked_at"] < FRESH_S:
        return {}               # the deciding thread ends it, or reads the campaign's page first
    with _lock:
        if item["id"] in _sending or not d.move_clipto(
                item["id"], "campaign", "campaign", "queued", match={"publish_state": ("", "publishing")},
                publish_state="publishing", publish_retry_at=0):
            return {}
        _sending.add(item["id"])
    try:
        if not item["chosen_clips"] or not _posts(d, item, *_POSTED):
            picked, why = pick(d, item, automation.publish_settings(watch), facts, now)
            if not picked and why in (WRONG_LENGTH, TOO_LATE) and normally(d, item, watch, why):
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
    """With "Post normally", clips the campaign doesn't take are like those of
    any other video of the channel: posted, asked about or left alone, as it is
    set up. Nothing of the campaign is in those posts, and no link goes in."""
    return watch is not None and watch["clipto_without"] == "normal" and d.move_clipto(
        item["id"], "campaign", "normal", "queued", match={"publish_state": ("", "publishing")}, publish_state="",
        publish_retry_at=0, publish_attempts=0, publish_error="", chosen_clips="", clipto_note=why)


def pick(d: StateDB, item, settings, facts: dict, now: float) -> tuple[list, str]:
    """The clips that go to the campaign, the best first, or why none does:
    the length it asks for, as many as the channel posts, and only what goes
    out before it ends. The others stay in the Library."""
    clips = d.clips_for_video(item["video_id"])
    if not clips:
        return [], automation._no_clips_error(d.get_outcome(item["video_id"]))
    low, high = facts.get("min_s") or 0, facts.get("max_s") or 0
    fits = [c for c in clips if low <= (long := float(c["end_s"]) - float(c["start_s"])) and (not high or long <= high)]
    if not fits:
        return [], WRONG_LENGTH
    if settings.max_posts:
        fits = fits[:settings.max_posts]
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


def look_again(d: StateDB, campaign) -> None:
    """One that couldn't be done is taken up as if it were being joined: its
    page is read, and Join is pressed only if it still shows not joined."""
    d.set_campaign(campaign["id"], join_state="joining")


def stop_these(d: StateDB, watch) -> None:
    """After it was turned off: what still waits doesn't go out either."""
    d.set_watch(watch["id"], clipto_stopping=2)


def doing(d: StateDB, watch, now: float) -> dict:
    """The fold's one line: {"text", "at"}: `at` is when it tries again, 0 for no time."""
    for item in d.watch_items(watch_id=watch["id"], limit=50):
        if item["state"] == "waiting" and item["clipto_state"] == "looking":
            return {"text": item["clipto_note"] or LOOKING, "at": item["clipto_next_at"] if _not_yet(item["clipto_next_at"], now, AGAIN_S[-1]) else 0}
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
    """It can't be told or done now. `every`: no other campaign fares better."""

    def __init__(self, why: str, *, every: bool = False):
        super().__init__(why)
        self.why, self.every = why, every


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
        self._sign_in_again = 0.0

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
        for item in d.clipto_items("campaign"):
            self._settle(d, item)
        for item in d.clipto_items("looking"):
            if self._stop.is_set():
                return
            self._decide(d, item)
        self._stopping(d)

    def _sign_in_back(self, d: StateDB) -> None:
        """While the site's half of the sign-in is gone, the page is looked at
        now and then: nobody may be there, and it may have been read wrong."""
        now = self.clock()
        if d.clipto_signin()["site"] == "ok" or _not_yet(self._sign_in_again, now, SIGN_IN_EVERY_S):
            return
        self._sign_in_again, browser = now + SIGN_IN_EVERY_S, d.clipto_browser()
        try:
            here = self.home.bridge.call("check_sign_in", browser or "chrome", wait=120)["signed_in"]
        except BrowserError:
            self._sign_in_again = now + SURE_AFTER_S
            return
        if here and d.clipto_browser() == browser and d.set_clipto_signin("site", "ok"):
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
            self._later(d, item, watch, e.why)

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
            raise _Later(UNREACHABLE if found.reason != "changed" else CHANGED)
        # One that was being joined, or was chosen for this video, is taken up again.
        fits = sorted(found.fits, key=lambda one: not self._begun(d, item, one))
        reason, wait = "", None
        for one in fits:
            try:
                reason = self._join(d, item, watch, one, places)
            except _Later as e:
                if e.every:
                    raise
                wait = wait or e
                continue
            if not reason:
                return
        if wait is not None:
            raise wait
        if found.skipped:       # named in the list, with a link to its page
            self._keep(d, item, found.skipped[0])
        self._no_campaign(d, item, rules.REASONS[found.reason or reason or "none"])

    def _find(self, d: StateDB, item, watch, places) -> lookup.Answer | None:
        """The answer of the lists, or None while they are still being read."""
        look, end = self.home.look, time.monotonic() + A_TURN_S

        def off() -> bool:
            row = d.get_watch(watch["id"])
            return self._stop.is_set() or row is None or row["clipto"] != "on"

        who, llm = look.who(d, watch), self._llm(d)
        # A hit ends the reading at once. Is it over or somebody else's, the
        # rest is read after all.
        said = look.refresh(d, stop=lambda: off() or time.monotonic() > end or bool(look.hits(d, who)))
        found = look.find(d, who, places, llm)
        if found.state != "campaign" and said == "stopped":
            said = look.refresh(d, stop=lambda: off() or time.monotonic() > end)
            found = look.find(d, who, places, llm)
            if found.state != "campaign" and said == "stopped":
                self._note(d, item, READING)
                return None
        return found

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
        row = d.site_campaign(SITE, one.uuid)
        return row is not None and (row["join_state"] == "joining" or row["id"] == item["clipto_campaign_id"])

    @staticmethod
    def _wanted(d: StateDB, item) -> bool:
        """Whether the video is still to be given a campaign, as it is now."""
        watch, item = d.get_watch(item["watch_id"]), d.get_watch_item(item["id"])
        return (watch is not None and watch["clipto"] == "on" and bool(watch["enabled"]) and automation.is_enabled(d)
                and item is not None and item["state"] == "waiting" and item["clipto_state"] == "looking")

    def _keep(self, d: StateDB, item, one, **fields):
        """The campaign's row, and the video beside it."""
        if not one.uuid:
            return None
        facts = _facts(d.site_campaign(SITE, one.uuid))
        _add(one.rules, rules.Rules(**facts.get("added") or {}))
        facts.update(one.facts() if one.campaign else {})
        facts.pop("over", None)
        cid = d.keep_site_campaign(SITE, one.uuid, one.name, method=SITE)
        fields = {"name": one.name, "facts": facts, "platforms": facts.get("platforms") or [], "ended_at": "",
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
        row = d.site_campaign(SITE, one.uuid)
        if row is not None and row["join_state"] == "refused":
            if 0 <= self.clock() - row["checked_at"] < REFUSED_S:
                return _facts(row).get("reason") or "none"
            look_again(d, row)
        if d.clipto_signin() != {"site": "ok", "api": "ok"}:
            raise _Later(SIGNED_OUT, every=True)
        row = self._keep(d, item, one)
        cid, facts = int(row["id"]), _facts(row)
        page = self._browser(d, "read", one)
        if page["joined"] is None:
            raise _Later(CHANGED)
        before = None
        if page["joined"]:
            if row["join_state"] == "joining":      # ended after the press: what showed before it was kept
                before = facts.get("before")
        else:
            now = self.clock()
            tries = [t for t in facts.get("tries") or [] if 0 <= now - t < 86400]
            if len(tries) >= JOINS_A_DAY:
                raise _Later(CHANGED)
            # Reading took a while, and joining can't be taken back.
            if not self._wanted(d, item):
                return ""
            before = [_print(line) for line in page.get("lines") or []]
            facts.update(tries=[*tries, now], before=before)
            facts.pop("added", None)
            d.set_campaign(cid, join_state="joining", facts=facts)
            try:
                self._browser(d, "join", one)
            except _Later as e:
                if e.why in ("ended", "gone"):
                    return self._refuse(d, cid, "none", join_state="")
                if e.why in ("apply", "invite"):
                    return self._refuse(d, cid, e.why)
                raise
            page = self._browser(d, "read", one)
            if not page["joined"]:
                raise _Later(CHANGED)
            self.watcher._say(f"Joined the campaign {automation._quoted(one.name)}", "info")
        # The same points once more: some rules show only to those who joined.
        try:
            seen = sites.campaign_from(page.get("campaign") or {}, one.uuid)
        except ValueError:
            raise _Later(CHANGED) from None
        if seen.status not in (None, "active"):
            return self._refuse(d, cid, "none", join_state="joined")
        llm = self._llm(d)
        one.campaign = dataclasses.replace(one.campaign, rules=list(dict.fromkeys([*one.campaign.rules, *seen.rules])),
                                           settings={**one.campaign.settings, **{k: v for k, v in seen.settings.items() if v}})
        self.home.look.judge(one, watch["name"], llm)
        if before is not None:
            new = [line for line in page.get("lines") or [] if _print(line) not in before]
            facts["added"] = dataclasses.asdict(rules.read(sites.Campaign(one.uuid), name=watch["name"], llm=llm, more=new))
        added = rules.Rules(**facts.get("added") or {})
        _add(one.rules, added)
        facts.update(one.facts())
        d.set_campaign(cid, facts=facts)
        if reason := one.reason or added.cannot:
            return self._refuse(d, cid, reason)
        facts.pop("before", None)
        d.set_campaign(cid, join_state="joined", facts=facts, checked_at=self.clock())
        if d.move_clipto(item["id"], "looking", "campaign", "waiting", clipto_campaign_id=cid, clipto_note="",
                         clipto_next_at=0, reason=""):
            self._waiting.pop(item["id"], None)
            self.watcher._say(f"{automation._quoted(item['title'])} goes to the campaign {automation._quoted(one.name)}", "info")
            self._tell()
            self.watcher.wake()
        return ""

    def _refuse(self, d: StateDB, cid: int, reason: str, *, join_state: str = "refused") -> str:
        d.set_campaign(cid, join_state=join_state, facts={**_facts(d.get_campaign(cid)), "reason": reason})
        return reason

    def _browser(self, d: StateDB, job: str, one) -> dict:
        args = {"uuid": one.uuid, **({"name": one.name} if job == "join" else {})}
        try:
            return self.home.bridge.call(job, d.clipto_browser() or "chrome", wait=120, **args)
        except BrowserError as e:
            if e.reason in ("ended", "gone", "apply", "invite") and job == "join":
                raise _Later(e.reason) from None
            if e.reason == "signed_out" and d.set_clipto_signin("site", "ended"):
                self.watcher._broadcaster.publish({"type": "clipto", "signed_out": "site"})
            # Join may have been pressed: this one is read again before another is tried.
            pressed = job == "join" and e.reason in ("timeout", "crashed")
            raise _Later(LOOKING if e.reason == "busy" else _BROWSER_SAYS.get(e.reason, UNREACHABLE),
                         every=pressed or e.reason in _EVERY_CAMPAIGN) from None

    # ---- not now, or not at all ------------------------------------------------------------------------

    def _note(self, d: StateDB, item, text: str, at: float = 0) -> None:
        if (item["clipto_note"], item["clipto_next_at"]) != (text, at):
            d.move_clipto(item["id"], "looking", "looking", "waiting", clipto_note=text, clipto_next_at=at)
            self._tell()

    def _later(self, d: StateDB, item, watch, why: str) -> None:
        """Look again later. How long that goes on counts from the first try
        since the app started; a night the PC slept counts as one hour."""
        now, w = self.clock(), self._waiting.setdefault(item["id"], _Waiting())
        if w.tries:
            w.seconds += min(max(0.0, now - w.last), AGAIN_S[-1])
        if w.tries and w.seconds >= WAITS_S["normal" if watch["clipto_without"] == "normal" else "nothing"]:
            self._no_campaign(d, item, TOO_LONG)
            return
        after = SOON_S if why in _SOON else AGAIN_S[min(w.tries, len(AGAIN_S) - 1)]
        w.tries, w.last = w.tries + (why not in _SOON or not w.tries), now
        self._note(d, item, why, now + after)

    def _no_campaign(self, d: StateDB, item, why: str) -> None:
        self._waiting.pop(item["id"], None)
        if without(d, item, why):
            self.watcher._say(f"{automation._quoted(item['title'])}: {why}", "info")
            self._tell()
            self.watcher.wake()

    # ---- a campaign's page, every hour ---------------------------------------------------------------------

    def _read_campaigns(self, d: StateDB) -> None:
        now = self.clock()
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
            d.set_campaign(cid, ended_at=datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="seconds"), checked_at=now)
            self.watcher._say(f"The campaign {automation._quoted(row['name'])} ended", "info")
            self._tell()
        elif closed:
            d.set_campaign(cid, facts={**facts, "over": now}, **({"checked_at": now} if asked else {}))
        else:
            facts.pop("over", None)
            facts["ends_at"] = rules.ends_at(one.campaign, one.reach)
            d.set_campaign(cid, facts=facts, checked_at=now, **({} if asked else {"join_state": ""}))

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


def _print(line: str) -> str:
    """A line of a signed-in page as it is kept: only to know it again."""
    return hashlib.sha256(str(line).encode("utf-8", "replace")).hexdigest()[:12]


def _add(to: rules.Rules, more: rules.Rules) -> None:
    """What showed only after joining, on top of what everybody sees."""
    to.hashtags = list(dict.fromkeys([*to.hashtags, *more.hashtags]))[:5]
    to.mention, to.no_logo = to.mention or more.mention, to.no_logo or more.no_logo
    if more.min_s or more.max_s:
        to.min_s, to.max_s = more.min_s or to.min_s, more.max_s or to.max_s
